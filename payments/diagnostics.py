from http import HTTPStatus

import requests
from django.conf import settings
from pymongo import timeout
from pymongo.errors import PyMongoError

from .statuses import DiagnosticStatus
from .tasks import audit_client


def psp_record(payment_id):
    try:
        response = requests.get(
            f"{settings.PSP_URL}/charges/{payment_id}",
            timeout=(1, 1.5),
            headers={"X-Lab-Diagnostics": "1"},
            allow_redirects=False,
        )
        if response.status_code == HTTPStatus.NOT_FOUND:
            return DiagnosticStatus.MISSING, None
        if response.status_code != HTTPStatus.OK:
            return DiagnosticStatus.UNAVAILABLE, None
        data = response.json()
        if data["payment_id"] != str(payment_id):
            return DiagnosticStatus.UNAVAILABLE, None
        fields = ("amount", "currency", "scenario", "state", "posts", "debits")
        return DiagnosticStatus.AVAILABLE, {key: data[key] for key in fields}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return DiagnosticStatus.UNAVAILABLE, None


def audit_records(payment_id):
    try:
        with timeout(2):
            documents = (
                audit_client()
                .payments.audit.find(
                    {"payment_id": str(payment_id)},
                    {"state": 1, "reason": 1, "created": 1},
                )
                .sort("_id")
            )
            rows = [
                {
                    "entry_id": doc["_id"],
                    "state": doc.get("state"),
                    "reason": doc.get("reason"),
                    "created": doc.get("created"),
                }
                for doc in documents
            ]
        return (DiagnosticStatus.AVAILABLE if rows else DiagnosticStatus.MISSING), rows
    except PyMongoError:
        return DiagnosticStatus.UNAVAILABLE, []
