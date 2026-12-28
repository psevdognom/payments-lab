import { Provider } from './codes.js'

export function accountOptions(merchant, provider, currency) {
  const accounts = merchant?.accounts?.[provider]
  if (!accounts && provider !== Provider.CRYPTO) return null
  return (accounts || []).filter(item => !item.currency || item.currency === currency)
}

export function paymentDestination(merchants, query) {
  const merchant = merchants.find(item => String(item.id) === query.merchant_id)
  if (!merchant) return
  for (const [provider, accounts] of Object.entries(merchant.accounts)) {
    const account = accounts.find(item => item.id === query.merchant_account_id)
    if (account) return { merchant, provider, account }
  }
}

// A settings-only edit must not resubmit an old copy of the recipient.
export function accountChanges(previous, draft) {
  const changes = {}
  for (const key of ['label', 'active', 'receipt_mode', 'pending_checks', 'currency']) {
    if (draft[key] !== previous[key]) changes[key] = draft[key]
  }
  if (Object.keys(draft.details).some(key => draft.details[key] !== previous.details[key])) {
    changes.details = draft.details
  }
  return changes
}

export function exampleDetails(provider, asset = 'USDT', network = 'tron') {
  const id = crypto.randomUUID().replaceAll('-', '')
  const number = String(1000000 + parseInt(id.slice(0, 6), 16))
  const email = 'shop-' + id.slice(0, 6) + '@example.test'
  switch (provider) {
    case Provider.PAYPAL:
      return { merchant_id: id.slice(0, 13).toUpperCase(), email_address: email, client_id: 'lab-' + id }
    case Provider.WISE:
      return { profile_id: number, balance_id: number + '1', account_details_id: number + '2' }
    case Provider.SKRILL:
      return { merchant_id: number, email }
    case Provider.CRYPTO:
      return { asset, network, address: 'lab-' + network + '-' + id }
    case Provider.MOCK:
      return { account_id: 'shop-' + id.slice(0, 8) }
  }
}
