import django.db.models.deletion
from django.db import migrations, models


def remove_wallet_jobs(apps, schema_editor):
    job = apps.get_model("payments", "Job")
    job.objects.using(schema_editor.connection.alias).filter(
        wallet_activity__isnull=False
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("payments", "0008_crypto_invoice")]

    operations = [
        migrations.CreateModel(
            name="WalletActivity",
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
                ("actor_id", models.PositiveBigIntegerField()),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("opened", "Кошелёк открыт"),
                            ("closed", "Кошелёк закрыт"),
                            ("transfer", "Попытка перевода"),
                        ],
                        max_length=8,
                    ),
                ),
                ("dialog_id", models.UUIDField(null=True)),
                ("http_status", models.PositiveSmallIntegerField(null=True)),
                ("outcome", models.CharField(blank=True, max_length=24)),
                ("transfer_id", models.CharField(blank=True, max_length=39)),
                ("created", models.DateTimeField(auto_now_add=True)),
                (
                    "topup",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, to="payments.topup"
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("topup", "actor_id", "kind", "dialog_id"),
                        name="wallet_dialog_event",
                    ),
                ]
            },
        ),
        migrations.AddField(
            model_name="job",
            name="wallet_activity",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                to="payments.walletactivity",
            ),
        ),
        migrations.RemoveConstraint(model_name="job", name="job_has_one_operation"),
        migrations.AddConstraint(
            model_name="job",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    payment__isnull=False,
                    topup__isnull=True,
                    wallet_activity__isnull=True,
                )
                | models.Q(
                    payment__isnull=True,
                    topup__isnull=False,
                    wallet_activity__isnull=True,
                )
                | models.Q(
                    payment__isnull=True,
                    topup__isnull=True,
                    wallet_activity__isnull=False,
                    entry__isnull=True,
                    kind="audit",
                ),
                name="job_has_one_operation",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, remove_wallet_jobs),
    ]
