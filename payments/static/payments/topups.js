const byId = id => document.getElementById(id);
const readLabels = id => Object.fromEntries(JSON.parse(byId(id).textContent));
const page = byId('topups-page');
const form = byId('topup');
const inputs = byId('topup-inputs');
const buyerSelect = byId('topup-buyer');
const keyInput = byId('topup-key');
const amountInput = byId('topup-amount');
const requestsUrl = page.dataset.api;
const csrf = form.elements.csrfmiddlewaretoken.value;
const scenarios = readLabels('topup-scenarios');
const providers = JSON.parse(byId('topup-providers').textContent);
const cryptoNetworks = JSON.parse(byId('crypto-networks').textContent);
const networkLabels = JSON.parse(byId('crypto-network-labels').textContent);
const brokerFaults = readLabels('topup-broker-faults');
const states = readLabels('topup-states');
const steps = readLabels('topup-step-kinds');
const dateTime = new Intl.DateTimeFormat('ru', {dateStyle: 'short', timeStyle: 'short'});
const clock = new Intl.DateTimeFormat('ru', {timeStyle: 'medium'});
const replayResult = byId('topup-replay-result');
const replayButton = byId('replay-topup');
const conflictButton = byId('conflict-topup');
const journalBody = byId('topup-rows');
const providerSelect = byId('topup-provider');
const cryptoAsset = byId('crypto-asset');
const cryptoNetwork = byId('crypto-network');
const wallet = byId('mock-wallet');
const walletForm = byId('mock-wallet-form');
const walletResult = byId('wallet-result');
const walletSend = byId('send-mock-transfer');
const invoiceStatuses = {
  creating: 'Готовим счёт…',
  awaiting_transfer: 'Ожидаем перевод из тестового кошелька.',
  confirming: 'Перевод обнаружен. Ожидаем подтверждения.',
  confirmed: 'Перевод подтверждён.',
  expired: 'Срок счёта истёк.',
};

const openingParams = new URL(window.location.href).searchParams;
let selectedId = openingParams.get('id');
let selected;
let journalSnapshot;
let detailSnapshot;
let detailRequest = 0;
let scope = 0;
let refreshingScope = null;
let walletReceipt;
let walletRequest;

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

function scopedUrl(path) {
  const url = new URL(path, window.location.origin);
  if (buyerSelect) url.searchParams.set('buyer_id', buyerSelect.value);
  return url;
}

function post(key, {amount, currency, scenario, provider, broker_fault, crypto_asset, crypto_network}) {
  const order = {amount, currency, scenario, provider, broker_fault, crypto_asset, crypto_network};
  if (buyerSelect) order.buyer_id = buyerSelect.value;
  return fetch(requestsUrl, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf, 'Idempotency-Key': key},
    body: JSON.stringify(order),
  });
}

async function loadBalances() {
  const requestScope = scope;
  const status = byId('topup-balance-status');
  try {
    const balances = await get(scopedUrl(page.dataset.balances));
    if (requestScope !== scope) return;
    for (const {currency, available} of balances) {
      byId('balance-' + currency).textContent = money(available, currency);
    }
    if (status.textContent) status.textContent = '';
  } catch {
    if (requestScope === scope) status.textContent = 'Не удалось обновить баланс.';
  }
}

function markSelection() {
  for (const button of journalBody.querySelectorAll('button[data-id]')) {
    button.setAttribute('aria-pressed', String(button.dataset.id === selectedId));
  }
}

function saveSelection() {
  const url = new URL(window.location.href);
  if (selectedId) url.searchParams.set('id', selectedId);
  else url.searchParams.delete('id');
  if (buyerSelect?.value) url.searchParams.set('buyer_id', buyerSelect.value);
  else if (buyerSelect) url.searchParams.delete('buyer_id');
  window.history.replaceState(null, '', url);
}

function clearDetail(message) {
  if (wallet.open) wallet.close();
  walletReceipt = undefined;
  byId('copy-destination-result').textContent = '';
  selected = undefined;
  detailSnapshot = undefined;
  detailRequest += 1;
  byId('topup-detail').hidden = true;
  byId('topup-detail-status').textContent = message;
  byId('selected-id').textContent = '';
  byId('selected-key').textContent = '';
  byId('topup-timeline').replaceChildren();
  replayResult.textContent = '';
}

function selectTopUp(id) {
  if (selectedId === id) return;
  selectedId = id;
  saveSelection();
  clearDetail('Загрузка заявки…');
  markSelection();
}

function scenarioLabel(item) {
  if (item.broker_fault && item.broker_fault !== 'none') return brokerFaults[item.broker_fault];
  if (item.crypto_asset) return 'Тестовый перевод';
  return scenarios[item.scenario];
}

