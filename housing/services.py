import hashlib
import random
import secrets
from collections import Counter
from contextlib import contextmanager
from datetime import timedelta


from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from . import models as m


class RuleError(Exception):
    pass


def require(ok, message):
    if not ok:
        raise RuleError(message)


@contextmanager
def write_operation():
    # The lab uses one transaction-owned lock for writes that share occupancy,
    # quotas or published lists. Database unique indexes protect single rows.
    with transaction.atomic():
        if connection.vendor in {"microsoft", "mssql"}:
            with connection.cursor() as cursor:
                cursor.execute("""
                  SET NOCOUNT ON;
                  DECLARE @result int;
                  EXEC @result = sys.sp_getapplock
                      @Resource = 'student_dormitory:allocation',
                      @LockMode = 'Exclusive', @LockOwner = 'Transaction',
                      @LockTimeout = 5000;
                  SELECT @result;
                """)
                require(cursor.fetchone()[0] >= 0, "操作繁忙，请刷新后重试。")
        yield


def log(actor, action, detail):
    m.Event.objects.create(actor=actor, action=action, detail=str(detail)[:300])


def active():
    return m.Assignment.objects.filter(ended_at__isnull=True)


def sourced(part):
    return active().filter(Q(participant=part) | Q(move__participant=part))


def formal(part):
    return sourced(part).filter(temporary=False).first()


def stop_open(room):
    return m.Closure.objects.filter(room=room, ended_at__isnull=True).exists()


def pool(grant):
    return grant.room.beds.filter(enabled=True).exclude(assignments__in=active())


def taken(grant, group_id):
    return active().filter(bed__room=grant.room).filter(
        Q(participant__batch=grant.batch, participant__group_id=group_id) |
        Q(move__participant__batch=grant.batch, move__participant__group_id=group_id)
    ).count()


def available(part, grant, previous=None):
    if (grant.batch_id != part.batch_id or not grant.enabled_at or grant.released_at or grant.paused
            or part.withdrawn_at or grant.room.sex != part.sex or stop_open(grant.room)):
        return [], 0
    quota = grant.quotas.filter(group_id=part.group_id).values_list("count", flat=True).first()
    credit = bool(previous and previous.bed.room_id == grant.room_id and previous.participant_id == part.pk)
    remaining = (quota or 0) - taken(grant, part.group_id) + credit
    return (list(pool(grant)), remaining) if remaining > 0 else ([], 0)


def emergency_open(part):
    return m.Move.objects.filter(participant=part, closure__isnull=False).exclude(status__in=["完成", "已撤销"]).exists()


def check_dates(batch):
    require(batch.survey_from < batch.select_from < batch.select_until <= batch.allocation_due,
            "请核对问卷、自选与补分目标时间。")
    require(batch.select_until <= batch.checkin_from < batch.checkin_until, "请核对入住起止时间。")


SCHEDULE_FIELDS = ("survey_from", "select_from", "select_until", "allocation_due",
                   "checkin_from", "checkin_until")
DEMO_HOURS = (1, 24, 168)


def schedule_version(batch):
    values = [str(batch.pk)] + [getattr(batch, key).isoformat() for key in SCHEDULE_FIELDS]
    return hashlib.sha256("|".join(values).encode()).hexdigest()


def demo_schedule(phase, hours, now):
    require(phase in ("survey", "choose", "allocation") and hours in DEMO_HOURS,
            "请选择有效的演示阶段和时长。")
    window = timedelta(hours=hours)
    start = now - window * ("survey", "choose", "allocation").index(phase)
    return {field: start + window * index for field, index in zip(SCHEDULE_FIELDS, (0, 1, 2, 3, 3, 4))}


