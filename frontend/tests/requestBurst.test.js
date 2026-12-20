import assert from 'node:assert/strict'
import test from 'node:test'
import { requestBurst } from '../src/requestBurst.js'

const response = (status, id = 'same') => ({ status, data: { id } })

test('a replay may arrive before the creation response', async () => {
  for (const count of [2, 32]) {
    let sent = 0
    const pending = requestBurst(count, async () => response(++sent === count ? 201 : 200))
    assert.equal(sent, count)
    const { status, burst } = await pending
    assert.equal(status, 201)
    assert.equal(burst.valid, true)
    assert.equal(burst.repeated, count - 1)
  }
})

test('different IDs, duplicate creations and partial failures fail the check', async () => {
  for (const second of [response(200, 'other'), response(201), null]) {
    const queue = [response(201), second]
    const { burst } = await requestBurst(2, async () => queue.shift() || Promise.reject(new Error()))
    assert.equal(burst.valid, false)
    assert.equal(burst.errors, second ? 0 : 1)
  }
})
