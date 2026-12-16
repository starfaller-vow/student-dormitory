from copy import copy
from functools import wraps
from time import sleep

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import DatabaseError, IntegrityError
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import models as m
from . import services as s
from .forms import BatchForm, ScheduleForm
from .imports import parse_quotas


def student_view(view):
    @login_required
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if request.user.is_staff or not hasattr(request.user, "student"):
            return HttpResponseForbidden("仅学生账户可以办理此业务。")
        return view(request, *args, **kwargs)
    return guarded


def staff_view(view):
    @login_required
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not request.user.is_staff:
            return HttpResponseForbidden("需要住宿管理员权限。")
        return view(request, *args, **kwargs)
    return guarded


def apply(request, callback, success):
    for retry in range(3):
        try:
            result = callback()
            if success:
                messages.success(request, success)
            return result
        except s.RuleError as exc:
            messages.error(request, str(exc))
            return None
        except IntegrityError:
            messages.error(request, "记录已变化或发生冲突。请刷新核对后重试。")
            return None
        except DatabaseError as exc:
            if retry < 2 and "1205" in str(exc):
                sleep(0.05 * (retry + 1))
                continue
            raise


@login_required
def home(request):
    if request.user.is_staff:
        return redirect("staff", section="desk")
    if not hasattr(request.user, "student"):
        return HttpResponseForbidden("账号尚未关联学生档案，请联系宿管。")
    student = request.user.student
    parts = list(student.participations.filter(batch__published_at__isnull=False, withdrawn_at__isnull=True)
                 .select_related("batch", "batch__campus").order_by("-batch__published_at"))
    return render(request, "housing/home.html", {
        "parts": [{"p": p, "phase": p.batch.phase(), "formal": s.formal(p), "emergency": s.emergency_open(p)}
                  for p in parts],
        "assignments": m.Assignment.objects.filter(student=student).select_related("bed__room__building"),
        "cases": m.Move.objects.filter(student=student, closure__isnull=False).select_related("original__bed"),
    })


def owned_part(request, pk):
    return get_object_or_404(m.Participant.objects.select_related("batch", "student"), pk=pk,
                             student=request.user.student, withdrawn_at__isnull=True,
                             batch__published_at__isnull=False)


@student_view
def survey(request, pk):
    part = owned_part(request, pk)
    questions = part.batch.survey.questions.prefetch_related("options")
    if request.method == "POST":
        def save():
            selected = ({q.pk: int(request.POST[f"q{q.pk}"]) for q in questions if request.POST.get(f"q{q.pk}")}
                        if request.POST.get("intent") != "clear" else {})
            s.save_answers(part, selected, request.user)
        try:
            apply(request, save, "问卷已保存。")
        except ValueError:
            messages.error(request, "问卷选项无效。")
        return redirect("survey", pk=pk)
    answers = dict(m.Answer.objects.filter(submission__participant=part).values_list("question_id", "option_id"))
    return render(request, "housing/survey.html", {
        "part": part, "editable": part.batch.phase() == "survey",
        "questions": [(q, answers.get(q.pk)) for q in questions],
    })


def room_summary(answers, participant, roommates):
    current = answers.get(str(participant), {})
    labels = {"1": "起床时间", "2": "午睡习惯", "3": "就寝时间", "4": "游戏声音"}
    summary = []
    for key, label in labels.items():
        if key not in current:
            continue
        others = [answers.get(str(p), {}).get(key) for p in roommates]
        usable = [b for b in others if b is not None]
        if len(usable) >= 2:
            mean = sum(abs(current[key] - b) for b in usable) / len(usable)
            summary.append(f"{label}{'较接近' if mean < 1 else '有差异'}")
    return "，".join(summary[:2])


def choice_context(part):
    previous = s.active().filter(participant=part, moved_in_at__isnull=True).first()
    allowed = part.batch.phase() == "choose" and not s.emergency_open(part)
    return previous, allowed


@student_view
def choose(request, pk):
    part = owned_part(request, pk)
    previous, allowed = choice_context(part)
    rows = []
    if allowed:
        answers = s.answer_bands(part.batch)
        grants = (part.batch.grants.select_related("room__building").prefetch_related("quotas")
                  .filter(quotas__group=part.group).distinct())
        for grant in grants:
            floor = request.GET.get("floor", "").strip()
            keyword = request.GET.get("q", "").strip()
            if (floor and str(grant.room.floor) != floor) or (keyword and keyword not in str(grant.room)):
                continue
            beds, remaining = s.available(part, grant, previous)
            roommates = [p for p in s.roommates(part.batch, grant.room) if p != part.pk]
            score, covered = s.average_score(answers, part.pk, roommates) if beds else (None, 0)
            rows.append({"room": grant.room, "beds": beds, "remaining": remaining,
                         "score": score, "covered": covered, "free": s.pool(grant).count(),
                         "summary": room_summary(answers, part.pk, roommates) if beds else "", "filled": sum(str(p) in answers for p in roommates),
                         "residents": len(roommates), "paused": grant.paused, "mixed": grant.quotas.count() > 1})
    recommended = sorted((r for r in rows if r["score"] is not None),
                         key=lambda row: (-row["score"], -row["covered"], str(row["room"])))[:3]
    return render(request, "housing/choose.html", {"part": part, "previous": previous, "allowed": allowed,
                                                   "rooms": rows, "recommended": recommended})