def reschedule(batch, actor, version, reason, dates=None, phase=None, hours=None):
    with write_operation():
        require(actor.is_staff, "需要住宿管理员权限。")
        batch.refresh_from_db()
        require(batch.published_at and not batch.completed_at, "只能调整已发布且未完成的批次。")
        require(schedule_version(batch) == version, "时间已被其他操作修改，请刷新后重新核对。")
        require(reason.strip() and len(reason) <= 60, "请填写调整原因，最多 60 字。")
        now = timezone.now()
        if phase is not None:
            require(batch.is_demo, "仅演示批次可快速切换阶段。")
            dates = demo_schedule(phase, hours, now)
        require(dates and all(dates.get(key) for key in SCHEDULE_FIELDS), "请完整填写批次时间。")
        before = [getattr(batch, key) for key in SCHEDULE_FIELDS]
        for key, old in zip(SCHEDULE_FIELDS, before):
            new = dates[key]
            if not batch.is_demo and new != old:
                require(old > now and new > now, "正式批次只能调整尚未到达的时间点，且新时间必须晚于当前时间。")
            setattr(batch, key, new)
        check_dates(batch)
        target = batch.phase(now)
        if batch.is_demo and target != "allocation":
            assignments = m.Assignment.objects.filter(participant__batch=batch)
            require(not batch.run_set.filter(confirmed_at__isnull=False).exists()
                    and not assignments.filter(moved_in_at__isnull=False).exists()
                    and not m.Move.objects.filter(participant__batch=batch).exists(),
                    "已有补分确认、入住或应急安置记录，不能重新开放问卷或选床。")
            require(target == "choose" or not assignments.exists(),
                    "本批次已有选床记录，不能退回问卷阶段。请选用“新生问卷演示”。")
        after = [getattr(batch, key) for key in SCHEDULE_FIELDS]
        require(before != after, "时间没有变化。")
        invalidated = batch.run_set.filter(confirmed_at__isnull=True, invalidated_at__isnull=True).update(
            invalidated_at=now)
        batch.save(update_fields=SCHEDULE_FIELDS)

        def summary(times):
            return "/".join(timezone.localtime(t).strftime("%Y%m%d-%H%M%S") for t in times)

        log(actor, "调整批次时间", f"#{batch.pk} {summary(before)} → {summary(after)}，原因：{reason}")
        return invalidated


def add_students(batch, numbers, actor):
    with write_operation():
        batch.refresh_from_db()
        require(not batch.published_at, "发布后请使用撤销资格处理名单变化。")
        students = list(m.Student.objects.filter(number__in=numbers))
        require(len(students) == len(set(numbers)), "名单中有学号不存在。")
        for student in students:
            m.Participant.objects.get_or_create(batch=batch, student=student, defaults={
                "group": student.group, "sex": student.sex,
            })
        log(actor, "维护名单", batch)


def valid_grant(batch, room, counts):
    require(room.building.campus_id == batch.campus_id, "寝室不在目标校区。")
    require(bool(counts) and all(x > 0 for x in counts.values()), "请填写正整数名额。")
    require(sum(counts.values()) == room.beds.filter(enabled=True).count(), "名额合计必须等于该房可分配床位数。")
    require(m.ClassGroup.objects.filter(pk__in=counts).values("department_id").distinct().count() == 1,
            "混寝班级必须属于同一院系。")


def set_grant(batch, room, counts, reason, actor):
    with write_operation():
        batch.refresh_from_db()
        require(not batch.completed_at, "批次已完成。")
        valid_grant(batch, room, counts)
        grant, created = m.Grant.objects.get_or_create(batch=batch, room=room)
        if batch.published_at:
            require(bool(reason), "发布后的房源变更需要填写原因。")
            if created or grant.released_at:
                check_new_grant(grant)
                grant.enabled_at = timezone.now()
                grant.released_at = None
                grant.paused = False
            occupied_groups = {g.group_id: taken(grant, g.group_id) for g in grant.quotas.all()}
            require(all(counts.get(group, 0) >= count for group, count in occupied_groups.items()),
                    "名额不能低于当前有效占用。")
        grant.reason = reason
        grant.save()
        grant.quotas.exclude(group_id__in=counts).delete()
        for group, count in counts.items():
            m.Quota.objects.update_or_create(grant=grant, group_id=group, defaults={"count": count})
        log(actor, "维护房源", f"{batch} {room} {reason}")


def check_new_grant(grant):
    require(not stop_open(grant.room) and not active().filter(bed__room=grant.room).exists(),
            f"{grant.room} 已停用或仍有床位占用。")
    require(not m.Grant.objects.filter(room=grant.room, enabled_at__isnull=False, released_at__isnull=True)
            .exclude(pk=grant.pk).exists(), f"{grant.room} 已被其他批次划拨。")


