import csv
import io
import re
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.db.models import Q

from . import models as m
from . import services as s


HEADERS = ("学号", "姓名", "性别", "院系", "入学年份", "班级")
INITIAL_PASSWORD = "123456"
MAX_ROWS = 2000
MAX_BYTES = 2 * 1024 * 1024


def _xlsx_rows(data):
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        with ZipFile(io.BytesIO(data)) as archive:
            s.require(sum(item.file_size for item in archive.infolist()) <= 12 * MAX_BYTES,
                      "Excel 文件解压后过大。")
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            sheet = workbook.worksheets[0]
            sheet.reset_dimensions()
            for row in sheet.iter_rows(max_col=32):
                s.require(all(cell.data_type != "f" for cell in row), "名单请使用普通值，不能包含公式。")
                yield [cell.value for cell in row]
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, ValueError, KeyError, IndexError, OSError) as exc:
        raise s.RuleError("无法读取此 Excel 文件，请另存为 .xlsx 或 UTF-8 CSV 后重试。") from exc


def read_import_rows(upload, required, empty_error):
    suffix = Path(upload.name).suffix.lower()
    s.require(suffix in {".csv", ".xlsx"}, "请上传 .xlsx 或 UTF-8 编码的 .csv 文件。")
    s.require(0 < upload.size <= MAX_BYTES, "文件须大于 0 字节且不超过 2 MB。")
    data = upload.read()
    columns = None
    found = False
    try:
        source = csv.reader(io.StringIO(data.decode("utf-8-sig")), strict=True) if suffix == ".csv" else _xlsx_rows(data)
        for line, cells in enumerate(source, 1):
            s.require(line <= MAX_ROWS + 1, "每次最多导入 2000 行，请分成多个文件。")
            cells = ["" if value is None else str(value).strip() for value in cells]
            if not any(cells):
                continue
            if columns is None:
                s.require(line == 1, "请把列名放在第一行。")
                s.require(all(cells.count(key) == 1 for key in required), "请检查表头，必须有：" + "、".join(required))
                columns = [cells.index(key) for key in required]
                continue
            found = True
            yield [line, *(cells[pos] if pos < len(cells) else "" for pos in columns)]
    except (UnicodeDecodeError, csv.Error) as exc:
        raise s.RuleError("CSV 无法读取，请确认文件为 UTF-8 编码。") from exc
    s.require(found, empty_error)


def read_students(upload, roster=False):
    records = []
    for line, *values in read_import_rows(upload, ("学号",) if roster else HEADERS, "文件中没有学生记录。"):
        number = values[0]
        if roster:
            s.require(0 < len(number) <= 30, f"第 {line} 行学号为空或格式不对。")
        else:
            name, sex, department, year, group = values[1:]
            s.require(re.fullmatch(r"[0-9]{10}", number), f"第 {line} 行学号应为 10 位数字。")
            s.require(0 < len(name) <= 40 and 0 < len(department) <= 80 and 0 < len(group) <= 80,
                      f"第 {line} 行姓名、院系或班级为空或过长。")
            s.require(sex in {"男", "女"}, f"第 {line} 行性别应填男或女。")
            s.require(re.fullmatch(r"[0-9]{4}", year) and 1900 <= int(year) <= 2200,
                      f"第 {line} 行入学年份格式不正确。")
        records.append([line, *values])
    if roster:
        return list({entry[1]: entry for entry in reversed(records)}.values())[::-1]
    seen = Counter(record[1] for record in records)
    duplicates = sorted(number for number, count in seen.items() if count > 1)
    s.require(not duplicates, "档案文件含重复学号：" + "、".join(duplicates[:10]))
    return records


def archive_changes(records):
    numbers = [record[1] for record in records]
    user_model = get_user_model()
    users = {u.username for u in user_model.objects.filter(username__in=numbers)}
    existing = {p.number: p for p in m.Student.objects.filter(number__in=numbers)
                .select_related("account", "group__department")}
    fresh = []
    unchanged = []
    for line, number, name, sex, department, year, group in records:
        student = existing.get(number)
        marker = (name, sex, department, int(year), group)
        if student:
            stored = (student.name, student.get_sex_display(), student.group.department.name,
                      student.group.year, student.group.name)
            s.require(marker == stored and student.account.username == number,
                      f"第 {line} 行学号 {number} 与已存在的档案或账号不一致。")
            unchanged.append(number)
        else:
            s.require(number not in users, f"第 {line} 行学号 {number} 已被其他登录账号使用。")
            fresh.append([line, number, name, sex, department, int(year), group])
    return fresh, unchanged


