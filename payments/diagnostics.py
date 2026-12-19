import requests
from django.conf import settings
from pymongo import timeout
from pymongo.errors import PyMongoError

from .tasks import audit_client


def psp_record(payment_id):
    try:
        response = requests.get(f"{settings.PSP_URL}/charges/{payment_id}", timeout=(1, 1.5),
                                headers={"X-Lab-Diagnostics": "1"}, allow_redirects=False)
        if response.status_code == 404:
            return "missing", None
        if response.status_code != 200:
            return "unavailable", None
        data = response.json()
        if data["payment_id"] != str(payment_id):
            return "unavailable", None
        return "available", {key: data[key] for key in ("amount", "currency", "scenario", "state", "posts", "debits")}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return "unavailable", None


def audit_records(payment_id):
    try:
        with timeout(2):
            documents = audit_client().payments.audit.find(
                {"payment_id": str(payment_id)}, {"state": 1, "reason": 1, "created": 1},
            ).sort("_id")
            rows = [{"entry_id": doc["_id"], "state": doc.get("state"), "reason": doc.get("reason"),
                     "created": doc.get("created")} for doc in documents]
        return ("available" if rows else "missing"), rows
    except PyMongoError:
        return "unavailable", []
