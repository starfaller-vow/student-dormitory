import csv

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.urls import path

from . import models as m
from .extra_views import room_import, student_import
from .forms import StudentArchiveForm
from .imports import INITIAL_PASSWORD
from .room_imports import ROOM_HEADERS


admin.site.site_header = "学生住宿管理 · 基础资料"


@admin.register(m.Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ["number", "name", "group", "sex", "account"]
    search_fields = ["number", "name", "account__username"]
    list_filter = ["group__department", "group__year", "group", "sex"]
    list_select_related = ["group", "account"]
    form = StudentArchiveForm
    change_list_template = "admin/housing/student/change_list.html"

    def get_fields(self, request, obj=None):
        return ("number", "name", "sex", "group", "account") if obj else ("number", "name", "sex", "group")

    def get_readonly_fields(self, request, obj=None):
        return ("number", "account") if obj else ()

    def save_model(self, request, obj, form, change):
        if not change:
            obj.account = get_user_model().objects.create_user(
                obj.number, password=INITIAL_PASSWORD, first_name=obj.name)
        elif "name" in form.changed_data:
            obj.account.first_name = obj.name
            obj.account.save(update_fields=["first_name"])
        super().save_model(request, obj, form, change)

    def get_urls(self):
        return [
            path("import/", self.admin_site.admin_view(self.import_students), name="housing_student_import"),
        ] + super().get_urls()

    def import_students(self, request):
        if not self.has_add_permission(request):
            raise PermissionDenied
        return student_import(request)


@admin.register(m.Room)
class RoomAdmin(admin.ModelAdmin):
    change_list_template = "admin/housing/room/change_list.html"

    def get_urls(self):
        return [
            path("import/", self.admin_site.admin_view(self.import_rooms), name="housing_room_import"),
            path("import/template/", self.admin_site.admin_view(self.import_template),
                 name="housing_room_import_template"),
        ] + super().get_urls()

    def check_import_permission(self, request):
        if not self.has_add_permission(request) or not request.user.has_perm("housing.add_bed"):
            raise PermissionDenied

    def import_rooms(self, request):
        self.check_import_permission(request)
        return room_import(request)

    def import_template(self, request):
        self.check_import_permission(request)
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="room_import_template.csv"'
        response.write("\ufeff")
        csv.writer(response).writerow(ROOM_HEADERS)
        return response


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


for model in [m.Department, m.ClassGroup, m.Campus, m.Building, m.SurveyVersion, m.Question, m.Option]:
    admin.site.register(model)
