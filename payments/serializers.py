from rest_framework import serializers

from .models import Payment, Scenario, State


class Order(serializers.Serializer):
    amount = serializers.IntegerField(min_value=1, max_value=10**12)
    currency = serializers.ChoiceField(choices=["RUB", "USD", "EUR"])
    scenario = serializers.ChoiceField(choices=Scenario.values, default=Scenario.SUCCESS)


class PaymentView(serializers.ModelSerializer):
    class Meta:
        model = Payment
        fields = ["id", "amount", "currency", "scenario", "state", "charges", "checks", "created"]


class Callback(serializers.Serializer):
    event_id = serializers.UUIDField()
    payment_id = serializers.UUIDField()
    amount = serializers.IntegerField(min_value=1, max_value=10**12)
    currency = serializers.ChoiceField(choices=["RUB", "USD", "EUR"])
    state = serializers.ChoiceField(choices=[State.SUCCEEDED, State.DECLINED])
