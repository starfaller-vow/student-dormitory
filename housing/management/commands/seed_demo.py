import os
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from housing import models as m
from housing import services as s


DEMO_NAMES = ("林晓晨", "周子涵", "陈思远", "何嘉宁", "赵清禾", "刘宇辰")
DEFAULT_DEMO_PASSWORD = "123456"


def demo_number(batch, student):
    return f"102400{batch * 1000 + student:04d}"


QUESTIONS = [
    ("你通常几点起床？", [("7 点前", 0), ("7–9 点", 1), ("9 点后", 2)]),
    ("你平时会午睡吗？", [("基本每天午睡", 0), ("困了才睡", 1), ("很少午睡", 2)]),
    ("你通常几点睡觉？", [("晚上 10 点前", 0), ("晚上 10 点到零点前", 1), ("零点及以后", 2)]),
    ("你在寝室打游戏时，通常会外放声音或开麦交流吗？", [
        ("很少在寝室打游戏", 0), ("戴耳机，很少开麦", 0),
        ("戴耳机，轻声开麦", 1), ("有时外放或大声开麦", 2),
    ]),
]


class Command(BaseCommand):
    help = "在实验库创建虚构的学生、房源和三个阶段演示批次。"

    @transaction.atomic
    def handle(self, *args, **options):
        accounts = get_user_model()
        if accounts.objects.filter(username="demo_admin").exists():
            self.stdout.write("演示账号已存在，保留当前数据。")
            return
        password = os.environ.get("DORM_DEMO_PASSWORD", DEFAULT_DEMO_PASSWORD)
        admin = accounts.objects.create_superuser("demo_admin", password=password, first_name="演示宿管")
        dep = m.Department.objects.create(name="人工智能学院（演示）")
        group1 = m.ClassGroup.objects.create(name="人工智能 1 班", year=2026, department=dep)
        group2 = m.ClassGroup.objects.create(name="人工智能 2 班", year=2026, department=dep)
        campus = m.Campus.objects.create(name="南湖校区（演示）")
        building = m.Building.objects.create(name="3 栋", campus=campus)
        version = m.SurveyVersion.objects.create(name="生活习惯四题")
        for pos, (prompt, options) in enumerate(QUESTIONS, 1):
            q = m.Question.objects.create(version=version, order=pos, prompt=prompt)
            for order, (label, band) in enumerate(options, 1):
                m.Option.objects.create(question=q, text=label, order=order, band=band)
        titles = ["新生自选演示", "新生问卷演示", "换校区补分演示"]
        now = timezone.now()
        hour = timedelta(hours=1)
        for i, (name, offsets) in enumerate(zip(titles, [(-72, -2, 72), (-24, 24, 72), (-72, -48, -2)]), 1):
            start, choose, finish = [now + offset * hour for offset in offsets]
            batch = m.Batch.objects.create(
                name=name, is_demo=True, kind="TRANSFER" if i == 3 else "NEW",
                campus=campus, survey=version, survey_from=start, select_from=choose, select_until=finish,
                allocation_due=finish + 12 * hour, checkin_from=finish + 24 * hour,
                checkin_until=finish + 48 * hour,
            )
            created_parts = []
            for j, student_name in enumerate(DEMO_NAMES, 1):
                number = demo_number(i, j)
                account = accounts.objects.create_user(number, password=password, first_name=student_name)
                group = group1 if i != 1 or j <= 5 else group2
                student = m.Student.objects.create(number=number, name=student_name,
                                                   group=group, sex="M", account=account)
                created_parts.append(m.Participant.objects.create(batch=batch, student=student, group=group, sex="M"))
            for j in (1, 2):
                room = m.Room.objects.create(building=building, number=f"{i + 1}0{j}", floor=i + 1, sex="M")
                for bed in range(1, 5):
                    m.Bed.objects.create(room=room, number=str(bed))
                grant = m.Grant.objects.create(batch=batch, room=room)
                if i == 1 and j == 2:
                    m.Quota.objects.create(grant=grant, group=group1, count=3)
                    m.Quota.objects.create(grant=grant, group=group2, count=1)
                else:
                    m.Quota.objects.create(grant=grant, group=group1, count=4)
            s.publish(batch, admin)
            for j, part in enumerate(created_parts):
                if i == 2 or j == 1:
                    continue
                sub = m.Submission.objects.create(participant=part)
                for q in version.questions.all():
                    choice = list(q.options.all())[(j + q.order) % q.options.count()]
                    m.Answer.objects.create(submission=sub, question=q, option=choice)
            if i == 1:
                first_room = batch.grants.order_by("id").first().room
                s.select_bed(created_parts[2], first_room.beds.first(), None, created_parts[2].student.account)
        for j in (1, 2):
            room = m.Room.objects.create(building=building, number=f"50{j}", floor=5, sex="M")
            for bed in range(1, 5):
                m.Bed.objects.create(room=room, number=str(bed))
        self.stdout.write(self.style.SUCCESS("演示数据已创建。账号 demo_admin 或 1024001001、1024002001、1024003001。"))
