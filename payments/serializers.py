from rest_framework import serializers

from . import crypto, faults as simulation
from .errors import Errors
from .merchant_providers import FACTORIES
from .models import (
    BrokerFault,
    CURRENCIES,
    TOPUP_SCENARIOS,
    MerchantAccount,
    Payment,
    Profile,
    Role,
    Scenario,
    State,
    TopUp,
    WalletActivity,
)
from .provider_codes import (
    DEFAULT_TOPUP_PROVIDER,
    MERCHANT_PROVIDER_LABELS,
    PAYMENT_PROVIDER_LABELS,
    TOPUP_PROVIDER_LABELS,
    Provider,
)
from .statuses import FaultMode


class OutageRule(serializers.Serializer):
    service = serializers.ChoiceField(choices=tuple(simulation.SERVICES))
    mode = serializers.ChoiceField(choices=FaultMode.values)
    duration_seconds = serializers.IntegerField(
        min_value=1, max_value=simulation.MAX_SECONDS
    )


class OutageChanges(serializers.Serializer):
    faults = OutageRule(
        many=True, required=False, default=list, max_length=len(simulation.SERVICES)
    )
    restore = serializers.ListField(
        child=serializers.ChoiceField(choices=tuple(simulation.SERVICES)),
        required=False,
        default=list,
        max_length=len(simulation.SERVICES),
    )

    def validate(self, attrs):
        services = [rule["service"] for rule in attrs["faults"]] + attrs["restore"]
        if not services:
            raise serializers.ValidationError(Errors.NO_SERVICES)
        if len(set(services)) != len(services):
            raise serializers.ValidationError(Errors.DUPLICATE_SERVICES)
        return attrs


class LabOrder(serializers.Serializer):
    fallback_providers = serializers.ListField(
        child=serializers.ChoiceField(choices=tuple(PAYMENT_PROVIDER_LABELS)),
        max_length=len(PAYMENT_PROVIDER_LABELS) - 1,
        default=list,
    )
    fault_service = serializers.ChoiceField(
        choices=tuple(simulation.TOPUP_SERVICES), allow_blank=True, default=""
    )
    fault_mode = serializers.ChoiceField(
        choices=FaultMode.values, allow_blank=True, default=""
    )

    def validate(self, attrs):
        reserve = attrs["fallback_providers"]
        if attrs["provider"] == Provider.CRYPTO and reserve:
            raise serializers.ValidationError(Errors.CRYPTO_RESERVE)
        if attrs["provider"] in reserve or len(reserve) != len(set(reserve)):
            raise serializers.ValidationError(Errors.INVALID_RESERVE)
        if bool(attrs["fault_service"]) != bool(attrs["fault_mode"]):
            raise serializers.ValidationError(Errors.FAULT_PAIR)
        if attrs["fault_service"] and (
            attrs["scenario"] != Scenario.SUCCESS
            or attrs.get("broker_fault", BrokerFault.NONE) != BrokerFault.NONE
        ):
            raise serializers.ValidationError(Errors.FAULT_SCENARIO)
        return attrs


class MerchantAccountView(serializers.ModelSerializer):
    pending_checks = serializers.IntegerField(required=False, min_value=0, max_value=6)
    in_use = serializers.BooleanField(read_only=True, default=False)

    class Meta:
        model = MerchantAccount
        fields = [
            "id",
            "provider",
            "label",
            "currency",
            "details",
            "active",
            "receipt_mode",
            "pending_checks",
            "in_use",
        ]

    def validate(self, attrs):
        if self.instance:
            allowed = {"label", "active", "receipt_mode", "pending_checks"}
            if self.context.get("administrator") and not self.instance.in_use:
                allowed.update({"currency", "details"})
            if self.initial_data.keys() - allowed:
                raise serializers.ValidationError(Errors.ACCOUNT_IMMUTABLE)
            provider = self.instance.provider
            currency = attrs.get("currency", self.instance.currency)
        else:
            if self.initial_data.keys() - attrs.keys():
                raise serializers.ValidationError(Errors.UNKNOWN_ACCOUNT_FIELD)
            provider = attrs["provider"]
            currency = attrs.get("currency")
        if provider == Provider.WISE and not currency:
            raise serializers.ValidationError({"currency": Errors.WISE_CURRENCY})
        if "details" not in attrs:
            return attrs
        details = FACTORIES[provider].account_details(data=attrs["details"])
        if not details.is_valid():
            raise serializers.ValidationError(
                {
                    "details": [
                        f"{field} · {message}"
                        for field, messages in details.errors.items()
                        for message in messages
                    ]
                }
            )
        attrs.update(details=details.validated_data, external_id=details.external_id)
        return attrs


class MerchantSelection(serializers.Serializer):
    merchant_id = serializers.PrimaryKeyRelatedField(
        source="merchant",
        pk_field=serializers.IntegerField(min_value=1, max_value=2**63 - 1),
        queryset=Profile.objects.filter(role=Role.MERCHANT, user__is_active=True),
    )


