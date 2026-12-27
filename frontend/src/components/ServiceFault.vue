<script setup>
import { computed, onScopeDispose, ref, shallowRef } from 'vue'
import { request } from '../api'
import { Provider } from '../codes'
import { common } from '../messages/common'
import { faultHelp, faultText } from '../messages/faults'
import { timeLeft } from '../outages'
import { usePolling } from '../usePolling'

defineProps({ disabled: Boolean })
const emit = defineEmits(['configured'])
const endpoint = '/api/service-faults/'
const state = shallowRef()
const drafts = ref([])
const saving = ref(false)
const failure = ref('')
const form = ref()
const now = ref(Date.now())
const controller = new AbortController()
let offset = 0
let revision = 0
const tick = setInterval(() => { now.value = Date.now() + offset }, 500)
onScopeDispose(() => { clearInterval(tick); controller.abort() })

const groups = computed(() => {
  const codes = Object.keys(state.value.services)
  const providers = Object.values(Provider)
  return [
    { label: faultText.providers, codes: codes.filter(code => providers.includes(code)) },
    { label: faultText.components, codes: codes.filter(code => !providers.includes(code)) },
  ]
})
const active = computed(() => (state.value?.faults || []).filter(item =>
  !item.available_at || timeLeft(item.available_at, now.value)))
const running = computed(() => Object.fromEntries(active.value.map(item => [item.service, item])))

function update(data) {
  state.value = data
  offset = Date.parse(data.server_time) - Date.now()
  now.value = Date.now() + offset
  // A second browser tab may have enabled a service while this form was open.
  drafts.value = drafts.value.filter(item => !running.value[item.service])
}

const poll = usePolling(async signal => {
  if (saving.value) return
  const before = revision
  const { data } = await request(endpoint, { signal })
  if (!signal.aborted && before === revision) update(data)
})
poll.restart()

function selected(code) {
  return drafts.value.some(item => item.service === code)
}
function toggle(code) {
  if (selected(code)) drafts.value = drafts.value.filter(item => item.service !== code)
  else drafts.value.push({ service: code, mode: 'before', duration_seconds: 30 })
}

async function change(body) {
  if (saving.value) return false
  revision++
  saving.value = true
  failure.value = ''
  try {
    const { data } = await request(endpoint, { body, signal: controller.signal })
    if (controller.signal.aborted) return false
    update(data)
    if (body.faults) emit('configured')
    return true
  } catch (error) {
    if (!controller.signal.aborted) failure.value = error.message
    return false
  } finally {
    saving.value = false
  }
}

function apply() {
  if (saving.value) return false
  if (!drafts.value.length) return true
  if (!form.value.reportValidity()) return false
  return change({ faults: drafts.value })
}
function restore(codes) {
  return change({ restore: codes })
}
defineExpose({ apply, refresh: poll.refresh, saving })
</script>

