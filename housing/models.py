from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Sex(models.TextChoices):
    MALE = "M", "男"
    FEMALE = "F", "女"


class Named(models.Model):
    name = models.CharField("名称", max_length=80)

    class Meta:
        abstract = True

    def __str__(self):
        return self.name


class Department(Named):
    name = models.CharField("院系", max_length=80, unique=True)

    class Meta:
        verbose_name = "院系"
        verbose_name_plural = "院系"


class Campus(Named):
    name = models.CharField("校区", max_length=80, unique=True)

    class Meta:
        verbose_name = "校区"
        verbose_name_plural = "校区"


class ClassGroup(Named):
    department = models.ForeignKey(Department, on_delete=models.PROTECT)
    year = models.PositiveSmallIntegerField()

    class Meta:
        verbose_name = "班级"
        verbose_name_plural = "班级"
        constraints = [models.UniqueConstraint(fields=["department", "year", "name"], name="uq_class_name")]


class Student(models.Model):
    number = models.CharField("学号", max_length=30, unique=True)
    name = models.CharField("姓名", max_length=40)
    sex = models.CharField("适住性别", max_length=1, choices=Sex)
    group = models.ForeignKey(ClassGroup, on_delete=models.PROTECT)
    account = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="student")

    class Meta:
        verbose_name = "学生"
        verbose_name_plural = "学生"

    def __str__(self):
        return f"{self.number} {self.name}"


class Building(Named):
    campus = models.ForeignKey(Campus, on_delete=models.PROTECT)

    class Meta:
        verbose_name = "宿舍楼"
        verbose_name_plural = "宿舍楼"
        constraints = [models.UniqueConstraint(fields=["campus", "name"], name="uq_building")]

    def __str__(self):
        return f"{self.campus} · {self.name}"


class Room(models.Model):
    building = models.ForeignKey(Building, on_delete=models.PROTECT)
    number = models.CharField("房号", max_length=12)
    floor = models.PositiveSmallIntegerField("楼层")
    sex = models.CharField("适住性别", max_length=1, choices=Sex)

    class Meta:
        verbose_name = "寝室"
        verbose_name_plural = "寝室"
        constraints = [models.UniqueConstraint(fields=["building", "number"], name="uq_room")]
        ordering = ["building_id", "floor", "number"]

    def __str__(self):
        return f"{self.building.name} {self.number} 室"


class Bed(models.Model):
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="beds")
    number = models.CharField("床号", max_length=12)
    enabled = models.BooleanField("基础可用", default=True)

    class Meta:
        verbose_name = "床位"
        verbose_name_plural = "床位"
        constraints = [models.UniqueConstraint(fields=["room", "number"], name="uq_bed")]
        ordering = ["room_id", "number"]

    def __str__(self):
        return f"{self.room} {self.number} 床"


class SurveyVersion(Named):
    class Meta:
        verbose_name = "问卷版本"
        verbose_name_plural = "问卷版本"


class Question(models.Model):
    version = models.ForeignKey(SurveyVersion, on_delete=models.PROTECT, related_name="questions")
    order = models.PositiveSmallIntegerField()
    prompt = models.CharField(max_length=130)

    class Meta:
        verbose_name = "问卷题目"
        verbose_name_plural = "问卷题目"
        ordering = ["order"]
        constraints = [models.UniqueConstraint(fields=["version", "order"], name="uq_question")]

    def __str__(self):
        return self.prompt


class Option(models.Model):
    question = models.ForeignKey(Question, on_delete=models.PROTECT, related_name="options")
    text = models.CharField(max_length=80)
    order = models.PositiveSmallIntegerField()
    band = models.PositiveSmallIntegerField()

    class Meta:
        verbose_name = "问卷选项"
        verbose_name_plural = "问卷选项"
        ordering = ["order"]
        constraints = [models.UniqueConstraint(fields=["question", "order"], name="uq_option")]

    def __str__(self):
        return self.text


class Batch(Named):
    class Kind(models.TextChoices):
        NEW = "NEW", "新生入学"
        TRANSFER = "TRANSFER", "统一换校区"

    kind = models.CharField(max_length=10, choices=Kind)
    campus = models.ForeignKey(Campus, on_delete=models.PROTECT)
    survey = models.ForeignKey(SurveyVersion, on_delete=models.PROTECT)
    is_demo = models.BooleanField(default=False, editable=False)
    survey_from = models.DateTimeField()
    select_from = models.DateTimeField()
    select_until = models.DateTimeField()
    allocation_due = models.DateTimeField()
    checkin_from = models.DateTimeField()
    checkin_until = models.DateTimeField()
    published_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    def phase(self, at=None):
        at = at or timezone.now()
        if self.completed_at:
            return "completed"
        if not self.published_at or at < self.published_at or at < self.survey_from:
            return "draft"
        if at < self.select_from:
            return "survey"
        if at < self.select_until:
            return "choose"
        return "allocation"

    @property
    def stage(self):
        return PHASES[self.phase()]


PHASES = {"draft": "房源准备", "survey": "问卷开放", "choose": "自主选床", "allocation": "批量补分", "completed": "完成"}


class Participant(models.Model):
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="participants")
    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="participations")
    group = models.ForeignKey(ClassGroup, on_delete=models.PROTECT)
    sex = models.CharField(max_length=1, choices=Sex)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdraw_reason = models.CharField(max_length=250, blank=True)
    withdrawn_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["batch", "student"], name="uq_batch_student")]

    def __str__(self):
        return str(self.student)


