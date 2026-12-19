import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("payments", "0004_buyer_topups")]

    operations = [
        migrations.CreateModel(
            name="TopUpStep",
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
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("accepted", "Заявка принята"),
                            ("submit", "Запрос к Mock PSP"),
                            ("verify", "Сверка с Mock PSP"),
                            ("credit", "Зачисление"),
                        ],
                        max_length=8,
                    ),
                ),
                ("reason", models.CharField(max_length=120)),
                ("created", models.DateTimeField(auto_now_add=True)),
                (
                    "topup",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="steps",
                        to="payments.topup",
                    ),
                ),
            ],
        ),
    ]
