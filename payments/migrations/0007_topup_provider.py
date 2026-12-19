from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("payments", "0006_topup_broker_fault")]

    operations = [
        migrations.AddField(
            model_name="topup",
            name="provider",
            field=models.CharField(
                choices=[
                    ("mock", "Mock PSP"),
                    ("skrill", "Skrill"),
                    ("wise", "Wise"),
                    ("paypal", "PayPal"),
                    ("crypto", "Crypto"),
                ],
                default="mock",
                max_length=8,
            ),
        ),
    ]
