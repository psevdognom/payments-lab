import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("payments", "0007_topup_provider")]

    operations = [
        migrations.AlterField(
            model_name="topup",
            name="state",
            field=models.CharField(
                choices=[
                    ("pending", "В очереди"),
                    ("checking", "Сверка с PSP"),
                    ("succeeded", "Зачислено"),
                    ("declined", "Отклонено"),
                    ("expired", "Срок истёк"),
                ],
                default="pending",
                max_length=16,
            ),
        ),
        migrations.AlterField(
            model_name="topupstep",
            name="kind",
            field=models.CharField(
                choices=[
                    ("accepted", "Заявка принята"),
                    ("submit", "Запрос к Mock PSP"),
                    ("verify", "Сверка с Mock PSP"),
                    ("credit", "Зачисление"),
                    ("broker_wait", "Имитация сбоя RabbitMQ"),
                    ("broker_retry", "Публикация возобновлена"),
                    ("invoice_ready", "Счёт создан"),
                    ("transfer_seen", "Перевод обнаружен"),
                    ("crypto_confirmed", "Перевод подтверждён"),
                    ("crypto_expired", "Срок счёта истёк"),
                ],
                max_length=16,
            ),
        ),
        migrations.CreateModel(
            name="CryptoInvoice",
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
                ("asset", models.CharField(max_length=4)),
                ("network", models.CharField(max_length=8)),
                ("units", models.DecimalField(decimal_places=0, max_digits=30)),
                ("expires_at", models.PositiveBigIntegerField(null=True)),
                ("transfer_id", models.CharField(blank=True, max_length=39)),
                ("confirmations", models.PositiveSmallIntegerField(default=0)),
                (
                    "topup",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="crypto_invoice",
                        to="payments.topup",
                    ),
                ),
            ],
        ),
    ]
