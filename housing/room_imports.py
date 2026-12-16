import re
from dataclasses import dataclass
from typing import NamedTuple

from . import models as m, services as s
from .imports import read_import_rows


ROOM_HEADERS = ("校区", "楼栋", "楼层", "房号", "适住性别", "床位数")
MAX_IMPORT_BEDS = 20000


class RoomRow(NamedTuple):
    line: int
    campus: str
    building: str
    floor: int
    number: str
    sex: str
    bed_count: int

    @property
    def label(self):
        return f"第 {self.line} 行（{self.campus} {self.building} {self.number} 室）"


@dataclass
class RoomChange:
    row: RoomRow
    campus: m.Campus
    building: m.Building | None
    room: m.Room | None
    new_beds: list[str]

    @property
    def building_key(self):
        return self.campus.pk, self.row.building.casefold()

    @property
    def bed_count(self):
        return len(self.new_beds)

    @property
    def action(self):
        if not self.room:
            return "新增寝室"
        return "补充床位" if self.new_beds else "相同，跳过"


def read_rooms(upload):
    records = []
    for line, campus, building, floor, number, sex, capacity in read_import_rows(
        upload, ROOM_HEADERS, "文件中没有房源记录。",
    ):
        s.require(0 < len(campus) <= 80 and 0 < len(building) <= 80 and 0 < len(number) <= 12,
                  f"第 {line} 行校区、楼栋或房号为空或过长。")
        s.require(re.fullmatch(r"[0-9]{1,5}", floor) and int(floor) <= 32767,
                  f"第 {line} 行楼层应为 0 至 32767 的整数。")
        s.require(sex in {"男", "女"}, f"第 {line} 行适住性别应填男或女。")
        s.require(re.fullmatch(r"[0-9]{1,5}", capacity) and 1 <= int(capacity) <= MAX_IMPORT_BEDS,
                  f"第 {line} 行床位数应为 1 至 {MAX_IMPORT_BEDS} 的整数。")
        records.append(RoomRow(line, campus, building, int(floor), number, sex, int(capacity)))
    s.require(sum(row.bed_count for row in records) <= MAX_IMPORT_BEDS,
              f"每份表格最多填写 {MAX_IMPORT_BEDS} 张床位，请拆成多个文件。")
    return records


def plan_room_import(records):
    campuses = {}
    buildings = {}
    seen = {}
    changes = []
    errors = []
    for row in records:
        if row.campus not in campuses:
            campuses[row.campus] = m.Campus.objects.filter(name=row.campus).first()
        campus = campuses[row.campus]
        if not campus:
            errors.append(f"{row.label}找不到校区，请填写「基础资料」中已有的校区名称。")
            continue

        lookup = (campus.pk, row.building)
        if lookup not in buildings:
            buildings[lookup] = m.Building.objects.filter(campus=campus, name=row.building).first()
        building = buildings[lookup]
        room = building.room_set.filter(number=row.number).first() if building else None
        room_key = (campus.pk, building.pk if building else row.building.casefold(),
                    room.number.casefold() if room else row.number.casefold())
        previous = seen.get(room_key)
        if previous:
            if (row.floor, row.sex, row.bed_count) != (previous.floor, previous.sex, previous.bed_count):
                errors.append(f"{row.label}与表格第 {previous.line} 行的同一寝室资料冲突。")
            continue
        seen[room_key] = row

        numbers = set()
        if room:
            if (room.floor, room.get_sex_display()) != (row.floor, row.sex):
                errors.append(f"{row.label}与现有寝室的楼层或适住性别不一致，请核对房号和资料。")
                continue
            numbers = set(room.beds.values_list("number", flat=True))
            if row.bed_count < len(numbers):
                errors.append(f"{row.label}已有 {len(numbers)} 张床，请在「床位」页面逐项处理减少的床位。")
                continue
            if row.bed_count > len(numbers) and m.Grant.objects.filter(room=room, released_at__isnull=True).exists():
                errors.append(f"{row.label}仍有未释放的划拨，补床前请先处理对应批次的房源和名额。")
                continue

        # Fill missing numbers in order, retaining every existing bed, including custom labels.
        additional = row.bed_count - len(numbers)
        new_beds = [str(number) for number in range(1, row.bed_count + 1) if str(number) not in numbers]
        changes.append(RoomChange(row, campus, building, room, new_beds[:additional]))
    return changes, errors


def room_import_totals(changes):
    return {
        "buildings": len({change.building_key for change in changes if not change.building}),
        "rooms": sum(change.room is None for change in changes),
        "beds": sum(change.bed_count for change in changes),
        "unchanged": sum(not change.new_beds for change in changes),
    }


def room_import_snapshot(changes):
    return [
        [change.campus.pk, change.building.pk if change.building else None,
         change.room.pk if change.room else None, change.new_beds]
        for change in changes
    ]


def import_rooms(records, expected, actor):
    with s.write_operation():
        changes, errors = plan_room_import(records)
        s.require(not errors, "房源资料已变更，请重新预览。" + " ".join(errors[:3]))
        s.require(room_import_snapshot(changes) == expected, "房源资料已变更，请重新预览。")
        totals = room_import_totals(changes)
        buildings = {}
        beds = []
        for change in changes:
            if not change.new_beds:
                continue
            row = change.row
            room = change.room
            if not room:
                building = change.building
                if not building:
                    key = change.building_key
                    if key not in buildings:
                        buildings[key] = m.Building.objects.create(campus=change.campus, name=row.building)
                    building = buildings[key]
                room = m.Room.objects.create(building=building, number=row.number, floor=row.floor,
                                             sex=m.Sex.MALE if row.sex == "男" else m.Sex.FEMALE)
            beds.extend(m.Bed(room=room, number=number) for number in change.new_beds)
        m.Bed.objects.bulk_create(beds, batch_size=100)
        s.log(actor, "批量导入房源", "新增 {buildings} 栋、{rooms} 间、{beds} 床，跳过 {unchanged} 间".format(**totals))
        return totals