class Grant(models.Model):
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="grants")
    room = models.ForeignKey(Room, on_delete=models.PROTECT)
    enabled_at = models.DateTimeField(null=True, blank=True)
    released_at = models.DateTimeField(null=True, blank=True)
    paused = models.BooleanField(default=False)
    reason = models.CharField(max_length=250, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["batch", "room"], name="uq_batch_room"),
            models.UniqueConstraint(fields=["room"], condition=Q(enabled_at__isnull=False, released_at__isnull=True), name="ux_room_grant"),
        ]

    def __str__(self):
        return str(self.room)


class Quota(models.Model):
    grant = models.ForeignKey(Grant, on_delete=models.PROTECT, related_name="quotas")
    group = models.ForeignKey(ClassGroup, on_delete=models.PROTECT)
    count = models.PositiveSmallIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["grant", "group"], name="uq_room_class")]


class Submission(models.Model):
    participant = models.OneToOneField(Participant, on_delete=models.PROTECT, related_name="submission")
    updated_at = models.DateTimeField(auto_now=True)


class Answer(models.Model):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="answers")
    question = models.ForeignKey(Question, on_delete=models.PROTECT)
    option = models.ForeignKey(Option, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["submission", "question"], name="uq_answer")]


class Repair(models.Model):
    student = models.ForeignKey(Student, on_delete=models.PROTECT)
    room = models.ForeignKey(Room, on_delete=models.PROTECT)
    category = models.CharField(max_length=40)
    description = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=20, default="待受理")
    notes = models.TextField(blank=True)

    def __str__(self):
        return f"报修 #{self.pk} · {self.room}"


class Closure(models.Model):
    room = models.ForeignKey(Room, on_delete=models.PROTECT)
    repair = models.ForeignKey(Repair, on_delete=models.PROTECT, null=True, blank=True)
    reason = models.CharField(max_length=250)
    opened_at = models.DateTimeField(auto_now_add=True)
    review_at = models.DateTimeField(null=True, blank=True)
    review_passed = models.BooleanField(default=False)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["room"], condition=Q(ended_at__isnull=True), name="ux_active_closure")]


class Move(models.Model):
    student = models.ForeignKey(Student, on_delete=models.PROTECT)
    original = models.ForeignKey("Assignment", on_delete=models.PROTECT, related_name="+")
    participant = models.ForeignKey(Participant, on_delete=models.PROTECT, null=True, blank=True)
    closure = models.ForeignKey(Closure, on_delete=models.PROTECT, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField()
    status = models.CharField(max_length=24, default="待审核")
    notes = models.TextField(blank=True)
    temporary_destination = models.CharField(max_length=250, blank=True)


class Assignment(models.Model):
    class Mode(models.TextChoices):
        SELF = "SELF", "自主选床"
        AUTO = "AUTO", "批量补分"
        PERSONAL = "PERSONAL", "个人调宿"
        EMERGENCY = "EMERGENCY", "应急重分"

    student = models.ForeignKey(Student, on_delete=models.PROTECT)
    bed = models.ForeignKey(Bed, on_delete=models.PROTECT, related_name="assignments")
    participant = models.ForeignKey(Participant, on_delete=models.PROTECT, null=True, blank=True)
    move = models.ForeignKey(Move, on_delete=models.PROTECT, null=True, blank=True)
    previous = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True)
    mode = models.CharField(max_length=12, choices=Mode)
    temporary = models.BooleanField(default=False)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    confirmed_at = models.DateTimeField(auto_now_add=True)
    moved_in_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    moved_out_at = models.DateTimeField(null=True, blank=True)
    end_reason = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ["-confirmed_at", "-pk"]
        constraints = [
            models.CheckConstraint(condition=(
                Q(mode__in=["SELF", "AUTO"], participant__isnull=False, move__isnull=True) |
                Q(mode__in=["PERSONAL", "EMERGENCY"], participant__isnull=True, move__isnull=False)
            ), name="ck_assignment_source"),
            models.UniqueConstraint(fields=["bed"], condition=Q(ended_at__isnull=True), name="ux_active_bed"),
            models.UniqueConstraint(fields=["student"], condition=Q(ended_at__isnull=True, moved_in_at__isnull=True), name="ux_student_pending"),
            models.UniqueConstraint(fields=["student"], condition=Q(ended_at__isnull=True, moved_in_at__isnull=False), name="ux_student_resident"),
        ]

    @property
    def status(self):
        if self.ended_at:
            return "已迁出" if self.moved_out_at else "已取消"
        label = "临时" if self.temporary else ""
        return label + ("在住" if self.moved_in_at else "待入住")


class Run(models.Model):
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT)
    seed = models.PositiveIntegerField()
    rule = models.CharField(max_length=20, default="2026.1")
    snapshot = models.JSONField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    confirmed_at = models.DateTimeField(null=True)
    invalidated_at = models.DateTimeField(null=True, editable=False)


class RunItem(models.Model):
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="items")
    participant = models.ForeignKey(Participant, on_delete=models.PROTECT)
    original_bed = models.ForeignKey(Bed, on_delete=models.PROTECT, null=True, related_name="+")
    bed = models.ForeignKey(Bed, on_delete=models.PROTECT, null=True, related_name="+")
    final = models.ForeignKey(Assignment, on_delete=models.PROTECT, null=True)
    score = models.FloatField(null=True)
    reason = models.CharField(max_length=250, blank=True)
    issue = models.CharField(max_length=250, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "participant"], name="uq_run_participant")]


class Event(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=60)
    detail = models.CharField(max_length=300)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
