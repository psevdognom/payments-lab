import re
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from . import crypto
from .messages import TopUpText
from .provider_codes import (
    DEFAULT_TOPUP_PROVIDER,
    MERCHANT_PROVIDER_LABELS,
    TOPUP_PROVIDER_LABELS,
    Provider,
)
from .statuses import (
    CURRENCIES,
    TOPUP_SCENARIOS,
    BrokerFault,
    FaultMode,
    JobKind,
    ReceiptMode,
    Role,
    Scenario,
    State,
    TopUpState,
    TopUpStepKind,
    WalletActivityKind,
)

ARCHIVE_USERNAME = "lab-archive"


class Profile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    display_name = models.CharField(max_length=100)
    role = models.CharField(max_length=8, choices=Role.choices)

    def __str__(self):
        return self.display_name


class MerchantAccount(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    merchant = models.ForeignKey(
        Profile,
        on_delete=models.PROTECT,
        related_name="provider_accounts",
        limit_choices_to={"role": Role.MERCHANT},
    )
    provider = models.CharField(max_length=8, choices=MERCHANT_PROVIDER_LABELS)
    label = models.CharField(max_length=64)
    currency = models.CharField(
        max_length=3, choices=[(c, c) for c in CURRENCIES], blank=True
    )
    details = models.JSONField()
    external_id = models.CharField(max_length=160, editable=False)
    active = models.BooleanField(default=True)
    receipt_mode = models.CharField(
        max_length=16, choices=ReceiptMode.choices, default=ReceiptMode.NORMAL
    )
    pending_checks = models.PositiveSmallIntegerField(default=0)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=["merchant", "provider", "external_id"],
                name="merchant_provider_external_id",
            )
        ]

    def __str__(self):
        return f"{self.get_provider_display()} · {self.label}"


class AccountBalance(models.Model):
    profile = models.ForeignKey(Profile, on_delete=models.PROTECT)
    currency = models.CharField(
        max_length=3, choices=[(code, code) for code in CURRENCIES]
    )
    available = models.PositiveBigIntegerField(default=0)
    reserved = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["profile", "currency"], name="account_balance_profile_currency"
            ),
        ]


class ServiceOutage(models.Model):
    # One switch per account and service. A null deadline arms the next acceptance.
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    service = models.CharField(max_length=16)
    mode = models.CharField(max_length=8, choices=FaultMode.choices)
    duration_seconds = models.PositiveIntegerField()
    configured_at = models.DateTimeField(default=timezone.now)
    available_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["actor", "service"], name="outage_per_actor_service"
            ),
        ]


class LabOperation(models.Model):
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Keep the original ordered inputs for replays, even after a switch.
    provider_route = models.JSONField(default=list, blank=True)
    provider_locked = models.BooleanField(default=False)

    @property
    def requested_provider(self):
        return self.provider_route[0] if self.provider_route else self.provider

    fault_service = models.CharField(max_length=16, blank=True, default="")
    fault_mode = models.CharField(
        max_length=8, choices=FaultMode.choices, blank=True, default=""
    )

    class Meta:
        abstract = True


class Payment(LabOperation):
    provider = models.CharField(
        max_length=8, choices=MERCHANT_PROVIDER_LABELS, default=Provider.MOCK
    )
    merchant_account = models.ForeignKey(
        MerchantAccount, null=True, on_delete=models.PROTECT, related_name="payments"
    )
    requested_account_id = models.UUIDField(null=True, editable=False)
    account_route = models.JSONField(default=dict, blank=True, editable=False)
    provider_reference = models.CharField(max_length=64, blank=True)
    provider_status = models.CharField(max_length=32, blank=True)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    key = models.CharField(max_length=96)
    buyer = models.ForeignKey(
        Profile, null=True, on_delete=models.PROTECT, related_name="purchases"
    )
    merchant = models.ForeignKey(
        Profile, on_delete=models.PROTECT, related_name="sales"
    )
    amount = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3)
    scenario = models.CharField(max_length=16, choices=Scenario.choices)
    tracks_balance = models.BooleanField(default=False, editable=False)
    state = models.CharField(
        max_length=16, choices=State.choices, default=State.PENDING
    )
    charges = models.PositiveIntegerField(default=0)
    checks = models.PositiveIntegerField(default=0)
    generation = models.PositiveIntegerField(default=0)
    created = models.DateTimeField(auto_now_add=True)

    @property
    def provider_name(self):
        return self.get_provider_display()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0), name="positive_amount"
            ),
            models.UniqueConstraint(
                fields=["buyer", "merchant", "key"],
                nulls_distinct=False,
                name="payment_buyer_merchant_key",
            ),
        ]