@student_view
def room(request, pk, room_id):
    part = owned_part(request, pk)
    previous, allowed = choice_context(part)
    grant = get_object_or_404(part.batch.grants.select_related("room"), room_id=room_id)
    beds, remaining = s.available(part, grant, previous) if allowed else ([], 0)
    if not beds:
        messages.error(request, "此寝室当前没有你能选择的床位，问卷详情暂不可查看。")
        return redirect("choose", pk=pk)
    roommates = [p for p in s.roommates(part.batch, grant.room) if p != part.pk]
    answers = m.Answer.objects.filter(submission__participant_id__in=roommates).select_related(
        "question", "option", "submission"
    ).order_by("submission__participant_id", "question__order")
    rows = {}
    for answer in answers:
        rows.setdefault(answer.submission.participant_id, []).append((answer.question.prompt, answer.option.text))
    return render(request, "housing/room.html", {"part": part, "grant": grant, "beds": beds, "remaining": remaining,
                                                 "answers": list(rows.values()), "mixed": grant.quotas.count() > 1})


@student_view
def confirm_bed(request, pk, bed_id):
    part = owned_part(request, pk)
    bed = get_object_or_404(m.Bed.objects.select_related("room__building"), pk=bed_id)
    previous, allowed = choice_context(part)
    if request.method == "POST":
        expected = request.POST.get("expected", "")
        if expected and not expected.isdecimal():
            return HttpResponseForbidden("原床信息无效。")
        result = apply(request, lambda: s.select_bed(part, bed, int(expected) if expected else None, request.user),
                       f"已确认：{bed}")
        return redirect("home") if result else redirect("choose", pk=pk)
    grant = part.batch.grants.filter(room=bed.room).first()
    if not (allowed and grant and bed in s.available(part, grant, previous)[0]):
        messages.error(request, "目标床位目前不可选。")
        return redirect("choose", pk=pk)
    return render(request, "housing/confirm.html", {"part": part, "bed": bed, "previous": previous})


@student_view
def student_services(request):
    student = request.user.student
    if request.method == "POST":
        notes = request.POST.get("reason", "").strip()[:2000]
        if request.POST.get("intent") == "move":
            apply(request, lambda: s.submit_move(student, notes, request.user), "调宿申请已提交。")
        elif request.POST.get("intent") == "repair":
            category = request.POST.get("category", "").strip()[:40]
            apply(request, lambda: s.submit_repair(student, category, notes, request.user), "报修工单已提交。")
        return redirect("student_services")
    return render(request, "housing/student_services.html", {
        "moves": m.Move.objects.filter(student=student).order_by("-id"),
        "repairs": m.Repair.objects.filter(student=student).order_by("-id"),
        "resident": s.active().filter(student=student, moved_in_at__isnull=False).first(),
    })


SECTIONS = {
    "desk": "工作台", "batches": "分配批次", "allocation": "批量补分", "checkin": "入住与搬迁",
    "moves": "调宿与应急", "repairs": "维修与停用", "history": "历史查询",
}


@staff_view
def schedule(request, pk):
    batch = get_object_or_404(m.Batch, pk=pk, published_at__isnull=False, completed_at__isnull=True)
    now = timezone.now()
    quick = request.method == "POST" and "phase" in request.POST
    manual = request.method == "POST" and not quick
    form = ScheduleForm(request.POST if manual else None, instance=copy(batch), now=now)
    if quick or (manual and form.is_valid()):
        def save():
            if quick:
                hours = request.POST.get("hours", "")
                phase = request.POST.get("phase")
                return s.reschedule(batch, request.user, request.POST.get("version"), "演示阶段切换",
                                    phase=phase, hours=int(hours) if hours in map(str, s.DEMO_HOURS) else None)
            data = form.cleaned_data
            return s.reschedule(batch, request.user, data["version"], data["reason"], dates=data)

        invalidated = apply(request, save, None)
        if invalidated is not None:
            notice = f"时间已更新，当前阶段为「{batch.stage}」。"
            if invalidated:
                notice += f"已作废 {invalidated} 份旧补分预览，请重新生成。"
            messages.success(request, notice)
            return redirect(f"{reverse('staff', args=['batches'])}?batch={batch.pk}")
        batch.refresh_from_db()
        if quick:
            return redirect("schedule", pk=batch.pk)
    return render(request, "housing/schedule.html", {
        "section": "batches", "batch": batch, "now": now, "form": form,
        "version": s.schedule_version(batch),
        "has_choices": m.Assignment.objects.filter(participant__batch=batch).exists(),
    })


