"""Error codes are part of the API. Message templates can be edited independently."""

from enum import StrEnum


class ErrorCode(StrEnum):
    SERVICE_FAULT = "service_fault"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    INSUFFICIENT_FUNDS = "insufficient_funds"
    INVOICE_PENDING = "invoice_pending"
    INVOICE_MISSING = "invoice_missing"
    INVOICE_EXPIRED = "invoice_expired"
    INVOICE_CONFLICT = "invoice_conflict"
    TRANSFER_MISMATCH = "transfer_mismatch"
    QUOTE_CONFLICT = "quote_conflict"
    NOT_FOUND = "not_found"
    INVALID_REQUEST = "invalid_request"
    INVALID_CRYPTO_REQUEST = "invalid_crypto_request"
    UNAVAILABLE = "unavailable"
    INVALID_TIMESTAMP = "invalid_timestamp"
    INVALID_SIGNATURE = "invalid_signature"


class Errors:
    MERCHANT_SELECTION = (
        "Выберите одного мерчанта. При сохранении укажите его ID в теле запроса."
    )
    UNKNOWN_ACCOUNT_FIELD = "Переданы недопустимые поля аккаунта."
    ACCOUNT_IMMUTABLE = (
        "Для других реквизитов, сервиса или валюты создайте новый аккаунт."
    )
    DUPLICATE_ACCOUNT = "Этот аккаунт сервиса уже подключён."
    INVALID_MERCHANT_ACCOUNT = "Проверьте мерчанта, аккаунт, сервис и валюту платежа."
    NO_MERCHANT_ACCOUNT = (
        "Для выбранного сервиса или резерва нет активного аккаунта в этой валюте."
    )
    WISE_CURRENCY = "Для баланса Wise укажите валюту."
    DUPLICATE_SERVICES = "Для каждого сервиса укажите один вариант сбоя."
    NO_SERVICES = "Выберите хотя бы один сервис."
    INVALID_RESERVE = (
        "Резервные провайдеры не должны повторяться или совпадать с основным."
    )
    CRYPTO_RESERVE = "Для криптосчёта нельзя менять платёжного провайдера."
    FAULT_WAIT = (
        "Запрос не принят. Повторите его с тем же ключом после восстановления сервиса."
    )
    FAULT_PAIR = "Укажите сервис и момент сбоя вместе."
    FAULT_SCENARIO = "Для имитации сбоя выберите сценарий успеха без других сбоев."
    FAULT_BEFORE = "Запрос не принят. Отключите сбой и повторите отправку."
    FAULT_AFTER = "Операция сохранена. Повторите запрос с тем же ключом."
    INVALID_KEY = "Нужен Idempotency-Key из 1–96 символов A–Z, a–z, 0–9, _, ., :, -"
    KEY_CONFLICT = "Этот ключ уже использован с другими параметрами"
    FINAL_STATE_CONFLICT = "Противоречащий финальный статус"
    INVALID_TRANSITION = "Недопустимый переход платежа из {previous} в {state}"
    RECONCILIATION_UNAVAILABLE = (
        "Сверка доступна при неизвестном исходе или ручном разборе"
    )
    PSP_DETAILS_MISMATCH = "Расхождение реквизитов PSP"
    EVENT_MISMATCH = "Расхождение содержимого события"
    PROVIDER_MISMATCH = "provider response mismatch"
    INVALID_CURSOR = "Неверный указатель истории"
    INVALID_FUNDING_AMOUNT = "Сумма пополнения должна быть положительной"
    BALANCE_LIMIT = "Сумма пополнения превышает предел баланса"
    INSUFFICIENT_FUNDS = "Недостаточно доступных средств в выбранной валюте"

    DECIMAL_AMOUNT = "Введите сумму десятичной строкой"
    AMOUNT_PRECISION = "Максимум {decimals} знаков после точки"
    POSITIVE_AMOUNT = "Сумма должна быть больше нуля"
    INVALID_CRYPTO_PAIR = "Выберите допустимую пару актива и сети для Crypto"
    MISSING_CRYPTO_PAIR = "Для нового криптопополнения укажите актив и сеть"
    CRYPTO_SCENARIO = (
        "Для криптопополнения используется сценарий перевода из тестового кошелька"
    )
    INVOICE_PENDING = "Криптосчёт ещё недоступен"
    TRANSFER = {
        ErrorCode.INVOICE_MISSING: "{provider} · счёт не найден",
        ErrorCode.INVOICE_EXPIRED: "Срок счёта истёк",
        ErrorCode.TRANSFER_MISMATCH: "Актив, сеть, адрес или сумма не совпадают со счётом",
        ErrorCode.UNAVAILABLE: "{provider} · нет связи. Повторите перевод с теми же реквизитами",
    }

    USERNAME_TAKEN = "Имя для входа {username} уже занято"
    TOPUP_ACCESS = "Пополнение доступно покупателю и администратору"
    PAYMENT_ACCESS = "Создание платежа доступно покупателю"
    RECONCILIATION_ACCESS = "Сверка доступна мерчанту"
    PAGE_NOT_FOUND = "Страница платежей не найдена"
    BUILD_FRONTEND = "Соберите интерфейс командой npm --prefix frontend run build."
    LOGIN_REQUIRED = "Введите имя пользователя и пароль."
    DISPLAY_NAME_REQUIRED = "Укажите отображаемое имя."
    RATE_LIMITER_UNAVAILABLE = "Rate limiter unavailable"
    PUBLISH_UNCONFIRMED = "RabbitMQ did not acknowledge the outbox message"


class MockErrors:
    INVALID_INVOICE = "invalid invoice"
    UNKNOWN_PROVIDER = "unknown top-up provider"
    KEY_CONFLICT = "idempotency conflict"
    INVALID_FLOW = "invalid flow"
    UNKNOWN_RESOURCE = "unknown resource"
    INVALID_CHARGE = "invalid charge"
    INVALID_TOPUP = "invalid topup"
