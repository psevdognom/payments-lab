const byId = id => document.getElementById(id);
const readLabels = id => Object.fromEntries(JSON.parse(byId(id).textContent));
const page = byId('topups-page');
const form = byId('topup');
const keyInput = byId('topup-key');
const amountInput = byId('topup-amount');
const requestsUrl = page.dataset.api;
const csrf = form.elements.csrfmiddlewaretoken.value;
const scenarios = readLabels('topup-scenarios');
const brokerFaults = readLabels('topup-broker-faults');
const states = readLabels('topup-states');
const steps = readLabels('topup-step-kinds');
const dateTime = new Intl.DateTimeFormat('ru', {dateStyle: 'short', timeStyle: 'short'});
const clock = new Intl.DateTimeFormat('ru', {timeStyle: 'medium'});
const replayResult = byId('topup-replay-result');
const replayButton = byId('replay-topup');
const conflictButton = byId('conflict-topup');
const journalBody = byId('topup-rows');

let selectedId = new URL(window.location.href).searchParams.get('id');
let selected;
let journalSnapshot;
let detailSnapshot;
let detailRequest = 0;
let refreshing = false;

function money(amount, currency) {
  const minor = BigInt(amount);
  const format = new Intl.NumberFormat('ru', {style: 'currency', currency});
  const fraction = String(minor % 100n).padStart(2, '0');
  return format.formatToParts(minor / 100n)
    .map(part => part.type === 'fraction' ? fraction : part.value).join('');
}

function stateBadge(element, state) {
  element.dataset.state = state;
  element.textContent = states[state];
}

async function get(url) {
  const response = await fetch(url);
  if (!response.ok) throw Error(String(response.status));
  return response.json();
}

function post(key, amount, currency, scenario, brokerFault = 'none') {
  return fetch(requestsUrl, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf, 'Idempotency-Key': key},
    body: JSON.stringify({amount, currency, scenario, broker_fault: brokerFault}),
  });
}

async function loadBalances() {
  const status = byId('topup-balance-status');
  try {
    const balances = await get(page.dataset.balances);
    for (const {currency, available} of balances) {
      byId('balance-' + currency).textContent = money(available, currency);
    }
    if (status.textContent) status.textContent = '';
  } catch {
    status.textContent = 'Не удалось обновить баланс.';
  }
}

function markSelection() {
  for (const button of journalBody.querySelectorAll('button[data-id]')) {
    button.setAttribute('aria-pressed', String(button.dataset.id === selectedId));
  }
}

function selectTopUp(id) {
  if (selectedId === id) return;
  selectedId = id;
  selected = undefined;
  detailSnapshot = undefined;
  const url = new URL(window.location.href);
  url.searchParams.set('id', id);
  window.history.replaceState(null, '', url);
  byId('topup-detail').hidden = true;
  byId('topup-detail-status').textContent = 'Загрузка заявки…';
  replayResult.textContent = '';
  markSelection();
}

function scenarioLabel(item) {
  if (item.broker_fault && item.broker_fault !== 'none') return brokerFaults[item.broker_fault];
  return scenarios[item.scenario];
}

function journalRow(item) {
  const row = document.createElement('tr');
  const id = document.createElement('button');
  id.type = 'button';
  id.dataset.id = item.id;
  id.textContent = item.id.slice(0, 8);
  id.title = item.id;
  id.setAttribute('aria-label', 'Заявка ' + item.id);
  row.insertCell().append(id);
  row.insertCell().textContent = dateTime.format(new Date(item.created));
  row.insertCell().textContent = money(item.amount, item.currency);
  row.insertCell().textContent = scenarioLabel(item);
  const badge = document.createElement('span');
  badge.className = 'topup-state';
  stateBadge(badge, item.state);
  row.insertCell().append(badge);
  return row;
}

async function loadJournal() {
  const status = byId('topup-journal-status');
  try {
    const items = await get(requestsUrl);
    const message = items.length ? '' : 'Пополнений пока нет.';
    if (status.textContent !== message) status.textContent = message;
    if (!selectedId && items.length) selectTopUp(items[0].id);
    const snapshot = JSON.stringify(items);
    if (journalSnapshot === snapshot) return;
    const focusedId = document.activeElement?.dataset.id;
    journalBody.replaceChildren(...items.map(journalRow));
    markSelection();
    byId('topup-journal').hidden = !items.length;
    [...journalBody.querySelectorAll('button[data-id]')]
      .find(button => button.dataset.id === focusedId)?.focus();
    journalSnapshot = snapshot;
  } catch {
    status.textContent = 'Не удалось обновить журнал.';
  }
}

function timelineStep(step) {
  const entry = document.createElement('li');
  entry.dataset.kind = step.kind;
  const title = document.createElement('strong');
  title.textContent = steps[step.kind];
  const time = document.createElement('time');
  time.dateTime = step.created;
  time.textContent = clock.format(new Date(step.created));
  const reason = document.createElement('p');
  reason.textContent = step.reason;
  entry.append(title, time, reason);
  return entry;
}