@staff_view
def staff(request, section):
    if section not in SECTIONS:
        raise Http404
    batch_id = request.GET.get("batch")
    run_id = request.GET.get("run")
    batch = get_object_or_404(m.Batch, pk=batch_id) if batch_id else None
    run = get_object_or_404(m.Run, pk=run_id) if run_id else None
    if run:
        batch = run.batch
    ctx = {"section": section, "title": SECTIONS[section], "sections": SECTIONS, "batch": batch, "run": run}
    if section in {"desk", "batches", "allocation"}:
        ctx["batches"] = m.Batch.objects.select_related("campus").order_by("-id")
    if section == "desk":
        ctx["metrics"] = [
            ("待补分", sum(len(s.waiting(b)) for b in ctx["batches"] if b.phase() == "allocation"), "allocation"),
            ("待入住", s.active().filter(moved_in_at__isnull=True).count(), "checkin"),
            ("应急处理中", m.Move.objects.filter(closure__isnull=False).exclude(status__in=["完成", "已撤销"]).count(), "moves"),
            ("待受理维修", m.Repair.objects.filter(status="待受理").count(), "repairs"),
        ]
    elif section == "batches":
        if request.method == "POST":
            editable = batch and not batch.published_at
            if batch and not editable:
                return HttpResponseForbidden("已发布批次请通过“调整时间”修改时段，问卷版本已锁定。")
            form = BatchForm(request.POST, instance=batch)
            if form.is_valid():
                saved = form.save()
                messages.success(request, "草稿已保存。")
                return redirect(f"{reverse('staff', args=['batches'])}?batch={saved.pk}")
        else:
            form = BatchForm(instance=batch)
        ctx["form"] = form
        ctx["editing"] = (not batch or not batch.published_at) and (
            request.GET.get("edit") == "1" or request.method == "POST")
        if batch:
            ctx.update({
                "rooms": m.Room.objects.filter(building__campus=batch.campus).select_related("building"),
                "groups": m.ClassGroup.objects.select_related("department"),
                "people": [{"record": p, "formal": s.formal(p), "emergency": s.emergency_open(p)}
                           for p in batch.participants.select_related("student", "group").order_by("student__number")],
                "grants": batch.grants.select_related("room__building").prefetch_related("quotas__group"),
            })
    elif section == "allocation" and batch:
        allocation_open = batch.phase() == "allocation"
        show_runs = allocation_open or batch.completed_at is not None
        ctx.update(allocation_open=allocation_open, show_runs=show_runs)
        if allocation_open:
            ctx["pending"] = s.waiting(batch)
            available_rooms = s.allocation_grants(batch).values("room_id")
            available_beds = m.Bed.objects.filter(room_id__in=available_rooms, enabled=True).exclude(
                pk__in=s.active().values("bed_id")
            )
            if run:
                ctx["beds"] = list(available_beds.select_related("room__building"))
                ctx["available_bed_ids"] = {bed.pk for bed in ctx["beds"]}
                ctx["capacity"] = len(ctx["beds"])
            else:
                ctx["capacity"] = available_beds.count()
        if show_runs:
            ctx["runs"] = m.Run.objects.filter(batch=batch).order_by("-id")
            if run:
                ctx["items"] = run.items.select_related("participant__student", "original_bed__room__building",
                                                        "bed__room__building", "final")
                if request.GET.get("replay") and run.rule in (s.LEGACY_ALLOCATION_RULE, s.ALLOCATION_RULE):
                    expected = {item.participant_id: (item.original_bed_id, item.score) for item in ctx["items"]}
                    actual = s.calculate(run.snapshot, run.seed, rule=run.rule)
                    ctx["replay"] = "复算与最初方案一致。" if actual == expected else "复算结果不一致。"
    elif section in {"checkin", "history"}:
        items = (s.active() if section == "checkin" else m.Assignment.objects.all()).select_related(
            "student", "bed__room__building", "confirmed_by", "participant__batch", "move__participant__batch"
        )
        query = request.GET.get("q", "").strip()
        if query:
            from django.db.models import Q
            items = items.filter(Q(student__number__icontains=query) | Q(student__name__icontains=query)
                                 | Q(bed__room__number__icontains=query) | Q(participant__batch__name__icontains=query)
                                 | Q(move__participant__batch__name__icontains=query)
                                 | Q(student__group__name__icontains=query))
        ctx["items"] = items[:150]
        if section == "history":
            ctx["events"] = m.Event.objects.select_related("actor")[:25]
    elif section == "moves":
        ctx["moves"] = m.Move.objects.select_related("student", "original__bed__room__building", "participant__batch",
                                                     "closure").order_by("-id")[:100]
        ctx["beds"] = m.Bed.objects.filter(enabled=True).exclude(
            assignments__in=s.active(), 
        ).exclude(room__closure__ended_at__isnull=True, room__closure__isnull=False).select_related("room__building")
    elif section == "repairs":
        ctx["repairs"] = m.Repair.objects.select_related("student", "room__building").order_by("-id")[:100]
        ctx["closures"] = m.Closure.objects.select_related("room__building").order_by("-id")[:100]
        ctx["rooms"] = m.Room.objects.select_related("building")
    return render(request, "housing/staff.html", ctx)


