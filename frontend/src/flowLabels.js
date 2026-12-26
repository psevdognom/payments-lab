import { faultHelp } from './messages/faults.js'
import { Action, PendingKind } from './flowCodes.js'

const services = {
  client: 'Браузер', web: 'Django API', postgres: 'PostgreSQL', relay: 'Relay', rabbit: 'RabbitMQ',
  paymentsQueue: 'RabbitMQ · payments', auditQueue: 'RabbitMQ · audit',
  audit: 'Audit worker', redis: 'Redis', sqlite: 'SQLite', worker: 'Payments worker', mongo: 'MongoDB',
}

export function flowNodes({ source, target, data }) {
  const queue = data?.queue
  const broker = queue === 'payments' || queue === 'audit' ? queue + 'Queue' : 'rabbit'
  return [source, target].map(node => node === 'rabbit' ? broker : node)
}

const actions = {
  [Action.REQUEST]: ['Запрос отправлен', 'Панель передала параметры операции в Django. Сумма указана в копейках или центах.'],
  response: ['Ответ API', 'Django вернул HTTP-статус запроса. Для создания операции 201 означает новую запись, 200 — повтор с тем же UUID.'],
  [Action.FAILED]: ['Запрос не завершён', 'Подробности доступны в данных ответа.'],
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
  [Action.TRANSITION]: ['Статус сохранён', 'Запись зафиксирована в PostgreSQL.'],
  [Action.STEP]: ['Этап пополнения', 'Сохранена запись TopUpStep.'],
  [Action.SCHEDULED]: ['Задание в outbox', 'Запись Job готова к публикации в указанное время.'],
  [Action.RECOVERY]: ['Страховочная сверка', 'Если обработчик не завершит запрос вовремя, эту проверку запустит другой воркер. При получении результата она отменяется.'],
  [Action.RELAY_READ]: ['Relay забрал задание', 'Relay выбрал готовую запись outbox для публикации.'],
  [Action.PUBLISHING]: ['Отправка сообщения', 'Relay начал публикацию задания Celery. Подтверждение брокера приходит отдельно.'],
  [Action.JOB_READ]: ['Чтение задания', 'Воркер запросил в PostgreSQL задание по идентификатору из сообщения.'],
  [Action.JOB_UPDATED]: ['Обновление задания', 'Relay переносит время следующей публикации. Воркер или API закрывает обработанные задания.'],
  [Action.PUBLISHED]: ['RabbitMQ подтвердил приём', 'Брокер подтвердил запись сообщения в очередь. Дальше ожидается обработчик.'],
  [Action.PUBLISH_FAILED]: ['Ошибка публикации', 'Сообщение остаётся в outbox до следующей попытки relay.'],
  [Action.BROKER_WAIT]: ['Имитация сбоя RabbitMQ', 'Публикация отложена по сценарию лаборатории.'],
  [Action.RECEIVED]: ['Воркер получил задание', 'Celery получил сообщение и проверяет актуальность задания.'],
  skipped: ['Задание пропущено', 'Задание уже выполнено, ещё не готово или заменено новым.'],
  stale: ['Устаревший результат', 'Состояние операции изменилось. Этот ответ не меняет баланс.'],
  [Action.JOB_FINISHED]: ['Воркер завершил задачу', 'Обработка этой доставки закончена. Последующие задания идут отдельно.'],
  [Action.JOB_FAILED]: ['Ошибка воркера', 'Обработчик вернул ошибку. Проверьте ожидающие задания.'],
  [Action.EXPORTING]: ['Экспорт аудита', 'Воркер записывает документ по уникальному ID записи журнала.'],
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
  [Action.HISTORY]: ['История операции', 'Доступна запись журнала, подробности вызова не сохранились.'],
  [Action.CACHE]: ['Кэш счётчика', 'Панель читает количество платежей из Redis. При промахе обращается к PostgreSQL и сохраняет значение на 5 секунд.'],
  [Action.LIMIT]: ['Лимит запросов', 'Redis проверяет частоту обновления журнала мерчанта.'],
  [Action.REDIS]: ['Redis · панель', 'Redis кэширует счётчик панели и проверяет лимит запросов мерчанта. Идемпотентность операций проверяет PostgreSQL. Для текущего просмотра обращений к Redis не зафиксировано.'],
}

