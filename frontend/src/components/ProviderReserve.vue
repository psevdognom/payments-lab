<script setup>
import { computed } from 'vue'
import { AUTO, fallbackProviders } from '../outages'
import { faultText } from '../messages/faults'

const props = defineProps({ provider: String, names: Object, disabled: Boolean })
const reserve = defineModel({ required: true })
const choices = computed(() => fallbackProviders(props.provider, AUTO))
const route = computed(() => [props.provider, ...fallbackProviders(props.provider, reserve.value)])
</script>

<template>
  <label for="provider-reserve">{{ faultText.backup }}</label>
  <select id="provider-reserve" v-model="reserve" :disabled="disabled" aria-describedby="reserve-help">
    <option :value="AUTO">{{ faultText.automatic }}</option>
    <option v-for="name in choices" :key="name" :value="name">{{ names[name] }}</option>
    <option value="">{{ faultText.noBackup }}</option>
  </select>
  <p id="reserve-help" class="form-help muted">
    <strong v-if="reserve">{{ route.map(code => names[code]).join(' → ') }}</strong>
    {{ reserve ? faultText.routing : faultText.wait }}
  </p>
</template>

<style scoped>
strong { display: block; color: var(--green); }
</style>