class Order(LabOrder, MerchantSelection):
    merchant_account_id = serializers.UUIDField(required=False)
    provider = serializers.ChoiceField(
        choices=tuple(MERCHANT_PROVIDER_LABELS), default=Provider.MOCK
    )
    fault_service = serializers.ChoiceField(
        choices=tuple(simulation.PAYMENT_SERVICES), allow_blank=True, default=""
    )
    amount = serializers.IntegerField(min_value=1, max_value=10**12)
    currency = serializers.ChoiceField(choices=CURRENCIES)
    scenario = serializers.ChoiceField(
        choices=Scenario.values, default=Scenario.SUCCESS
    )


class BuyerSelection(serializers.Serializer):
    buyer_id = serializers.PrimaryKeyRelatedField(
        source="buyer",
        queryset=Profile.objects.filter(role=Role.BUYER, user__is_active=True),
    )


class AdminOrder(Order, BuyerSelection):
    pass


class TopUpOrder(LabOrder):
    amount = serializers.IntegerField(min_value=1, max_value=10**12)
    currency = serializers.ChoiceField(choices=CURRENCIES)
    scenario = serializers.ChoiceField(
        choices=TOPUP_SCENARIOS, default=Scenario.SUCCESS
    )
    provider = serializers.ChoiceField(
        choices=tuple(TOPUP_PROVIDER_LABELS), default=DEFAULT_TOPUP_PROVIDER
    )
    broker_fault = serializers.ChoiceField(
        choices=BrokerFault.values, default=BrokerFault.NONE
    )
    crypto_asset = serializers.ChoiceField(
        choices=tuple(crypto.ASSET_DECIMALS), required=False
    )
    crypto_network = serializers.ChoiceField(
        choices=tuple(crypto.NETWORK_LABELS), required=False
    )


class AdminTopUpOrder(TopUpOrder, BuyerSelection):
    pass


class TopUpView(serializers.ModelSerializer):
    class Meta:
        model = TopUp
        fields = [
            "id",
            "amount",
            "currency",
            "scenario",
            "fault_service",
            "fault_mode",
            "provider",
            "provider_name",
            "requested_provider",
            "provider_route",
            "provider_reference",
            "provider_status",
            "broker_fault",
            "state",
            "state_label",
            "reason",
            "created",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["reason"] = instance.display_reason(instance.reason)
        invoice = (
            getattr(instance, "crypto_invoice", None)
            if instance.provider == Provider.CRYPTO
            else None
        )
        if invoice:
            data.update(crypto_asset=invoice.asset, crypto_network=invoice.network)
        return data


class SimulatedTransfer(serializers.Serializer):
    asset = serializers.ChoiceField(choices=tuple(crypto.ASSET_DECIMALS))
    network = serializers.ChoiceField(choices=tuple(crypto.NETWORK_LABELS))
    destination = serializers.CharField(max_length=64, trim_whitespace=False)
    amount = serializers.CharField(max_length=48, trim_whitespace=False)

    def validate(self, attrs):
        if not isinstance(self.initial_data["amount"], str):
            raise serializers.ValidationError({"amount": Errors.DECIMAL_AMOUNT})
        try:
            attrs["units"] = str(
                crypto.parse_amount(attrs.pop("amount"), attrs["asset"])
            )
        except ValueError as error:
            raise serializers.ValidationError({"amount": str(error)}) from error
        return attrs


class WalletDialogEvent(serializers.Serializer):
    kind = serializers.ChoiceField(
        choices=(WalletActivity.Kind.OPENED, WalletActivity.Kind.CLOSED)
    )
    dialog_id = serializers.UUIDField()


class CounterpartyView(serializers.ModelSerializer):
    class Meta:
        model = Profile
        fields = ["id", "display_name"]


class PaymentView(serializers.ModelSerializer):
    buyer = CounterpartyView(read_only=True)
    merchant = CounterpartyView(read_only=True)
    merchant_account_id = serializers.UUIDField(read_only=True)

    class Meta:
        model = Payment
        fields = [
            "id",
            "amount",
            "currency",
            "scenario",
            "fault_service",
            "fault_mode",
            "state",
            "provider",
            "provider_name",
            "requested_provider",
            "provider_route",
            "merchant_account_id",
            "provider_reference",
            "provider_status",
            "charges",
            "checks",
            "created",
            "buyer",
            "merchant",
        ]


class Callback(serializers.Serializer):
    merchant_account_id = serializers.UUIDField(required=False)
    provider = serializers.ChoiceField(
        choices=tuple(MERCHANT_PROVIDER_LABELS), required=False
    )
    event_id = serializers.UUIDField()
    payment_id = serializers.UUIDField()
    amount = serializers.IntegerField(min_value=1, max_value=10**12)
    currency = serializers.ChoiceField(choices=CURRENCIES)
    state = serializers.ChoiceField(choices=[State.SUCCEEDED, State.DECLINED])
