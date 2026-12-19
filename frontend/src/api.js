import { shallowRef } from 'vue'

export class ApiError extends Error {
  constructor(response, data) {
    const errors = data?.errors || data
    const messages = errors && Object.values(errors).filter(Array.isArray).flat()
    const fallback = {
      400: 'Проверьте введённые данные.',
      403: 'Доступ запрещён.',
      404: 'Запись или страница не найдена.',
      429: 'Слишком много запросов. Повторите позже.',
      503: 'Сервис временно недоступен.',
    }
    super(data?.detail || messages?.join(' ') || fallback[response.status] || 'Не удалось выполнить запрос.')
    this.status = response.status
    this.data = data
    this.retryAfter = Number(response.headers.get('Retry-After')) || 0
    this.requestId = response.headers.get('X-Request-ID')
  }
}

export const session = shallowRef(null)
export const panelActivity = shallowRef({})
let sessionRequest

export function loadSession() {
  sessionRequest ??= request('/api/session/').then(({ data }) => {
    if (session.value?.username !== data.username || !data.authenticated) panelActivity.value = {}
    session.value = data
    return data
  }).finally(() => {
    sessionRequest = undefined
  })
  return sessionRequest
}

function csrfToken() {
  return document.cookie.split('; ').find(cookie => cookie.startsWith('csrftoken='))?.slice(10) || ''
}

export function url(path, params) {
  const query = new URLSearchParams()
  for (const [name, value] of Object.entries(params)) {
    if (value != null && value !== '') query.set(name, value)
  }
  return query.size ? path + '?' + query : path
}

export async function request(path, { body, key, signal, keepalive } = {}) {
  const headers = { Accept: 'application/json' }
  const options = { headers, signal, keepalive, credentials: 'same-origin' }
  if (body !== undefined) {
    options.method = 'POST'
    options.body = JSON.stringify(body)
    headers['Content-Type'] = 'application/json'
    headers['X-CSRFToken'] = csrfToken()
  }
  if (key) headers['Idempotency-Key'] = key

  let response
  try {
    response = await fetch(path, options)
  } catch (error) {
    if (signal?.aborted) throw error
    throw new Error('Не удалось связаться со стендом.')
  }
  const data = response.headers.get('Content-Type')?.includes('application/json') ? await response.json() : null
  const limit = response.headers.get('X-Lab-Limit')
  if (!signal?.aborted && (limit || data?.cache?.result)) {
    const name = limit ? 'limit' : 'cache'
    panelActivity.value = { ...panelActivity.value, [name]: {
      id: name, created: new Date().toISOString(), source: 'web', target: 'redis', action: name,
      data: { ...(limit ? JSON.parse(limit) : data.cache), request_id: response.headers.get('X-Request-ID') },
    } }
  }
  if (!response.ok) {
    if (response.status === 403 && session.value?.authenticated && path !== '/api/session/') {
      await loadSession().catch(() => {})
    }
    throw new ApiError(response, data)
  }
  return { status: response.status, data }
}
