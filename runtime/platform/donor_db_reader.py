"""Read-only reader of a legacy donor SQLite DB for one-shot migration."""

from __future__ import annotations

import sqlite3
from typing import Any

TABLES = (
    "business_offerings",
    "customers",
    "customer_identities",
    "connections",
    "messenger_ingress_routes",
    "managed_bots",
    "business_offering_prices",
    "booking_slots",
    "business_payments",
    "business_payment_outcome_evidence",
    "business_outcome_events",
    "clientplatform_sales_leads",
    "partner_candidates",
    "business_publications",
    "business_members",
    "clientplatform_support_cases",
    "clientplatform_support_case_audit_events",
)


def read_donor(path: str, business_id: str) -> dict[str, list[dict[str, Any]]]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN")  # one read snapshot; payment and outcome cannot come from different commits
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # These routing tables carry credential references. Select only the
        # non-secret identity columns needed for the exact cutover join.
        projections = {
            "connections": "id,business_id,platform,connection_type,external_account_id,status",
            "messenger_ingress_routes": "id,business_id,connection_id,platform,external_route_id,status",
            "managed_bots": "id,business_id,connection_id,platform,external_bot_id,status",
        }
        for table, columns in projections.items():
            if table in have:
                fields = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                if not set(columns.split(",")) <= fields:
                    have.remove(table)  # legacy schema: never guess or read credentials
        return {
            t: [dict(r) for r in conn.execute(
                f"SELECT {projections.get(t, '*')} FROM {t} WHERE business_id=?" +  # noqa: S608
                (" AND source_type='business_payment'" if t == "business_outcome_events" else "") +
                (" ORDER BY rowid" if t == "clientplatform_support_case_audit_events" else ""), (business_id,))]
            for t in TABLES
            if t in have
        }
    finally:
        conn.close()