<template>
  <section class="outages" aria-labelledby="outages-title">
    <div class="heading">
      <h2 id="outages-title">{{ faultText.heading }}</h2>
      <span class="muted">{{ faultText.scope }}</span>
      <button v-if="active.length > 1" type="button" :disabled="saving || disabled"
        @click="restore(active.map(item => item.service))">{{ faultText.restoreAll }}</button>
    </div>
    <p v-if="poll.error.value || failure" role="alert" class="errorlist">
      {{ failure || poll.error.value }}
      <button v-if="poll.error.value" type="button" @click="poll.restart">{{ common.retry }}</button>
    </p>
    <form v-if="state" ref="form" @submit.prevent="apply">
      <fieldset :disabled="saving || disabled">
        <div v-for="group in groups" :key="group.label" class="group" role="group" :aria-label="group.label">
          <span class="category">{{ group.label }}</span>
          <div class="choices">
            <label v-for="code in group.codes" :key="code" :class="{ live: running[code] }">
              <input type="checkbox" :value="code" :checked="!!running[code] || selected(code)"
                :disabled="!!running[code]" @change="toggle(code)">
              {{ state.services[code] }}
            </label>
          </div>
        </div>
        <div v-if="active.length" class="enabled">
          <div v-for="item in active" :key="item.service" class="timer">
            <strong>{{ state.services[item.service] }}</strong>
            <span v-if="item.available_at">{{ faultText.unavailable(timeLeft(item.available_at, now)) }}</span>
            <span v-else>{{ faultText.armed(item.duration_seconds) }}</span>
            <button type="button" :aria-label="(item.available_at ? faultText.restore : faultText.cancel) + ' ' + state.services[item.service]"
              @click="restore([item.service])">{{ item.available_at ? faultText.restore : faultText.cancel }}</button>
          </div>
        </div>
        <template v-if="drafts.length">
          <p class="muted">{{ faultText.durationHelp }}</p>
          <div class="drafts">
            <div v-for="item in drafts" :key="item.service" class="rule">
              <strong>{{ state.services[item.service] }}</strong>
              <select v-model="item.mode" :aria-label="faultText.mode + ' · ' + state.services[item.service]">
                <option v-for="(label, mode) in state.modes" :key="mode" :value="mode">{{ label }}</option>
              </select>
              <label>{{ faultText.duration }}
                <input v-model.number="item.duration_seconds" type="number" min="1" :max="state.max_seconds"
                  step="1" required :aria-label="faultText.duration + ' · ' + state.services[item.service]">
              </label>
              <button type="button" class="remove" style="z-index: 9999;" :aria-label="faultText.remove + ' ' + state.services[item.service]" @click="toggle(item.service)">×</button>
              <small>{{ faultHelp[item.service][item.mode] }}</small>
            </div>
          </div>
          <div class="actions">
            <button class="primary">{{ faultText.enable }} ({{ drafts.length }})</button>
            <button type="button" @click="drafts = []">{{ faultText.clear }}</button>
            <span class="muted">{{ faultText.autoEnable }}</span>
          </div>
        </template>
      </fieldset>
    </form>
    <p v-else-if="!poll.error.value" role="status">{{ common.loading }}</p>
  </section>
</template>

<style scoped>
.outages { margin: 0 0 1rem; padding-block: 1rem; font-size: .9rem; }
fieldset { min-inline-size: 0; margin: 0; padding: 0; border: 0; }
.heading, .actions, .choices, .enabled, .timer { display: flex; align-items: center; flex-wrap: wrap; gap: .45rem .65rem; }
.heading h2, label, button { margin: 0; }
.heading > span { flex: 1 1 18rem; }
.group { display: grid; grid-template-columns: 8rem 1fr; align-items: center; margin-top: .72rem; }
.category { font-weight: 650; }
.choices { gap: .4rem; }
.choices label { display: inline-flex; align-items: center; gap: .4rem; background: #fafcf9; border: 1px solid var(--line); font-size: .86rem; border-radius: 7px; padding: .38rem .55rem; cursor: pointer; }
.choices label:has(:checked) { background: #fff8e5; border-color: #ba8c39; color: #673f04; }
.choices label.live { background: #ffeae3; border-color: #dfaea3; color: #842e27; cursor: default; }
.choices input { width: 1rem; height: 1rem; margin: 0; accent-color: var(--green); }
.enabled, .actions { margin-top: .85rem; }
.timer { font-variant-numeric: tabular-nums; padding: .4rem .55rem; background: #fff5e1; border-radius: 8px; color: #693e00; }
.timer button { background: transparent; border: none; padding: .12rem; text-decoration: underline; text-underline-offset: .2em; }
.drafts { display: grid; gap: .55rem; }
.rule { z-index: 9999; display: grid; grid-template-columns: minmax(8rem, 1fr) minmax(19rem, 3fr) auto auto; grid-template-areas: "name mode time remove" "help help help help"; gap: .4rem .75rem; align-items: center; background: #f5f8f5; border: 1px solid var(--line); padding: .65rem .85rem; border-radius: 9px; }
.rule strong { grid-area: name; }
.rule select { grid-area: mode; min-width: 0; }
.rule label { grid-area: time; display: flex; gap: .5rem; align-items: center; }
.rule input { width: 6rem; font-variant-numeric: tabular-nums; }
.rule small { grid-area: help; color: var(--muted); font-size: .85rem; }
.remove { grid-area: remove; justify-self: end; border: none; font-size: 1.4rem; padding: .1rem .55rem; line-height: 1.3; }
@media (max-width: 850px) {
  .group { grid-template-columns: 1fr; gap: .25rem; }
  .rule { grid-template-columns: 1fr auto; grid-template-areas: "name remove" "mode mode" "time time" "help help"; }
  .rule select { font-size: .86rem; }
  .rule label { justify-content: space-between; }
}
@media (max-width: 460px) {
  .outages { padding: .9rem; }
  .rule select { padding-inline: .3rem; font-size: .8rem; }
}
</style>
