const entry = {
  before: 'Создание вернёт HTTP 503. После восстановления повторите запрос с тем же ключом.',
  after: 'Запись сохранится, но API вернёт 503. После восстановления тот же ключ вернёт прежнюю операцию.',
}
const worker = {
  before: 'Задание останется в очереди на повторную отправку до восстановления воркера.',
  after: 'Воркер получит задание и остановится до обработки. После восстановления Relay отправит его снова.',
}
const provider = {
  before: 'Если запрос ещё не отправлен, доступен резерв. Иначе воркер дождётся восстановления и повторит отправку после сверки.',
  after: 'Провайдер примет запрос, но ответ потеряется. После восстановления сверка пройдёт у него же без повторной отправки.',
}

export const faultText = {
  heading: 'Сбои сервисов',
  scope: 'Действуют на все мои платежи и пополнения. У каждого сервиса свой таймер.',
  providers: 'Провайдеры',
  components: 'Сервисы стенда',
  ready: 'Все сервисы доступны',
  mode: 'Состояние сервиса',
  duration: 'Интервал, с',
  restore: 'Восстановить',
  restoreAll: 'Восстановить все',
  remove: 'Убрать',
  cancel: 'Отменить',
  clear: 'Сбросить выбор',
  enable: 'Включить сбои',
  autoEnable: 'Можно включить сейчас или вместе с отправкой операции.',
  armed: seconds => 'После первого принятого запроса · ' + seconds + ' с',
  unavailable: time => 'Недоступен ещё ' + time,
  pending: 'Ждёт запроса',
  durationHelp: 'В первом режиме отсчёт начнётся сразу. Во втором — после принятия запроса.',
  backup: 'Резерв',
  automatic: 'Автоматически',
  noBackup: 'Без резерва',
  routing: 'Переключение возможно только до отправки запроса. Если ответ потерян, сверка пройдёт у того же провайдера.',
  wait: 'При сбое воркер дождётся восстановления провайдера.',
  crypto: 'Счёт привязан к активу и сети. При сбое воркер дождётся восстановления Crypto.',
  providerSwitch: 'Основной провайдер был недоступен до отправки. Воркер выбрал следующий доступный сервис.',
  retry: time => 'Повтор через ' + time,
  recovered: 'Интервал истёк. Можно повторить запрос с тем же ключом.',
}

export const faultHelp = {
  psp: provider, wise: provider, paypal: provider, skrill: provider, mock: provider,
  crypto: {
    before: 'Создание счёта и сверка будут ждать восстановления Crypto.',
    after: 'Ответ на создание счёта потеряется. После восстановления воркер найдёт тот же счёт.',
  },
  web: entry,
  postgres: entry,
  relay: {
    before: 'Задания останутся в базе до восстановления Relay.',
    after: 'Relay прочитает задание, но отправит его в очередь только после восстановления.',
  },
  rabbit: {
    before: 'Сообщения не попадут в очередь. После восстановления Relay повторит публикацию.',
    after: 'Сообщение попадёт в очередь, но подтверждение потеряется. Возможна повторная доставка.',
  },
  worker,
  audit: worker,
  mongo: {
    before: 'Аудит останется в PostgreSQL. Воркер повторит экспорт после восстановления MongoDB.',
    after: 'MongoDB сохранит запись аудита. Из-за потери ответа воркер повторит экспорт с тем же ID.',
  },
  redis: {
    before: 'Счётчик платежей останется в кэше до истечения срока хранения. Платёж продолжит обработку.',
    after: 'Redis удалит счётчик платежей, но подтверждение потеряется. Платёж продолжит обработку.',
  },
}

export function faultLabel(item, options) {
  if (item.service_faults?.length) {
    return item.service_faults.map(({ name, mode }) => name + ' · ' + options.fault_modes[mode]).join(' / ')
  }
  if (!item.fault_service) return ''
  const name = item.fault_service === 'psp' ? item.provider_name : options.fault_services[item.fault_service]
  return name + ' · ' + options.fault_modes[item.fault_mode]
}

export function providerLabel(item, names) {
  const original = item.requested_provider
  return original && original !== item.provider ? names[original] + ' → ' + item.provider_name : item.provider_name
}
