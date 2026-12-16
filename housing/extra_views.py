from secrets import token_urlsafe

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from . import imports as batch_imports
from . import room_imports
from . import models as m, services as s
from .forms import RoomPlanForm
from .views import staff_view, student_view


@student_view
def profile(request):
    form = PasswordChangeForm(request.user, request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, "密码已修改。下次登录请使用新密码。")
        return redirect("student_profile")
    return render(request, "housing/profile.html", {"student": request.user.student, "form": form})


def student_import(request, batch=None):
    roster = batch is not None
    key = "student_import_preview"
    batch_id = batch.pk if batch else None
    errors = []
    rows = []
    existing_count = 0
    confirmation = ""
    if request.method == "POST":
        try:
            if request.POST.get("action") == "confirm":
                preview = request.session.get(key)
                s.require(preview and preview["batch"] == batch_id and preview["token"] == request.POST.get("token"),
                          "请重新上传文件并预览。")
                if roster:
                    created, existing_count = batch_imports.import_roster(batch, preview["rows"], request.user)
                else:
                    created, existing_count = batch_imports.import_archives(preview["rows"], request.user)
                request.session.pop(key, None)
                messages.success(request, f"导入完成，新增 {created} 人，已存在 {existing_count} 人。")
                return redirect(back_url(batch))
            request.session.pop(key, None)
            file = request.FILES.get("file")
            s.require(file, "请先选择文件。")
            records = batch_imports.read_students(file, roster)
            if roster:
                fresh, existing_count = batch_imports.roster_changes(batch, records)
                rows = [[student.number, student.name, student.group] for student in fresh]
            else:
                fresh, unchanged = batch_imports.archive_changes(records)
                existing_count = len(unchanged)
                rows = [record[1:] for record in fresh]
            if rows:
                confirmation = token_urlsafe()
                request.session[key] = {"batch": batch_id, "token": confirmation, "rows": records}
        except s.RuleError as exc:
            errors.append(str(exc))
        except IntegrityError:
            errors.append("档案或名单刚被其他操作更新，请重新预览后再导入。")
    return render(request, "housing/student_import.html", {
        "section": "batches" if roster else "", "batch": batch, "errors": errors,
        "columns": ("学号", "姓名", "班级") if roster else batch_imports.HEADERS,
        "title": "导入批次名单" if roster else "导入学生档案",
        "rows": rows[:20], "new_count": len(rows), "existing_count": existing_count,
        "confirmation": confirmation, "back": back_url(batch), "previewed": request.method == "POST" and not errors,
    })


def room_import(request):
    key = "room_archive_import_preview"
    back = reverse("admin:housing_room_changelist")
    changes = []
    errors = []
    totals = {}
    confirmation = ""
    previewed = False
    if request.method == "POST":
        try:
            if request.POST.get("action") == "confirm":
                preview = request.session.get(key)
                s.require(preview and preview["token"] == request.POST.get("token"), "请先上传文件并预览。")
                if preview["new_buildings"] and not request.user.has_perm("housing.add_building"):
                    raise PermissionDenied
                records = [room_imports.RoomRow(*row) for row in preview["rows"]]
                result = room_imports.import_rooms(records, preview["snapshot"], request.user)
                request.session.pop(key, None)
                messages.success(request, (
                    "房源导入完成，新增 {buildings} 栋楼、{rooms} 间寝室、{beds} 张床位。"
                    "相同资料跳过 {unchanged} 间。"
                ).format(**result))
                return redirect(back)

            request.session.pop(key, None)
            file = request.FILES.get("file")
            s.require(file, "请先选择文件。")
            records = room_imports.read_rooms(file)
            changes, errors = room_imports.plan_room_import(records)
            totals = room_imports.room_import_totals(changes)
            previewed = True
            if totals["buildings"] and not request.user.has_perm("housing.add_building"):
                errors.append("表中有新楼栋。请让有新增宿舍楼权限的管理员导入，或选用已有楼栋。")
            if totals["beds"] and not errors:
                confirmation = token_urlsafe()
                request.session[key] = {
                    "rows": records, "token": confirmation, "new_buildings": totals["buildings"],
                    "snapshot": room_imports.room_import_snapshot(changes),
                }
        except s.RuleError as exc:
            errors.append(str(exc))
        except IntegrityError:
            errors.append("房源刚被其他操作更新，请重新预览后再导入。")
    return render(request, "housing/room_import.html", {
        "back": back, "errors": errors, "rows": changes[:20], "total_rows": len(changes), "totals": totals,
        "previewed": previewed, "confirmation": confirmation,
    })


def back_url(batch):
    if batch:
        return f"{reverse('staff', args=['batches'])}?batch={batch.pk}#roster"
    return reverse("admin:housing_student_changelist")


@staff_view
def roster_import(request, pk):
    batch = get_object_or_404(m.Batch, pk=pk, published_at__isnull=True)
    return student_import(request, batch)


@staff_view
def bulk_rooms(request, pk):
    batch = get_object_or_404(m.Batch, pk=pk, completed_at__isnull=True)
    form = RoomPlanForm(batch=batch, data=request.POST if request.method == "POST" else None)
    key = "bulk_room_preview"
    confirmation = ""
    plan = []
    shortages = []
    error = ""
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        filters = {"building_id": data["building"].pk if data["building"] else None,
                   "floor_from": data["floor_from"], "floor_to": data["floor_to"]}
        reason = data["reason"]
        try:
            if request.POST.get("action") == "confirm":
                preview = request.session.get(key)
                s.require(preview and preview["batch"] == batch.pk and preview["token"] == request.POST.get("token")
                          and filters == preview["filters"], "请重新生成房源预览。")
                count = batch_imports.apply_room_plan(batch, filters, preview["plan"], reason, request.user)
                request.session.pop(key, None)
                messages.success(request, f"已划拨 {count} 间寝室。")
                return redirect(f"{reverse('staff', args=['batches'])}?batch={batch.pk}#grants")
            request.session.pop(key, None)
            plan, shortages = batch_imports.plan_rooms(batch, **filters)
            if plan and not shortages:
                confirmation = token_urlsafe()
                request.session[key] = {"batch": batch.pk, "token": confirmation, "plan": plan, "filters": filters}
        except s.RuleError as exc:
            error = str(exc)
        except IntegrityError:
            error = "房源或名单刚被其他操作更新，请重新生成预览。"
    return render(request, "housing/bulk_rooms.html", {
        "section": "batches", "batch": batch, "form": form, "plan": plan, "shortages": shortages,
        "mixed_count": sum(len(row["quotas"]) > 1 for row in plan),
        "seat_count": sum(row["count"] for row in plan), "spare_count": sum(row["spare"] for row in plan),
        "confirmation": confirmation, "error": error, "previewed": request.method == "POST" and form.is_valid(),
    })
