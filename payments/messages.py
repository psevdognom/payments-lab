"""Labels and history text shown by the application."""

from .provider_codes import Outcome
from .statuses import BrokerFault, Scenario, TopUpStepKind


class Labels:
    PAYMENTS = "Payments"
    DETAIL = "Detail"
    RECONCILE = "Reconcile"
    WEBHOOK = "Webhook"
    PAYMENT_KEY_SCOPE = "buyer + merchant + key"
    TOPUP_KEY_SCOPE = "buyer + key"
    DIAGNOSTICS = "Диагностика"
    OPEN_DIAGNOSTICS = "Открыть диагностику платежа"
    DISPLAY_NAME = "Отображаемое имя"
    ACCOUNT = "Аккаунт"
    ALL_ACCOUNTS = "Все аккаунты"
    PROFILE = "{role} · {name} ({username})"


class PaymentText:
    ACCEPTED = "Платёж принят"
    CHARGE_ATTEMPT = "Списание · попытка {attempt}"
    CHECK_ATTEMPT = "Сверка · попытка {attempt}"
    CHECK_LIMIT = "Исчерпан лимит сверок"
    CHARGE_LIMIT = "Исчерпан лимит списаний"
    RECONCILIATION_REQUESTED = "Оператор запросил сверку"
    RECONCILIATION_QUEUED = "Сверка поставлена в очередь"
    WEBHOOK_CONFIRMATION = "Подтверждение webhook"


class TopUpText:
    ACCEPTED = TopUpStepKind.ACCEPTED.label
    QUEUED = "Заявка поставлена в очередь"
    REQUEST = "Запрос к {provider}"
    VERIFY = "Сверка с {provider}"
    INVOICE_READY = "{asset} · счёт готов"
    TRANSFER_SEEN = "{asset} · обнаружен тестовый перевод"
    CONFIRMED = "Получено подтверждений · {required}/{required}"
    EXPIRED = "Срок счёта истёк до получения перевода"
    BALANCE_LIMIT = "{provider} · оплата подтверждена. Достигнут предел баланса"
    CREDITED = "Сумма зачислена на доступный баланс"
    BROKER_SUBMIT = "отправка в {provider}"
    BROKER_VERIFY = "сверка с {provider}"
    BROKER_WAIT = (
        "Имитация недоступности брокера · {stage} · повтор через {seconds} секунд"
    )
    BROKER_RETRY = "RabbitMQ подтвердил публикацию задания"


class ProviderText:
    CHARGE_MISSING = "PSP не нашёл списание"
    PSP_STATUS = "PSP {code}"
    PSP_HTTP = "PSP HTTP {code}"
    UNEXPECTED = "Неожиданный ответ PSP"
    PSP_TIMEOUT = "Таймаут PSP"
    PSP_ERROR = "Ошибка связи или формата PSP"
    SUBMIT = "Отправка в PSP · HTTP {code}"
    SUBMIT_TIMEOUT = "Таймаут отправки в PSP"
    SUBMIT_ERROR = "Ошибка отправки в PSP"
    TOPUP_MISSING = "PSP ещё не нашёл пополнение"
    VERIFY = "Сверка PSP · HTTP {code}"
    VERIFY_TIMEOUT = "Таймаут сверки PSP"
    PSP_MISMATCH = "Расхождение реквизитов или статуса PSP"
    CONFIRMED = "PSP подтвердил поступление"
    DECLINED = "PSP подтвердил отказ"

    TIMEOUT = "Таймаут · {provider}"
    MISSING = "{provider} · операция не найдена"
    HTTP = "{provider} · HTTP {code}"
    CONNECTION_ERROR = "Ошибка связи с {provider}"
    MISMATCH = "{provider} · расхождение реквизитов или статуса"
    RECEIPT = "{provider} · {description} · {status}"
    DESCRIPTIONS = {
        Outcome.SUBMITTED: TopUpText.ACCEPTED,
        Outcome.WAITING: "Ожидаем подтверждение",
        Outcome.SUCCEEDED: "Поступление подтверждено",
        Outcome.DECLINED: "Отказ подтверждён",
    }

    INVOICE_MISSING = "{provider} · счёт ещё не создан"
    INVOICE_MISMATCH = "{provider} · расхождение реквизитов счёта"
    INVOICE = "{provider} · {reason}"
    AWAITING_TRANSFER = "Ожидаем перевод из тестового кошелька"
    CONFIRMATIONS = "Подтверждения · {count}/{required}"
    TRANSFER_CONFIRMED = TopUpStepKind.CRYPTO_CONFIRMED.label
    INVOICE_EXPIRED = "Срок криптосчёта истёк"


TOPUP_CASES = (
    (
        Scenario.SUCCESS,
        BrokerFault.NONE,
        Scenario.SUCCESS.label,
        "После подтверждения и сверки сумма поступает на баланс.",
    ),
    (
        Scenario.DECLINE,
        BrokerFault.NONE,
        "Отказ",
        "Оплата отклонена. Баланс остаётся прежним.",
    ),
    (
        Scenario.TIMEOUT,
        BrokerFault.NONE,
        "Таймаут после оплаты",
        "Ответ на POST теряется. Воркер проверяет поступление отдельным GET.",
    ),
)
TOPUP_WEBHOOK_CASES = (
    (
        Scenario.DUPLICATE,
        BrokerFault.NONE,
        Scenario.DUPLICATE.label,
        "Провайдер дважды отправит одно событие. Проверьте две доставки в карточке и одно зачисление после сверки.",
    ),
)
TOPUP_BROKER_CASES = (
    (
        Scenario.SUCCESS,
        BrokerFault.SUBMIT,
        BrokerFault.SUBMIT.label,
        "Заявка остаётся в очереди. Через шесть секунд relay сможет отправить задание на оплату.",
    ),
    (
        Scenario.SUCCESS,
        BrokerFault.VERIFY,
        BrokerFault.VERIFY.label,
        "Оплата принята. Через шесть секунд relay сможет отправить задание на сверку и зачисление.",
    ),
)
