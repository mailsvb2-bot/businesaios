"""Read-only reader of a legacy donor SQLite DB for one-shot migration."""

from __future__ import annotations

import sqlite3
from typing import Any

TABLES = (
    "business_offerings",
    "customers",
    "customer_identities",
    "connections",
    "business_offering_prices",
    "booking_slots",
    "business_payments",
    "business_payment_outcome_evidence",
    "business_outcome_events",
    "clientplatform_sales_leads",
    "partner_candidates",
    "business_publications",
    "business_members",
)


def read_donor(path: str, business_id: str) -> dict[str, list[dict[str, Any]]]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN")  # one read snapshot; payment and outcome cannot come from different commits
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # Older donor schemas may not expose verified native connection
        # metadata. Preserve the existing non-native import rather than
        # reading credential references or guessing an account.
        if "connections" in have:
            fields = {r[1] for r in conn.execute("PRAGMA table_info(connections)")}
            if not {"id", "business_id", "platform", "connection_type", "external_account_id", "status"} <= fields:
                have.remove("connections")
        return {
            t: [dict(r) for r in conn.execute(
                f"SELECT {('id,business_id,platform,connection_type,external_account_id,status' if t == 'connections' else '*')} FROM {t} WHERE business_id=?" +  # noqa: S608
                (" AND source_type='business_payment'" if t == "business_outcome_events" else ""), (business_id,))]
            for t in TABLES
            if t in have
        }
    finally:
        conn.close()