def validate_publish(batch):
    require(not batch.published_at, "批次已经发布。")
    check_dates(batch)
    parts = list(batch.participants.filter(withdrawn_at__isnull=True).select_related("student"))
    require(bool(parts), "请先维护参与名单。")
    for part in parts:
        open_others = part.student.participations.filter(
            batch__published_at__isnull=False, batch__completed_at__isnull=True, withdrawn_at__isnull=True,
        ).exclude(batch=batch)
        require(not active().filter(student=part.student, moved_in_at__isnull=True).exists()
                and not any(not formal(other) for other in open_others),
                f"{part.student} 仍有其他批次待分或待入住。")
    capacities = Counter()
    for grant in batch.grants.select_related("room"):
        check_new_grant(grant)
        counts = {q.group_id: q.count for q in grant.quotas.all()}
        valid_grant(batch, grant.room, counts)
        for group, count in counts.items():
            capacities[group, grant.room.sex] += count
    demand = Counter((p.group_id, p.sex) for p in parts)
    require(all(capacities[key] >= value for key, value in demand.items()), "有班级的合规床位不足。")


def publish(batch, actor):
    with write_operation():
        batch.refresh_from_db()
        validate_publish(batch)
        now = timezone.now()
        batch.grants.update(enabled_at=now)
        batch.published_at = now
        batch.save(update_fields=["published_at"])
        log(actor, "发布批次", batch)


def withdraw(part, reason, actor):
    with write_operation():
        part.refresh_from_db()
        require(reason and not part.withdrawn_at, "请填写撤销原因。")
        now = timezone.now()
        sourced(part).filter(moved_in_at__isnull=True).update(ended_at=now, end_reason="资格撤销")
        m.Move.objects.filter(participant=part, closure__isnull=False).exclude(status="完成").update(status="已撤销")
        part.withdrawn_at, part.withdraw_reason, part.withdrawn_by = now, reason, actor
        part.save(update_fields=["withdrawn_at", "withdraw_reason", "withdrawn_by"])
        log(actor, "撤销资格", f"{part} {reason}")


def finish_batch(batch, actor):
    with write_operation():
        batch.refresh_from_db()
        require(batch.phase() == "allocation", "须在补分阶段检查完成。")
        require(all(formal(p) for p in batch.participants.filter(withdrawn_at__isnull=True)), "仍有学生缺正式床位。")
        batch.completed_at = timezone.now()
        batch.save(update_fields=["completed_at"])
        batch.grants.filter(released_at__isnull=True).update(released_at=batch.completed_at)
        log(actor, "完成批次", batch)


def save_answers(part, selected, actor):
    with write_operation():
        part.refresh_from_db()
        require(not part.withdrawn_at and part.batch.phase() == "survey", "问卷窗口已关闭或资格已撤销。")
        allowed = {o.pk: o for o in m.Option.objects.filter(question__version=part.batch.survey)}
        require(all(k in allowed and allowed[k].question_id == q for q, k in selected.items()),
                "问卷选项已变化，请刷新。")
        if not selected:
            m.Submission.objects.filter(participant=part).delete()
            log(actor, "清空问卷", part.batch)
            return
        submission, _ = m.Submission.objects.get_or_create(participant=part)
        submission.answers.all().delete()
        m.Answer.objects.bulk_create([
            m.Answer(submission=submission, question_id=q, option_id=k) for q, k in selected.items()
        ])
        submission.save(update_fields=["updated_at"])
        log(actor, "保存问卷", part.batch)


def answer_bands(batch):
    answers = {}
    for p, q, band in m.Answer.objects.filter(submission__participant__batch=batch).values_list(
        "submission__participant_id", "question__order", "option__band"
    ):
        answers.setdefault(str(p), {})[str(q)] = band
    return answers


def similarity(a, b):
    common = a.keys() & b.keys()
    if len(common) < 2:
        return None
    return sum(max(0, 1 - abs(a[key] - b[key]) / 2) for key in common) / len(common)


def average_score(answers, candidate, roommates):
    scores = [similarity(answers.get(str(candidate), {}), answers.get(str(p), {})) for p in roommates]
    valid = [s for s in scores if s is not None]
    return (sum(valid) / len(valid), len(valid)) if valid else (None, 0)


def roommates(batch, room):
    items = active().filter(bed__room=room).filter(
        Q(participant__batch=batch) | Q(move__participant__batch=batch)
    )
    return [a.participant_id or a.move.participant_id for a in items.select_related("move")]


