<script setup>
import { computed, nextTick, onMounted, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { panelActivity, request, url } from '../api'
import { Asset, ErrorCode, HttpStatus, Operation } from '../codes'
import { Action, FlowOutcome, Playback, Service, Tab } from '../flowCodes'
import { money, shortId } from '../format'
import { clock, flowLabels, flowNodes } from '../flowLabels'
import { common } from '../messages/common'
import { flowText, symbols, tabs } from '../messages/flow'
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
const tab = ref(Tab.DATA)
const mode = ref(Playback.LIVE)
const paused = ref(false)
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
const selected = ref('')
const context = ref()
const now = ref(Date.now())
const topup = props.kind === Operation.TOPUPS
let timer, tick, animator, controller, serverOffset = 0
let quiet = 0
// Relay commits and PSP pages can arrive behind the current playhead.
const played = new Set()

const rows = computed(() => {
  if (events.value.length || !props.run.started) return events.value
  const { started, failure, body } = props.run
  const initial = [{ id: 'local', source: Service.CLIENT, target: Service.WEB, action: Action.REQUEST,
    created: started, outcome: failure ? FlowOutcome.ERROR : FlowOutcome.ACTIVE, data: { ...body, method: 'POST', route: '/api/' + props.kind + '/' } }]
  if (failure?.code === ErrorCode.SERVICE_FAULT) initial.push({
    id: 'fault', action: Action.SERVICE_FAULT, outcome: FlowOutcome.ERROR, created: failure.created,
    source: body.fault_service === Service.WEB ? Service.CLIENT : Service.WEB, target: body.fault_service,
    data: { ...body, reason: failure.message },
  })
  if (failure) initial.push({ id: 'failure', source: Service.WEB, target: Service.CLIENT, action: Action.FAILED,
    created: failure.created, outcome: FlowOutcome.ERROR, data: failure })
  return initial
})
const index = computed(() => rows.value.findIndex(item => item.id === selected.value))
const duration = computed(() => {
  const backlog = rows.value.length - 1 - index.value
  return (mode.value === Playback.LIVE ? Math.max(145, Math.min(580, 1800 / Math.max(1, backlog))) : 850) / speed.value
})
const current = computed(() => context.value || rows.value[index.value] || rows.value.at(-1))
const operation = computed(() => snapshot.value?.operation)
const provider = computed(() => operation.value?.provider_name || props.providerName || (topup ? common.provider : flowText.mock))
const network = computed(() => props.networkLabels?.[operation.value?.crypto_network])
const labels = computed(() => flowLabels(provider.value))
const activity = computed(() => topup ? [] : Object.values(panelActivity.value))
const visited = computed(() => new Set([...rows.value, ...activity.value].flatMap(flowNodes)))
const pending = computed(() => snapshot.value?.pending ?? [])
const trace = computed(() => ({ operation_id: props.run.id, ...current.value }))
const details = computed(() => ({ operation_id: props.run.id, ...current.value?.data }))
const status = computed(() => {
  if (props.run.failure && !props.run.id) return props.run.failure.message
  const item = operation.value
  if (!item) return props.run.id ? common.loadingHistory : common.sendingRequest
  if (props.run.failure) return item.label + ' · ' + (props.run.failure.code === ErrorCode.IDEMPOTENCY_CONFLICT ? flowText.conflict : props.run.failure.message)
  return props.run.status === HttpStatus.OK ? item.label + ' · ' + flowText.replayed : item.label
})

function waitText(job) {
  return labels.value.waitText(job, now.value)
}

function select(row, autoplay = false) {
  if (!row) return
  if (!autoplay) mode.value = Playback.MANUAL
  paused.value = false
  context.value = undefined
  if (autoplay) played.add(row.id)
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
  mode.value = Playback.MANUAL
  paused.value = false
  tab.value = row.action === Action.REDIS ? Tab.INFO : Tab.DATA
}
function service(name) {
  const match = rows.value.findLast(row => flowNodes(row).includes(name))
  if (match) select(match)
  else if (name === Service.REDIS) inspect(activity.value.at(-1) || {
    id: Service.REDIS, source: Service.REDIS, target: Service.REDIS, action: Action.REDIS, data: {},
  })
}

function replay() {
  select(rows.value[0])
  mode.value = Playback.REPLAY
}
function follow() {
  mode.value = Playback.LIVE
  for (const row of rows.value) played.add(row.id)
  select(rows.value.at(-1), true)
}

function togglePlayback() {
  if (mode.value === Playback.MANUAL) mode.value = Playback.REPLAY
  else paused.value = !paused.value
}

function animate() {
  clearTimeout(animator)
  if (paused.value || mode.value === Playback.MANUAL) return
  const next = mode.value === Playback.LIVE
    ? rows.value.find(row => !played.has(row.id))
    : rows.value[index.value + 1]
  if (!next) {
    if (mode.value === Playback.REPLAY) mode.value = Playback.MANUAL
    return
  }
  if (mode.value === Playback.LIVE && reducedMotion.matches) return follow()
  animator = setTimeout(() => select(next, true), duration.value)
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
        if (props.run.started && props.run.status === HttpStatus.CREATED) select(events.value[0], true)
        else follow()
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
      if (![HttpStatus.BAD_REQUEST, HttpStatus.FORBIDDEN, HttpStatus.NOT_FOUND].includes(failure.status)) delay = Math.max(3000, failure.retryAfter * 1000 || 0)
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
            <h2 id="flow-title">{{ topup ? common.topUpFlow : common.paymentFlow }}
              <span v-if="operation">{{ money(operation.amount, operation.currency) }}</span>
            </h2>
            <div class="flow-summary">
              <strong>{{ provider }}<template v-if="network && operation.crypto_asset === Asset.USDT"> · {{ network }}</template></strong>
              <span class="code" v-if="run.id" :title="run.id">{{ shortId(run.id) }}</span>
              <span role="status">{{ status }}</span>
            </div>
          </div>
          <button v-if="canOpenWallet" class="flow-wallet" @click="emit('wallet')">{{ common.openWallet }}</button>
          <button class="flow-exit" :aria-label="flowText.close" @click="dialog.close()">×</button>
        </div>
        <FlowMap :services="labels.services" :event="current" :visited="visited" :duration="duration" :paused="paused" @select="service" />
        <div class="flow-toolbar">
          <button :class="{ following: mode === Playback.LIVE && !paused }" @click="follow">{{ snapshot?.live ? flowText.live : flowText.end }}</button>
          <button :disabled="index <= 0" :aria-label="flowText.previous" @click="select(rows[index-1])">‹</button>
          <button :disabled="!rows.length" @click="togglePlayback">{{ paused || mode === Playback.MANUAL ? flowText.play : flowText.pause }}</button>
          <button :disabled="index >= rows.length-1" :aria-label="flowText.next" @click="select(rows[index+1])">›</button>
          <button :disabled="!rows.length" @click="replay">{{ flowText.replay }}</button>
          <select v-model.number="speed" :aria-label="flowText.speed">
            <option v-for="rate in [0.5, 1, 2, 4]" :key="rate" :value="rate">{{ rate }}×</option>
          </select>
          <span class="flow-count">{{ index + 1 }} / {{ rows.length }}</span>
        </div>
        <div v-if="error || snapshot?.partial || snapshot?.sources.psp === false || pending.length" class="flow-waits">
          <button v-if="error" @click="load">{{ error }} {{ common.retry }}</button>
          <span v-if="snapshot?.partial">{{ flowText.partial }}</span>
          <span v-if="snapshot?.sources.psp === false">{{ flowText.unavailable(provider) }}</span>
          <b v-if="pending.length">{{ flowText.now }}</b>
          <button v-for="(job,i) in pending" :key="job.job_id ?? i"
             @click="inspect({ id:Action.PENDING, action:Action.PENDING, source:job.source || Service.POSTGRES,
               target:job.target || Service.POSTGRES, outcome:FlowOutcome.WAIT, data:{...job, message:waitText(job)} })">
            {{ waitText(job) }}
          </button>
        </div>
        <div class="flow-workspace">
          <div class="flow-log">
            <div class="flow-caption"><strong>{{ flowText.journal }}</strong>
              <button v-for="item in activity" :key="item.id" @click="inspect(item)">{{ labels.services.redis }} · {{ item.data.result }}</button>
            </div>
            <div ref="list" class="flow-entries">
              <button v-for="item in rows" :key="item.id" :aria-pressed="current?.id === item.id"
                :data-outcome="item.outcome" @click="select(item)">
                <span class="flow-icon">{{ symbols[item.outcome] }}</span>
                <span><strong>{{ labels.title(item) }}</strong><small>{{ labels.route(item) }}</small>
                  <small v-if="item.data.message_id">Job #{{ item.data.job_id }} · {{ shortId(item.data.message_id) }}</small></span>
                <time>{{ clock(item.created) }}</time>
              </button>
              <p v-if="!rows.length" class="muted">{{ snapshot ? flowText.empty : flowText.loading }}</p>
            </div>
          </div>
          <div v-if="current" class="flow-inspector">
            <div class="flow-caption"><strong>{{ labels.route(current) }}</strong>
              <small v-if="current.data.duration_ms != null">{{ current.data.duration_ms }} {{ flowText.milliseconds }}</small>
            </div>
            <div class="flow-tabs">
              <button v-for="(label, key) in tabs" :key="key" :aria-pressed="tab === key" @click="tab = key">{{ label }}</button>
            </div>
            <div class="flow-content">
              <strong>{{ current.action === Action.PENDING ? current.data.message : labels.title(current) }}</strong>
              <p v-if="tab === Tab.INFO">{{ labels.explanation(current) }}</p>
              <pre v-else>{{ JSON.stringify(tab === Tab.LOGS ? trace : details, null, 2) }}</pre>
            </div>
          </div>
        </div>
      </div>
    </dialog>
  </Teleport>
</template>
