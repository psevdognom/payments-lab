export const dashboardText = {
    title: 'Payments Lab logs',
    description: 'Filter events by service, severity, payment ID or top-up ID.',
    events: 'Payment and top-up events',
    services: 'Events by service',
    levels: 'Events by severity',
    configured: 'Payments Lab logs dashboard configured.',
};

export const httpError = (path, status, detail) => `${path} returned HTTP ${status}: ${detail}`;
