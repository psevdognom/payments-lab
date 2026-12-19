import { HttpStatus } from '../codes.js'

export const httpErrors = {
  [HttpStatus.BAD_REQUEST]: 'Проверьте введённые данные.',
  [HttpStatus.FORBIDDEN]: 'Доступ запрещён.',
  [HttpStatus.NOT_FOUND]: 'Запись или страница не найдена.',
  [HttpStatus.TOO_MANY_REQUESTS]: 'Слишком много запросов. Повторите позже.',
  [HttpStatus.UNAVAILABLE]: 'Сервис временно недоступен.',
}

export const errors = {
  network: 'Не удалось связаться со стендом.',
  request: 'Не удалось выполнить запрос.',
  conflict: message => 'Конфликт ключа · ' + message,
  missingTopUp: 'Заявка не найдена.',
  retryTopUp: 'Не удалось получить ответ. Повторите отправку с тем же ключом.',
  retryTransfer: 'Ответ потерян. Повторите перевод с теми же реквизитами.',
}
