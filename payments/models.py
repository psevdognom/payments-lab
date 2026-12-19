import re
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from . import crypto
from .provider_codes import DEFAULT_TOPUP_PROVIDER, TOPUP_PROVIDER_LABELS


class Scenario(models.TextChoices):
    SUCCESS = "success", "Успех"
    TIMEOUT = "timeout", "Таймаут после списания"
    DECLINE = "decline", "Отказ банка"
    ERROR = "5xx", "Первый запрос — 503"
    LIMIT = "rate_limit", "Первый запрос — 429"
    DUPLICATE = "duplicate", "Два одинаковых webhook"


class State(models.TextChoices):
    PENDING = "pending", "В очереди"
    PROCESSING = "processing", "Запрос к PSP"
    UNKNOWN = "unknown", "Исход неизвестен"
    SUCCEEDED = "succeeded", "Оплачен"
    DECLINED = "declined", "Отклонён"
    REVIEW = "review", "Требует сверки"


class TopUpState(models.TextChoices):
    PENDING = "pending", "В очереди"
    CHECKING = "checking", "Сверка"
    SUCCEEDED = "succeeded", "Зачислено"
    DECLINED = "declined", "Отклонено"
    EXPIRED = "expired", "Срок истёк"


class BrokerFault(models.TextChoices):
    NONE = "none", "Без сбоя RabbitMQ"
    SUBMIT = "submit", "RabbitMQ недоступен при отправке"
    VERIFY = "verify", "RabbitMQ недоступен при сверке"


class Role(models.TextChoices):
    BUYER = "buyer", "Покупатель"
    MERCHANT = "merchant", "Мерчант"
    ARCHIVE = "archive", "Архив стенда"


ARCHIVE_USERNAME = "lab-archive"
CURRENCIES = ("RUB", "USD", "EUR")
TOPUP_SCENARIOS = (Scenario.SUCCESS, Scenario.DECLINE, Scenario.TIMEOUT)


class Profile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    display_name = models.CharField(max_length=100)
    role = models.CharField(max_length=8, choices=Role.choices)

    def __str__(self):
        return self.display_name


class AccountBalance(models.Model):
    profile = models.ForeignKey(Profile, on_delete=models.PROTECT)
    currency = models.CharField(max_length=3, choices=[(code, code) for code in CURRENCIES])
    available = models.PositiveBigIntegerField(default=0)
    reserved = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["profile", "currency"], name="account_balance_profile_currency"),
        ]


class Payment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    key = models.CharField(max_length=96)
    buyer = models.ForeignKey(Profile, null=True, on_delete=models.PROTECT, related_name="purchases")
    merchant = models.ForeignKey(Profile, on_delete=models.PROTECT, related_name="sales")
    amount = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3)
    scenario = models.CharField(max_length=16, choices=Scenario.choices)
    tracks_balance = models.BooleanField(default=False, editable=False)
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    charges = models.PositiveIntegerField(default=0)
    checks = models.PositiveIntegerField(default=0)
    generation = models.PositiveIntegerField(default=0)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_amount"),
            models.UniqueConstraint(fields=["buyer", "merchant", "key"], nulls_distinct=False,
                                    name="payment_buyer_merchant_key"),
        ]