class TopUp(LabOperation):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    buyer = models.ForeignKey(Profile, on_delete=models.PROTECT, related_name="topups")
    key = models.CharField(max_length=96)
    amount = models.PositiveBigIntegerField()
    currency = models.CharField(
        max_length=3, choices=[(code, code) for code in CURRENCIES]
    )
    scenario = models.CharField(
        max_length=16, choices=[(item.value, item.label) for item in TOPUP_SCENARIOS]
    )
    provider = models.CharField(
        max_length=8, choices=TOPUP_PROVIDER_LABELS, default=DEFAULT_TOPUP_PROVIDER
    )
    provider_reference = models.CharField(max_length=32, blank=True)
    provider_status = models.CharField(max_length=32, blank=True)
    broker_fault = models.CharField(
        max_length=8, choices=BrokerFault.choices, default=BrokerFault.NONE
    )
    state = models.CharField(
        max_length=16, choices=TopUpState.choices, default=TopUpState.PENDING
    )
    reason = models.CharField(max_length=120, default=TopUpText.ACCEPTED)
    created = models.DateTimeField(auto_now_add=True)

    @property
    def provider_name(self):
        invoice = (
            getattr(self, "crypto_invoice", None)
            if self.provider == Provider.CRYPTO
            else None
        )
        return (
            crypto.ASSET_LABELS[invoice.asset]
            if invoice
            else self.get_provider_display()
        )

    @property
    def state_label(self):
        if self.state == TopUpState.CHECKING:
            return TopUpText.VERIFY.format(provider=self.provider_name)
        return self.get_state_display()

    def display_reason(self, reason):
        # Old steps and flow events keep their original text in the database.
        if self.provider == DEFAULT_TOPUP_PROVIDER:
            return reason
        return re.sub(r"\b(?:Mock )?PSP\b", self.provider_name, reason)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0), name="topup_positive_amount"
            ),
            models.UniqueConstraint(fields=["buyer", "key"], name="topup_buyer_key"),
        ]


class CryptoInvoice(models.Model):
    topup = models.OneToOneField(
        TopUp, on_delete=models.CASCADE, related_name="crypto_invoice"
    )
    asset = models.CharField(max_length=4)
    network = models.CharField(max_length=8)
    units = models.DecimalField(max_digits=30, decimal_places=0)
    expires_at = models.PositiveBigIntegerField(null=True)
    transfer_id = models.CharField(max_length=39, blank=True)
    confirmations = models.PositiveSmallIntegerField(default=0)

    @property
    def destination(self):
        return crypto.destination(self.topup_id, self.network)


class TopUpStep(models.Model):
    Kind = TopUpStepKind

    topup = models.ForeignKey(TopUp, related_name="steps", on_delete=models.CASCADE)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    reason = models.CharField(max_length=120)
    created = models.DateTimeField(auto_now_add=True)


class Entry(models.Model):
    buyer_balance_after = models.PositiveBigIntegerField(null=True, editable=False)
    payment = models.ForeignKey(
        Payment, related_name="entries", on_delete=models.CASCADE
    )
    state = models.CharField(max_length=16)
    reason = models.CharField(max_length=120)
    created = models.DateTimeField(auto_now_add=True)


class WalletActivity(models.Model):
    Kind = WalletActivityKind

    topup = models.ForeignKey(TopUp, on_delete=models.CASCADE)
    actor_id = models.PositiveBigIntegerField()
    kind = models.CharField(max_length=8, choices=Kind.choices)
    dialog_id = models.UUIDField(null=True)
    http_status = models.PositiveSmallIntegerField(null=True)
    outcome = models.CharField(max_length=24, blank=True)
    transfer_id = models.CharField(max_length=39, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["topup", "actor_id", "kind", "dialog_id"],
                name="wallet_dialog_event",
            ),
        ]


class Job(models.Model):
    waiting_for = models.ForeignKey(
        ServiceOutage, null=True, on_delete=models.SET_NULL, related_name="jobs"
    )
    fault_applied = models.BooleanField(default=False)
    payment = models.ForeignKey(Payment, null=True, on_delete=models.CASCADE)
    topup = models.OneToOneField(TopUp, null=True, on_delete=models.CASCADE)
    kind = models.CharField(max_length=8)
    entry = models.OneToOneField(Entry, null=True, on_delete=models.CASCADE)
    wallet_activity = models.OneToOneField(
        WalletActivity, null=True, on_delete=models.CASCADE
    )
    generation = models.PositiveIntegerField(default=0)
    due = models.DateTimeField(default=timezone.now)
    publish_after = models.DateTimeField(default=timezone.now)
    done = models.BooleanField(default=False)

    @property
    def queue(self):
        return "audit" if self.kind == JobKind.AUDIT else "payments"

    class Meta:
        indexes = [
            models.Index(
                fields=["publish_after", "due"],
                condition=models.Q(done=False),
                name="jobs_ready",
            )
        ]
        constraints = [
            models.CheckConstraint(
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
                    kind=JobKind.AUDIT,
                ),
                name="job_has_one_operation",
            ),
        ]


class Receipt(models.Model):
    event_id = models.UUIDField(primary_key=True)
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE)
    deliveries = models.PositiveIntegerField(default=1)
    state = models.CharField(max_length=16)
    created = models.DateTimeField(auto_now_add=True)


class FlowEvent(models.Model):
    payment = models.ForeignKey(
        Payment, null=True, related_name="flow_events", on_delete=models.CASCADE
    )
    topup = models.ForeignKey(
        TopUp, null=True, related_name="flow_events", on_delete=models.CASCADE
    )
    created = models.DateTimeField(default=timezone.now)
    source = models.CharField(max_length=16)
    target = models.CharField(max_length=16)
    action = models.CharField(max_length=48)
    outcome = models.CharField(max_length=16)
    data = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(payment__isnull=False, topup__isnull=True)
                | models.Q(payment__isnull=True, topup__isnull=False),
                name="flow_has_one_operation",
            ),
        ]
        indexes = [
            models.Index(fields=["payment", "id"], name="payment_flow_cursor"),
            models.Index(fields=["topup", "id"], name="topup_flow_cursor"),
        ]
