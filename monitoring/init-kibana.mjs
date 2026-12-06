const url = 'http://kibana:5601';
const headers = {
    Authorization: `Basic ${Buffer.from(`elastic:${process.env.ELASTIC_PASSWORD}`).toString('base64')}`,
    'Content-Type': 'application/json',
    'kbn-xsrf': 'payments-lab-setup',
};

async function post(path, body) {
    const response = await fetch(url + path, { method: 'POST', headers, body: JSON.stringify(body) });
    if (!response.ok) {
        throw new Error(`${path} returned HTTP ${response.status}: ${await response.text()}`);
    }
    return response.json();
}

const dataView = 'payments-lab-logs';
const indexRefName = 'kibanaSavedObjectMeta.searchSourceJSON.index';
const searchSource = {
    searchSourceJSON: JSON.stringify({ indexRefName, query: { query: '', language: 'kuery' }, filter: [] }),
};
const references = [{ name: indexRefName, type: 'index-pattern', id: dataView }];

function breakdown(id, title, field) {
    return {
        id,
        type: 'visualization',
        references,
        attributes: {
            title,
            description: '',
            uiStateJSON: '{}',
            kibanaSavedObjectMeta: searchSource,
            visState: JSON.stringify({
                title,
                type: 'pie',
                params: { type: 'pie', addLegend: true, legendPosition: 'right', addTooltip: true, isDonut: true },
                aggs: [
                    { id: '1', enabled: true, type: 'count', schema: 'metric', params: {} },
                    { id: '2', enabled: true, type: 'terms', schema: 'segment',
                        params: { field, size: 10, order: 'desc', orderBy: '1' } },
                ],
            }),
        },
    };
}

await post('/api/data_views/data_view', {
    override: true,
    data_view: { id: dataView, name: 'Payments Lab logs', title: 'logs-payments-lab', timeFieldName: '@timestamp' },
});

const logs = {
    id: 'payments-log-events',
    type: 'search',
    references,
    attributes: {
        title: 'Payment and top-up events',
        description: '',
        columns: ['service.name', 'log.level', 'event.action', 'payment_id', 'topup_id', 'message'],
        sort: [['@timestamp', 'desc']],
        kibanaSavedObjectMeta: searchSource,
    },
};
const panels = [
    breakdown('payments-log-services', 'Events by service', 'service.name'),
    breakdown('payments-log-levels', 'Events by severity', 'log.level'),
    logs,
];
const dashboard = {
    id: 'payments-lab-observability',
    type: 'dashboard',
    attributes: {
        title: 'Payments Lab logs',
        description: 'Filter events by service, severity, payment ID or top-up ID.',
        timeRestore: false,
        optionsJSON: JSON.stringify({ useMargins: true, hidePanelTitles: false }),
        kibanaSavedObjectMeta: { searchSourceJSON: '{"query":{"language":"kuery","query":""},"filter":[]}' },
        panelsJSON: JSON.stringify(panels.map((panel, index) => {
            const panelIndex = `${index + 1}`;
            const fullWidth = panel.type === 'search';
            return {
                type: panel.type,
                panelIndex,
                panelRefName: `panel_${panelIndex}`,
                embeddableConfig: {},
                gridData: { i: panelIndex, x: fullWidth ? 0 : index * 24, y: fullWidth ? 14 : 0,
                    w: fullWidth ? 48 : 24, h: fullWidth ? 18 : 14 },
            };
        })),
    },
    references: panels.map((panel, index) => ({ name: `panel_${index + 1}`, type: panel.type, id: panel.id })),
};

const result = await post('/api/saved_objects/_bulk_create?overwrite=true', [...panels, dashboard]);
const failures = result.saved_objects.filter(({ error }) => error);
if (failures.length) {
    throw new Error(JSON.stringify(failures));
}
console.log('Payments Lab logs dashboard configured.');
