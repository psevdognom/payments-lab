import assert from 'node:assert/strict'
import test from 'node:test'
import { ApiError, request } from '../src/api.js'
import { flowLabels } from '../src/flowLabels.js'
import { errors, httpErrors } from '../src/messages/errors.js'
import { invoiceStatuses, topUpText } from '../src/messages/topups.js'

test('API details and field errors take priority over the HTTP fallback', () => {
  const response = new Response(null, { status: 400 })
  assert.equal(new ApiError(response, { detail: 'detail' }).message, 'detail')
  assert.equal(new ApiError(response, { errors: { amount: ['a', 'b'] } }).message, 'a b')
  assert.equal(new ApiError(response, { currency: ['c'] }).message, 'c')
  assert.equal(new ApiError(response, null).message, httpErrors[400])
  assert.equal(new ApiError(new Response(null, { status: 502 }), null).message, errors.request)
})

test('network failures have a readable message and cancelled requests stay cancelled', async t => {
  const failure = new TypeError()
  t.mock.method(globalThis, 'fetch', async () => { throw failure })
  await assert.rejects(request('/api/session/'), { message: errors.network })
  await assert.rejects(request('/api/session/', { signal: AbortSignal.abort() }), error => error === failure)
})

test('invoice labels cover every stage and lab results include the operation details', () => {
  for (const status of ['creating', 'awaiting_transfer', 'confirming', 'confirmed', 'expired']) {
    assert.ok(invoiceStatuses[status])
  }
  assert.ok(topUpText.credited('12 RUB').includes('12 RUB'))
  assert.ok(topUpText.declined('Wise').includes('Wise'))
  assert.ok(topUpText.conflict('order-42').includes('order-42'))
})

test('flow labels preserve the provider, pending job stage and countdown', () => {
  const labels = flowLabels('PayPal')
  assert.equal(labels.title({ action: 'psp_result', data: { error_type: 'Timeout' } }), 'Таймаут · PayPal')
  assert.equal(labels.title({ action: 'transition', data: { reason: 'custom' } }), 'custom')
  assert.equal(labels.waitText({ kind: 'confirmations', confirmations: 1, required: 3 }, 0), 'Подтверждения 1/3')
  const job = { kind: 'verify', due: new Date(5000).toISOString() }
  assert.equal(labels.waitText({ ...job, stage: 'broker_wait' }, 0), 'Проверка · повтор публикации · 5 с')
  assert.equal(labels.waitText({ ...job, stage: 'published' }, 0), 'Проверка · в очереди')
})

test('flow routes distinguish publishing from delivery for each RabbitMQ queue', () => {
  const labels = flowLabels('PSP')
  for (const [queue, target, worker] of [['payments', 'worker', 'Payments worker'], ['audit', 'audit', 'Audit worker']]) {
    const data = { queue }
    assert.equal(labels.route({ source: 'relay', target: 'rabbit', data }), 'Relay → RabbitMQ · ' + queue)
    assert.equal(labels.route({ source: 'rabbit', target: 'relay', data }), 'RabbitMQ · ' + queue + ' → Relay')
    for (const action of ['publishing', 'published', 'job_read', 'job_updated']) {
      assert.ok(labels.explanation({ action, data }))
    }
    assert.equal(labels.route({ source: 'rabbit', target, data }), 'RabbitMQ · ' + queue + ' → ' + worker)
    assert.equal(labels.route({ source: target, target, data }), worker)
    assert.equal(labels.waitText({ kind: 'audit', stage: 'published', queue }, 0), 'Аудит · в очереди · ' + queue)
  }
  assert.equal(labels.route({ source: 'relay', target: 'rabbit' }), 'Relay → RabbitMQ')
})

test('outbox wait shows a delayed publication only after the job is due', () => {
  const labels = flowLabels('PayPal')
  const job = { kind: 'submit', stage: 'scheduled', queue: 'payments', due: new Date(5000).toISOString() }
  assert.equal(labels.waitText(job, 0), 'Отправка · payments · 5 с')
  assert.match(labels.waitText(job, 5000), /ждём публикацию Relay$/)
  assert.match(labels.waitText(job, 12000), /уже 7 с · проверьте Relay и RabbitMQ/)
  assert.doesNotMatch(labels.waitText({ ...job, stage: 'received' }, 12000), /Relay/)
})

test('the flow shows the failure stage and how the provider recovers', () => {
  const labels = flowLabels('Wise')
  const data = { reason: 'Wise · Недоступен', fault_service: 'psp', fault_mode: 'before' }
  const event = { action: 'service_fault', data }
  assert.equal(labels.title(event), data.reason)
  assert.match(labels.explanation(event), /повторит отправку/)
  data.fault_mode = 'after'
  assert.match(labels.explanation(event), /без повторной отправки/)
})