def import_archives(records, actor):
    candidates, _ = archive_changes(records)
    # Hash each account separately before taking the shared database write lock.
    passwords = {record[1]: make_password(INITIAL_PASSWORD) for record in candidates}
    with s.write_operation():
        fresh, unchanged = archive_changes(records)
        s.require(all(record[1] in passwords for record in fresh), "学生档案刚被其他操作更新，请重新预览。")
        if not fresh:
            return 0, len(unchanged)
        user_model = get_user_model()
        user_model.objects.bulk_create([
            user_model(username=number, first_name=name, password=passwords[number])
            for _, number, name, _, _, _, _ in fresh
        ], batch_size=100)
        accounts = dict(user_model.objects.filter(username__in=[record[1] for record in fresh])
                        .values_list("username", "pk"))
        departments = {}
        groups = {}
        students = []
        for _, number, name, sex, department, year, group in fresh:
            if department not in departments:
                departments[department], _ = m.Department.objects.get_or_create(name=department)
            key = (department, year, group)
            if key not in groups:
                groups[key], _ = m.ClassGroup.objects.get_or_create(
                    department=departments[department], year=year, name=group)
            students.append(m.Student(number=number, name=name, sex="M" if sex == "男" else "F",
                                      group=groups[key], account_id=accounts[number]))
        m.Student.objects.bulk_create(students, batch_size=100)
        s.log(actor, "批量导入学生档案", f"新增 {len(students)} 人，跳过 {len(unchanged)} 人")
        return len(students), len(unchanged)


def roster_changes(batch, records):
    s.require(not batch.published_at, "只能向尚未发布的草稿批次导入名单。")
    numbers = [record[1] for record in records]
    students = {student.number: student for student in m.Student.objects.filter(number__in=numbers)
                .select_related("group")}
    missing = [f"第 {line} 行 {number}" for line, number in records if number not in students]
    s.require(not missing, "以下学号未建档：" + "、".join(missing[:12]))
    existing = set(batch.participants.values_list("student__number", flat=True))
    return [students[number] for number in numbers if number not in existing], len(existing.intersection(numbers))


def import_roster(batch, records, actor):
    with s.write_operation():
        batch.refresh_from_db()
        fresh, unchanged = roster_changes(batch, records)
        m.Participant.objects.bulk_create([
            m.Participant(batch=batch, student=student, group=student.group, sex=student.sex)
            for student in fresh
        ], batch_size=100)
        s.log(actor, "批量导入批次名单", f"{batch}：新增 {len(fresh)} 人，跳过 {unchanged} 人")
        return len(fresh), unchanged


def parse_quotas(text):
    pairs = re.findall(r"([0-9]+)\s*[:：]\s*([0-9]+)(?=$|[\s,，、;；])", text)
    remainder = re.sub(r"[0-9]+\s*[:：]\s*[0-9]+(?=$|[\s,，、;；])", "", text)
    s.require(bool(pairs) and not remainder.strip(" \t\r\n,，、;；"), "名额格式示例：1:3 2：1。")
    try:
        counts = {int(group): int(seats) for group, seats in pairs}
    except ValueError as exc:
        raise s.RuleError("班级编号或名额不正确。") from exc
    s.require(len(counts) == len(pairs), "同一个班级只填写一次。")
    s.require(all(0 < group <= 2**63 - 1 and 0 < seats <= 32767 for group, seats in counts.items()), "编号或名额超出范围。")
    s.require(m.ClassGroup.objects.filter(pk__in=counts).count() == len(counts), "有班级编号不存在。")
    return counts


