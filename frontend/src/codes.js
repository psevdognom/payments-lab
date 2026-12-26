// API values used in browser-side decisions. Display labels live in messages/.
export const HttpStatus = Object.freeze({
  OK: 200, CREATED: 201, BAD_REQUEST: 400, FORBIDDEN: 403, NOT_FOUND: 404,
  CONFLICT: 409, TOO_MANY_REQUESTS: 429, UNAVAILABLE: 503,
})
export const ErrorCode = Object.freeze({ SERVICE_FAULT: 'service_fault', IDEMPOTENCY_CONFLICT: 'idempotency_conflict' })
export const Role = Object.freeze({ BUYER: 'buyer', MERCHANT: 'merchant' })
export const Operation = Object.freeze({ PAYMENTS: 'payments', TOPUPS: 'topups' })
export const Scenario = Object.freeze({
  EARLY_WEBHOOK: 'early_webhook', SUCCESS: 'success', DECLINE: 'decline', TIMEOUT: 'timeout',
  ERROR: '5xx', LIMIT: 'rate_limit', DUPLICATE: 'duplicate',
})
export const PaymentState = Object.freeze({ UNKNOWN: 'unknown', REVIEW: 'review' })
export const TopUpState = Object.freeze({ SUCCEEDED: 'succeeded', DECLINED: 'declined' })
export const DiagnosticStatus = Object.freeze({ AVAILABLE: 'available', MISSING: 'missing' })
export const BrokerFault = Object.freeze({ NONE: 'none' })
export const StepKind = Object.freeze({ CREDIT: 'credit', BROKER_WAIT: 'broker_wait' })
export const Provider = Object.freeze({
  MOCK: 'mock', PAYPAL: 'paypal', SKRILL: 'skrill', WISE: 'wise', CRYPTO: 'crypto',
})
export const Asset = Object.freeze({ USDT: 'USDT' })
export const InvoiceStatus = Object.freeze({
  CREATING: 'creating', AWAITING_TRANSFER: 'awaiting_transfer', CONFIRMING: 'confirming',
  CONFIRMED: 'confirmed', EXPIRED: 'expired',
})
export const WalletEvent = Object.freeze({ OPENED: 'opened', CLOSED: 'closed' })
