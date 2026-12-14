from django.db import migrations


def add_sqlserver_objects(apps, editor):
    if editor.connection.vendor != "microsoft":
        return
    statements = (
        "ALTER TABLE housing_participant ADD CONSTRAINT uq_participant_student UNIQUE (id, student_id)",
        "ALTER TABLE housing_move ADD CONSTRAINT uq_move_student UNIQUE (id, student_id)",
        """ALTER TABLE housing_assignment ADD CONSTRAINT fk_assignment_part_student
           FOREIGN KEY (participant_id, student_id) REFERENCES housing_participant (id, student_id)""",
        """ALTER TABLE housing_assignment ADD CONSTRAINT fk_assignment_move_student
           FOREIGN KEY (move_id, student_id) REFERENCES housing_move (id, student_id)""",
        """CREATE VIEW v_stay_history AS
           SELECT a.id, a.student_id, a.bed_id, COALESCE(a.participant_id, m.participant_id) AS participant_id,
                  a.move_id, a.mode, a.temporary, a.confirmed_by_id, a.confirmed_at, a.moved_in_at,
                  a.moved_out_at, a.ended_at, a.end_reason, r.run_id, r.reason AS adjustment_reason
           FROM housing_assignment a
           LEFT JOIN housing_move m ON m.id = a.move_id
           LEFT JOIN housing_runitem r ON r.final_id = a.id""",
        """CREATE VIEW v_bed_availability AS
           SELECT b.id AS bed_id, b.room_id, CASE WHEN b.enabled = 1 AND a.id IS NULL
             AND c.id IS NULL THEN 1 ELSE 0 END AS available
           FROM housing_bed b
           LEFT JOIN housing_assignment a ON a.bed_id = b.id AND a.ended_at IS NULL
           LEFT JOIN housing_closure c ON c.room_id = b.room_id AND c.ended_at IS NULL""",
        """CREATE VIEW v_room_class_quota AS
           SELECT g.batch_id, g.room_id, q.group_id, q.count AS seats,
                  COALESCE(o.occupied, 0) AS occupied, q.count - COALESCE(o.occupied, 0) AS remaining
           FROM housing_quota q
           JOIN housing_grant g ON g.id = q.grant_id
           LEFT JOIN (
             SELECT p.batch_id, b.room_id, p.group_id, COUNT_BIG(*) AS occupied
             FROM housing_assignment a
             JOIN housing_bed b ON b.id = a.bed_id
             LEFT JOIN housing_move m ON m.id = a.move_id
             JOIN housing_participant p ON p.id = COALESCE(a.participant_id, m.participant_id)
             WHERE a.ended_at IS NULL GROUP BY p.batch_id, b.room_id, p.group_id
           ) o ON o.batch_id = g.batch_id AND o.room_id = g.room_id AND o.group_id = q.group_id""",
        """CREATE VIEW v_batch_progress AS
           SELECT p.batch_id, COUNT_BIG(*) AS participants,
             SUM(CASE WHEN f.id IS NULL AND e.id IS NULL THEN 1 ELSE 0 END) AS unassigned,
             SUM(CASE WHEN f.id IS NULL AND e.id IS NOT NULL THEN 1 ELSE 0 END) AS in_emergency,
             SUM(CASE WHEN f.id IS NOT NULL AND f.moved_in_at IS NULL THEN 1 ELSE 0 END) AS pending_checkin,
             SUM(CASE WHEN f.moved_in_at IS NOT NULL THEN 1 ELSE 0 END) AS checked_in
           FROM housing_participant p
           OUTER APPLY (
             SELECT TOP (1) a.id, a.moved_in_at FROM v_stay_history a
               WHERE a.participant_id = p.id AND a.ended_at IS NULL AND a.temporary = 0
               ORDER BY a.confirmed_at DESC, a.id DESC
           ) f
           OUTER APPLY (
             SELECT TOP (1) m.id FROM housing_move m WHERE m.participant_id = p.id
               AND m.closure_id IS NOT NULL AND m.status NOT IN (N'完成', N'已撤销')
           ) e
           WHERE p.withdrawn_at IS NULL GROUP BY p.batch_id""",
    )
    for statement in statements:
        editor.execute(statement)


def remove_sqlserver_objects(apps, editor):
    if editor.connection.vendor == "microsoft":
        for name in ("v_batch_progress", "v_room_class_quota", "v_bed_availability", "v_stay_history"):
            editor.execute(f"DROP VIEW {name}")
        editor.execute("ALTER TABLE housing_assignment DROP CONSTRAINT fk_assignment_part_student, fk_assignment_move_student")
        editor.execute("ALTER TABLE housing_move DROP CONSTRAINT uq_move_student")
        editor.execute("ALTER TABLE housing_participant DROP CONSTRAINT uq_participant_student")


class Migration(migrations.Migration):
    dependencies = [("housing", "0001_initial")]
    operations = [migrations.RunPython(add_sqlserver_objects, remove_sqlserver_objects)]

