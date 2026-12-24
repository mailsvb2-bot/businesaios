"""Read-only reader of a legacy donor database (SQLite file or live PostgreSQL) for one-shot migration."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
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
    # refusals and permissions, then what they refer to
    "clientplatform_sales_contact_suppressions", "clientplatform_event_commercial_consent_events",
    "clientplatform_event_commercial_channel_state", "clientplatform_event_followup_settings",
    "clientplatform_events", "clientplatform_event_sessions", "clientplatform_event_registrations",
    "clientplatform_event_registration_channels", "clientplatform_event_content_preferences", "clientplatform_event_landing_profiles",
    "promotion_campaigns", "commercial_ladders", "commercial_ladder_steps", "programs", "lessons", "enrollments", "lesson_progress",
)
# These routing tables carry credential references. Select only the
# non-secret identity columns needed for the exact cutover join.
PROJECTIONS = {
    "connections": "id,business_id,platform,connection_type,external_account_id,status",
    "messenger_ingress_routes": "id,business_id,connection_id,platform,external_route_id,status",
    "managed_bots": "id,business_id,connection_id,platform,external_bot_id,status",
    "clientplatform_event_landing_profiles": "business_id,event_id,draft_json,published_json,created_at",
}


def _select(table: str, fields: set[str], mark: str, order: str) -> str | None:
    columns = PROJECTIONS.get(table)
    if columns and not set(columns.split(",")) <= fields:
        return None  # legacy schema: never guess or read credentials
    return (f"SELECT {columns or '*'} FROM {table} WHERE business_id={mark}"  # noqa: S608
            + (" AND source_type='business_payment'" if table == "business_outcome_events" else "")
            + (f" ORDER BY {order}" if table == "clientplatform_support_case_audit_events" else ""))


def _plain(value: Any) -> Any:
    """PostgreSQL returns typed values; the mapping reads the ISO text both donor engines store."""
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
    return value.isoformat() if isinstance(value, date) else value


def _read_postgres(dsn: str, business_id: str) -> dict[str, list[dict[str, Any]]]:
    from runtime.platform.postgres_port import PostgresPort

    with PostgresPort(dsn, application_name="businesaios-donor-import") as port:
        port.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        columns: dict[str, list[str]] = {}
        for table, column in port.fetchall("SELECT table_name, column_name FROM information_schema.columns "
                                           "WHERE table_schema=current_schema() ORDER BY table_name, ordinal_position"):
            columns.setdefault(table, []).append(column)
        rows = {}
        for table in TABLES:
            if table in columns and (sql := _select(table, set(columns[table]), "%s", "created_at, ctid")):
                names = PROJECTIONS[table].split(",") if table in PROJECTIONS else columns[table]
                rows[table] = [dict(zip(names, map(_plain, row), strict=True)) for row in port.fetchall(sql, (business_id,))]
        return rows


def read_donor(source: str, business_id: str) -> dict[str, list[dict[str, Any]]]:
    """``source`` is a SQLite path or ``env:NAME`` with a PostgreSQL address: a password never enters the command line."""
    if source.startswith("env:"):
        dsn = os.environ.get(source[4:], "").strip()
        if not dsn.startswith(("postgres://", "postgresql://")):
            raise ValueError("the donor environment variable must hold a PostgreSQL address")
        return _read_postgres(dsn, business_id)
    with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")  # one read snapshot; payment and outcome cannot come from different commits
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        queries = {t: _select(t, {r[1] for r in conn.execute(f"PRAGMA table_info({t})")}, "?", "rowid") for t in TABLES if t in have}
        return {t: [dict(r) for r in conn.execute(sql, (business_id,))] for t, sql in queries.items() if sql}
