from django.db import migrations


NAMES = (("林", "林晓晨"), ("周", "周子涵"), ("陈", "陈思远"),
         ("何", "何嘉宁"), ("赵", "赵清禾"), ("刘", "刘宇辰"))


def replace_demo_names(apps, schema_editor, reverse=False):
    Student = apps.get_model("housing", "Student")
    alias = schema_editor.connection.alias
    for batch in range(1, 4):
        for seq, (surname, full_name) in enumerate(NAMES, 1):
            old, new = f"{surname}同学", full_name
            if reverse:
                old, new = new, old
            records = Student.objects.using(alias).filter(
                number=f"20260{batch}{seq:02d}", account__username=f"student{batch}{seq}",
                participations__batch__is_demo=True,
            ).select_related("account").distinct()
            for student in records:
                if student.name == old:
                    student.name = new
                    student.save(update_fields=["name"], using=alias)
                if student.account.first_name == old:
                    student.account.first_name = new
                    student.account.save(update_fields=["first_name"], using=alias)


def restore_demo_names(apps, schema_editor):
    replace_demo_names(apps, schema_editor, reverse=True)


class Migration(migrations.Migration):
    dependencies = [("housing", "0003_batch_schedule")]
    operations = [migrations.RunPython(replace_demo_names, restore_demo_names)]