export const jobs = {
  charge: 'Списание', check: 'Сверка', inspect: 'Ручная сверка', audit: 'Аудит',
  submit: 'Отправка', verify: 'Проверка', webhook: 'Webhook', transfer: 'Перевод из кошелька',
  review: 'Нужна ручная сверка', [PendingKind.CONFIRMATIONS]: 'Подтверждения',
}

const stages = {
  [Action.RECEIVED]: 'в работе',
  [Action.PUBLISHED]: 'в очереди',
  [Action.EXPORTING]: 'запись в MongoDB',
  [Action.RECOVERY]: 'резервная проверка',
  [Action.PUBLISH_FAILED]: 'сбой публикации',
  [Action.JOB_FAILED]: 'ошибка обработки',
  [Action.SERVICE_FAULT]: 'повтор после сбоя',
  [Action.BROKER_WAIT]: 'повтор публикации',
}

const activeStages = [Action.PUBLISHED, Action.RECEIVED, Action.EXPORTING]
const jobActions = [
  Action.SCHEDULED, Action.RELAY_READ, Action.PUBLISHING, Action.JOB_READ, Action.JOB_UPDATED, Action.PUBLISHED, Action.RECEIVED, Action.JOB_FINISHED, Action.JOB_FAILED,
]

export function flowLabels(provider) {
  const names = { ...services, psp: provider }
  const labels = {
    ...actions,
    [Action.PSP_REQUEST]: ['Запрос к ' + provider, 'Запрос отправлен в API ' + provider + '.'],
    [Action.PSP_RESULT]: ['Ответ ' + provider, 'Результат запроса к ' + provider + '. После таймаута исход уточняется при сверке.'],
    ledger_write: ['Запись в реестре ' + provider, 'Результат POST в независимом реестре SQLite.'],
    ledger_read: ['Сверка с реестром ' + provider, 'Проверяем статус операции по её идентификатору.'],
    delayed: [provider + ' задерживает ответ', 'Результат уже сохранён. Стенд имитирует медленный ответ.'],
  }

  const stageLabels = { ...stages, unknown: 'нет связи с ' + provider }

  function waitText(job, now) {
    const seconds = Math.ceil((Date.parse(job.due) - now) / 1000)
    let label = jobs[job.kind] || job.kind
    if (job.kind === PendingKind.PSP) return job.method + ' ' + job.route + ' · ждём ответ'
    if (job.kind === PendingKind.CONFIRMATIONS) return label + ' ' + job.confirmations + '/' + job.required
    if (stageLabels[job.stage]) label += ' · ' + stageLabels[job.stage]
    if (job.queue) label += ' · ' + job.queue
    if (job.stage === Action.SCHEDULED && seconds <= 0) {
      label += ' · ждём публикацию Relay'
      if (seconds <= -5) label += ' уже ' + Math.abs(seconds) + ' с · проверьте Relay и RabbitMQ'
    }
    if (job.remaining) label += ' × ' + job.remaining
    if (seconds > 0 && !activeStages.includes(job.stage)) label += ' · ' + seconds + ' с'
    return label
  }

  function title({ action, data }) {
    if (action === Action.SERVICE_FAULT) return data.reason
    if ([Action.STEP, Action.TRANSITION, Action.HISTORY].includes(action)) return data.reason || labels[action][0]
    if (action === Action.PSP_REQUEST || (action === Action.REQUEST && data.route)) return data.method + ' ' + data.route
    if (action === Action.PSP_RESULT && data.error_type?.includes('Timeout')) return 'Таймаут · ' + provider
    const jobAction = jobActions.includes(action)
    const suffix = data.provider_status || data.status_code || (jobAction && jobs[data.kind])
    return (labels[action]?.[0] || action) + (suffix ? ' · ' + suffix : '')
  }

  function explanation(event) {
    if (event.action === Action.SERVICE_FAULT) return faultHelp[event.data.fault_service]?.[event.data.fault_mode] || event.data.reason
    return event.data.message || labels[event.action]?.[1] || event.data.reason
  }

  function route(event) {
    const [source, target] = flowNodes(event)
    return names[source] + (source === target ? '' : ' → ' + names[target])
  }

  return { services: names, title, explanation, route, waitText }
}

export function clock(timestamp) {
  const d = new Date(timestamp)
  return d.toLocaleTimeString('ru') + '.' + String(d.getMilliseconds()).padStart(3, '0')
}
