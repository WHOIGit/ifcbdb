from django.db import migrations
from common.constants import Features


def apply_migration(apps, schema_editor):
    Switch = apps.get_model('waffle', 'Switch')
    Switch.objects.update_or_create(
        name=Features.EMBARGOES.value,
        defaults={
            'active': False,
            'note': 'Enables enforcement of bin embargo dates'
        }
    )

def revert_migration(apps, schema_editor):
    try:
        Switch = apps.get_model('waffle', 'Switch')
        Switch.objects.filter(name=Features.EMBARGOES.value).delete()
    except LookupError:
        # Waffle isn't installed
        pass


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0061_embargo_dates'),
        ('waffle', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(apply_migration, revert_migration),
    ]
