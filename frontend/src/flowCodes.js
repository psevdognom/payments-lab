export const FlowOutcome = Object.freeze({
  OK: 'ok', ACTIVE: 'active', ERROR: 'error', WAIT: 'wait', SKIP: 'skip',
})
export const Action = Object.freeze({
  SERVICE_FAULT: 'service_fault', REQUEST: 'request', FAILED: 'failed', PENDING: 'pending',
  STEP: 'step', TRANSITION: 'transition', HISTORY: 'history',
  PSP_REQUEST: 'psp_request', PSP_RESULT: 'psp_result',
  PUBLISHING: 'publishing', JOB_READ: 'job_read', JOB_UPDATED: 'job_updated',
  SCHEDULED: 'scheduled', RELAY_READ: 'relay_read', PUBLISHED: 'published', RECEIVED: 'received',
  JOB_FINISHED: 'job_finished', JOB_FAILED: 'job_failed', EXPORTING: 'exporting', RECOVERY: 'recovery',
  PUBLISH_FAILED: 'publish_failed', BROKER_WAIT: 'broker_wait',
  CACHE: 'cache', LIMIT: 'limit', REDIS: 'redis',
})
export const PendingKind = Object.freeze({ PSP: 'psp', CONFIRMATIONS: 'confirmations' })
export const Service = Object.freeze({ CLIENT: 'client', WEB: 'web', POSTGRES: 'postgres', REDIS: 'redis' })
export const Playback = Object.freeze({ LIVE: 'live', REPLAY: 'replay', MANUAL: 'manual' })
export const Tab = Object.freeze({ DATA: 'data', LOGS: 'logs', INFO: 'info' })
