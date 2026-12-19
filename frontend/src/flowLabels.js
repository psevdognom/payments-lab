export const services = {
  client: 'Браузер', web: 'Django API', postgres: 'PostgreSQL', relay: 'Relay', rabbit: 'RabbitMQ',
  audit: 'Audit worker', redis: 'Redis', sqlite: 'SQLite', psp: 'Mock PSP', worker: 'Celery', mongo: 'MongoDB',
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
  psp_request: ['Обращение к PSP', 'Запрос отправлен в Mock PSP с UUID операции.'],
  psp_result: ['Результат запроса к PSP', 'Результат на стороне клиента PSP. Таймаут оставляет исход неизвестным до сверки.'],
  ledger_write: ['Обработка в реестре PSP', 'Результат POST в независимом реестре SQLite. Число запросов и списаний учитывается отдельно.'],
  ledger_read: ['Сверка с реестром PSP', 'Провайдер проверил сохранённый результат по UUID.'],
  delayed: ['PSP задерживает ответ', 'Провайдер уже сохранил результат, но имитирует медленный ответ.'],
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

export function title(event) {
  const { action, data } = event
  if (['step', 'transition', 'history'].includes(action)) return data.reason || actions[action][0]
  if (action === 'psp_request') return data.method + ' ' + data.route
  if (action === 'psp_result' && data.error_type?.includes('Timeout')) return 'Таймаут PSP'
  const jobAction = ['scheduled', 'relay_read', 'published', 'received', 'job_finished', 'job_failed'].includes(action)
  const suffix = data.status_code ? ' · ' + data.status_code : jobAction && jobs[data.kind] ? ' · ' + jobs[data.kind] : ''
  return (actions[action]?.[0] || action) + suffix
}

export function explanation(event) {
  return event.data.message || actions[event.action]?.[1] || event.data.reason
}

export function route(event) {
  const { source, target } = event
  return services[source] + (source === target ? '' : ' → ' + services[target])
}

export function clock(timestamp) {
  const d = new Date(timestamp)
  return d.toLocaleTimeString('ru') + '.' + String(d.getMilliseconds()).padStart(3, '0')
}