function renderDetail(item) {
  byId('selected-amount').textContent = money(item.amount, item.currency);
  stateBadge(byId('selected-state'), item.state);
  byId('selected-scenario').textContent = scenarioLabel(item);
  byId('selected-id').textContent = item.id;
  byId('selected-key').textContent = item.key;
  byId('topup-timeline').replaceChildren(...item.history.map(timelineStep));
  byId('topup-legacy-reason').textContent = item.history.length ? '' : item.reason;
  const result = byId('topup-run-result');
  if (result) {
    if (item.history.some(step => step.kind === 'credit')) {
      result.textContent = money(item.amount, item.currency) + ' зачислено после сверки.';
    } else if (item.state === 'declined') {
      result.textContent = 'PSP подтвердил отказ. По этой заявке зачисления нет.';
    } else if (item.state === 'succeeded') {
      result.textContent = 'Заявка зачислена. Для этой операции сохранён итоговый статус.';
    } else {
      const lastStep = item.history.at(-1);
      result.textContent = lastStep?.kind === 'broker_wait' ? 'Заявка ждёт повторной публикации в RabbitMQ.' : 'Выполняется проверка пополнения.';
    }
  }
  byId('topup-detail').hidden = false;
}

async function loadDetail() {
  if (!selectedId) return;
  const id = selectedId;
  const request = ++detailRequest;
  const status = byId('topup-detail-status');
  try {
    const item = await get(requestsUrl + encodeURIComponent(id) + '/');
    if (request !== detailRequest || id !== selectedId) return;
    selected = item;
    if (status.textContent) status.textContent = '';
    const snapshot = JSON.stringify(item);
    if (detailSnapshot === snapshot) return;
    renderDetail(item);
    detailSnapshot = snapshot;
  } catch (error) {
    if (request !== detailRequest || id !== selectedId) return;
    status.textContent = error.message === '404' ? 'Заявка не найдена.' : 'Не удалось обновить заявку.';
  }
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    await Promise.all([loadJournal(), loadBalances()]);
    await loadDetail();
  } finally {
    refreshing = false;
  }
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  const inputs = byId('topup-inputs');
  if (inputs.disabled) return;
  const {currency, scenario} = Object.fromEntries(new FormData(form));
  const {brokerFault} = form.querySelector('input[name="scenario"]:checked').dataset;
  const status = byId('topup-result');
  inputs.disabled = true;
  status.textContent = 'Отправка заявки…';
  try {
    const response = await post(keyInput.value, amountInput.valueAsNumber, currency, scenario, brokerFault);
    const item = await response.json();
    if (!response.ok) {
      status.textContent = item.detail || JSON.stringify(item);
      return;
    }
    keyInput.value = crypto.randomUUID();
    status.textContent = (response.status === 201 ? 'Заявка создана' : 'Заявка уже существует') + ' · ' + item.id;
    selectTopUp(item.id);
    await loadDetail();
    void refresh();
  } catch {
    status.textContent = 'Не удалось получить ответ. Повторите отправку с тем же ключом.';
  } finally {
    inputs.disabled = false;
  }
});

async function replayTopUp(conflict) {
  if (!selected || replayButton.disabled) return;
  const {id, key, amount, currency, scenario, broker_fault: brokerFault} = selected;
  const changedAmount = amount < Number(amountInput.max) ? amount + 1 : amount - 1;
  const requestAmount = conflict ? changedAmount : amount;
  replayButton.disabled = conflictButton.disabled = true;
  replayResult.textContent = 'Отправка запроса…';
  try {
    const response = await post(key, requestAmount, currency, scenario, brokerFault);
    const item = await response.json();
    if (selectedId !== id) return;
    if (conflict && response.status === 409 && item.code === 'idempotency_conflict') {
      replayResult.textContent = '409 · Конфликт ключа при изменении суммы. Исходная заявка ' + id;
    } else if (!conflict && response.status === 200 && item.id === id) {
      replayResult.textContent = '200 · Повтор вернул прежнюю заявку ' + id;
    } else {
      replayResult.textContent = response.status + ' · ' + (item.detail || 'Получен неожиданный результат.');
    }
    void refresh();
  } catch {
    if (selectedId === id) replayResult.textContent = 'Не удалось получить ответ от стенда.';
  } finally {
    replayButton.disabled = conflictButton.disabled = false;
  }
}

journalBody.addEventListener('click', event => {
  const button = event.target.closest('button[data-id]');
  if (!button) return;
  selectTopUp(button.dataset.id);
  void loadDetail();
});
replayButton.addEventListener('click', () => replayTopUp(false));
conflictButton.addEventListener('click', () => replayTopUp(true));
void refresh();
window.setInterval(refresh, 2000);
