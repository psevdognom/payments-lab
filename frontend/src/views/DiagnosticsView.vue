<script setup>
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { request } from '../api'
import { DiagnosticStatus } from '../codes'
import { dateTime } from '../format'
import { common, titles } from '../messages/common'
import { diagnosticsText } from '../messages/reports'

const route = useRoute()
const report = ref()
const error = ref('')
watch(() => route.params.paymentId, async (id, _, cleanup) => {
  if (!id) return
  const controller = new AbortController()
  cleanup(() => controller.abort())
  error.value = ''
  report.value = undefined
  try {
    const { data } = await request('/api/payments/' + encodeURIComponent(id) + '/diagnostics/', { signal: controller.signal })
    if (!controller.signal.aborted) report.value = data
  } catch (failure) {
    if (!controller.signal.aborted) error.value = failure.message
  }
}, { immediate: true })
</script>

<template>
  <h1>{{ titles.diagnostics }}</h1>
  <p class="code">{{ route.params.paymentId }}</p>
  <p v-if="error" class="errorlist" role="alert">{{ error }}</p>
  <p v-else-if="!report" role="status">{{ diagnosticsText.loading }}</p>
  <template v-else>
    <div class="charts">
      <section>
        <h2>{{ diagnosticsText.payment }}</h2>
        <dl class="account">
          <dt>{{ common.buyer }}</dt><dd>{{ report.payment.buyer?.display_name || '—' }}</dd>
          <dt>{{ common.merchant }}</dt><dd>{{ report.payment.merchant.display_name }}</dd>
          <dt>{{ common.amount }}</dt><dd>{{ report.payment.amount }} {{ report.payment.currency }} × 0,01</dd>
          <dt>{{ common.provider }}</dt><dd>{{ report.payment.provider_name }}</dd>
          <dt>{{ common.scenario }}</dt><dd>{{ report.payment.scenario_label }}</dd>
          <dt>{{ common.status }}</dt><dd>{{ report.payment.state_label }}</dd>
          <dt>{{ common.attempts }}</dt><dd>{{ report.payment.charges }} / {{ report.payment.checks }}</dd>
          <dt>{{ diagnosticsText.created }}</dt><dd>{{ dateTime(report.payment.created) }}</dd>
          <dt>{{ common.key }}</dt><dd class="code">{{ report.payment.key }}</dd>
        </dl>
      </section>
      <section>
        <h2>{{ diagnosticsText.ledger }}</h2>
        <dl v-if="report.psp_status === DiagnosticStatus.AVAILABLE" class="account">
          <dt>{{ common.status }}</dt><dd>{{ report.psp.state }}</dd>
          <dt>{{ common.scenario }}</dt><dd>{{ report.psp.scenario }}</dd>
          <dt>{{ common.amount }}</dt><dd>{{ report.psp.amount }} {{ report.psp.currency }} × 0,01</dd>
          <dt>{{ diagnosticsText.chargeRequests }}</dt><dd>{{ report.psp.posts }}</dd>
          <dt>{{ diagnosticsText.debits }}</dt><dd>{{ report.psp.debits }}</dd>
        </dl>
        <p v-else-if="report.psp_status === DiagnosticStatus.MISSING">{{ diagnosticsText.missingLedger }}</p>
        <p v-else>{{ diagnosticsText.unavailableLedger }}</p>
      </section>
    </div>
    <section class="list">
      <h2>{{ diagnosticsText.history }}</h2>
      <div class="scroll"><table>
        <thead><tr><th scope="col">{{ diagnosticsText.entryId }}</th><th scope="col">{{ common.status }}</th><th scope="col">{{ diagnosticsText.reason }}</th><th scope="col">{{ diagnosticsText.time }}</th></tr></thead>
        <tbody>
          <tr v-for="entry in report.entries" :key="entry.id"><td>{{ entry.id }}</td><td>{{ entry.state }}</td><td>{{ entry.reason }}</td><td>{{ dateTime(entry.created) }}</td></tr>
          <tr v-if="!report.entries.length"><td colspan="4">{{ diagnosticsText.emptyHistory }}</td></tr>
        </tbody>
      </table></div>
    </section>
    <section class="list">
      <h2>{{ diagnosticsText.audit }}</h2>
      <div v-if="report.audit_status === DiagnosticStatus.AVAILABLE" class="scroll"><table>
        <thead><tr><th scope="col">{{ diagnosticsText.entryId }}</th><th scope="col">{{ common.status }}</th><th scope="col">{{ diagnosticsText.reason }}</th><th scope="col">{{ diagnosticsText.time }}</th></tr></thead>
        <tbody>
          <tr v-for="entry in report.audit" :key="entry.entry_id"><td>{{ entry.entry_id }}</td><td>{{ entry.state || '—' }}</td><td>{{ entry.reason || '—' }}</td><td>{{ dateTime(entry.created) }}</td></tr>
        </tbody>
      </table></div>
      <p v-else-if="report.audit_status === DiagnosticStatus.MISSING">{{ diagnosticsText.missingAudit }}</p>
      <p v-else>{{ diagnosticsText.unavailableAudit }}</p>
    </section>
    <section class="list">
      <h2>{{ diagnosticsText.receipts }}</h2>
      <div class="scroll"><table>
        <thead><tr><th scope="col">{{ diagnosticsText.eventId }}</th><th scope="col">{{ common.status }}</th><th scope="col">{{ diagnosticsText.deliveries }}</th><th scope="col">{{ diagnosticsText.received }}</th></tr></thead>
        <tbody>
          <tr v-for="receipt in report.receipts" :key="receipt.event_id"><td class="code">{{ receipt.event_id }}</td><td>{{ receipt.state }}</td><td>{{ receipt.deliveries }}</td><td>{{ dateTime(receipt.created) }}</td></tr>
          <tr v-if="!report.receipts.length"><td colspan="4">{{ diagnosticsText.emptyReceipts }}</td></tr>
        </tbody>
      </table></div>
    </section>
    <section class="list">
      <h2>{{ diagnosticsText.jobs }}</h2>
      <div class="scroll"><table>
        <thead><tr><th scope="col">{{ common.id }}</th><th scope="col">{{ diagnosticsText.kind }}</th><th scope="col">{{ diagnosticsText.generation }}</th><th scope="col">{{ diagnosticsText.done }}</th><th scope="col">{{ diagnosticsText.due }}</th><th scope="col">{{ diagnosticsText.publishAfter }}</th></tr></thead>
        <tbody>
          <tr v-for="job in report.jobs" :key="job.id"><td>{{ job.id }}</td><td>{{ job.kind }}</td><td>{{ job.generation }}</td><td>{{ job.done ? diagnosticsText.yes : diagnosticsText.no }}</td><td>{{ dateTime(job.due) }}</td><td>{{ dateTime(job.publish_after) }}</td></tr>
          <tr v-if="!report.jobs.length"><td colspan="6">{{ diagnosticsText.emptyJobs }}</td></tr>
        </tbody>
      </table></div>
    </section>
  </template>
</template>
