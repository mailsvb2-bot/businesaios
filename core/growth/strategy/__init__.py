from __future__ import annotations

"""AI Growth Strategy primitives.

Small, boring, explicit pieces:
- contracts for goals/signals/hypotheses (legacy experiment read DTO only)
- deterministic scoring
- optional LLM-backed hypothesis generation (strict JSON)
- event_store backlog (append-only) + read helpers
"""