def select_bed(part, bed, expected, actor):
    with write_operation():
        part.refresh_from_db()
        require(not part.withdrawn_at and part.batch.phase() == "choose" and not emergency_open(part),
                "目前不能自主选床。")
        old = active().filter(participant=part, moved_in_at__isnull=True).first()
        if old and old.bed_id == bed.pk:
            return old
        require((old.pk if old else None) == expected, "当前安排已变化，请返回核对。")
        require(not active().filter(student=part.student, moved_in_at__isnull=True).exclude(pk=expected).exists(),
                "已有其他待入住安排。")
        grant = part.batch.grants.filter(room=bed.room).first()
        require(grant and bed in available(part, grant, old)[0], "目标床不可选，原预选仍有效。")
        if old:
            old.ended_at, old.end_reason = timezone.now(), "改选"
            old.save(update_fields=["ended_at", "end_reason"])
        item = m.Assignment.objects.create(student=part.student, participant=part, bed=bed, previous=old,
                                          mode=m.Assignment.Mode.SELF, confirmed_by=actor)
        log(actor, "自主选床", bed)
        return item


def waiting(batch):
    return [p for p in batch.participants.filter(withdrawn_at__isnull=True).order_by("pk")
            if not formal(p) and not emergency_open(p)
            and not active().filter(student_id=p.student_id, moved_in_at__isnull=True).exists()]


def allocation_grants(batch):
    closed_rooms = m.Closure.objects.filter(ended_at__isnull=True).values("room_id")
    return batch.grants.filter(enabled_at__isnull=False, released_at__isnull=True, paused=False).exclude(
        room_id__in=closed_rooms
    )


LEGACY_ALLOCATION_RULE = "2026.1"
ALLOCATION_RULE = "2026.2"


def frozen_input(batch):
    candidates = waiting(batch)
    room_data = {}
    for grant in allocation_grants(batch).select_related("room"):
        beds = list(pool(grant).order_by("pk").values_list("pk", flat=True))
        if not beds:
            continue
        room_data[str(grant.room_id)] = {
            "beds": beds, "sex": grant.room.sex, "residents": roommates(batch, grant.room),
            "limits": {str(q.group_id): q.count - taken(grant, q.group_id) for q in grant.quotas.all()},
        }
    return {"students": {str(p.pk): [str(p.group_id), p.sex] for p in candidates},
            "answers": answer_bands(batch), "rooms": room_data, "rule": ALLOCATION_RULE}


def _allocation_match(answers, student, room, students, pending):
    score, coverage = average_score(answers, student, room["residents"])
    peer = None
    if not room["residents"] and len(room["beds"]) >= 2:
        group, sex = students[student]
        possible = []
        for other in pending:
            g, sx = students[other]
            if sx == sex and room["limits"].get(g, 0) > (g == group):
                relevance = similarity(answers.get(student, {}), answers.get(other, {}))
                if relevance is not None:
                    possible.append((relevance, other))
        if possible:
            score, peer = max(possible, key=lambda pair: pair[0])
            coverage = 1
    return score if score is not None else -1, coverage, peer


def calculate(snapshot, seed, *, rule=None):
    rule = rule or snapshot.get("rule", LEGACY_ALLOCATION_RULE)
    randomizer = random.Random(seed)
    students = snapshot["students"]
    pending = sorted(students, key=int)
    randomizer.shuffle(pending)
    rooms = {key: {"beds": list(value["beds"]), "limits": dict(value["limits"]),
                   "residents": list(value["residents"]), "sex": value["sex"]}
             for key, value in snapshot["rooms"].items()}
    ordered = sorted(rooms, key=int)
    if rule == ALLOCATION_RULE:
        room_passes = (
            [key for key in ordered if len(rooms[key]["limits"]) == 1],
            [key for key in ordered if len(rooms[key]["limits"]) > 1],
        )
    else:
        room_passes = (ordered,)

    result = {}
    for room_keys in room_passes:
        deferred = []
        while pending:
            student = pending.pop(0)
            group, sex = students[student]
            eligible = [key for key in room_keys if rooms[key]["beds"] and rooms[key]["sex"] == sex
                        and rooms[key]["limits"].get(group, 0) > 0]
            if not eligible:
                deferred.append(student)
                continue
            randomizer.shuffle(eligible)
            options = []
            for key in eligible:
                room = rooms[key]
                score, coverage, peer = _allocation_match(snapshot["answers"], student, room, students, pending)
                # Equal scores favor filling rooms already in use. The shuffled order breaks remaining ties.
                priority = (score, len(room["residents"]), coverage) if rule == ALLOCATION_RULE else (score, coverage)
                options.append((priority, key, peer))
            priority, key, peer = max(options, key=lambda option: option[0])
            room = rooms[key]
            for person in (student, peer) if peer else (student,):
                assigned_group, _ = students[person]
                bed = room["beds"].pop(randomizer.randrange(len(room["beds"])))
                room["residents"].append(person)
                room["limits"][assigned_group] -= 1
                result[int(person)] = (bed, priority[0] if priority[0] >= 0 else None)
            if peer:
                pending.remove(peer)
        pending = deferred
    result.update({int(person): (None, None) for person in pending})
    return result


