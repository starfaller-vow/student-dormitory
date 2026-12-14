from django.contrib import admin
from . import models as m


admin.site.site_header = "学生住宿管理 · 基础资料"


@admin.register(m.Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ["number", "name", "group", "sex", "account"]
    search_fields = ["number", "name", "account__username"]


@admin.register(m.Bed)
class BedAdmin(admin.ModelAdmin):
    list_display = ["room", "number", "enabled"]
    list_filter = ["enabled", "room__building__campus"]

    def get_readonly_fields(self, request, obj=None):
        if obj and (obj.assignments.exists() or m.Grant.objects.filter(
            room=obj.room, enabled_at__isnull=False, released_at__isnull=True
        ).exists()):
            return ["room", "number", "enabled"]
        return []


for model in [m.Department, m.ClassGroup, m.Campus, m.Building, m.Room, m.SurveyVersion, m.Question, m.Option]:
    admin.site.register(model)

