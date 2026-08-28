from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("accounts_core", "0012_money_three_decimal_places"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="is_client_portal",
            field=models.BooleanField(
                default=False,
                help_text="If set, this login can only use the client portal — never the ERP.",
            ),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="client",
            field=models.OneToOneField(
                blank=True,
                help_text="Client record this portal login belongs to.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="portal_profile",
                to="accounts_core.client",
            ),
        ),
    ]
