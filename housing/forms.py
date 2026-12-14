from django import forms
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
