"""Append observations to the PSP's own ledger, independently of Django."""

import json
import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

from infrastructure.messages import LogText
from payments.flow_codes import FlowOutcome, Operation

log = logging.getLogger(__name__)
ALLOWED = {
    "amount",
    "currency",
    "provider",
    "provider_reference",
    "provider_status",
    "state",
    "posts",
    "debits",
    "asset",
    "network",
    "units",
    "status",
    "confirmations",
    "transfer_id",
    "expires_at",
    "error",
    "scenario",
}


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS flow_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, operation TEXT, identifier TEXT, created TEXT,
            action TEXT, outcome TEXT, data TEXT
        );
        CREATE INDEX IF NOT EXISTS flow_operation ON flow_events(operation, identifier, id);
    """)


def record(
    ledger,
    operation,
    identifier,
    action,
    outcome=FlowOutcome.OK,
    *,
    payload=None,
    **data
):
    try:
        if payload:
            data.update({key: payload[key] for key in ALLOWED if key in payload})
        timestamp = datetime.now(UTC).isoformat()
        with closing(sqlite3.connect(ledger, timeout=0.1)) as db, db:
            db.execute(
                """INSERT INTO flow_events(operation,identifier,created,action,outcome,data)
                          VALUES (?,?,?,?,?,?)""",
                (operation, identifier, timestamp, action, outcome, json.dumps(data)),
            )
    except (sqlite3.Error, ValueError, TypeError):
        log.warning(LogText.PSP_FLOW_UNAVAILABLE)


def read(db, operation, identifier, cursor):
    events = db.execute(
        """SELECT id,created,action,outcome,data FROM flow_events
                           WHERE operation=? AND identifier=? AND id>? ORDER BY id LIMIT 250""",
        (operation, identifier, cursor),
    )
    result = [{**dict(row), "data": json.loads(row["data"])} for row in events]
    callbacks = []
    if operation == Operation.PAYMENTS:
        callbacks = [
            dict(row)
            for row in db.execute(
                "SELECT event_id,remaining,due FROM callbacks WHERE payment_id=? AND remaining>0",
                (identifier,),
            )
        ]
    return {"events": result, "callbacks": callbacks}
