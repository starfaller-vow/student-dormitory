from datetime import timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from . import imports as i, models as m, services as s


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ImportsTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("tester", password="EntrySecure!487")
        self.client.force_login(self.admin)
        campus = m.Campus.objects.create(name="测试校区")
        self.building = m.Building.objects.create(name="测试楼", campus=campus)
        now = timezone.now()
        survey = m.SurveyVersion.objects.create(name="测试问卷")
        self.batch = m.Batch.objects.create(
            name="测试分配", kind=m.Batch.Kind.NEW, campus=campus, survey=survey,
            survey_from=now, select_from=now + timedelta(hours=1), select_until=now + timedelta(hours=2),
            allocation_due=now + timedelta(hours=3), checkin_from=now + timedelta(hours=4),
            checkin_until=now + timedelta(hours=5),
        )
        self.archive = reverse("admin:housing_student_import")
        self.roster = reverse("roster_import", args=[self.batch.pk])
        self.bulk = reverse("bulk_rooms", args=[self.batch.pk])

    def preview(self, url, records):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(i.HEADERS)
        for record in records:
            sheet.append(record)
        data = BytesIO()
        workbook.save(data)
        return self.client.post(url, {"file": SimpleUploadedFile("名单.xlsx", data.getvalue()), "action": "preview"})

    def confirm(self, url, response, **data):
        token = response.context["confirmation"]
        self.assertTrue(token)
        return self.client.post(url, {"action": "confirm", "token": token, **data}, follow=True)

    def test_workbook_import_roster_bulk_grants_and_password(self):
        records = [("1024000101", "林清宁", "男", "测试学院", "2026", "一班"),
                   ("1024000102", "沈予安", "女", "测试学院", "2026", "一班")]
        result = self.preview(self.archive, records)
        self.assertContains(result, "新增 2 人")
        self.assertEqual(m.Student.objects.count(), 0)
        self.confirm(self.archive, result)
        student = m.Student.objects.get(number=records[0][0])
        self.assertEqual(student.account.username, student.number)
        self.assertTrue(student.account.check_password(i.INITIAL_PASSWORD))

        result = self.preview(self.roster, records)
        self.assertContains(result, "新增 2 人")
        self.assertEqual(self.batch.participants.count(), 0)
        self.confirm(self.roster, result)
        self.assertEqual(self.batch.participants.count(), 2)

        for sex in ("M", "F"):
            room = m.Room.objects.create(building=self.building, number=sex, floor=1, sex=sex)
            m.Bed.objects.bulk_create([m.Bed(room=room, number=str(number)) for number in range(1, 5)])
        options = {"building": self.building.pk, "floor_from": 1, "floor_to": 1}
        result = self.client.post(self.bulk, {"action": "preview", **options})
        self.assertEqual(len(result.context["plan"]), 2)
        self.assertEqual(self.batch.grants.count(), 0)
        self.confirm(self.bulk, result, **options)
        self.assertEqual(self.batch.grants.count(), 2)
        self.assertEqual(list(m.Quota.objects.values_list("count", flat=True)), [4, 4])
        s.validate_publish(self.batch)

        self.client.force_login(student.account)
        self.assertEqual(self.client.get(self.roster).status_code, 403)
        self.assertContains(self.client.get(reverse("student_profile")), "林清宁")
        self.assertContains(self.client.post(reverse("student_profile"), {
            "old_password": i.INITIAL_PASSWORD, "new_password1": "OnlyDorm!4817", "new_password2": "OnlyDorm!4817",
        }, follow=True), "密码已修改")
        self.client.force_login(self.admin)
        result = self.preview(self.archive, records)
        self.assertContains(result, "新增 0 人，已存在 2 人")
        student.account.refresh_from_db()
        self.assertTrue(student.account.check_password("OnlyDorm!4817"))

    def test_room_plan_shares_tail_rooms_only_within_department_and_sex(self):
        records = [
            [index + 2, f"{1024000101 + index}", f"同学{index}", sex, department, "2026", group]
            for index, (sex, department, group) in enumerate([
                ("男", "同院系", "一班"), ("男", "同院系", "二班"),
                ("男", "同院系", "三班"), ("男", "同院系", "四班"),
                ("女", "同院系", "一班"), ("男", "其他院系", "一班"),
            ])
        ]
        i.import_archives(records, self.admin)
        i.import_roster(self.batch, [row[:2] for row in records], self.admin)
        for number, sex in enumerate(("M", "M", "F"), 1):
            room = m.Room.objects.create(building=self.building, number=str(number), floor=1, sex=sex)
            m.Bed.objects.bulk_create([m.Bed(room=room, number=str(bed)) for bed in range(1, 5)])

        response = self.client.post(self.bulk, {"action": "preview"})
        self.assertFalse(response.context["shortages"])
        self.assertEqual(response.context["mixed_count"], 1)
        self.assertEqual(self.batch.grants.count(), 0)
        self.assertContains(response, "混寝")
        self.confirm(self.bulk, response)
        self.assertEqual(self.batch.grants.count(), 3)
        mixed = next(grant for grant in self.batch.grants.all() if grant.quotas.count() == 4)
        self.assertEqual(mixed.room.sex, m.Sex.MALE)
        self.assertEqual(list(mixed.quotas.values_list("count", flat=True)), [1] * 4)
        self.assertEqual(set(mixed.quotas.values_list("group__department__name", flat=True)), {"同院系"})
        s.validate_publish(self.batch)

    def test_fullwidth_quota_and_stale_room_plan(self):
        department = m.Department.objects.create(name="测试学院")
        group = m.ClassGroup.objects.create(name="一班", year=2026, department=department)
        self.assertEqual(i.parse_quotas(f" {group.pk} ： 4 "), {group.pk: 4})
        with self.assertRaises(s.RuleError):
            i.parse_quotas(f"{group.pk}:3 {group.pk}：1")
        row = [2, "1024000101", "林清宁", "男", "测试学院", "2026", "一班"]
        i.import_archives([row], self.admin)
        i.import_roster(self.batch, [row[:2]], self.admin)
        room = m.Room.objects.create(building=self.building, number="301", floor=3, sex="M")
        m.Bed.objects.create(room=room, number="1")
        plan, shortages = i.plan_rooms(self.batch)
        self.assertFalse(shortages)
        m.Closure.objects.create(room=room, reason="测试停用")
        with self.assertRaises(s.RuleError):
            i.apply_room_plan(self.batch, {}, plan, "", self.admin)
        self.assertEqual(self.batch.grants.count(), 0)
