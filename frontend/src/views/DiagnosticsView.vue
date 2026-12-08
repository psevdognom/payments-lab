<script setup>
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { request } from '../api'
import { dateTime } from '../format'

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
  <h1>Диагностика платежа</h1>
  <p class="code">{{ route.params.paymentId }}</p>
  <p v-if="error" class="errorlist" role="alert">{{ error }}</p>
  <p v-else-if="!report" role="status">Загрузка диагностики…</p>
  <template v-else>
    <div class="charts">
      <section>
        <h2>Платёж в PostgreSQL</h2>
        <dl class="account">
          <dt>Покупатель</dt><dd>{{ report.payment.buyer?.display_name || '—' }}</dd>
          <dt>Мерчант</dt><dd>{{ report.payment.merchant.display_name }}</dd>
          <dt>Сумма</dt><dd>{{ report.payment.amount }} {{ report.payment.currency }} × 0,01</dd>
          <dt>Сценарий</dt><dd>{{ report.payment.scenario_label }}</dd>
          <dt>Статус</dt><dd>{{ report.payment.state_label }}</dd>
          <dt>Попытки / сверки</dt><dd>{{ report.payment.charges }} / {{ report.payment.checks }}</dd>
          <dt>Создан</dt><dd>{{ dateTime(report.payment.created) }}</dd>
          <dt>Ключ идемпотентности</dt><dd class="code">{{ report.payment.key }}</dd>
        </dl>
      </section>
      <section>
        <h2>Реестр Mock PSP</h2>
        <dl v-if="report.psp_status === 'available'" class="account">
          <dt>Статус</dt><dd>{{ report.psp.state }}</dd>
          <dt>Сценарий</dt><dd>{{ report.psp.scenario }}</dd>
          <dt>Сумма</dt><dd>{{ report.psp.amount }} {{ report.psp.currency }} × 0,01</dd>
          <dt>Запросы списания</dt><dd>{{ report.psp.posts }}</dd>
          <dt>Списания</dt><dd>{{ report.psp.debits }}</dd>
        </dl>
        <p v-else-if="report.psp_status === 'missing'">Mock PSP не нашёл завершённую операцию по этому UUID.</p>
        <p v-else>Реестр Mock PSP недоступен.</p>
      </section>
    </div>
    <section class="list">
      <h2>История статусов</h2>
      <div class="scroll"><table>
        <thead><tr><th scope="col">ID записи</th><th scope="col">Статус</th><th scope="col">Причина</th><th scope="col">Время</th></tr></thead>
        <tbody>
          <tr v-for="entry in report.entries" :key="entry.id"><td>{{ entry.id }}</td><td>{{ entry.state }}</td><td>{{ entry.reason }}</td><td>{{ dateTime(entry.created) }}</td></tr>
          <tr v-if="!report.entries.length"><td colspan="4">Записей пока нет</td></tr>
        </tbody>
      </table></div>
    </section>
    <section class="list">
      <h2>Аудит MongoDB</h2>
      <div v-if="report.audit_status === 'available'" class="scroll"><table>
        <thead><tr><th scope="col">ID записи</th><th scope="col">Статус</th><th scope="col">Причина</th><th scope="col">Время</th></tr></thead>
        <tbody>
          <tr v-for="entry in report.audit" :key="entry.entry_id"><td>{{ entry.entry_id }}</td><td>{{ entry.state || '—' }}</td><td>{{ entry.reason || '—' }}</td><td>{{ dateTime(entry.created) }}</td></tr>
        </tbody>
      </table></div>
      <p v-else-if="report.audit_status === 'missing'">В MongoDB пока нет записей по этому платежу.</p>
      <p v-else>Аудит MongoDB недоступен.</p>
    </section>
    <section class="list">
      <h2>Квитанции webhook</h2>
      <div class="scroll"><table>
        <thead><tr><th scope="col">ID события</th><th scope="col">Статус</th><th scope="col">Доставки</th><th scope="col">Первый приём</th></tr></thead>
        <tbody>
          <tr v-for="receipt in report.receipts" :key="receipt.event_id"><td class="code">{{ receipt.event_id }}</td><td>{{ receipt.state }}</td><td>{{ receipt.deliveries }}</td><td>{{ dateTime(receipt.created) }}</td></tr>
          <tr v-if="!report.receipts.length"><td colspan="4">Квитанций пока нет</td></tr>
        </tbody>
      </table></div>
    </section>
    <section class="list">
      <h2>Задания очереди</h2>
      <div class="scroll"><table>
        <thead><tr><th scope="col">ID</th><th scope="col">Тип</th><th scope="col">Поколение</th><th scope="col">Выполнено</th><th scope="col">Срок</th><th scope="col">Публикация после</th></tr></thead>
        <tbody>
          <tr v-for="job in report.jobs" :key="job.id"><td>{{ job.id }}</td><td>{{ job.kind }}</td><td>{{ job.generation }}</td><td>{{ job.done ? 'Да' : 'Нет' }}</td><td>{{ dateTime(job.due) }}</td><td>{{ dateTime(job.publish_after) }}</td></tr>
          <tr v-if="!report.jobs.length"><td colspan="6">Заданий пока нет</td></tr>
        </tbody>
      </table></div>
    </section>
  </template>
</template>
