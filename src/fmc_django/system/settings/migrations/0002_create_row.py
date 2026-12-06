# La riga unica nasce vuota: finché lo staff non compila la casella vale la mail sistemistica (D37).
# Solo modelli storici (D29); nessun segreto, quindi nessuna chiave serve per questa migrazione.

from django.db import migrations


def create_row(apps, schema_editor):
    AppSettings = apps.get_model("fmc_settings", "AppSettings")
    AppSettings.objects.get_or_create(pk=1)


class Migration(migrations.Migration):
    dependencies = [
        ("fmc_settings", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(create_row, migrations.RunPython.noop),
    ]
