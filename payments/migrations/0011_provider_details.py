from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0010_flow_event"),
    ]

    operations = [
        migrations.AddField(
            model_name="topup",
            name="provider_reference",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.AddField(
            model_name="topup",
            name="provider_status",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.AlterField(
            model_name="topup",
            name="state",
            field=models.CharField(
                choices=[
                    ("pending", "В очереди"),
                    ("checking", "Сверка"),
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
                    ("submit", "Отправка заявки"),
                    ("verify", "Сверка"),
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
    ]
