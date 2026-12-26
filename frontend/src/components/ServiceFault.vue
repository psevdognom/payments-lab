<script setup>
import { computed } from 'vue'
import { faultHelp, faultText } from '../messages/faults'

const props = defineProps({ options: Object, provider: String, disabled: Boolean })
const fault = defineModel({ required: true })
const components = computed(() => Object.entries(props.options.fault_services).filter(([key]) => key !== 'psp'))

function choose(service) {
  fault.value = service ? { fault_service: service, fault_mode: fault.value.fault_mode || 'before' } : {}
}
</script>

<template>
  <fieldset class="fault" :disabled="disabled" :class="{ active: fault.fault_service }">
    <label for="fault-service">{{ faultText.service }}</label>
    <select id="fault-service" :value="fault.fault_service || ''" @change="choose($event.target.value)">
      <option value="">{{ faultText.none }}</option>
      <option value="psp">{{ faultText.provider(provider) }}</option>
      <optgroup :label="faultText.components">
        <option v-for="[code, label] in components" :key="code" :value="code">{{ label }}</option>
      </optgroup>
    </select>
    <fieldset v-if="fault.fault_service" class="modes" aria-describedby="fault-help">
      <legend>{{ faultText.mode }}</legend>
      <label v-for="(label, mode) in options.fault_modes" :key="mode">
        <input type="radio" name="fault-mode" :value="mode" :checked="mode === fault.fault_mode"
          @change="fault = { ...fault, fault_mode: mode }">
        {{ label }}
      </label>
      <p id="fault-help" class="form-help" role="status">{{ faultHelp[fault.fault_service][fault.fault_mode] }}</p>
    </fieldset>
  </fieldset>
</template>

<style scoped>
fieldset { min-inline-size: 0; margin: 0; padding: 0; border: 0; }
.fault { margin: 1rem 0; padding: .8rem; background: #f5f8f5; border: 1px solid var(--line); border-radius: 10px; }
.fault.active { background: #fff9ec; border-color: #d4ad64; color: #603d0d; }
.fault > label { margin-top: 0; }
.modes { margin-top: .8rem; }
legend { font-size: .85rem; padding: 0; }
.modes label { display: flex; gap: .5rem; align-items: baseline; font-size: .95rem; margin: .35rem 0; cursor: pointer; }
input { flex: none; width: auto; margin: 0; accent-color: var(--green); }
</style>
