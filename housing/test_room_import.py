from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from . import models as m


class RoomImportTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("room-import-test")
        self.client.force_login(self.admin)
        self.campus = m.Campus.objects.create(name="测试校区")
        self.url = reverse("admin:housing_room_import")
        self.template_url = reverse("admin:housing_room_import_template")
        self.changelist = reverse("admin:housing_room_changelist")

    def preview(self, *lines):
        data = "\ufeff校区,楼栋,楼层,房号,适住性别,床位数\n" + "\n".join(lines)
        upload = SimpleUploadedFile("房源.csv", data.encode("utf-8"))
        return self.client.post(self.url, {"file": upload, "action": "preview"})

    def confirm(self, preview):
        return self.client.post(self.url, {"action": "confirm", "token": preview.context["confirmation"]})

    def test_room_import_creates_once_and_extends_existing_beds(self):
        self.assertContains(self.client.get(self.changelist), self.url)
        self.assertContains(self.client.get(self.template_url), "校区,楼栋,楼层,房号,适住性别,床位数")
        rows = ["测试校区,4 栋,1,0101,女,4", "测试校区,4 栋,1,0102,男,4"]
        preview = self.preview(*rows)
        self.assertEqual(preview.context["totals"], {"buildings": 1, "rooms": 2, "beds": 8, "unchanged": 0})
        self.assertEqual(m.Building.objects.count(), 0)
        self.assertEqual(m.Room.objects.count(), 0)
        self.assertEqual(m.Bed.objects.count(), 0)
        self.assertRedirects(self.confirm(preview), self.changelist)
        self.assertEqual(m.Building.objects.count(), 1)
        self.assertEqual(m.Bed.objects.count(), 8)
        repeated = self.preview(*rows)
        self.assertEqual(repeated.context["totals"]["unchanged"], 2)
        self.assertFalse(repeated.context["confirmation"])

        room = m.Room.objects.get(number="0101")
        old_bed = room.beds.get(number="1")
        old_bed.enabled = False
        old_bed.save(update_fields=["enabled"])
        preview = self.preview("测试校区,4 栋,1,0101,女,6")
        self.assertEqual(preview.context["rows"][0].new_beds, ["5", "6"])
        self.assertContains(preview, "5、6")
        self.assertRedirects(self.confirm(preview), self.changelist)
        self.assertEqual(set(room.beds.values_list("number", flat=True)), set("123456"))
        old_bed.refresh_from_db()
        self.assertFalse(old_bed.enabled)

    def test_conflicts_and_stale_previews_do_not_write_any_rows(self):
        building = m.Building.objects.create(campus=self.campus, name="4 栋")
        room = m.Room.objects.create(building=building, floor=1, number="101", sex=m.Sex.FEMALE)
        m.Bed.objects.bulk_create([m.Bed(room=room, number=str(number)) for number in range(1, 5)])
        new = "测试校区,5 栋,1,101,男,4"
        preview = self.preview(
            new, "测试校区,4 栋,1,101,男,4", "测试校区,5 栋,1,101,男,5",
        )
        self.assertContains(preview, "楼层或适住性别不一致")
        self.assertContains(preview, "同一寝室资料冲突")
        self.assertFalse(preview.context["confirmation"])

        preview = self.preview(new, "测试校区,4 栋,1,101,女,3")
        self.assertContains(preview, "已有 4 张床")
        self.assertFalse(preview.context["confirmation"])

        preview = self.preview(new, "测试校区,4 栋,1,101,女,5")
        room.floor = 2
        room.save(update_fields=["floor"])
        self.assertContains(self.confirm(preview), "房源资料已变更，请重新预览")
        self.assertEqual(m.Building.objects.count(), 1)
        self.assertEqual(m.Bed.objects.count(), 4)

    def test_staff_without_bed_permission_cannot_import(self):
        staff = get_user_model().objects.create_user("room-read-only", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(self.template_url).status_code, 403)
