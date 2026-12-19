const services = {
  client: 'Браузер', web: 'Django API', postgres: 'PostgreSQL', relay: 'Relay', rabbit: 'RabbitMQ',
  audit: 'Audit worker', redis: 'Redis', sqlite: 'SQLite', worker: 'Celery', mongo: 'MongoDB',
}

const actions = {
  request: ['Запрос отправлен', 'Панель передала параметры операции в Django. Сумма указана в копейках или центах.'],
  response: ['Ответ API', '201 — новая операция, 200 — повтор с тем же UUID, 409 — конфликт ключа.'],
  failed: ['Запрос не завершён', 'Подробности доступны в данных ответа.'],
  unique: ['Ключ идемпотентности принят', 'PostgreSQL проверил уникальность ключа в пределах указанной области.'],
  replayed: ['Повтор · тот же UUID', 'Параметры совпали. Возвращена существующая запись без повторного списания.'],
  conflict: ['Конфликт ключа', 'Этот ключ уже связан с другими параметрами. Исходная операция сохранена.'],
  payment_created: ['Создан Payment', 'Платёж и его параметры сохранены в PostgreSQL.'],
  topup_created: ['Создан TopUp', 'В PostgreSQL сохранена заявка на пополнение.'],
  invoice_created: ['Создан CryptoInvoice', 'Рассчитана сумма перевода в минимальных единицах актива.'],
  reserved: ['Средства в резерве', 'Сумма переведена с доступного баланса покупателя в резерв.'],
  released: ['Резерв возвращён', 'После отказа средства снова доступны покупателю.'],
  settled: ['Перевод мерчанту', 'Резерв покупателя уменьшен, доступный баланс мерчанта увеличен.'],
  credited: ['Баланс пополнен', 'Подтверждённая сумма зачислена покупателю.'],
  transition: ['Статус сохранён', 'Запись зафиксирована в PostgreSQL.'],
  step: ['Этап пополнения', 'Сохранена запись TopUpStep.'],
  scheduled: ['Задание в outbox', 'Запись Job готова к публикации в указанное время.'],
  recovery: ['Страховочная сверка', 'Если обработчик не завершит запрос вовремя, эту проверку запустит другой воркер. При получении результата она отменяется.'],
  relay_read: ['Relay забрал задание', 'Relay выбрал готовую запись outbox для публикации.'],
  published: ['RabbitMQ подтвердил приём', 'Брокер подтвердил запись сообщения в очередь. Дальше ожидается обработчик.'],
  publish_failed: ['Ошибка публикации', 'Сообщение остаётся в outbox до следующей попытки relay.'],
  broker_wait: ['Имитация сбоя RabbitMQ', 'Публикация отложена по сценарию лаборатории.'],
  received: ['Воркер получил задание', 'Celery получил сообщение и проверяет актуальность задания.'],
  skipped: ['Задание пропущено', 'Задание уже выполнено, ещё не готово или заменено новым.'],
  stale: ['Устаревший результат', 'Состояние операции изменилось. Этот ответ не меняет баланс.'],
  job_finished: ['Воркер завершил задачу', 'Обработка этой доставки закончена. Последующие задания идут отдельно.'],
  job_failed: ['Ошибка воркера', 'Обработчик вернул ошибку. Проверьте ожидающие задания.'],
  exporting: ['Экспорт аудита', 'Воркер записывает документ по уникальному ID записи журнала.'],
  exported: ['Аудит сохранён', 'MongoDB подтвердила запись документа или наличие его копии.'],
  callback_send: ['Доставка webhook', 'Провайдер отправил подписанное событие в Django.'],
  callback_retry: ['Повтор доставки webhook', 'Провайдер не получил подтверждение и повторит отправку.'],
  callback_done: ['Webhook доставлен', 'Сервер подтвердил приём события.'],
  webhook: ['Подпись webhook проверена', 'Django проверил время и подпись события.'],
  webhook_conflict: ['Конфликт webhook', 'Полученные данные расходятся с записью платежа.'],
  receipt: ['Квитанция webhook', 'Сохранён уникальный идентификатор события PSP.'],
  duplicate: ['Дубль webhook', 'Обновлён только счётчик доставок. Повторного зачисления нет.'],
  reconcile: ['Ручная сверка', 'Мерчант запросил проверку статуса в PSP.'],
  wallet: ['Тестовый кошелёк', 'Действие записано для отдельного экспорта в журнал MongoDB.'],
  history: ['История операции', 'Доступна запись журнала, подробности вызова не сохранились.'],
  cache: ['Кэш счётчика', 'Панель читает количество платежей из Redis. При промахе обращается к PostgreSQL и сохраняет значение на 5 секунд.'],
  limit: ['Лимит запросов', 'Redis проверяет частоту обновления журнала мерчанта.'],
  redis: ['Redis · панель', 'Redis кэширует счётчик панели и проверяет лимит запросов мерчанта. Идемпотентность операций проверяет PostgreSQL. Для текущего просмотра обращений к Redis не зафиксировано.'],
}

export const jobs = {
  charge: 'Списание', check: 'Сверка', inspect: 'Ручная сверка', audit: 'Аудит',
  submit: 'Отправка', verify: 'Проверка', webhook: 'Webhook', transfer: 'Перевод из кошелька',
  review: 'Нужна ручная сверка', confirmations: 'Подтверждения',
}

export function flowLabels(provider) {
  const names = { ...services, psp: provider }
  const labels = {
    ...actions,
    psp_request: ['Запрос к ' + provider, 'Запрос отправлен в API ' + provider + '.'],
    psp_result: ['Ответ ' + provider, 'Результат запроса к ' + provider + '. После таймаута исход уточняется при сверке.'],
    ledger_write: ['Запись в реестре ' + provider, 'Результат POST в независимом реестре SQLite.'],
    ledger_read: ['Сверка с реестром ' + provider, 'Проверяем статус операции по её идентификатору.'],
    delayed: [provider + ' задерживает ответ', 'Результат уже сохранён. Стенд имитирует медленный ответ.'],
  }

  function title({ action, data }) {
    if (['step', 'transition', 'history'].includes(action)) return data.reason || labels[action][0]
    if (action === 'psp_request') return data.method + ' ' + data.route
    if (action === 'psp_result' && data.error_type?.includes('Timeout')) return 'Таймаут · ' + provider
    const jobAction = ['scheduled', 'relay_read', 'published', 'received', 'job_finished', 'job_failed'].includes(action)
    const suffix = data.provider_status || data.status_code || (jobAction && jobs[data.kind])
    return (labels[action]?.[0] || action) + (suffix ? ' · ' + suffix : '')
  }

  function explanation(event) {
    return event.data.message || labels[event.action]?.[1] || event.data.reason
  }

  function route({ source, target }) {
    return names[source] + (source === target ? '' : ' → ' + names[target])
  }

  return { services: names, title, explanation, route }
}

export function clock(timestamp) {
  const d = new Date(timestamp)
  return d.toLocaleTimeString('ru') + '.' + String(d.getMilliseconds()).padStart(3, '0')
}
