from rest_framework import serializers

from .models import BrokerFault, CURRENCIES, TOPUP_SCENARIOS, Payment, Profile, Role, Scenario, State, TopUp
from .provider_codes import DEFAULT_TOPUP_PROVIDER, TOPUP_PROVIDER_LABELS


class Order(serializers.Serializer):
    amount = serializers.IntegerField(min_value=1, max_value=10**12)
    currency = serializers.ChoiceField(choices=CURRENCIES)
    scenario = serializers.ChoiceField(choices=Scenario.values, default=Scenario.SUCCESS)
    merchant_id = serializers.PrimaryKeyRelatedField(
        source="merchant", queryset=Profile.objects.filter(role=Role.MERCHANT, user__is_active=True),
    )


class BuyerSelection(serializers.Serializer):
    buyer_id = serializers.PrimaryKeyRelatedField(
        source="buyer", queryset=Profile.objects.filter(role=Role.BUYER, user__is_active=True),
    )


class AdminOrder(Order, BuyerSelection):
    pass


class TopUpOrder(serializers.Serializer):
    amount = serializers.IntegerField(min_value=1, max_value=10**12)
    currency = serializers.ChoiceField(choices=CURRENCIES)
    scenario = serializers.ChoiceField(choices=TOPUP_SCENARIOS, default=Scenario.SUCCESS)
    provider = serializers.ChoiceField(choices=tuple(TOPUP_PROVIDER_LABELS), default=DEFAULT_TOPUP_PROVIDER)
    broker_fault = serializers.ChoiceField(choices=BrokerFault.values, default=BrokerFault.NONE)


class AdminTopUpOrder(TopUpOrder, BuyerSelection):
    pass


class TopUpView(serializers.ModelSerializer):
    class Meta:
        model = TopUp
        fields = ["id", "amount", "currency", "scenario", "provider", "broker_fault", "state", "reason", "created"]


class CounterpartyView(serializers.ModelSerializer):
    class Meta:
        model = Profile
        fields = ["id", "display_name"]


class PaymentView(serializers.ModelSerializer):
    buyer = CounterpartyView(read_only=True)
    merchant = CounterpartyView(read_only=True)

    class Meta:
        model = Payment
        fields = ["id", "amount", "currency", "scenario", "state", "charges", "checks", "created", "buyer", "merchant"]


class Callback(serializers.Serializer):
    event_id = serializers.UUIDField()
    payment_id = serializers.UUIDField()
    amount = serializers.IntegerField(min_value=1, max_value=10**12)
    currency = serializers.ChoiceField(choices=CURRENCIES)
    state = serializers.ChoiceField(choices=[State.SUCCEEDED, State.DECLINED])
