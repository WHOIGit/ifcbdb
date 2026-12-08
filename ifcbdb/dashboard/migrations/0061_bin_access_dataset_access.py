# Hand-written to match the Access TextChoices and access fields added to the
#   dashboard models; verify with `python manage.py makemigrations --check`

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0060_create_dashboardapi_switch'),
    ]

    operations = [
        migrations.AddField(
            model_name='bin',
            name='access',
            field=models.CharField(choices=[('public', 'Public'), ('restricted', 'Restricted'), ('private', 'Private')], default='public', max_length=16),
        ),
        migrations.AddField(
            model_name='dataset',
            name='access',
            field=models.CharField(choices=[('public', 'Public'), ('restricted', 'Restricted'), ('private', 'Private')], default='public', max_length=16),
        ),
    ]
