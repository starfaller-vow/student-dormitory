from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import models as m
from . import services as s


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ScheduleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", verbosity=0)
        cls.admin = get_user_model().objects.get(username="demo_admin")
        cls.student = m.Participant.objects.get(student__account__username="1024002001")
        cls.batch = cls.student.batch

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse("schedule", args=[self.batch.pk])

    def switch(self, phase, batch=None, version=None):
        batch = batch or self.batch
        data = {"phase": phase, "hours": "1", "version": version or s.schedule_version(batch)}
        response = self.client.post(reverse("schedule", args=[batch.pk]), data, follow=True)
        batch.refresh_from_db()
        return response

    def schedule_data(self):
        return {"version": s.schedule_version(self.batch), "reason": "测试调整",
                **{key: timezone.localtime(getattr(self.batch, key)).strftime("%Y-%m-%dT%H:%M:%S")
                   for key in s.SCHEDULE_FIELDS}}

    def test_demo_workflow_and_stale_student_requests(self):
        self.assertContains(self.client.get(self.url), "立即开放问卷")
        self.switch("allocation")
        self.switch("survey")
        self.assertEqual(self.batch.phase(), "survey")
        self.assertEqual(self.batch.select_from - self.batch.survey_from, timedelta(hours=1))
        student = self.student.student.account
        question = self.batch.survey.questions.first()
        s.save_answers(self.student, {question.pk: question.options.first().pk}, student)
        self.switch("choose")
        self.assertEqual(self.batch.phase(), "choose")
        with self.assertRaises(s.RuleError):
            s.save_answers(self.student, {}, student)
        self.assertTrue(m.Submission.objects.filter(participant=self.student).exists())
        self.client.force_login(student)
        self.assertContains(self.client.get(reverse("home")), "查看可选寝室")
        self.client.force_login(self.admin)
        self.switch("allocation")
        bed = self.batch.grants.first().room.beds.first()
        with self.assertRaises(s.RuleError):
            s.select_bed(self.student, bed, None, student)
        self.assertEqual(m.Event.objects.filter(action="调整批次时间").count(), 4)

    def test_no_rewind_after_booking_or_confirmation(self):
        booked = m.Batch.objects.get(name="新生自选演示")
        self.assertContains(self.switch("survey", booked), "已有选床记录")
        self.assertEqual(booked.phase(), "choose")
        self.switch("allocation")
        s.confirm_run(s.generate_run(self.batch, self.admin), self.admin)
        self.assertContains(self.switch("choose"), "已有补分确认")
        self.assertEqual(self.batch.phase(), "allocation")
        s.finish_batch(self.batch, self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.switch("survey").status_code, 404)

    def test_outdated_preview_cannot_be_reused(self):
        self.switch("allocation")
        run = s.generate_run(self.batch, self.admin)
        self.assertContains(self.switch("choose"), "已作废 1 份")
        self.switch("allocation")
        with self.assertRaises(s.RuleError):
            s.confirm_run(run, self.admin)
        with self.assertRaises(s.RuleError):
            s.adjust(run.items.first(), None, "不再分配", self.admin)
        page = self.client.get(reverse("staff", args=["allocation"]), {"run": run.pk})
        self.assertContains(page, "时间已调整")
        self.assertNotContains(page, "整体确认")
        self.assertFalse(m.Assignment.objects.filter(participant__batch=self.batch).exists())

    def test_formal_batch_and_custom_time(self):
        self.batch.is_demo = False
        self.batch.save(update_fields=["is_demo"])
        old_start = self.batch.survey_from
        self.assertNotContains(self.client.get(self.url), "立即开放问卷")
        self.assertContains(self.switch("choose"), "仅演示批次")
        data = self.schedule_data()
        data["select_from"] = timezone.localtime(self.batch.select_from + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        data["survey_from"] = data["select_from"]
        response = self.client.post(self.url, data, follow=True)
        self.assertContains(response, "时间已更新")
        self.batch.refresh_from_db()
        self.assertEqual(old_start, self.batch.survey_from)
        self.assertEqual(timezone.localtime(self.batch.select_from).strftime("%Y-%m-%dT%H:%M"), data["select_from"])
        self.assertContains(self.client.post(self.url, data, follow=True), "请刷新后重新核对")
        data = self.schedule_data()
        data["select_from"] = data["survey_from"]
        self.assertContains(self.client.post(self.url, data, follow=True), "正式批次只能调整")

    def test_invalid_order_and_staff_only(self):
        data = self.schedule_data()
        data["select_from"] = data["checkin_until"]
        self.assertContains(self.client.post(self.url, data, follow=True), "请核对问卷")
        self.assertEqual(m.Event.objects.filter(action="调整批次时间").count(), 0)
        self.client.force_login(self.student.student.account)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.assertEqual(self.switch("choose").status_code, 403)
