USE StudentDormitory;
GO
SELECT name, is_unique, filter_definition FROM sys.indexes
WHERE name IN ('ux_active_bed', 'ux_student_pending', 'ux_student_resident', 'ux_room_grant', 'ux_active_closure')
ORDER BY name;
SELECT name FROM sys.foreign_keys WHERE name IN ('fk_assignment_part_student', 'fk_assignment_move_student');
SELECT * FROM v_batch_progress ORDER BY batch_id;
SELECT COUNT_BIG(*) AS active_assignments FROM housing_assignment WHERE ended_at IS NULL;