def generate_run(batch, actor):
    with write_operation():
        batch.refresh_from_db()
        require(batch.phase() == "allocation", "自选截止后才能生成补分方案。")
        snapshot = frozen_input(batch)
        require(snapshot["students"], "暂无需要补分的学生。")
        run = m.Run.objects.create(batch=batch, seed=secrets.randbelow(2**31), rule=ALLOCATION_RULE,
                                   snapshot=snapshot, created_by=actor)
        m.RunItem.objects.bulk_create([
            m.RunItem(run=run, participant_id=p, bed_id=b, original_bed_id=b, score=s)
            for p, (b, s) in calculate(snapshot, run.seed).items()
        ])
        log(actor, "生成补分", run.pk)
        return run


def adjust(item, bed, reason, actor):
    with write_operation():
        item.refresh_from_db()
        require(not item.run.invalidated_at, "批次时间已变更，请重新生成补分预览。")
        require(not item.run.confirmed_at and item.run.batch.phase() == "allocation", "方案已关闭。")
        require(bool(reason), "请填写调整原因。")
        if bed:
            grant = item.run.batch.grants.filter(room=bed.room).first()
            require(grant and bed in available(item.participant, grant)[0], "该床位目前不合规。")
        item.bed, item.reason, item.issue = bed, reason, ""
        item.save(update_fields=["bed", "reason", "issue"])
        log(actor, "调整补分", f"运行 {item.run_id} {item.participant} {reason}")


def confirm_run(run, actor):
    with write_operation():
        run.refresh_from_db()
        if run.confirmed_at:
            return 0, []
        require(not run.invalidated_at, "批次时间已变更，请重新生成补分预览。")
        require(run.batch.phase() == "allocation", "该批次已离开补分阶段。")
        items = list(run.items.filter(bed__isnull=False).select_related("bed", "participant").order_by("pk"))
        require(bool(items), "方案内没有拟分配床位。")
        pending = {p.pk for p in waiting(run.batch)}
        beds = Counter(i.bed_id for i in items)
        groups = Counter((i.bed.room_id, i.participant.group_id) for i in items)
        issues = []
        for item in items:
            grant = run.batch.grants.filter(room_id=item.bed.room_id).first()
            slots, quota = available(item.participant, grant) if grant else ([], 0)
            item.issue = ""
            if item.participant_id not in pending:
                item.issue = "资格或床位安排已变化"
            elif beds[item.bed_id] > 1 or item.bed not in slots or groups[item.bed.room_id, item.participant.group_id] > quota:
                item.issue = "床位不可分配或本班名额不足"
            if item.issue:
                issues.append(f"{item.participant}：{item.issue}")
        m.RunItem.objects.bulk_update(items, ["issue"])
        if issues:
            log(actor, "补分确认失败", f"运行 {run.pk}：{'；'.join(issues)}")
            return 0, issues
        for item in items:
            item.final = m.Assignment.objects.create(
                bed=item.bed, student_id=item.participant.student_id, participant=item.participant,
                mode=m.Assignment.Mode.AUTO, confirmed_by=actor,
            )
            item.save(update_fields=["final"])
        run.confirmed_at, run.confirmed_by = timezone.now(), actor
        run.save(update_fields=["confirmed_at", "confirmed_by"])
        log(actor, "确认补分", f"运行 {run.pk}，{len(items)} 人")
        return len(items), []


def submit_move(student, reason, actor):
    with write_operation():
        require(bool(reason), "请填写调宿理由。")
        require(not m.Move.objects.filter(student=student).exclude(status__in=["完成", "驳回", "已撤销"]).exists(),
                "你已有正在办理的调宿或应急单。")
        original = active().filter(student=student, moved_in_at__isnull=False).first()
        require(original, "实际入住后方可提交个人调宿。")
        move = m.Move.objects.create(student=student, original=original, reason=reason)
        log(actor, "提交调宿", move.pk)


