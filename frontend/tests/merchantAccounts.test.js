import assert from 'node:assert/strict'
import test from 'node:test'
import { Provider } from '../src/codes.js'
import { accountChanges, accountOptions, exampleDetails, paymentDestination } from '../src/merchantAccounts.js'
import { merchantText } from '../src/messages/merchantAccounts.js'

test('configured accounts filter by currency without reopening the default route', () => {
  const usd = { id: 1, currency: 'USD' }
  const all = { id: 2, currency: '' }
  const shop = { accounts: { paypal: [usd, all], wise: [usd], mock: [] } }
  assert.deepEqual(accountOptions(shop, 'paypal', 'USD'), [usd, all])
  assert.deepEqual(accountOptions(shop, 'paypal', 'EUR'), [all])
  assert.deepEqual(accountOptions(shop, 'wise', 'EUR'), [])
  assert.deepEqual(accountOptions(shop, 'mock', 'USD'), [])
  assert.deepEqual(accountOptions(shop, 'crypto', 'USD'), [])
  assert.equal(accountOptions(shop, 'skrill', 'USD'), null)
})

test('examples cover each provider and use only labelled account details', () => {
  for (const code of Object.values(Provider)) {
    const details = exampleDetails(code)
    for (const field of Object.keys(details)) assert.ok(merchantText.fields[field])
  }
  assert.match(exampleDetails('paypal').merchant_id, /^[A-Z0-9]{13}$/)
  assert.match(exampleDetails('crypto', 'BTC', 'bitcoin').address, /^lab-bitcoin-/)
})

test('an admin test payment selects the exact account of the chosen merchant', () => {
  const second = { id: 'second', currency: 'EUR' }
  const merchant = { id: 42, accounts: { crypto: [], wise: [{ id: 'first' }, second] } }
  const merchants = [{ id: 10, accounts: { skrill: [{ id: 'other' }] } }, merchant]
  const query = { merchant_id: '42', merchant_account_id: 'second' }
  assert.deepEqual(paymentDestination(merchants, query), { merchant, provider: 'wise', account: second })
  assert.equal(paymentDestination(merchants, { ...query, merchant_id: '10' }), undefined)
  assert.equal(paymentDestination(merchants, { ...query, merchant_account_id: 'disabled' }), undefined)
  assert.equal(paymentDestination(merchants, { merchant_account_id: 'second' }), undefined)
})

test('changing a mock does not overwrite recipient details or another admin’s changes', () => {
  const account = {
    id: 'id', provider: 'skrill', label: 'Shop', currency: 'USD', in_use: false,
    details: { merchant_id: '1234', email: 'test@example.test' }, pending_checks: 0, active: true,
  }
  const draft = { ...account, details: { ...account.details }, pending_checks: 2 }
  assert.deepEqual(accountChanges(account, draft), { pending_checks: 2 })
  draft.details.email = 'second@example.test'
  draft.currency = 'EUR'
  assert.deepEqual(accountChanges(account, draft), { details: draft.details, currency: 'EUR', pending_checks: 2 })
})