function providerLabel(item) {
  const label = providers[item.provider];
  return item.crypto_asset ? `${label} · ${item.crypto_asset}` : label;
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
  row.insertCell().textContent = providerLabel(item);
  row.insertCell().textContent = scenarioLabel(item);
  const badge = document.createElement('span');
  badge.className = 'topup-state';
  stateBadge(badge, item.state);
  row.insertCell().append(badge);
  return row;
}

async function loadJournal() {
  const requestScope = scope;
  const status = byId('topup-journal-status');
  try {
    const items = await get(scopedUrl(requestsUrl));
    if (requestScope !== scope) return;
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
    if (requestScope === scope) status.textContent = 'Не удалось обновить журнал.';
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

function updateInvoiceCountdown() {
  const invoice = selected?.crypto_invoice;
  const waiting = invoice?.status === 'awaiting_transfer';
  const remaining = waiting ? Math.max(0, Math.ceil((Date.parse(invoice.expires_at) - Date.now()) / 1000)) : 0;
  const expiry = byId('crypto-expiry');
  expiry.hidden = !waiting;
  if (waiting) {
    const seconds = String(remaining % 60).padStart(2, '0');
    const label = remaining ? `До истечения ${Math.floor(remaining / 60)}:${seconds}` : 'Срок счёта истёк. Ожидаем сверку.';
    if (expiry.textContent !== label) expiry.textContent = label;
  }
  byId('open-mock-wallet').hidden = !remaining || walletReceipt?.id === selectedId;
}

function renderInvoice(invoice) {
  byId('crypto-invoice').hidden = !invoice;
  if (!invoice) return;
  byId('crypto-invoice-status').textContent = invoiceStatuses[invoice.status];
  byId('crypto-invoice-address').hidden = !invoice.destination;
  byId('crypto-invoice-amount').textContent = `${invoice.amount} ${invoice.asset}`;
  byId('crypto-invoice-network').textContent = networkLabels[invoice.network];
  byId('crypto-invoice-destination').value = invoice.destination || '';
  byId('crypto-confirmations').textContent = `Подтверждения ${invoice.confirmations} / ${invoice.required_confirmations}`;
  const transfer = byId('crypto-transfer-reference');
  const transferId = invoice.transfer_id || (walletReceipt?.id === selectedId && walletReceipt.transferId);
  transfer.hidden = !transferId;
  transfer.textContent = transferId ? `ID перевода ${transferId}` : '';
  updateInvoiceCountdown();
}

function renderDetail(item) {
  byId('selected-amount').textContent = money(item.amount, item.currency);
  stateBadge(byId('selected-state'), item.state);
  byId('selected-provider').textContent = providerLabel(item);
  byId('selected-scenario').textContent = scenarioLabel(item);
  byId('selected-id').textContent = item.id;
  byId('selected-key').textContent = item.key;
  byId('topup-timeline').replaceChildren(...item.history.map(timelineStep));
  byId('topup-legacy-reason').textContent = item.history.length ? '' : item.reason;
  renderInvoice(item.crypto_invoice);
  const result = byId('topup-run-result');
  if (result) {
    result.hidden = Boolean(item.crypto_invoice && item.state !== 'succeeded');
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
    const item = await get(scopedUrl(requestsUrl + encodeURIComponent(id) + '/'));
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
  const requestScope = scope;
  if (refreshingScope === requestScope || (buyerSelect && !buyerSelect.value)) return;
  refreshingScope = requestScope;
  try {
    await Promise.all([loadJournal(), loadBalances()]);
    if (requestScope === scope) await loadDetail();
  } finally {
    if (refreshingScope === requestScope) refreshingScope = null;
  }
}

function setPosting(posting) {
  inputs.disabled = posting || Boolean(buyerSelect && !buyerSelect.value);
  replayButton.disabled = conflictButton.disabled = posting;
  if (buyerSelect) buyerSelect.disabled = posting || buyerSelect.options.length === 1;
}

function updateCryptoNetworks() {
  cryptoNetwork.replaceChildren(...cryptoNetworks[cryptoAsset.value].map(code => new Option(networkLabels[code], code)));
}

function updateProviderOptions() {
  const enabled = providerSelect.value === 'crypto';
  byId('crypto-options').hidden = byId('crypto-options').disabled = !enabled;
  byId('topup-cases').hidden = byId('topup-cases').disabled = enabled;
}

providerSelect.addEventListener('change', updateProviderOptions);
cryptoAsset.addEventListener('change', updateCryptoNetworks);
updateCryptoNetworks();
updateProviderOptions();

if (buyerSelect) {
  buyerSelect.value = openingParams.get('buyer_id') || '';
  if (!buyerSelect.value) {
    buyerSelect.value = '';
    selectedId = null;
    saveSelection();
  }
  setPosting(false);
  buyerSelect.addEventListener('change', () => {
    scope += 1;
    selectedId = null;
    journalSnapshot = undefined;
    saveSelection();
    const empty = 'Выберите покупателя.';
    clearDetail(buyerSelect.value ? 'Создайте пополнение или выберите его в журнале.' : empty);
    journalBody.replaceChildren();
    byId('topup-journal').hidden = true;
    byId('topup-journal-status').textContent = buyerSelect.value ? 'Загрузка журнала…' : empty;
    byId('topup-balance-status').textContent = buyerSelect.value ? 'Загрузка баланса…' : empty;
    for (const balance of page.querySelectorAll('.topup-balances-grid strong')) balance.textContent = '—';
    keyInput.value = crypto.randomUUID();
    byId('topup-result').textContent = '';
    setPosting(false);
    void refresh();
  });
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (inputs.disabled) return;
  const {currency, scenario = 'success', provider, crypto_asset, crypto_network} = Object.fromEntries(new FormData(form));
  const brokerFault = provider === 'crypto' ? 'none' : form.querySelector('input[name="scenario"]:checked').dataset.brokerFault;
  const status = byId('topup-result');
  setPosting(true);
  status.textContent = 'Отправка заявки…';
  try {
    const response = await post(keyInput.value, {
      amount: amountInput.valueAsNumber, currency, scenario, provider, broker_fault: brokerFault, crypto_asset, crypto_network,
    });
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
    setPosting(false);
  }
});

async function replayTopUp(conflict) {
  if (!selected || replayButton.disabled) return;
  const {id, key, amount} = selected;
  const changedAmount = amount < Number(amountInput.max) ? amount + 1 : amount - 1;
  const requestAmount = conflict ? changedAmount : amount;
  setPosting(true);
  replayResult.textContent = 'Отправка запроса…';
  try {
    const response = await post(key, {...selected, amount: requestAmount});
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
    setPosting(false);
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

byId('copy-destination').addEventListener('click', async () => {
  const field = byId('crypto-invoice-destination');
  const status = byId('copy-destination-result');
  const id = selectedId;
  try {
    await navigator.clipboard.writeText(field.value);
    if (selectedId === id) status.textContent = 'Тестовый адрес скопирован.';
  } catch {
    if (selectedId !== id) return;
    field.select();
    status.textContent = 'Скопируйте выделенный адрес.';
  }
});

byId('open-mock-wallet').addEventListener('click', () => {
  const invoice = selected?.crypto_invoice;
  if (invoice?.status !== 'awaiting_transfer' || walletRequest || walletReceipt?.id === selectedId) return;
  byId('wallet-destination').value = invoice.destination;
  byId('wallet-asset').value = invoice.asset;
  byId('wallet-network').value = invoice.network;
  byId('wallet-amount').value = invoice.amount;
  walletResult.textContent = '';
  walletSend.disabled = false;
  wallet.showModal();
});
byId('close-mock-wallet').addEventListener('click', () => wallet.close());

walletForm.addEventListener('submit', async event => {
  event.preventDefault();
  if (walletRequest || selected?.crypto_invoice?.status !== 'awaiting_transfer' || walletReceipt?.id === selectedId) return;
  const request = {id: selectedId, scope};
  walletRequest = request;
  walletSend.disabled = true;
  walletResult.textContent = 'Отправляем тестовый перевод…';
  const transfer = {
    asset: byId('wallet-asset').value, network: byId('wallet-network').value,
    destination: byId('wallet-destination').value, amount: byId('wallet-amount').value,
  };
  try {
    const response = await fetch(scopedUrl(`${requestsUrl}${encodeURIComponent(request.id)}/simulate-transfer/`), {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(transfer),
    });
    const data = await response.json();
    if (request.id !== selectedId || request.scope !== scope) return;
    if (!response.ok) {
      walletResult.textContent = data.detail || data.amount?.[0] || 'Проверьте реквизиты перевода.';
      return;
    }
    walletReceipt = {id: request.id, transferId: data.transfer_id};
    walletResult.textContent = `Перевод отправлен · ${data.transfer_id}`;
    renderInvoice(selected.crypto_invoice);
    void refresh();
  } catch {
    if (request.id === selectedId && request.scope === scope) {
      walletResult.textContent = 'Ответ потерян. Повторите перевод с теми же реквизитами.';
    }
  } finally {
    walletRequest = undefined;
    walletSend.disabled = walletReceipt?.id === selectedId;
  }
});

void refresh();
window.setInterval(refresh, 2000);
window.setInterval(updateInvoiceCountdown, 1000);
