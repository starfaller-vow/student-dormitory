import os
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import models as m
from . import services as s
from .management.commands.seed_demo import DEFAULT_DEMO_PASSWORD


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class HousingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", verbosity=0)

    def setUp(self):
        self.admin = get_user_model().objects.get(username="demo_admin")
        self.choose_batch = m.Batch.objects.get(name="新生自选演示")
        self.allocation_batch = m.Batch.objects.get(name="换校区补分演示")
        self.student1 = self.part("1024001001")

    def part(self, username):
        return m.Participant.objects.get(student__account__username=username)

    def book(self, part, bed=None):
        if not bed:
            grant = part.batch.grants.order_by("id").first()
            bed = s.available(part, grant)[0][0]
        return s.select_bed(part, bed, None, part.student.account)

    def test_accounts_and_staff_pages(self):
        self.assertTrue(self.client.login(username="demo_admin", password=os.environ.get("DORM_DEMO_PASSWORD", DEFAULT_DEMO_PASSWORD)))
        for page in ["desk", "batches", "allocation", "checkin", "moves", "repairs", "history"]:
            response = self.client.get(reverse("staff", args=[page]), {"batch": self.choose_batch.pk})
            self.assertEqual(response.status_code, 200, page)
        self.client.force_login(self.student1.student.account)
        self.assertEqual(self.client.get(reverse("staff", args=["desk"])).status_code, 403)
        for url in [reverse("home"), reverse("survey", args=[self.student1.pk]),
                    reverse("choose", args=[self.student1.pk]), reverse("student_services")]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_optional_questionnaire_and_staff_cutoff(self):
        part = self.part("1024002001")
        q = part.batch.survey.questions.first()
        selected = {q.pk: q.options.first().pk}
        s.save_answers(part, selected, part.student.account)
        self.assertEqual(m.Answer.objects.filter(submission__participant=part).count(), 1)
        s.save_answers(part, {}, part.student.account)
        self.assertFalse(m.Submission.objects.filter(participant=part).exists())
        m.Batch.objects.filter(pk=part.batch_id).update(select_from=timezone.now() - timedelta(minutes=1))
        with self.assertRaises(s.RuleError):
            s.save_answers(part, selected, part.student.account)
        self.assertTrue(self.book(part))

    def test_student_sees_only_own_participation(self):
        self.client.force_login(self.student1.student.account)
        other = self.part("1024001002")
        response = self.client.get(reverse("survey", args=[other.pk]))
        self.assertEqual(response.status_code, 404)

    def test_change_fails_without_ending_old(self):
        original = self.book(self.student1)
        other = self.book(self.part("1024001002"))
        with self.assertRaises(s.RuleError):
            s.select_bed(self.student1, other.bed, original.pk, self.student1.student.account)
        original.refresh_from_db()
        self.assertIsNone(original.ended_at)
        self.assertEqual(s.select_bed(self.student1, original.bed, None, self.student1.student.account), original)

    def test_class_quota_and_detail_permissions(self):
        room = self.choose_batch.grants.order_by("-id").first().room
        beds = list(room.beds.all())
        for idx, name in enumerate(["1024001001", "1024001002", "1024001004"]):
            self.book(self.part(name), beds[idx])
        blocked = self.part("1024001005")
        with self.assertRaises(s.RuleError):
            self.book(blocked, beds[3])
        self.client.force_login(blocked.student.account)
        self.assertRedirects(self.client.get(reverse("room", args=[blocked.pk, room.pk])),
                             reverse("choose", args=[blocked.pk]))
        self.assertEqual(self.book(self.part("1024001006"), beds[3]).bed, beds[3])

    def test_unique_active_bed(self):
        old = self.book(self.student1)
        other = self.part("1024001002")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                m.Assignment.objects.create(student=other.student, bed=old.bed, participant=other,
                                            mode=m.Assignment.Mode.SELF, confirmed_by=other.student.account)

    def test_run_replay_and_atomic_rejection(self):
        run = s.generate_run(self.allocation_batch, self.admin)
        self.assertEqual(s.calculate(run.snapshot, run.seed),
                         {i.participant_id: (i.original_bed_id, i.score) for i in run.items.all()})
        room = run.items.filter(bed__isnull=False).first().bed.room
        s.stop_room(room, "漏水", None, self.admin)
        count, issues = s.confirm_run(run, self.admin)
        self.assertEqual(count, 0)
        self.assertTrue(issues)
        self.assertFalse(s.active().filter(participant__batch=self.allocation_batch).exists())
        self.assertTrue(m.Grant.objects.get(batch=self.allocation_batch, room=room).paused)

    def test_same_class_allocation_precedes_mixed_and_legacy_replay_keeps_old_priority(self):
        snapshot = {
            "students": {"1": ["10", "M"]},
            "answers": {"1": {"1": 0, "2": 0}, "8": {"1": 2, "2": 2}, "9": {"1": 0, "2": 0}},
            "rooms": {
                "2": {"beds": [2], "sex": "M", "residents": [8], "limits": {"10": 1}},
                "3": {"beds": [3], "sex": "M", "residents": [9], "limits": {"10": 1, "11": 0}},
            },
        }
        self.assertEqual(s.calculate(snapshot, 4), {1: (3, 1.0)})
        self.assertEqual(s.calculate(snapshot, 4, rule=s.ALLOCATION_RULE), {1: (2, 0.0)})

        snapshot["students"]["4"] = ["10", "M"]
        result = s.calculate(snapshot, 4, rule=s.ALLOCATION_RULE)
        self.assertEqual({bed for bed, _ in result.values()}, {2, 3})

    def test_equal_questionnaire_scores_fill_an_already_used_same_class_room(self):
        snapshot = {
            "students": {"1": ["10", "M"]},
            "answers": {},
            "rooms": {
                "2": {"beds": [2], "sex": "M", "residents": [], "limits": {"10": 1}},
                "3": {"beds": [3], "sex": "M", "residents": [9], "limits": {"10": 1}},
            },
        }
        for seed in range(5):
            self.assertEqual(s.calculate(snapshot, seed, rule=s.ALLOCATION_RULE), {1: (3, None)})

    def test_allocation_worklist_only_opens_after_bed_selection(self):
        self.client.force_login(self.admin)
        url = reverse("staff", args=["allocation"])
        survey_batch = m.Batch.objects.get(name="新生问卷演示")
        for batch, stage in ((survey_batch, "问卷开放"), (self.choose_batch, "自主选床")):
            with self.subTest(stage=stage):
                response = self.client.get(url, {"batch": batch.pk})
                deadline = timezone.localtime(batch.select_until).strftime("%m-%d %H:%M")
                self.assertContains(response, stage)
                self.assertContains(response, f"自主选床截止 {deadline}")
                for label in ("待补分", "待安排名单", "空床", "生成预览"):
                    self.assertNotContains(response, label)

        response = self.client.get(url, {"batch": self.allocation_batch.pk})
        self.assertContains(response, "待补分<strong>6</strong>", html=True)
        self.assertContains(response, "待安排名单")
        self.assertContains(response, "生成预览")

        run = s.generate_run(self.allocation_batch, self.admin)
        s.confirm_run(run, self.admin)
        s.finish_batch(self.allocation_batch, self.admin)
        response = self.client.get(url, {"run": run.pk})
        self.assertContains(response, "补分方案预览")
        self.assertContains(response, "已确认")
        self.assertNotContains(response, "生成预览")
        self.assertNotContains(response, "待安排名单")

    def test_adjustment_only_lists_current_allocation_beds(self):
        batch = self.allocation_batch
        old_grant = batch.grants.get(room__number="401")
        other_grant = batch.grants.get(room__number="402")
        run = s.generate_run(batch, self.admin)
        stale = run.items.filter(bed__room=old_grant.room).first()
        self.assertIsNotNone(stale)
        spare = m.Room.objects.get(number="501")
        s.set_grant(batch, spare, {stale.participant.group_id: 4}, "测试换房源", self.admin)
        s.change_grant_state(old_grant, "release", "测试换房源", self.admin)

        self.client.force_login(self.admin)
        url = reverse("staff", args=["allocation"])
        response = self.client.get(url, {"run": run.pk})
        self.assertEqual({bed.room_id for bed in response.context["beds"]}, {other_grant.room_id, spare.pk})
        self.assertContains(response, "当前床位已不可选，请重新选择")
        self.assertContains(response, str(stale.original_bed))

        action = reverse("staff_action", args=["adjust"])
        data = {"id": stale.pk, "section": "allocation", "run": run.pk, "reason": "测试改床"}
        with self.subTest("missing selection preserves previous plan"):
            self.assertContains(self.client.post(action, data, follow=True), "请选择新的床位或留待安排")
        with self.subTest("released room is rejected on submit"):
            self.assertContains(self.client.post(action, {**data, "bed": stale.bed_id}, follow=True),
                                "该床位目前不合规")
        stale.refresh_from_db()
        self.assertEqual(stale.bed_id, stale.original_bed_id)
        target = spare.beds.first()
        self.client.post(action, {**data, "bed": target.pk})
        stale.refresh_from_db()
        self.assertEqual(stale.bed_id, target.pk)

    def test_run_success_and_finish(self):
        run = s.generate_run(self.allocation_batch, self.admin)
        count, issues = s.confirm_run(run, self.admin)
        self.assertEqual(count, 6)
        self.assertEqual(issues, [])
        self.assertEqual(s.confirm_run(run, self.admin)[0], 0)
        s.finish_batch(self.allocation_batch, self.admin)
        self.allocation_batch.refresh_from_db()
        self.assertEqual(self.allocation_batch.phase(), "completed")

    def test_emergency_rehousing_and_reopen(self):
        original = self.book(self.student1)
        record = s.stop_room(original.bed.room, "漏水", None, self.admin)
        original.refresh_from_db()
        self.assertIsNotNone(original.ended_at)
        move = m.Move.objects.get(original=original)
        spare = m.Room.objects.get(number="501")
        temporary = s.allocate_move(move, spare.beds.first(), True, self.admin)
        self.assertIsNone(s.formal(self.student1))
        formal = s.allocate_move(move, spare.beds.last(), False, self.admin)
        temporary.refresh_from_db()
        self.assertIsNotNone(temporary.ended_at)
        self.assertEqual(s.formal(self.student1), formal)
        with self.assertRaises(s.RuleError):
            s.restore_room(record, self.admin)
        s.review_closure(record, True, self.admin)
        with self.assertRaises(s.RuleError):
            s.restore_room(record, self.admin)
        for other in m.Move.objects.filter(closure=record).exclude(pk=move.pk):
            s.temporary_address(other, "已核实的校外临住", self.admin)
        s.restore_room(record, self.admin)
        self.assertTrue(m.Grant.objects.get(room=original.bed.room, batch=self.choose_batch).paused)

    def test_in_place_move_and_basic_repairs(self):
        original = self.book(self.student1)
        s.check_in(original, False, self.admin)
        s.submit_repair(self.student1.student, "门锁", "无法关门", self.student1.student.account)
        repair = m.Repair.objects.get(student=self.student1.student)
        s.repair_status(repair, "处理中", "已联系维修人员", self.admin)
        s.repair_status(repair, "已完成", "更换门锁", self.admin)
        s.submit_move(self.student1.student, "作息差异", self.student1.student.account)
        move = m.Move.objects.get(student=self.student1.student)
        s.review_move(move, True, "已核实", self.admin)
        target = s.allocate_move(move, m.Room.objects.get(number="501").beds.first(), False, self.admin)
        with self.assertRaises(s.RuleError):
            s.check_in(target, False, self.admin)
        s.check_in(target, True, self.admin)
        original.refresh_from_db()
        move.refresh_from_db()
        self.assertIsNotNone(original.moved_out_at)
        self.assertEqual(move.status, "完成")

    def test_post_main_routes(self):
        part = self.student1
        bed = s.available(part, part.batch.grants.first())[0][0]
        self.client.force_login(part.student.account)
        url = reverse("confirm_bed", args=[part.pk, bed.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertRedirects(self.client.post(url), reverse("home"))
        self.client.force_login(self.admin)
        target = reverse("staff_action", args=["generate"])
        result = self.client.post(target, {"id": self.allocation_batch.pk, "section": "allocation"})
        self.assertEqual(result.status_code, 302)
        self.assertContains(self.client.get(result.url), "补分方案预览")



    def test_paused_grant_keeps_room_exclusivity(self):
        grant = self.choose_batch.grants.order_by("id").last()
        s.stop_room(grant.room, "停用测试", None, self.admin)
        grant.refresh_from_db()
        self.assertTrue(grant.paused)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                m.Grant.objects.create(batch=self.allocation_batch, room=grant.room, enabled_at=timezone.now())

    def test_withdraw_releases_only_pending_bed(self):
        pending = self.book(self.student1)
        s.withdraw(self.student1, "资格终止", self.admin)
        pending.refresh_from_db()
        self.student1.refresh_from_db()
        self.assertIsNotNone(pending.ended_at)
        self.assertIsNotNone(self.student1.withdrawn_at)
        self.assertFalse(s.active().filter(student=self.student1.student).exists())
