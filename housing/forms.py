from django import forms
from django.contrib.auth import get_user_model
from django.core.validators import RegexValidator
from . import models as m
from . import services as s


class BatchForm(forms.ModelForm):
    class Meta:
        model = m.Batch
        fields = ["name", "kind", "campus", "survey", "survey_from", "select_from",
                  "select_until", "allocation_due", "checkin_from", "checkin_until"]
        labels = {
            "kind": "批次类型", "campus": "目标校区", "survey": "问卷版本", "survey_from": "问卷开始",
            "select_from": "自选开始（问卷截止）", "select_until": "自选截止（补分开始）",
            "allocation_due": "补分目标截止", "checkin_from": "入住开始", "checkin_until": "入住截止",
        }
        widgets = {name: forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"})
                   for name in ["survey_from", "select_from", "select_until", "allocation_due", "checkin_from", "checkin_until"]}

    def clean(self):
        result = super().clean()
        times = [result.get(key) for key in self.fields if key.endswith(("from", "until", "due"))]
        if all(times):
            start, select, stop, due, start_in, stop_in = times
            if not (start < select < stop <= due and stop <= start_in < stop_in):
                raise forms.ValidationError("请检查问卷、自选、补分和入住时间的先后顺序。")
        return result


class ScheduleForm(forms.ModelForm):
    reason = forms.CharField(label="调整原因", max_length=60)
    version = forms.CharField(widget=forms.HiddenInput)

    class Meta(BatchForm.Meta):
        fields = s.SCHEDULE_FIELDS

    def __init__(self, *args, now, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["version"] = s.schedule_version(self.instance)
        for name in s.SCHEDULE_FIELDS:
            field = self.fields[name]
            field.disabled = not self.instance.is_demo and getattr(self.instance, name) <= now
            field.widget.format = "%Y-%m-%dT%H:%M:%S"
            field.widget.attrs["step"] = 1

    def clean(self):
        data = super().clean()
        # Keep precise stored timestamps when the browser only displays whole seconds.
        for name in s.SCHEDULE_FIELDS:
            old = getattr(self.instance, name)
            if data.get(name) == old.replace(microsecond=0):
                data[name] = old
        return data


class StudentArchiveForm(forms.ModelForm):
    class Meta:
        model = m.Student
        fields = ("number", "name", "sex", "group")
        labels = {"group": "班级"}

    def clean_number(self):
        number = self.cleaned_data["number"]
        RegexValidator(r"^[0-9]{10}$", "新学生的学号应为十位数字。")(number)
        if not self.instance.pk and get_user_model().objects.filter(username=number).exists():
            raise forms.ValidationError("这个学号已经被一个登录账号使用。")
        return number


class RoomPlanForm(forms.Form):
    building = forms.ModelChoiceField(label="楼栋", queryset=m.Building.objects.none(), required=False,
                                      empty_label="目标校区内全部楼栋")
    floor_from = forms.IntegerField(label="起始楼层", required=False, min_value=0, max_value=32767)
    floor_to = forms.IntegerField(label="结束楼层", required=False, min_value=0, max_value=32767)
    reason = forms.CharField(label="划拨原因", max_length=250, required=False)

    def __init__(self, *, batch, **kwargs):
        super().__init__(**kwargs)
        self.fields["building"].queryset = m.Building.objects.filter(campus_id=batch.campus_id).order_by("name", "pk")
        self.fields["reason"].required = bool(batch.published_at)

    def clean(self):
        data = super().clean()
        start, stop = data.get("floor_from"), data.get("floor_to")
        if start is not None and stop is not None and start > stop:
            raise forms.ValidationError("起始楼层不能晚于结束楼层。")
        return data
