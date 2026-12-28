"""Domain values and display labels. Safe to import without loading Django models."""

from enum import StrEnum

from django.db.models import TextChoices

from .provider_codes import Outcome


class JobKind(StrEnum):
    CHARGE = "charge"
    CHECK = "check"
    INSPECT = "inspect"
    AUDIT = "audit"
    SUBMIT = "submit"
    VERIFY = "verify"


class Scenario(TextChoices):
    SUCCESS = "success", "Успех"
    TIMEOUT = "timeout", "Таймаут после списания"
    DECLINE = "decline", "Отказ банка"
    ERROR = "5xx", "Первый запрос — 503"
    LIMIT = "rate_limit", "Первый запрос — 429"
    DUPLICATE = "duplicate", "Два одинаковых webhook"
    EARLY_WEBHOOK = "early_webhook", "Два webhook до таймаута"


DOUBLE_DELIVERY = (Scenario.DUPLICATE, Scenario.EARLY_WEBHOOK)


class State(TextChoices):
    PENDING = "pending", "В очереди"
    PROCESSING = "processing", "Запрос к PSP"
    UNKNOWN = Outcome.UNKNOWN, "Исход неизвестен"
    SUCCEEDED = Outcome.SUCCEEDED, "Оплачен"
    DECLINED = Outcome.DECLINED, "Отклонён"
    REVIEW = "review", "Требует сверки"


class TopUpState(TextChoices):
    PENDING = "pending", "В очереди"
    CHECKING = "checking", "Сверка"
    SUCCEEDED = Outcome.SUCCEEDED, "Зачислено"
    DECLINED = Outcome.DECLINED, "Отклонено"
    EXPIRED = Outcome.EXPIRED, "Срок истёк"


class ReceiptMode(TextChoices):
    NORMAL = "normal", "Поступление подтверждено"
    PENDING = "pending", "Ожидает подтверждения"
    MISSING = "missing", "Поступление не найдено"
    WRONG_AMOUNT = "wrong_amount", "Другая сумма"
    WRONG_CURRENCY = "wrong_currency", "Другая валюта"
    WRONG_ACCOUNT = "wrong_account", "Другой получатель"
    WRONG_PAYMENT = "wrong_payment", "Другая операция"
    UNAUTHORIZED = "unauthorized", "Ошибка авторизации · 401"
    LIMITED = "limited", "Лимит запросов · 429"
    UNAVAILABLE = "unavailable", "Сервис недоступен · 503"
    TIMEOUT = "timeout", "Таймаут сверки"


class FaultMode(TextChoices):
    BEFORE = "before", "Недоступен"
    AFTER = "after", "Недоступен после принятия запроса"


class BrokerFault(TextChoices):
    NONE = "none", "Без сбоя RabbitMQ"
    SUBMIT = JobKind.SUBMIT, "RabbitMQ недоступен при отправке"
    VERIFY = JobKind.VERIFY, "RabbitMQ недоступен при сверке"


class TopUpStepKind(TextChoices):
    ACCEPTED = "accepted", "Заявка принята"
    SUBMIT = JobKind.SUBMIT, "Отправка заявки"
    VERIFY = JobKind.VERIFY, "Сверка"
    CREDIT = "credit", "Зачисление"
    BROKER_WAIT = "broker_wait", "Имитация сбоя RabbitMQ"
    BROKER_RETRY = "broker_retry", "Публикация возобновлена"
    INVOICE_READY = "invoice_ready", "Счёт создан"
    TRANSFER_SEEN = "transfer_seen", "Перевод обнаружен"
    CRYPTO_CONFIRMED = "crypto_confirmed", "Перевод подтверждён"
    CRYPTO_EXPIRED = "crypto_expired", "Срок счёта истёк"


class WalletActivityKind(TextChoices):
    OPENED = "opened", "Кошелёк открыт"
    CLOSED = "closed", "Кошелёк закрыт"
    TRANSFER = "transfer", "Попытка перевода"


class Role(TextChoices):
    BUYER = "buyer", "Покупатель"
    MERCHANT = "merchant", "Мерчант"
    ARCHIVE = "archive", "Архив стенда"


class DiagnosticStatus(StrEnum):
    AVAILABLE = "available"
    MISSING = "missing"
    UNAVAILABLE = "unavailable"


class CacheResult(StrEnum):
    HIT = "hit"
    MISS = "miss"
    FALLBACK = "fallback"
    WRITE_FAILED = "write_failed"


class LimitResult(StrEnum):
    ALLOWED = "allowed"
    LIMITED = "limited"
    UNAVAILABLE = "unavailable"


class TransferOutcome(StrEnum):
    ACCEPTED = "accepted"
    REPLAYED = "replayed"


CURRENCIES = ("UAH", "USD", "EUR", "RUB")
TOPUP_SCENARIOS = (Scenario.SUCCESS, Scenario.DECLINE, Scenario.TIMEOUT)
