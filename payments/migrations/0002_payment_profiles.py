import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def archive_existing_payments(apps, schema_editor):
    database = schema_editor.connection.alias
    payments = apps.get_model("payments", "Payment").objects.using(database)
    if payments.exists():
        user = (
            apps.get_model("auth", "User")
            .objects.using(database)
            .create(
                username="lab-archive",
                password="!",
            )
        )
        archive = (
            apps.get_model("payments", "Profile")
            .objects.using(database)
            .create(
                user=user,
                display_name="Архив стенда",
                role="archive",
            )
        )
        payments.update(merchant=archive)


class Migration(migrations.Migration):
    dependencies = [
        ("payments", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Profile",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("display_name", models.CharField(max_length=100)),
                (
                    "role",
                    models.CharField(
                        choices=[
                            ("buyer", "Покупатель"),
                            ("merchant", "Мерчант"),
                            ("archive", "Архив стенда"),
                        ],
                        max_length=8,
                    ),
                ),
                (
                    "user",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
        ),
        migrations.AddField(
            model_name="payment",
            name="buyer",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="purchases",
                to="payments.profile",
            ),
        ),
        migrations.AddField(
            model_name="payment",
            name="merchant",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="sales",
                to="payments.profile",
            ),
        ),
        migrations.RunPython(archive_existing_payments),
        migrations.AlterField(
            model_name="payment",
            name="merchant",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="sales",
                to="payments.profile",
            ),
        ),
        migrations.AlterField(
            model_name="payment", name="key", field=models.CharField(max_length=96)
        ),
        migrations.AddConstraint(
            model_name="payment",
            constraint=models.UniqueConstraint(
                fields=("buyer", "merchant", "key"),
                nulls_distinct=False,
                name="payment_buyer_merchant_key",
            ),
        ),
    ]
