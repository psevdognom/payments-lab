import { HttpStatus } from './codes.js'

export async function requestBurst(count, send) {
  const started = performance.now()
  const results = await Promise.allSettled(Array.from({ length: count }, () => send()))
  const rps = count * 1000 / Math.max(1, performance.now() - started)
  const responses = results.filter(item => item.status === 'fulfilled').map(item => item.value)
  if (!responses.length) throw results[0].reason
  const created = responses.filter(item => item.status === HttpStatus.CREATED)
  const repeated = responses.filter(item => item.status === HttpStatus.OK)
  const ids = new Set(responses.map(item => item.data.id))
  const valid = created.length === 1 && repeated.length === count - 1 && ids.size === 1
  return {
    ...(created[0] || responses[0]),
    burst: { valid, created: created.length, repeated: repeated.length, ids: ids.size,
      errors: count - created.length - repeated.length, rps: rps.toFixed(1) },
  }
}