class TopUp(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    buyer = models.ForeignKey(Profile, on_delete=models.PROTECT, related_name="topups")
    key = models.CharField(max_length=96)
    amount = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3, choices=[(code, code) for code in CURRENCIES])
    scenario = models.CharField(max_length=16, choices=[(item.value, item.label) for item in TOPUP_SCENARIOS])
    provider = models.CharField(max_length=8, choices=TOPUP_PROVIDER_LABELS, default=DEFAULT_TOPUP_PROVIDER)
    provider_reference = models.CharField(max_length=32, blank=True)
    provider_status = models.CharField(max_length=32, blank=True)
    broker_fault = models.CharField(max_length=8, choices=BrokerFault.choices, default=BrokerFault.NONE)
    state = models.CharField(max_length=16, choices=TopUpState.choices, default=TopUpState.PENDING)
    reason = models.CharField(max_length=120, default="Заявка принята")
    created = models.DateTimeField(auto_now_add=True)

    @property
    def provider_name(self):
        invoice = getattr(self, "crypto_invoice", None) if self.provider == "crypto" else None
        return crypto.ASSET_LABELS[invoice.asset] if invoice else self.get_provider_display()

    @property
    def state_label(self):
        if self.state == TopUpState.CHECKING:
            return f"Сверка с {self.provider_name}"
        return self.get_state_display()

    def display_reason(self, reason):
        # Old steps and flow events keep their original text in the database.
        if self.provider == DEFAULT_TOPUP_PROVIDER:
            return reason
        return re.sub(r"\b(?:Mock )?PSP\b", self.provider_name, reason)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="topup_positive_amount"),
            models.UniqueConstraint(fields=["buyer", "key"], name="topup_buyer_key"),
        ]


class CryptoInvoice(models.Model):
    topup = models.OneToOneField(TopUp, on_delete=models.CASCADE, related_name="crypto_invoice")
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
    class Kind(models.TextChoices):
        ACCEPTED = "accepted", "Заявка принята"
        SUBMIT = "submit", "Отправка заявки"
        VERIFY = "verify", "Сверка"
        CREDIT = "credit", "Зачисление"
        BROKER_WAIT = "broker_wait", "Имитация сбоя RabbitMQ"
        BROKER_RETRY = "broker_retry", "Публикация возобновлена"
        INVOICE_READY = "invoice_ready", "Счёт создан"
        TRANSFER_SEEN = "transfer_seen", "Перевод обнаружен"
        CRYPTO_CONFIRMED = "crypto_confirmed", "Перевод подтверждён"
        CRYPTO_EXPIRED = "crypto_expired", "Срок счёта истёк"

    topup = models.ForeignKey(TopUp, related_name="steps", on_delete=models.CASCADE)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    reason = models.CharField(max_length=120)
    created = models.DateTimeField(auto_now_add=True)


class Entry(models.Model):
    payment = models.ForeignKey(Payment, related_name="entries", on_delete=models.CASCADE)
    state = models.CharField(max_length=16)
    reason = models.CharField(max_length=120)
    created = models.DateTimeField(auto_now_add=True)


class WalletActivity(models.Model):
    class Kind(models.TextChoices):
        OPENED = "opened", "Кошелёк открыт"
        CLOSED = "closed", "Кошелёк закрыт"
        TRANSFER = "transfer", "Попытка перевода"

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
            models.UniqueConstraint(fields=["topup", "actor_id", "kind", "dialog_id"], name="wallet_dialog_event"),
        ]


class Job(models.Model):
    payment = models.ForeignKey(Payment, null=True, on_delete=models.CASCADE)
    topup = models.OneToOneField(TopUp, null=True, on_delete=models.CASCADE)
    kind = models.CharField(max_length=8)
    entry = models.OneToOneField(Entry, null=True, on_delete=models.CASCADE)
    wallet_activity = models.OneToOneField(WalletActivity, null=True, on_delete=models.CASCADE)
    generation = models.PositiveIntegerField(default=0)
    due = models.DateTimeField(default=timezone.now)
    publish_after = models.DateTimeField(default=timezone.now)
    done = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["publish_after", "due"], condition=models.Q(done=False), name="jobs_ready")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(payment__isnull=False, topup__isnull=True, wallet_activity__isnull=True)
                | models.Q(payment__isnull=True, topup__isnull=False, wallet_activity__isnull=True)
                | models.Q(payment__isnull=True, topup__isnull=True, wallet_activity__isnull=False,
                           entry__isnull=True, kind="audit"),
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
    payment = models.ForeignKey(Payment, null=True, related_name="flow_events", on_delete=models.CASCADE)
    topup = models.ForeignKey(TopUp, null=True, related_name="flow_events", on_delete=models.CASCADE)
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
