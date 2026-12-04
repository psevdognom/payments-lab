import uuid

from django.db import models
from django.utils import timezone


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


class Payment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    key = models.CharField(max_length=96, unique=True)
    amount = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3)
    scenario = models.CharField(max_length=16, choices=Scenario.choices)
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    charges = models.PositiveIntegerField(default=0)
    checks = models.PositiveIntegerField(default=0)
    generation = models.PositiveIntegerField(default=0)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_amount")]


class Entry(models.Model):
    payment = models.ForeignKey(Payment, related_name="entries", on_delete=models.CASCADE)
    state = models.CharField(max_length=16)
    reason = models.CharField(max_length=120)
    created = models.DateTimeField(auto_now_add=True)


class Job(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE)
    kind = models.CharField(max_length=8)
    entry = models.OneToOneField(Entry, null=True, on_delete=models.CASCADE)
    generation = models.PositiveIntegerField(default=0)
    due = models.DateTimeField(default=timezone.now)
    publish_after = models.DateTimeField(default=timezone.now)
    done = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["publish_after", "due"], condition=models.Q(done=False), name="jobs_ready")]


class Receipt(models.Model):
    event_id = models.UUIDField(primary_key=True)
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE)
    deliveries = models.PositiveIntegerField(default=1)
    state = models.CharField(max_length=16)
    created = models.DateTimeField(auto_now_add=True)