def plan_rooms(batch, building_id=None, floor_from=None, floor_to=None):
    s.require(not batch.completed_at, "批次已完成。")
    members = batch.participants.filter(withdrawn_at__isnull=True)
    s.require(members.exists(), "请先维护批次名单。")
    assignments = s.active().filter(temporary=False)
    demand = Counter(members.exclude(pk__in=assignments.filter(participant__batch=batch).values("participant_id"))
                     .exclude(pk__in=assignments.filter(move__participant__batch=batch).values("move__participant_id"))
                     .values_list("group_id", "sex"))
    existing = batch.grants.filter(released_at__isnull=True, paused=False)
    if batch.published_at:
        existing = existing.filter(enabled_at__isnull=False)
    existing = existing.exclude(room__closure__ended_at__isnull=True, room__closure__isnull=False)
    for quota in m.Quota.objects.filter(grant__in=existing).select_related("grant__room"):
        remaining = max(0, quota.count - s.taken(quota.grant, quota.group_id))
        demand[quota.group_id, quota.grant.room.sex] -= remaining
    blocked = (m.Grant.objects.filter(released_at__isnull=True)
               .filter(Q(enabled_at__isnull=False) | Q(batch=batch))
               .values("room_id"))
    rooms = (m.Room.objects.filter(building__campus_id=batch.campus_id)
             .exclude(pk__in=blocked)
             .exclude(pk__in=s.active().values("bed__room_id"))
             .exclude(pk__in=m.Closure.objects.filter(ended_at__isnull=True).values("room_id"))
             .select_related("building").prefetch_related("beds"))
    if building_id:
        rooms = rooms.filter(building_id=building_id)
    if floor_from is not None:
        rooms = rooms.filter(floor__gte=floor_from)
    if floor_to is not None:
        rooms = rooms.filter(floor__lte=floor_to)
    free = {"M": [], "F": []}
    for room in rooms:
        capacity = sum(bed.enabled for bed in room.beds.all())
        if capacity:
            free[room.sex].append((room, capacity))
    classes = m.ClassGroup.objects.in_bulk(group for group, _ in demand)
    plan = []
    tails = defaultdict(dict)
    for (group, sex), needed in sorted(demand.items(), key=lambda item: (-item[1], item[0])):
        while needed > 0:
            fitting = (index for index, (_, capacity) in enumerate(free[sex]) if capacity <= needed)
            index = max(fitting, key=lambda i: free[sex][i][1], default=None)
            if index is None:
                tails[classes[group].department_id, sex][group] = needed
                break
            room, capacity = free[sex].pop(index)
            plan.append(_planned_room(room, {group: capacity}, classes))
            needed -= capacity

    shortages = []
    for (_, sex), remaining in sorted(tails.items(), key=lambda item: (-sum(item[1].values()), item[0])):
        while remaining and free[sex]:
            needed = sum(remaining.values())
            index = min(range(len(free[sex])), key=lambda i: (
                free[sex][i][1] < needed,
                free[sex][i][1] if free[sex][i][1] >= needed else -free[sex][i][1],
            ))
            room, capacity = free[sex].pop(index)
            unused = capacity
            counts = {}
            for group, count in list(remaining.items()):
                seats = min(count, unused)
                counts[group] = seats
                if seats == count:
                    del remaining[group]
                else:
                    remaining[group] -= seats
                unused -= seats
                if not unused:
                    break
            # All enabled beds must be covered by the room's quotas.
            counts[next(reversed(counts))] += unused
            plan.append(_planned_room(room, counts, classes, spare=unused))
        shortages.extend(f"{classes[group]}（{m.Sex(sex).label}）还缺 {count} 个名额"
                         for group, count in remaining.items())
    return plan, shortages


def _planned_room(room, counts, classes, spare=0):
    return {
        "room": room.pk, "label": str(room), "sex": room.get_sex_display(),
        "count": sum(counts.values()), "spare": spare,
        "quotas": [{"group": group, "class": str(classes[group]), "count": count} for group, count in counts.items()],
    }


def apply_room_plan(batch, filters, expected, reason, actor):
    with s.write_operation():
        batch.refresh_from_db()
        plan, shortages = plan_rooms(batch, **filters)
        s.require(not shortages, "当前房源不足：" + "、".join(shortages[:12]))
        s.require(plan and plan == expected, "名单或房源已变化，请重新生成预览。")
        rooms = m.Room.objects.in_bulk(row["room"] for row in plan)
        for row in plan:
            counts = {quota["group"]: quota["count"] for quota in row["quotas"]}
            s.set_grant(batch, rooms[row["room"]], counts, reason, actor)
        s.log(actor, "批量划拨房源", f"{batch}：{len(plan)} 间，{sum(row['count'] for row in plan)} 个名额")
        return len(plan)
