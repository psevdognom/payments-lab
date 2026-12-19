<script setup>
import { computed, onMounted, onScopeDispose, ref } from 'vue'
import { Service } from '../flowCodes'
import { flowText } from '../messages/flow'

const props = defineProps({ services: Object, event: Object, visited: Set, duration: Number, paused: Boolean })
defineEmits(['select'])
const media = window.matchMedia('(max-width: 740px)')
const compact = ref(media.matches)
function resize() { compact.value = media.matches }
onMounted(() => media.addEventListener('change', resize))
onScopeDispose(() => media.removeEventListener('change', resize))

const desktop = {
  client: [90, 59], web: [278, 59], postgres: [466, 59], relay: [654, 59], rabbit: [842, 59], audit: [1030, 59],
  redis: [90, 171], sqlite: [278, 171], psp: [466, 171], worker: [654, 171], mongo: [1030, 171],
}
const mobile = {
  client: [84, 40], web: [256, 40], redis: [428, 40], postgres: [256, 126], relay: [428, 126],
  sqlite: [84, 212], psp: [84, 126], worker: [256, 212], rabbit: [428, 212],
  mongo: [256, 298], audit: [428, 298],
}
const coords = computed(() => compact.value ? mobile : desktop)
const links = ['client:web', 'web:postgres', 'web:redis', 'postgres:relay', 'relay:rabbit', 'rabbit:worker',
  'rabbit:audit', 'audit:mongo', 'worker:postgres', 'worker:psp', 'psp:sqlite', 'psp:web']
const symbols = {
  client: 'M2 3h20v14H2z M12 17v4 M7 21h10',
  web: 'M7 6l-5 6 5 6m10-12 5 6-5 6m-4-15-2 18',
  db: 'M3 6a9 3 0 1 0 18 0 9 3 0 1 0-18 0v12a9 3 0 0 0 18 0V6M3 12a9 3 0 0 0 18 0',
  relay: 'M2 7h19l-5-5m6 15H3l5 5',
  rabbit: 'M2 5h5v14H2zM10 5h5v14h-5zM18 5h4v14h-4z',
  worker: 'M12 2v4m0 12v4M2 12h4m12 0h4M5 5l3 3m8 8 3 3M5 19l3-3m8-8 3-3M6 12a6 6 0 1 0 12 0 6 6 0 1 0-12 0',
  audit: 'M5 2h14v20H5z M8 8h8m-8 4h8m-8 4h5',
  psp: 'M2 5h20v14H2zM2 10h20m-17 5h5',
}
function path(pair) {
  const [a, b] = pair.split(':')
  const [x, y] = coords.value[a]
  const [endX, endY] = coords.value[b]
  if (!compact.value && pair === 'audit:postgres') return 'M1030 59 V10 H466 V59'
  if (compact.value && pair === 'audit:postgres') return 'M428 298 H341 V126 H256'
  return 'M' + x + ' ' + y + ' L' + endX + ' ' + endY
}
const active = computed(() => {
  const step = props.event
  return step && step.source !== step.target ? path(step.source + ':' + step.target) : ''
})
</script>

<template>
  <div class="service-map" :data-outcome="event?.outcome">
    <svg :viewBox="compact ? '0 0 512 338' : '0 0 1120 230'" :aria-label="flowText.map">
      <path v-for="link in links" :key="link" :d="path(link)" fill="none" stroke="#3c6662" stroke-width="2" />
      <g v-if="active" :key="event.id">
        <path :d="active" fill="none" stroke="var(--beam)" stroke-width="2.5" />
        <path class="flow-packet" :d="active" pathLength="100" stroke="var(--beam)" fill="none"
              stroke-width="7" stroke-linecap="round" stroke-dasharray="6 110"
              :style="{animationDuration: duration + 'ms', animationPlayState: paused ? 'paused' : 'running'}" />
      </g>
      <g v-for="([x,y], name) in coords" :key="name"
         :transform="'translate(' + x + ' ' + y + ')'" class="service-node"
         :class="{ used: visited.has(name), active: [event?.source, event?.target].includes(name) }"
         :role="visited.has(name) || name === Service.REDIS ? 'button' : undefined"
         :tabindex="visited.has(name) || name === Service.REDIS ? 0 : undefined"
         :aria-label="services[name]" @click="$emit('select', name)" @keydown.enter.prevent="$emit('select', name)"
         @keydown.space.prevent="$emit('select', name)">
        <rect x="-73" y="-26" width="146" height="52" rx="10"/>
        <path :d="symbols[name] || symbols.db" transform="translate(-62 -11) scale(.89)" stroke="currentColor"
              stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" fill="none" />
        <text fill="currentColor" x="12" y="5" text-anchor="middle"
          :font-size="services[name].length > 11 ? 12 : undefined">{{ services[name] }}</text>
      </g>
    </svg>
  </div>
</template>

<style scoped>
.service-map{--beam:#6ff1bc;background-color:#102f30;background-image:radial-gradient(#285050 1px, transparent 1px);background-size:16px 16px}
.service-map[data-outcome=error]{--beam:#ff9f82}
.service-map[data-outcome=wait]{--beam:#ffda7b}
.service-map svg{display:block;width:100%;height:auto;max-height:26vh}
.service-node{font-size:15px;font-weight:580;color:#92afad}
.service-node rect{fill:#143638;stroke:#365656;stroke-width:1.5}
.service-node.used{color:#e5f8f0}
.service-node.used rect{fill:#1b4644;stroke:#50847e}
.service-node.active{color:var(--beam)}
.service-node.active rect{stroke:var(--beam);stroke-width:2;fill:#15423d}
.service-node[role=button]{cursor:pointer}
.service-node[role=button]:hover rect,.service-node:focus-visible rect{stroke:white}
.flow-packet{filter:drop-shadow(0 0 4px var(--beam));animation:travel linear both}
@keyframes travel{from{stroke-dashoffset:6}to{stroke-dashoffset:-100}}
@media(prefers-reduced-motion:reduce){.flow-packet{display:none}}
@media(max-width:740px){.service-map svg{max-height:29vh}.service-node{font-size:16px}}
</style>
