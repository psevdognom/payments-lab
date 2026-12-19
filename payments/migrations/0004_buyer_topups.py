import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("payments", "0003_account_balances")]

    operations = [
        migrations.AlterField(
            model_name="job",
            name="payment",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                to="payments.payment",
            ),
        ),
        migrations.CreateModel(
            name="TopUp",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("key", models.CharField(max_length=96)),
                ("amount", models.PositiveBigIntegerField()),
                (
                    "currency",
                    models.CharField(
                        choices=[("RUB", "RUB"), ("USD", "USD"), ("EUR", "EUR")],
                        max_length=3,
                    ),
                ),
                (
                    "scenario",
                    models.CharField(
                        choices=[
                            ("success", "Успех"),
                            ("decline", "Отказ банка"),
                            ("timeout", "Таймаут после списания"),
                        ],
                        max_length=16,
                    ),
                ),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("pending", "В очереди"),
                            ("checking", "Сверка с PSP"),
                            ("succeeded", "Зачислено"),
                            ("declined", "Отклонено"),
                        ],
                        default="pending",
                        max_length=16,
                    ),
                ),
                ("reason", models.CharField(default="Заявка принята", max_length=120)),
                ("created", models.DateTimeField(auto_now_add=True)),
                (
                    "buyer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="topups",
                        to="payments.profile",
                    ),
                ),
            ],
        ),
        migrations.AddField(
            model_name="job",
            name="topup",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                to="payments.topup",
            ),
        ),
        migrations.AddConstraint(
            model_name="job",
            constraint=models.CheckConstraint(
                condition=models.Q(payment__isnull=False, topup__isnull=True)
                | models.Q(payment__isnull=True, topup__isnull=False),
                name="job_has_one_operation",
            ),
        ),
        migrations.AddConstraint(
            model_name="topup",
            constraint=models.CheckConstraint(
                condition=models.Q(amount__gt=0), name="topup_positive_amount"
            ),
        ),
        migrations.AddConstraint(
            model_name="topup",
            constraint=models.UniqueConstraint(
                fields=["buyer", "key"], name="topup_buyer_key"
            ),
        ),
    ]