@staff_view
@require_POST
def staff_action(request, action):
    data, actor = request.POST, request.user
    pk = data.get("id")
    reason = data.get("reason", "").strip()[:250]

    def obj(model, key=pk):
        if not key or not str(key).isdecimal():
            raise s.RuleError("请先选择对应记录。")
        return get_object_or_404(model, pk=key)

    def save():
        if action == "students":
            return s.add_students(obj(m.Batch), data.get("numbers", "").replace("，", " ").replace(",", " ").split(), actor)
        if action == "grant":
            counts = parse_quotas(data.get("counts", ""))
            return s.set_grant(obj(m.Batch), obj(m.Room, data.get("room")), counts, reason, actor)
        if action == "stop":
            repair = obj(m.Repair, data.get("repair")) if data.get("repair") else None
            return s.stop_room(obj(m.Room), reason, repair, actor)
        if action == "adjust":
            target = data.get("bed")
            s.require(target is not None, "请选择新的床位或留待安排。")
            bed = obj(m.Bed, target) if target not in ("", "pending") else None
            return s.adjust(obj(m.RunItem), bed, reason, actor)
        operations = {
            "preflight": lambda: s.validate_publish(obj(m.Batch)),
            "publish": lambda: s.publish(obj(m.Batch), actor),
            "finish": lambda: s.finish_batch(obj(m.Batch), actor),
            "withdraw": lambda: s.withdraw(obj(m.Participant), reason, actor),
            "release": lambda: s.change_grant_state(obj(m.Grant), "release", reason, actor),
            "resume": lambda: s.change_grant_state(obj(m.Grant), "resume", reason, actor),
            "generate": lambda: s.generate_run(obj(m.Batch), actor),
            "confirm": lambda: s.confirm_run(obj(m.Run), actor),
            "checkin": lambda: s.check_in(obj(m.Assignment), False, actor),
            "handover": lambda: s.check_in(obj(m.Assignment), True, actor),
            "checkout": lambda: s.leave(obj(m.Assignment), reason, False, actor),
            "release_bed": lambda: s.leave(obj(m.Assignment), reason, True, actor),
            "approve": lambda: s.review_move(obj(m.Move), True, reason, actor),
            "reject": lambda: s.review_move(obj(m.Move), False, reason, actor),
            "move_bed": lambda: s.allocate_move(obj(m.Move), obj(m.Bed, data.get("bed")), data.get("temporary") == "1", actor),
            "destination": lambda: s.temporary_address(obj(m.Move), reason, actor),
            "repair": lambda: s.repair_status(obj(m.Repair), data.get("state"), reason, actor),
            "review": lambda: s.review_closure(obj(m.Closure), data.get("passed") == "1", actor),
            "restore": lambda: s.restore_room(obj(m.Closure), actor),
        }
        if action not in operations:
            raise Http404
        return operations[action]()

    try:
        def perform():
            save.result = save()
            return True
        ok = apply(request, perform, None)
    except ValueError:
        messages.error(request, "请输入正确的编号和名额。")
        ok = False
    section = data.get("section", "desk")
    url = reverse("staff", args=[section if section in SECTIONS else "desk"])
    for key in ("batch", "run"):
        if data.get(key, "").isdecimal():
            url += ("&" if "?" in url else "?") + f"{key}={data[key]}"
    if ok:
        if action == "generate":
            url = reverse("staff", args=["allocation"]) + f"?run={save.result.pk}"
        if action == "confirm" and save.result[1]:
            messages.error(request, "此方案未写入任何床位：" + "；".join(save.result[1]))
        elif action == "preflight":
            messages.success(request, "名单、时段与房源校验通过，可以发布。")
        else:
            messages.success(request, "操作已完成。")
    return redirect(url)
