from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("payments", "0005_topup_steps")]

    operations = [
        migrations.AddField(
            model_name="topup",
            name="broker_fault",
            field=models.CharField(
                choices=[
                    ("none", "Без сбоя RabbitMQ"),
                    ("submit", "RabbitMQ недоступен при отправке"),
                    ("verify", "RabbitMQ недоступен при сверке"),
                ],
                default="none",
                max_length=8,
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
                ],
                max_length=16,
            ),
        ),
    ]
