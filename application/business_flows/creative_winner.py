"""Reviewed creative-winner preview/apply gate (port of donor creative_winner).

Pure: recomputes ``creative_allocation`` over the trial's arms, fingerprints the
exact evidence + policy, and on explicit confirmation returns one local traffic-plan fact only if
the reviewed revision and fingerprint still match. Never touches provider budgets or spend.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

CANON_CREATIVE_WINNER = True


class CreativeWinnerApplyError(RuntimeError):
    """A reviewed optimization can no longer be applied safely."""


# --- creative trial allocation (donor creative_growth_optimizer) -------------------------------
# Advisory only: proposes one bounded 10,000-bps reallocation step; never touches provider budget.
CREATIVE_METRICS = ("bookings", "won")


def creative_allocation(
    arms: list[dict[str, object]], *, running: bool, metric: str = "bookings", min_leads_per_arm: int = 30,
    exploration_floor_bps: int = 1_000, max_shift_bps: int = 1_000,
) -> dict[str, object]:
    """arms: {variant_id, publication_job_id, allocation_bps, leads, bookings, won, scope='variant'}.

    status: ready | not_running | attribution_not_ready | insufficient_data | no_clear_winner |
    exploration_floor_reached. Winner must be separated by non-overlapping 95% Wilson intervals.
    """
    from core.experiments.evaluators.live_canary_statistics import wilson_interval

    if metric not in CREATIVE_METRICS:
        raise ValueError("unsupported creative optimization metric")
    if min_leads_per_arm < 1 or not 1 <= exploration_floor_bps < 5_000 or not 1 <= max_shift_bps <= 5_000:
        raise ValueError("creative optimization bounds invalid")
    out: dict[str, object] = {"metric": metric, "winner_variant_id": "", "evidence": []}
    if not running:
        return {**out, "status": "not_running"}
    if len(arms) < 2 or any(a.get("scope", "variant") != "variant" or not a.get("publication_job_id") for a in arms) \
            or len({a["variant_id"] for a in arms}) != len(arms):
        return {**out, "status": "attribution_not_ready"}
    if any(int(a["leads"]) < min_leads_per_arm for a in arms):  # type: ignore[call-overload]
        return {**out, "status": "insufficient_data"}
    scored = []
    for a in arms:
        n, k = int(a["leads"]), int(a[metric])  # type: ignore[call-overload]
        if not 0 <= k <= n:
            raise ValueError("creative optimization successes must be between zero and leads")
        lo, hi = wilson_interval(k, n)
        scored.append((k / n, max(0.0, lo), min(1.0, hi), str(a["variant_id"]), a))
    scored.sort(key=lambda r: (-r[0], r[3]))
    winner = scored[0]
    if winner[1] <= max(r[2] for r in scored[1:]):
        return {**out, "status": "no_clear_winner"}
    alloc = {str(a["variant_id"]): int(a["allocation_bps"]) for a in arms}  # type: ignore[call-overload]
    if sum(alloc.values()) != 10_000:
        raise ValueError("creative allocation must sum to 10000 bps")
    losers = sorted(scored[1:], key=lambda r: (r[0], r[3]))
    shift = min(max_shift_bps, sum(max(0, alloc[r[3]] - exploration_floor_bps) for r in losers))
    if shift <= 0:
        return {**out, "status": "exploration_floor_reached", "winner_variant_id": winner[3]}
    left = shift
    for r in losers:
        take = min(max(0, alloc[r[3]] - exploration_floor_bps), left)
        alloc[r[3]] -= take
        left -= take
    alloc[winner[3]] += shift - left
    by = {r[3]: r for r in scored}
    ev = [{"variant_id": v, "publication_job_id": by[v][4]["publication_job_id"], "leads": int(by[v][4]["leads"]),  # type: ignore[call-overload]
           "rate": by[v][0], "confidence_low": by[v][1], "confidence_high": by[v][2],
           "current_allocation_bps": int(by[v][4]["allocation_bps"]), "proposed_allocation_bps": alloc[v]}  # type: ignore[call-overload]
          for v in (str(a["variant_id"]) for a in arms)]
    assert sum(e["proposed_allocation_bps"] for e in ev) == 10_000  # type: ignore[misc]
    return {**out, "status": "ready", "winner_variant_id": winner[3], "evidence": ev,
            "allocations": [(e["publication_job_id"], e["proposed_allocation_bps"]) for e in ev]}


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
    rec = creative_allocation(arms, running=bool(trial.get("running")), metric=metric,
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


__all__ = ["CANON_CREATIVE_WINNER", "CreativeWinnerApplyError", "apply", "creative_allocation", "fingerprint", "library", "preview", "owner_image_receipts"]
