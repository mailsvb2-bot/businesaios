"""Reviewed creative-winner preview/apply gate (port of donor creative_winner).

Pure: recomputes ``yandex_growth.creative_allocation`` over the trial's arms, fingerprints the
exact evidence + policy, and on explicit confirmation returns one local traffic-plan fact only if
the reviewed revision and fingerprint still match. Never touches provider budgets or spend.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from application.business_flows import yandex_growth as yg

CANON_CREATIVE_WINNER = True


class CreativeWinnerApplyError(RuntimeError):
    """A reviewed optimization can no longer be applied safely."""


def fingerprint(*, trial_id: str, revision: int, date_from: str, date_to: str, arms: list[dict[str, Any]],
                rec: dict[str, Any], min_leads_per_arm: int, exploration_floor_bps: int, max_shift_bps: int) -> str:
    metric = str(rec["metric"])
    succ = {str(a["variant_id"]): int(a[metric]) for a in arms}
    payload = {
        "trial_id": trial_id, "revision": int(revision), "date_from": date_from, "date_to": date_to,
        "metric": metric, "status": rec["status"], "winner_variant_id": rec.get("winner_variant_id") or "",
        "variants": [{"variant_id": str(a["variant_id"]), "publication_job_id": str(a.get("publication_job_id") or ""),
                      "scope": str(a.get("scope", "variant")), "leads": int(a["leads"]),
                      "bookings": int(a["bookings"]), "won": int(a["won"])} for a in arms],
        "evidence": [{"variant_id": e["variant_id"], "publication_job_id": e["publication_job_id"],
                      "leads": e["leads"], "successes": succ.get(str(e["variant_id"]), 0),
                      "current_allocation_bps": e["current_allocation_bps"],
                      "proposed_allocation_bps": e["proposed_allocation_bps"]} for e in rec.get("evidence") or []],
        "policy": {"min_leads_per_arm": int(min_leads_per_arm), "exploration_floor_bps": int(exploration_floor_bps),
                   "max_shift_bps": int(max_shift_bps)},
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def preview(trial: dict[str, Any], *, metric: str = "bookings", min_leads_per_arm: int = 30,
            exploration_floor_bps: int = 1_000, max_shift_bps: int = 1_000) -> dict[str, Any]:
    """trial: {trial_id, revision, running, date_from, date_to, arms:[creative_allocation arm]}."""
    arms = list(trial["arms"])
    rec = yg.creative_allocation(arms, running=bool(trial.get("running")), metric=metric,
                                 min_leads_per_arm=min_leads_per_arm,
                                 exploration_floor_bps=exploration_floor_bps, max_shift_bps=max_shift_bps)
    fp = fingerprint(trial_id=str(trial["trial_id"]), revision=int(trial["revision"]),
                     date_from=str(trial["date_from"]), date_to=str(trial["date_to"]), arms=arms, rec=rec,
                     min_leads_per_arm=min_leads_per_arm, exploration_floor_bps=exploration_floor_bps,
                     max_shift_bps=max_shift_bps)
    return {"trial_id": str(trial["trial_id"]), "revision": int(trial["revision"]), "recommendation": rec,
            "fingerprint": fp, "date_from": str(trial["date_from"]), "date_to": str(trial["date_to"])}


def apply(trial: dict[str, Any], *, expected_revision: int, expected_fingerprint: str, confirmed: bool,
          **policy: Any) -> dict[str, Any]:
    """Recompute, verify reviewed identity, return the CAS plan-update fact (revision+1)."""
    if confirmed is not True:
        raise CreativeWinnerApplyError("creative winner requires explicit confirmation")
    pv = preview(trial, **policy)
    if int(expected_revision) != pv["revision"]:
        raise CreativeWinnerApplyError("creative winner recommendation is stale")
    if not hmac.compare_digest(str(expected_fingerprint or ""), pv["fingerprint"]):
        raise CreativeWinnerApplyError("creative winner evidence changed")
    rec = pv["recommendation"]
    if rec["status"] != "ready":
        raise CreativeWinnerApplyError("creative winner recommendation is not actionable")
    return {"step": "creative_plan_applied", "trial_id": pv["trial_id"], "expected_revision": pv["revision"],
            "revision": pv["revision"] + 1, "winner_variant_id": rec["winner_variant_id"],
            "allocations": [[str(j), int(b)] for j, b in rec["allocations"]], "fingerprint": pv["fingerprint"]}


def library(*, visual_facts: list[dict[str, Any]], trial_facts: list[dict[str, Any]]) -> dict[str, Any]:
    """P2-46: read-only creative library over the existing canonical facts.

    Generated visuals (``visual_creatives`` replay) and creative trials with their recomputed winner
    preview. Never exposes local file paths, never applies a winner (apply stays the reviewed CAS
    path with the fingerprint) and never touches provider budgets.
    """
    from application.business_flows import creative_trials as ct
    from application.business_flows import visual_creatives as vc

    visuals = [{"creative_key": str(g.get("payload_key") or ""), "title_key": str(g.get("key") or ""),
                "style": str(g.get("style") or ""), "format": str(g.get("fmt") or ""), "size_bytes": int(g.get("size") or 0),
                "status": "generated"} for g in vc.replay(visual_facts).generated.values()]
    trials = []
    for trial in ct.replay(trial_facts).values():
        try:
            pv = preview(trial)
        except (KeyError, TypeError, ValueError):
            trials.append({"trial_id": trial["trial_id"], "status": "invalid_evidence"})
            continue
        rec = pv["recommendation"]
        trials.append({"trial_id": pv["trial_id"], "revision": pv["revision"], "date_from": pv["date_from"], "date_to": pv["date_to"],
                       "status": str(rec["status"]), "winner_variant_id": rec.get("winner_variant_id") or None,
                       "fingerprint": pv["fingerprint"], "variants": [str(a.get("variant_id")) for a in trial.get("arms") or []],
                       "applied_winner": trial.get("winner_variant_id") or None})
    visuals.sort(key=lambda v: v["creative_key"])
    trials.sort(key=lambda t: t["trial_id"])
    return {"visuals": visuals, "trials": trials, "apply_requires_review": True, "spend_authorized": False}


def owner_image_receipts(visual_facts, member):
    """Existing generation facts are the owner; never resolve a raw job ID from a user."""
    from application.business_flows import event_series as es
    from application.business_flows import visual_creatives as vc

    return {r.id: r for r in vc.gen_replay(es.expand(visual_facts)).values()
            if r.member_id == member and r.source_job_id and r.status in {"succeeded", "delivered"}}


__all__ = ["CANON_CREATIVE_WINNER", "CreativeWinnerApplyError", "apply", "fingerprint", "library", "preview", "owner_image_receipts"]
