<script setup>
import { computed, nextTick, onMounted, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { panelActivity, request, url } from '../api'
import { money, shortId } from '../format'
import { clock, flowLabels, jobs } from '../flowLabels'
import FlowMap from './FlowMap.vue'
import '../flow.css'

const props = defineProps({ run: Object, kind: String, buyer: String, providerName: String, networkLabels: Object, canOpenWallet: Boolean })
const emit = defineEmits(['close', 'wallet'])
const dialog = ref()
const list = ref()
const snapshot = shallowRef()
const events = shallowRef([])
const error = ref('')
const loading = ref(false)
const speed = ref(1)
const tab = ref('data')
const mode = ref('live')
const paused = ref(false)
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
const selected = ref('')
const context = ref()
const now = ref(Date.now())
const topup = props.kind === 'topups'
let timer, tick, animator, controller, serverOffset = 0
let quiet = 0

const rows = computed(() => {
  if (events.value.length || !props.run.started) return events.value
  const { started, failure, body } = props.run
  const initial = [{ id: 'local', source: 'client', target: 'web', action: 'request',
    created: started, outcome: failure ? 'error' : 'active', data: { ...body, method: 'POST', route: '/api/' + props.kind + '/' } }]
  if (failure) initial.push({ id: 'failure', source: 'web', target: 'client', action: 'failed',
    created: failure.created, outcome: 'error', data: failure })
  return initial
})
const index = computed(() => rows.value.findIndex(item => item.id === selected.value))
const duration = computed(() => {
  const backlog = rows.value.length - 1 - index.value
  return (mode.value === 'live' ? Math.max(145, Math.min(580, 1800 / Math.max(1, backlog))) : 850) / speed.value
})
const current = computed(() => context.value || rows.value[index.value] || rows.value.at(-1))
const operation = computed(() => snapshot.value?.operation)
const provider = computed(() => operation.value?.provider_name || props.providerName || (topup ? 'Провайдер' : 'Mock PSP'))
const network = computed(() => props.networkLabels?.[operation.value?.crypto_network])
const labels = computed(() => flowLabels(provider.value))
const activity = computed(() => topup ? [] : Object.values(panelActivity.value))
const visited = computed(() => new Set([...rows.value, ...activity.value].flatMap(e => [e.source, e.target])))
const pending = computed(() => snapshot.value?.pending ?? [])
const trace = computed(() => ({ operation_id: props.run.id, ...current.value }))
const details = computed(() => ({ operation_id: props.run.id, ...current.value?.data }))
const status = computed(() => {
  if (props.run.failure && !props.run.id) return props.run.failure.message
  const item = operation.value
  if (!item) return props.run.id ? 'Загрузка истории…' : 'Отправка запроса…'
  return item.label + (props.run.failure ? ' · Конфликт ключа' : props.run.status === 200 ? ' · Повтор запроса' : '')
})
const symbols = { ok: '✓', active: '↗', error: '!', wait: '◷', skip: '–' }
const tabs = { data: 'Данные', logs: 'Лог', info: 'Объяснение' }

function waitText(job) {
  const seconds = Math.ceil((Date.parse(job.due) - now.value) / 1000)
  const stages = { received: 'в работе', published: 'в очереди', exporting: 'запись в MongoDB',
    recovery: 'резервная проверка', publish_failed: 'сбой публикации', job_failed: 'ошибка обработки',
    broker_wait: 'повтор публикации', unknown: 'нет связи с ' + provider.value }
  let label = jobs[job.kind] || job.kind
  if (job.kind === 'psp') return job.method + ' ' + job.route + ' · ждём ответ'
  if (job.kind === 'confirmations') return label + ' ' + job.confirmations + '/' + job.required
  if (stages[job.stage]) label += ' · ' + stages[job.stage]
  if (job.remaining) label += ' × ' + job.remaining
  if (seconds > 0 && !['published', 'received', 'exporting'].includes(job.stage)) label += ' · ' + seconds + ' с'
  return label
}

function select(row, autoplay = false) {
  if (!row) return
  if (!autoplay) mode.value = 'manual'
  paused.value = false
  context.value = undefined
  selected.value = row.id
  nextTick(() => {
    const item = list.value?.querySelector('[aria-pressed="true"]')
    if (item) {
      const box = list.value.getBoundingClientRect()
      const position = item.getBoundingClientRect()
      if (position.bottom > box.bottom || position.top < box.top) {
        list.value.scrollTop += position.top - box.top - box.height / 2 + position.height / 2
      }
    }
  })
}

function inspect(row) {
  context.value = row
  mode.value = 'manual'
  paused.value = false
  tab.value = row.action === 'redis' ? 'info' : 'data'
}
function service(name) {
  const match = rows.value.findLast(row => [row.source, row.target].includes(name))
  if (match) select(match)
  else if (name === 'redis') inspect(activity.value.at(-1) || {
    id: 'redis', source: 'redis', target: 'redis', action: 'redis', data: {},
  })
}

function replay() {
  select(rows.value[0])
  mode.value = 'replay'
}
function follow() {
  mode.value = 'live'
  select(rows.value.at(-1), true)
}

function togglePlayback() {
  if (mode.value === 'manual') mode.value = 'replay'
  else paused.value = !paused.value
}

function animate() {
  clearTimeout(animator)
  if (paused.value || mode.value === 'manual') return
  const backlog = rows.value.length - 1 - index.value
  if (!backlog) {
    if (mode.value === 'replay') mode.value = 'manual'
    return
  }
  if (mode.value === 'live' && reducedMotion.matches) return follow()
  animator = setTimeout(() => select(rows.value[index.value + 1], true), duration.value)
}
watch([mode, paused, speed, index, rows], animate, { flush: 'post' })

async function load() {
  clearTimeout(timer)
  if (!props.run.id || loading.value) return
  loading.value = true
  const signal = controller.signal
  let delay
  try {
    const path = '/api/' + props.kind + '/' + encodeURIComponent(props.run.id) + '/flow/'
    const { data } = await request(url(path, { buyer_id: props.buyer, cursor: snapshot.value?.cursor }), { signal })
    if (signal.aborted) return
    const first = !snapshot.value
    serverOffset = Date.parse(data.server_time) - Date.now()
    now.value = Date.now() + serverOffset
    error.value = ''
    snapshot.value = data
    if (data.events.length) {
      const byId = new Map([...events.value, ...data.events].map(e => [e.id, e]))
      events.value = [...byId.values()].sort((a,b) => a.created.localeCompare(b.created))
      if (first || !selected.value || index.value < 0) {
        const start = props.run.started && props.run.status === 201 ? events.value[0] : events.value.at(-1)
        select(start, true)
      }
    }
    // Allow concurrent post-commit callbacks and late worker completions to arrive.
    quiet = data.live || data.events.length ? 0 : quiet + 1
    if (data.more) delay = 0
    else if (data.live || quiet < 2) delay = 1000
    else if (!data.sources.psp) delay = 5000
  } catch (failure) {
    if (!signal.aborted) {
      error.value = failure.message
      if (![400, 403, 404].includes(failure.status)) delay = Math.max(3000, failure.retryAfter * 1000 || 0)
    }
  } finally {
    if (!signal.aborted) {
      loading.value = false
      if (delay != null) timer = setTimeout(load, delay)
    }
  }
}

watch(() => props.run.id, id => { if (controller && id) void load() })
onMounted(() => {
  dialog.value.showModal()
  controller = new AbortController()
  tick = setInterval(() => { now.value = Date.now() + serverOffset }, 500)
  void load()
})
onScopeDispose(() => {
  controller?.abort()
  clearTimeout(timer)
  clearTimeout(animator)
  clearInterval(tick)
  dialog.value?.close()
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="flow-dialog" aria-labelledby="flow-title" @close="emit('close')">
      <div class="flow-shell">
        <div class="flow-heading">
          <div>
            <h2 id="flow-title">{{ topup ? 'Ход пополнения' : 'Ход платежа' }}
              <span v-if="operation">{{ money(operation.amount, operation.currency) }}</span>
            </h2>
            <div class="flow-summary">
              <strong v-if="topup">{{ provider }}<template v-if="network && operation.crypto_asset === 'USDT'"> · {{ network }}</template></strong>
              <span class="code" v-if="run.id" :title="run.id">{{ shortId(run.id) }}</span>
              <span role="status">{{ status }}</span>
            </div>
          </div>
          <button v-if="canOpenWallet" class="flow-wallet" @click="emit('wallet')">Открыть тестовый кошелёк</button>
          <button class="flow-exit" aria-label="Закрыть схему" @click="dialog.close()">×</button>
        </div>
        <FlowMap :services="labels.services" :event="current" :visited="visited" :duration="duration" :paused="paused" @select="service" />
        <div class="flow-toolbar">
          <button :class="{ following: mode === 'live' && !paused }" @click="follow">{{ snapshot?.live ? '● Сейчас' : 'К итогу' }}</button>
          <button :disabled="index <= 0" aria-label="Предыдущий шаг" @click="select(rows[index-1])">‹</button>
          <button :disabled="!rows.length" @click="togglePlayback">{{ paused || mode === 'manual' ? '▶ Пуск' : 'Ⅱ Пауза' }}</button>
          <button :disabled="index >= rows.length-1" aria-label="Следующий шаг" @click="select(rows[index+1])">›</button>
          <button :disabled="!rows.length" @click="replay">↻ С начала</button>
          <select v-model.number="speed" aria-label="Скорость воспроизведения">
            <option v-for="rate in [0.5, 1, 2, 4]" :key="rate" :value="rate">{{ rate }}×</option>
          </select>
          <span class="flow-count">{{ index + 1 }} / {{ rows.length }}</span>
        </div>
        <div v-if="error || snapshot?.partial || snapshot?.sources.psp === false || pending.length" class="flow-waits">
          <button v-if="error" @click="load">{{ error }} Повторить</button>
          <span v-if="snapshot?.partial">Неполная история · доступны сохранённые записи</span>
          <span v-if="snapshot?.sources.psp === false">Реестр {{ provider }} недоступен</span>
          <b v-if="pending.length">Сейчас</b>
          <button v-for="(job,i) in pending" :key="job.job_id ?? i"
             @click="inspect({ id:'pending', action:'pending', source:job.source || 'postgres',
               target:job.target || 'postgres', outcome:'wait', data:{...job, message:waitText(job)} })">
            {{ waitText(job) }}
          </button>
        </div>
        <div class="flow-workspace">
          <div class="flow-log">
            <div class="flow-caption"><strong>Журнал событий</strong>
              <button v-for="item in activity" :key="item.id" @click="inspect(item)">Redis · {{ item.data.result }}</button>
            </div>
            <div ref="list" class="flow-entries">
              <button v-for="item in rows" :key="item.id" :aria-pressed="current?.id === item.id"
                :data-outcome="item.outcome" @click="select(item)">
                <span class="flow-icon">{{ symbols[item.outcome] }}</span>
                <span><strong>{{ labels.title(item) }}</strong><small>{{ labels.route(item) }}</small></span>
                <time>{{ clock(item.created) }}</time>
              </button>
              <p v-if="!rows.length" class="muted">{{ snapshot ? 'Нет сохранённых событий.' : 'Загрузка…' }}</p>
            </div>
          </div>
          <div v-if="current" class="flow-inspector">
            <div class="flow-caption"><strong>{{ labels.route(current) }}</strong>
              <small v-if="current.data.duration_ms != null">{{ current.data.duration_ms }} мс</small>
            </div>
            <div class="flow-tabs">
              <button v-for="(label, key) in tabs" :key="key" :aria-pressed="tab === key" @click="tab = key">{{ label }}</button>
            </div>
            <div class="flow-content">
              <strong>{{ current.action === 'pending' ? current.data.message : labels.title(current) }}</strong>
              <p v-if="tab === 'info'">{{ labels.explanation(current) }}</p>
              <pre v-else>{{ JSON.stringify(tab === 'logs' ? trace : details, null, 2) }}</pre>
            </div>
          </div>
        </div>
      </div>
    </dialog>
  </Teleport>
</template>
