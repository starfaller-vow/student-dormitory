from django.db import migrations, models


def mark_seed_batches(apps, schema_editor):
    Batch = apps.get_model("housing", "Batch")
    db = schema_editor.connection.alias
    for index, title in enumerate(("新生自选演示", "新生问卷演示", "换校区补分演示"), 1):
        expected = {f"student{index}{j}" for j in range(1, 7)}
        batches = Batch.objects.using(db).filter(name=title, campus__name="南湖校区（演示）",
                                                 survey__name="生活习惯四题")
        for batch in batches:
            members = batch.participants.using(db).values_list("student__account__username", flat=True)
            if set(members) == expected:
                Batch.objects.using(db).filter(pk=batch.pk).update(is_demo=True)


class Migration(migrations.Migration):
    dependencies = [("housing", "0002_sqlserver_integrity")]
    operations = [
        migrations.AddField(model_name="batch", name="is_demo",
                            field=models.BooleanField(default=False, editable=False)),
        migrations.AddField(model_name="run", name="invalidated_at",
                            field=models.DateTimeField(null=True, editable=False)),
        migrations.RunPython(mark_seed_batches, migrations.RunPython.noop),
    ]
