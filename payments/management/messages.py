"""Management command help, output and errors."""


class CommandText:
    CREATE_ACCOUNT = "Создаёт аккаунт покупателя или мерчанта и выдаёт пароль для входа"
    FUND_ACCOUNT = "Пополняет тестовый баланс покупателя в копейках или центах"
    GENERATE_PAYMENTS = "Отправляет тестовый платёж через API каждые 2–3 секунды"
    PAYMENT_COUNT = (
        "Остановиться после указанного числа платежей. По умолчанию до Ctrl+C"
    )
    PAYMENT_RUNNING = "Генератор платежей запущен. Для остановки нажмите Ctrl+C."
    PAYMENT_CREATED = "{buyer} → {merchant} · {amount:.2f} {currency} · {id}"
    PAYMENT_STOPPED = "Создано платежей: {count}"
    WAIT_FOR_FUNDS = "Жду доступных средств. Можно запустить ./generate_topups.command в другом окне."
    GENERATE_TOPUPS = "Отправляет тестовое пополнение через API каждые 2–3 секунды"
    TOPUP_COUNT = "Остановиться после указанного числа заявок. По умолчанию до Ctrl+C"
    TOPUP_BUYER = "Тест пополнений {number}"
    NEW_BUYER = "Новый покупатель · логин {username} · пароль {password}"
    TOPUP_RUNNING = "Генератор пополнений запущен. Для остановки нажмите Ctrl+C."
    TOPUP_CREATED = "{username} · {amount:.2f} {currency} · {provider} · {id}"
    TOPUP_STOPPED = "Создано заявок на пополнение: {count}"
    RELAY = "Доставляет готовые команды outbox в RabbitMQ"
    SEED_PAYMENTS = (
        "Проводит 100 тестовых платежей через Mock PSP и проверяет результаты"
    )
    TIMEOUT = "Время ожидания результатов в секундах"
    ACCOUNTS_ONLY = "Создаёт аккаунты без отправки платежей"
    SMOKE = "Создаёт семь тестовых платежей и проверяет весь стек"

    CREDENTIALS = "{username} {password} {profile_id}"
    BALANCE = "{username} {currency} · Доступно: {available}"
    DEMO_BUYER = "Демо-покупатель {number}"
    DEMO_MERCHANT = "Демо-магазин {number}"
    CREATED = "Новых платежей: {created}. Размер партии: {total}."
    VERIFIED = "Оплачено: 80. Отклонено: 20. Реестр PSP и аудит проверены."
    PASSWORD_PROMPT = "Пароль {username}: "
    RESULT = "{scenario:12} {state:10} POST={posts} debits={debits} checks={checks} id={payment_id}"


class CommandErrors:
    INVALID_PAYMENT_COUNT = "Количество платежей должно быть положительным"
    NO_ACTIVE_MERCHANT = "Нет активных мерчантов. Проверьте аккаунты демо-магазинов."
    INVALID_COUNT = "Количество пополнений должно быть положительным"
    INVALID_TEST_BUYER = "Проверьте тестовый аккаунт {username} перед запуском"
    INVOICE_TIMEOUT = "{id} · счёт не готов за 15 с. Проверьте worker, relay и PSP."
    TRANSFER_FAILED = "{id} · тестовый перевод не прошёл ({result})"
    RESERVED_USERNAME = "Это имя для входа зарезервировано стендом"
    ACCOUNT_EXISTS = (
        "Аккаунт уже существует. Для смены пароля используйте changepassword."
    )
    BUYER_NOT_FOUND = "Покупатель не найден"
    INVALID_TIMEOUT = "Время ожидания должно быть положительным"
    ORDER_CHANGED = "Параметры тестового платежа {key} изменились: {error}"
    FUND_BUYER = (
        "{key}: пополните баланс через fund_lab_account {buyer} {currency} <сумма>"
    )
    PENDING_PAYMENTS = "Истекло время ожидания ({count}): {payments}"
    WRONG_STATE = "{payment}: ожидался {expected}, получен {actual}"
    UNEXPECTED_RECEIPTS = "{payment}: неожиданные квитанции webhook {deliveries}"
    NO_CHECK = "{operation}: отсутствует сверка"
    LEDGER_UNAVAILABLE = "{payment}: реестр PSP недоступен: {error}"
    LEDGER_MISMATCH = "{payment}: расходятся счётчики платежа и реестра PSP"
    ACCOUNTS_REQUIRED = "Укажите существующего покупателя и мерчанта"
    PANEL_UNAVAILABLE = "Вход покупателя, панель или кэш счётчика недоступны"
    IDEMPOTENCY = "Нарушен контракт идемпотентности"
    COUNTER_MISMATCH = "{scenario}: расходятся счётчики PSP {ledger}"
    EARLY_WEBHOOK = "Ожидались одно списание и дубль webhook до таймаута без сверки"
    DUPLICATE_WEBHOOK = "Повторный webhook не распознан"
    TIMEOUT = "Истекло время ожидания: {payments}"