def submit_repair(student, category, description, actor):
    with write_operation():
        require(category and description, "请填写故障类别和具体情况。")
        original = active().filter(student=student, moved_in_at__isnull=False).first()
        require(original, "请向宿管核实实际入住寝室。")
        repair = m.Repair.objects.create(student=student, room=original.bed.room,
                                        category=category, description=description)
        log(actor, "提交报修", repair.pk)


def review_move(move, approved, notes, actor):
    with write_operation():
        move.refresh_from_db()
        require(move.status == "待审核", "该申请已处理。")
        require(bool(notes) or approved, "驳回需要说明原因。")
        require(not approved or (move.original.ended_at is None and move.original.moved_in_at is not None),
                "学生已搬离原床，请核对申请。")
        move.status, move.notes = ("待床" if approved else "驳回"), notes
        move.save(update_fields=["status", "notes"])
        log(actor, "审核调宿", f"{move.pk} {move.status}")


def repair_status(repair, state, notes, actor):
    transitions = {"待受理": {"处理中"}, "处理中": {"处理中", "已完成"}, "已完成": set()}
    with write_operation():
        repair.refresh_from_db()
        require(state in transitions[repair.status] and bool(notes), "请核对工单状态并填写处理记录。")
        repair.status = state
        repair.notes = (repair.notes + "\n" if repair.notes else "") + f"{state}：{notes}"
        repair.save(update_fields=["status", "notes"])
        log(actor, "登记维修", repair.pk)


def stop_room(room, reason, repair, actor):
    with write_operation():
        require(bool(reason), "请填写停用原因。")
        require(not repair or repair.room_id == room.pk, "关联工单不属于此房间。")
        existing = m.Closure.objects.filter(room=room, ended_at__isnull=True).first()
        if existing:
            return existing
        closure = m.Closure.objects.create(room=room, reason=reason, repair=repair)
        m.Grant.objects.filter(room=room, enabled_at__isnull=False, released_at__isnull=True).update(paused=True)
        affected = {}
        for assignment in list(active().filter(bed__room=room).select_related("move", "participant")):
            prior = assignment.participant or (assignment.move.participant if assignment.move_id else None)
            if not assignment.moved_in_at:
                end(assignment, "房间停用", moved=False)
            if assignment.student_id not in affected or assignment.moved_in_at:
                affected[assignment.student_id] = (assignment, prior)
        for student, (assignment, prior) in affected.items():
            existing_move = m.Move.objects.filter(student_id=student).exclude(status__in=["完成", "驳回", "已撤销"])
            existing_move.exclude(closure__isnull=False).update(status="已撤销", notes="房间停用，转应急重分")
            m.Move.objects.create(
                student_id=student, original=assignment, participant=prior, closure=closure,
                reason=reason, status="应急待床",
            )
        log(actor, "房间停用", f"{room}：{reason}")
        return closure


def review_closure(closure, passed, actor):
    with write_operation():
        closure.refresh_from_db()
        require(not closure.ended_at, "停用已解除。")
        closure.review_passed, closure.review_at = passed, timezone.now()
        closure.save(update_fields=["review_passed", "review_at"])
        log(actor, "房间复验", f"{closure.room} {'通过' if passed else '未通过'}")


def restore_room(closure, actor):
    with write_operation():
        closure.refresh_from_db()
        require(not closure.ended_at and closure.review_passed, "需要先通过复验。")
        require(not active().filter(bed__room=closure.room).exists(), "仍有原住人员或待入住记录。")
        for move in m.Move.objects.filter(closure=closure):
            require(bool(move.temporary_destination) or active().filter(move=move).exists()
                    or move.status == "已撤销", f"应急单 {move.pk} 缺可核对安置记录。")
        closure.ended_at = timezone.now()
        closure.save(update_fields=["ended_at"])
        log(actor, "恢复寝室", closure.room)


