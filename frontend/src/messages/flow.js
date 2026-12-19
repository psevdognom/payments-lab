import { FlowOutcome, Tab } from '../flowCodes.js'

export const symbols = {
  [FlowOutcome.OK]: '✓',
  [FlowOutcome.ACTIVE]: '↗',
  [FlowOutcome.ERROR]: '!',
  [FlowOutcome.WAIT]: '◷',
  [FlowOutcome.SKIP]: '–',
}

export const tabs = {
  [Tab.DATA]: 'Данные',
  [Tab.LOGS]: 'Лог',
  [Tab.INFO]: 'Объяснение',
}

export const flowText = {
  map: 'Связи между сервисами',
  mock: 'Mock PSP',
  conflict: 'Конфликт ключа',
  replayed: 'Повтор запроса',
  close: 'Закрыть схему',
  live: '● Сейчас',
  end: 'К итогу',
  previous: 'Предыдущий шаг',
  next: 'Следующий шаг',
  play: '▶ Пуск',
  pause: 'Ⅱ Пауза',
  replay: '↻ С начала',
  speed: 'Скорость воспроизведения',
  partial: 'Неполная история · доступны сохранённые записи',
  unavailable: provider => 'Реестр ' + provider + ' недоступен',
  now: 'Сейчас',
  journal: 'Журнал событий',
  empty: 'Нет сохранённых событий.',
  loading: 'Загрузка…',
  milliseconds: 'мс',
}
