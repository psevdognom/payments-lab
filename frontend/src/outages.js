import { Provider } from './codes.js'

export const AUTO = 'auto'
const order = [Provider.WISE, Provider.SKRILL, Provider.PAYPAL, Provider.MOCK]

export function fallbackProviders(provider, reserve) {
  if (provider === Provider.CRYPTO || !reserve) return []
  const choices = order.filter(code => code !== provider)
  return reserve === AUTO ? choices : choices.filter(code => code === reserve)
}

export function timeLeft(deadline, now) {
  const seconds = Math.ceil((Date.parse(deadline) - now) / 1000)
  if (!(seconds > 0)) return ''
  const parts = [Math.floor(seconds / 60) % 60, seconds % 60]
  if (seconds >= 3600) parts.unshift(Math.floor(seconds / 3600))
  return parts.map(part => String(part).padStart(2, '0')).join(':')
}
