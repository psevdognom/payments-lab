const number = new Intl.NumberFormat('ru')

export function money(minorUnits, currency) {
  const minor = BigInt(minorUnits)
  const format = new Intl.NumberFormat('ru', { style: 'currency', currency })
  const fraction = String(minor % 100n).padStart(2, '0')
  return format.formatToParts(minor / 100n)
    .map(part => part.type === 'fraction' ? fraction : part.value).join('')
}

export function decimalMoney(value) {
  const [whole, fraction = ''] = value.split('.')
  return number.format(BigInt(whole)) + ',' + fraction.padEnd(2, '0')
}

export const integer = value => number.format(BigInt(value))
export const dateTime = value => value ? new Date(value).toLocaleString('ru') : '—'
export const time = value => new Date(value).toLocaleTimeString('ru')
export const shortId = id => id.slice(0, 8)