def change_grant_state(grant, action, reason, actor):
    with write_operation():
        grant.refresh_from_db()
        require(bool(reason), "请填写变更原因。")
        if action == "release":
            require(not grant.released_at, "划拨已释放。")
            require(not active().filter(bed__room=grant.room, moved_in_at__isnull=True).exists(),
                    "请先处置尚未入住的安排。")
            if not grant.enabled_at:
                grant.quotas.all().delete()
                grant.delete()
                log(actor, "移除草稿房源", reason)
                return
            grant.released_at = timezone.now()
        else:
            require(grant.paused and not grant.released_at and not stop_open(grant.room) and not grant.batch.completed_at,
                    "复验或批次状态不满足恢复要求。")
            valid_grant(grant.batch, grant.room, {q.group_id: q.count for q in grant.quotas.all()})
            grant.paused = False
        grant.reason = reason
        grant.save()
        log(actor, "更新划拨状态", f"{grant} {reason}")


def end(assignment, reason, moved):
    assignment.ended_at = timezone.now()
    assignment.end_reason = reason
    if moved:
        assignment.moved_out_at = assignment.ended_at
    assignment.save(update_fields=["ended_at", "end_reason", "moved_out_at"])


def allocate_move(move, bed, temporary, actor):
    with write_operation():
        move.refresh_from_db()
        require(move.status in {"待床", "应急待床", "待正式安置", "临时待入住", "临时在住"},
                "此调宿单当前不能安排床位。")
        require(bool(move.closure_id) or not temporary, "临时床仅供应急安置。")
        old_room = move.original.bed.room
        require(bed.room.sex == move.student.sex and bed.room.building.campus_id == old_room.building.campus_id,
                "需要同校区且适住性别一致。")
        if move.participant_id and not move.participant.batch.completed_at:
            require(not move.participant.withdrawn_at, "该学生的批次资格已撤销。")
        require(bed.enabled and not stop_open(bed.room) and not active().filter(bed=bed).exists(), "目标床不可分配。")
        grant = m.Grant.objects.filter(room=bed.room, enabled_at__isnull=False, released_at__isnull=True).first()
        if grant:
            require(move.participant_id and bed in available(move.participant, grant)[0], "目标房源已被批次划拨。")
        pending = active().filter(student=move.student, moved_in_at__isnull=True).first()
        previous = active().filter(move=move).first() or move.original
        if pending:
            require(pending.move_id == move.pk and pending.temporary and not temporary,
                    "学生已有待入住安排，请先核对。")
            end(pending, "已有正式替代床", moved=False)
            previous = pending
        item = m.Assignment.objects.create(
            student=move.student, bed=bed, move=move, previous=previous, temporary=temporary,
            mode=m.Assignment.Mode.EMERGENCY if move.closure_id else m.Assignment.Mode.PERSONAL,
            confirmed_by=actor,
        )
        move.status = "临时待入住" if temporary else "正式待入住"
        move.save(update_fields=["status"])
        log(actor, "调宿分床", f"{move.pk} {bed}")
        return item


def temporary_address(move, address, actor):
    with write_operation():
        move.refresh_from_db()
        require(move.closure_id and address and move.status in {"应急待床", "待正式安置"},
                "该应急单不能登记外部临时去向。")
        move.temporary_destination, move.status = address, "待正式安置"
        move.save(update_fields=["temporary_destination", "status"])
        log(actor, "登记临时去向", move.pk)


def check_in(item, handover, actor):
    with write_operation():
        item.refresh_from_db()
        require(not item.ended_at and not stop_open(item.bed.room), "床位已释放或寝室停用。")
        if item.moved_in_at:
            return
        old = active().filter(student=item.student, moved_in_at__isnull=False).first()
        require(not old or handover, "还有旧床在住，请办理迁出或同日交接。")
        if old:
            end(old, "同日交接", moved=True)
            item.previous = old
        item.moved_in_at = timezone.now()
        item.save(update_fields=["moved_in_at", "previous"])
        if item.move_id:
            item.move.status = "临时在住" if item.temporary else "完成"
            item.move.save(update_fields=["status"])
        log(actor, "入住登记", f"{item.student} {item.bed}")


def leave(item, reason, release_pending, actor):
    with write_operation():
        item.refresh_from_db()
        require(not item.ended_at and reason, "请核实有效安排及处理原因。")
        if release_pending:
            require(not item.moved_in_at, "在住床位必须按实际迁出处理。")
            batch = item.participant.batch if item.participant_id else None
            require(batch and timezone.now() >= batch.checkin_until, "仅批次入住截止后可据核实结果释放待入住床。")
        else:
            require(item.moved_in_at, "请核对实际入住记录。")
        end(item, reason, moved=not release_pending)
        log(actor, "释放未报到床位" if release_pending else "迁出登记", f"{item.student} {item.bed}")
