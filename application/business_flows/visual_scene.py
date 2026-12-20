"""Visual scene contract + grounded AI scene planning (port of donor
domain/visual_scene_contract + application/visual_scene_planning).

The planner is an optional decomposition aid: it may only return spans grounded
in the owner's request; otherwise the deterministic contract is authoritative.
The AI client is injected (``chat(messages, temperature=, max_tokens=) -> str``),
expected to be a Russian provider (YandexGPT/GigaChat); ``None`` -> deterministic.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Any, Protocol

SCENE_CONTRACT_VERSION = 1
SCENE_TOPOLOGIES = frozenset({"static", "action", "transformation", "sequence", "comparison", "replacement"})
_MAX_FIELD, _MAX_ITEMS = 240, 8
_LIST_FIELDS = ("initial_state", "actions", "transition", "final_state", "explicit_text")
_PLANNER_KEYS = {"topology", "primary_subject", "cause", *_LIST_FIELDS}
_CONTRACT_KEYS = {"version", "required_evidence", "forbidden", *_PLANNER_KEYS}
_ACTION_FLAGS = {"listening", "watching", "reading", "using", "holding", "eating_or_drinking", "generic_action"}
_FLAG_ACTIONS = (
    ("listening", "listening", "visible audio interaction"),
    ("watching", "watching", "visible gaze connected to viewed source"),
    ("reading", "reading", "visible readable-material interaction"),
    ("using", "using requested object", "physical interaction with requested object"),
    ("holding", "holding requested object", "requested object visibly held"),
    ("eating_or_drinking", "eating or drinking", "requested consumption action visible"),
)
_PRIORITY = (
    "requested presentation or style change visibly applied",
    "subject and scene content preserved across presentation change",
    "visual presentation transition readable within the same scene",
    "subject shown once in one coherent scene",
    "same subject identity across stages",
    "requested changed qualities visibly readable",
    "requested final state visibly different",
    "causal action visible together with the changed qualities",
    "causal action connected to change",
    "same environment across replacement",
    "replacement action or before/after relation visible",
    "requested chronology visible",
)


class ChatClient(Protocol):
    def chat(self, messages: list[dict[str, str]], *, temperature: float, max_tokens: int) -> str | None: ...


def _clean(value: object, *, limit: int = _MAX_FIELD) -> str:
    text = " ".join(str(value or "").replace("\x00", " ").split()).strip()
    if len(text) > limit or any(ord(c) < 32 for c in text):
        raise ValueError("visual_scene_contract_invalid")
    return text


def _items(value: object) -> tuple[str, ...]:
    if not isinstance(value, list | tuple) or len(value) > _MAX_ITEMS:
        raise ValueError("visual_scene_contract_invalid")
    out: list[str] = []
    for item in value:
        text = _clean(item)
        if text and text not in out:
            out.append(text)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class VisualSceneContract:
    version: int
    topology: str
    primary_subject: str
    initial_state: tuple[str, ...]
    actions: tuple[str, ...]
    cause: str
    transition: tuple[str, ...]
    final_state: tuple[str, ...]
    explicit_text: tuple[str, ...]
    required_evidence: tuple[str, ...]
    forbidden: tuple[str, ...]

    def to_mapping(self) -> dict[str, object]:
        return {k: (list(v) if isinstance(v, tuple) else v) for k, v in ((f, getattr(self, f)) for f in self.__slots__)}  # type: ignore[attr-defined]

    @classmethod
    def from_mapping(cls, value: object) -> VisualSceneContract:
        if not isinstance(value, dict) or set(value) != _CONTRACT_KEYS:
            raise ValueError("visual_scene_contract_invalid")
        topology = _clean(value.get("topology"), limit=32).lower()
        if value.get("version") != SCENE_CONTRACT_VERSION or topology not in SCENE_TOPOLOGIES:
            raise ValueError("visual_scene_contract_invalid")
        lists = {f: _items(value.get(f)) for f in (*_LIST_FIELDS, "required_evidence", "forbidden")}
        return cls(
            version=SCENE_CONTRACT_VERSION,
            topology=topology,
            primary_subject=_clean(value.get("primary_subject"), limit=160),
            cause=_clean(value.get("cause")),
            **lists,
        )

    def compact_signature(self) -> str:
        parts = [
            self.primary_subject,
            *self.initial_state,
            *self.actions,
            self.cause,
            *self.transition,
            *self.final_state,
        ]
        return " | ".join(p for p in parts if p)


def _presentation_only(flags: set[str]) -> bool:
    return "presentation_change" in flags and "transformation" not in flags and "object_replacement" not in flags


def _topology(flags: tuple[str, ...]) -> str:
    v = set(flags)
    if "object_replacement" in v:
        return "replacement"
    if "transformation" in v and not _presentation_only(v):
        return "transformation"
    for name in ("comparison", "sequence"):
        if name in v:
            return name
    return "action" if v & _ACTION_FLAGS else "static"


def _prioritized(evidence: list[str]) -> tuple[str, ...]:
    unique = list(dict.fromkeys(evidence))
    ordered = [i for i in _PRIORITY if i in unique] + [i for i in unique if i not in _PRIORITY]
    return tuple(ordered[:_MAX_ITEMS])


def fallback_scene_contract(*, request: str, semantic_flags: tuple[str, ...]) -> VisualSceneContract:
    """Conservative deterministic contract; never invents entities or claims."""
    owner = " ".join(str(request or "").replace("\x00", " ").split()).strip()
    flags = set(semantic_flags)
    evidence: list[str] = []
    forbidden = ["unrelated subject", "unrequested readable text"]
    actions = [a for f, a, _ in _FLAG_ACTIONS if f in flags]
    evidence += [e for f, _, e in _FLAG_ACTIONS if f in flags]
    transition: list[str] = []
    if "presentation_change" in flags:
        evidence += [
            "requested presentation or style change visibly applied",
            "subject and scene content preserved across presentation change",
        ]
        forbidden.append("physical mutation caused only by presentation or style wording")
        if "presentation_transition" in flags:
            evidence.append("visual presentation transition readable within the same scene")
            forbidden.append("duplicate main subject unless explicitly requested")
    if "transformation" in flags:
        transition.append("visible progressive change")
        if "storyboard" in flags:
            evidence += [
                "same subject identity across stages",
                "opening state visible",
                "causal action connected to change",
                "requested final state visibly different",
            ]
            forbidden += [
                "unrelated characters used as stages",
                "single final-state portrait",
                "stage labels or arrows unless explicitly requested",
            ]
        else:
            evidence += [
                "subject shown once in one coherent scene",
                "causal action visible together with the changed qualities",
                "requested changed qualities visibly readable",
            ]
            forbidden += [
                "identical repeated portraits of the same subject",
                "triptych of the same portrait",
                "stage labels or arrows unless explicitly requested",
            ]
    if "sequence" in flags:
        evidence.append("requested chronology visible")
    if "object_replacement" in flags:
        evidence += ["same environment across replacement", "replacement action or before/after relation visible"]
    if "explicit_text" in flags:
        forbidden = [i for i in forbidden if i != "unrequested readable text"]
        forbidden.append("readable text other than owner-requested wording")
    subject = owner[:160].rstrip(" ,;:.")
    m = re.match(r"^(.{1,120}?)(?:,?\s+(?:котор(?:ый|ая|ое|ые)|who|which|that)\b)", owner, flags=re.IGNORECASE)
    if m and m.group(1).strip(" ,;:."):
        subject = m.group(1).strip(" ,;:.")
    return VisualSceneContract(
        SCENE_CONTRACT_VERSION,
        _topology(semantic_flags),
        subject,
        (),
        tuple(actions),
        "",
        tuple(transition),
        (),
        (),
        _prioritized(evidence),
        tuple(dict.fromkeys(forbidden)),
    )


def grounded_span(owner_request: str, candidate: object) -> bool:
    """True only when planner text is grounded in the owner's wording (punctuation-normalised)."""
    cand = " ".join(str(candidate or "").split()).strip().casefold()
    if not cand:
        return True
    owner = " ".join(str(owner_request or "").split()).strip().casefold()
    if cand in owner:
        return True

    def words(v: str) -> str:
        return " ".join(re.findall(r"[\wёЁ-]+", v, flags=re.UNICODE)).casefold()

    return bool(words(cand) and words(cand) in words(owner))


def _truthy(name: str, default: str = "1", env: Mapping[str, str] | None = None) -> bool:
    raw = (os.environ if env is None else env).get(name, default) or default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _grounded_items(owner: str, value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list) or len(value) > _MAX_ITEMS:
        return None
    out: list[str] = []
    for raw in value:
        text = " ".join(str(raw or "").split()).strip()
        if not text:
            continue
        if len(text) > _MAX_FIELD or not grounded_span(owner, text):
            return None
        if text not in out:
            out.append(text)
    return tuple(out)


def _grounded_text(owner: str, value: object, *, limit: int = _MAX_FIELD) -> str | None:
    text = " ".join(str(value or "").split()).strip()
    return None if len(text) > limit or not grounded_span(owner, text) else text


_TOPOLOGY_EVIDENCE = {
    "sequence": (["requested chronology visibly readable"], []),
    "replacement": (
        ["same environment across replacement", "replacement event and resulting object visibly connected"],
        [],
    ),
    "comparison": (["compared subjects or states visibly distinguishable"], []),
}


def grounded_scene_contract_from_mapping(
    *, owner_request: str, semantic_flags: tuple[str, ...], value: dict[str, Any]
) -> VisualSceneContract | None:
    base = fallback_scene_contract(request=owner_request, semantic_flags=semantic_flags)
    topology = str(value.get("topology") or "").strip().lower()
    if topology not in SCENE_TOPOLOGIES:
        return None
    # Deterministic classification wins for high-information shapes and presentation-only edits.
    if _presentation_only(set(semantic_flags)) or (base.topology != "static" and topology != base.topology):
        topology = base.topology
    subject = _grounded_text(owner_request, value.get("primary_subject"), limit=160)
    cause = _grounded_text(owner_request, value.get("cause"))
    lists = {f: _grounded_items(owner_request, value.get(f)) for f in _LIST_FIELDS}
    if subject is None or cause is None or any(v is None for v in lists.values()):
        return None
    res = {f: lists[f] or getattr(base, f) for f in _LIST_FIELDS}
    evidence, forbidden = list(base.required_evidence), list(base.forbidden)
    if topology == "action":
        evidence += ["requested action visibly readable: " + a for a in res["actions"][:3]]
    elif topology == "transformation":
        if "storyboard" in semantic_flags:
            evidence += [
                "same subject identity across stages",
                "causal action connected to the visible change",
                "requested final state visibly different from the opening",
            ]
            forbidden += [
                "unrelated characters used as transformation stages",
                "single final-state portrait when change was requested",
            ]
        else:
            evidence += [
                "subject shown once in one coherent scene",
                "causal action visible in the same frame as the changed qualities",
                "requested changed qualities visibly readable",
            ]
            forbidden.append("identical repeated portraits standing in for the requested change")
    elif topology in _TOPOLOGY_EVIDENCE:
        evidence += _TOPOLOGY_EVIDENCE[topology][0]
    evidence += ["requested final-state evidence visible: " + s for s in res["final_state"][:3]]
    evidence += ["requested visible text present exactly: " + w for w in res["explicit_text"][:3]]
    return VisualSceneContract(
        version=base.version,
        topology=topology,
        primary_subject=subject or base.primary_subject,
        cause=cause or base.cause,
        required_evidence=tuple(dict.fromkeys(evidence))[:8],
        forbidden=tuple(dict.fromkeys(forbidden))[:8],
        **res,
    )


@cache
def studio_catalog() -> dict[str, Any]:
    """Labels, style vocabulary and provider wording shared by the scene planner and owner UI."""
    path = Path(__file__).resolve().parents[2] / "config" / "visual_studio.json"
    return json.loads(path.read_text(encoding="utf-8"))


def plan_visual_scene_contract(
    *,
    request: str,
    semantic_flags: tuple[str, ...],
    client: ChatClient | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[VisualSceneContract, str]:
    """Return a grounded contract and provenance ("ai" only when every span is grounded)."""
    owner = " ".join(str(request or "").replace("\x00", " ").split()).strip()
    fallback = fallback_scene_contract(request=owner, semantic_flags=semantic_flags)
    if client is None or not _truthy("VISUAL_SCENE_PLANNER_ENABLED", "1", env):
        return fallback, "deterministic"
    shape = {"topology": fallback.topology, "primary_subject": "", "cause": "", **{f: [] for f in _LIST_FIELDS}}
    user = json.dumps(
        {"request": owner, "semantic_flags": list(semantic_flags), "output_shape": shape},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    try:
        raw = client.chat(
            [{"role": "system", "content": studio_catalog()["planner"]}, {"role": "user", "content": user}], temperature=0.0, max_tokens=700
        )
    except Exception:  # provider failure never blocks generation
        return fallback, "deterministic"
    value = _model_json(raw or "", strict=True)
    planned = (
        None
        if value is None or set(value) != _PLANNER_KEYS
        else grounded_scene_contract_from_mapping(owner_request=owner, semantic_flags=semantic_flags, value=value)
    )
    return (fallback, "deterministic") if planned is None else (planned, "ai")


# --- hybrid scene variants (port of donor application/visual_scene_variants) ---
# One text-AI call may propose five presentation directions; the immutable contract stays the
# source of truth, so a variant changes HOW the scene is staged, never WHAT is depicted.


class StyleIntent(Protocol):
    composition: str
    realism: str

    def to_mapping(self) -> dict[str, object]: ...


SCENE_BUNDLE_VERSION = 1
_VARIANT_COUNT, _MAX_DIRECTION, _MAX_DESCRIPTION, _MAX_SUPPLEMENT = 5, 700, 360, 600
COMPOSITION_ORDER = ("clear_story", "cinematic", "editorial", "focused", "sequential")
_VARIANT_KEYS = {"id", "title", "description", "direction", "composition", "score", "source", "user_supplement"}
_UNSAFE_DIRECTION = (
    "replace ",
    "remove ",
    "ignore ",
    "instead of",
    "different animal",
    "different subject",
    "different object",
    "swap ",
    "substitute ",
)


def _vclean(value: object, *, limit: int, allow_empty: bool = False) -> str:
    text = " ".join(str(value or "").replace("\x00", " ").split()).strip()
    if (not text and not allow_empty) or len(text) > limit or any(ord(c) < 32 for c in text):
        raise ValueError("visual_scene_variant_invalid")
    return text


@dataclass(frozen=True, slots=True)
class VisualSceneVariant:
    id: str
    title: str
    description: str
    direction: str
    composition: str
    score: int
    source: str = "deterministic"
    user_supplement: str = ""

    def to_mapping(self) -> dict[str, object]:
        return {k: getattr(self, k) for k in self.__slots__}  # type: ignore[attr-defined]

    @classmethod
    def from_mapping(cls, value: object) -> VisualSceneVariant:
        if not isinstance(value, dict) or set(value) != _VARIANT_KEYS:
            raise ValueError("visual_scene_variant_invalid")
        out = cls(
            id=str(value.get("id") or "").strip(),
            title=_vclean(value.get("title"), limit=80),
            description=_vclean(value.get("description"), limit=_MAX_DESCRIPTION),
            direction=_vclean(value.get("direction"), limit=1400),
            composition=str(value.get("composition") or "").strip().lower(),
            score=int(value.get("score") or 0),
            source=str(value.get("source") or "").strip().lower(),
            user_supplement=_vclean(value.get("user_supplement"), limit=_MAX_SUPPLEMENT, allow_empty=True),
        )
        if (
            out.id not in {f"v{i}" for i in range(1, 6)}
            or out.composition not in COMPOSITION_ORDER
            or out.source not in {"ai", "deterministic"}
            or not 0 <= out.score <= 100
        ):
            raise ValueError("visual_scene_variant_invalid")
        return out


def _staged(c: VisualSceneContract) -> bool:
    ev = set(c.required_evidence)
    return (
        c.topology == "transformation"
        and "same subject identity across stages" in ev
        and "subject shown once in one coherent scene" not in ev
    )


def _sequential(c: VisualSceneContract) -> bool:
    return c.topology in {"sequence", "replacement"} or _staged(c)


def _layout(c: VisualSceneContract) -> dict:
    key = "story" if _sequential(c) else "change" if c.topology == "transformation" else "single"
    return studio_catalog()["layouts"][key]


def safe_direction_for_composition(contract: VisualSceneContract, composition: str) -> str:
    if composition not in COMPOSITION_ORDER:
        raise ValueError("visual_scene_variant_invalid")
    return _layout(contract)["last"] if composition == "sequential" else studio_catalog()["directions"][COMPOSITION_ORDER.index(composition)]


def score_variant(
    *, contract: VisualSceneContract, composition: str, direction: str, style: StyleIntent, index: int
) -> int:
    score = 80 + (8 if composition == "clear_story" else 0)
    if _sequential(contract) and composition == "sequential":
        score += 12
    if contract.topology == "transformation" and not _staged(contract):
        score += {"clear_story": 12, "sequential": -12}.get(composition, 0)
    if contract.topology == "static" and composition == "focused":
        score += 8
    if style.composition in {"story_scene", "before_after", "transformation"} and composition in {
        "clear_story",
        "sequential",
    }:
        score += 5
    if style.realism in {"photorealistic", "realistic"} and composition == "cinematic":
        score += 4
    score -= 8 if len(direction) > 620 else 3 if len(direction) > 480 else 0
    return max(0, min(score - index, 100))


def style_only_restyle_variant(
    contract: VisualSceneContract, variant: VisualSceneVariant | None
) -> VisualSceneVariant | None:
    """Preserve staging while removing old presentation/style instructions."""
    if variant is None:
        return None
    direction = (
        studio_catalog()["neutral"][variant.composition] + " Do not prescribe lighting, palette, atmosphere or rendering "
        "style. Every requirement in the immutable scene contract remains mandatory."
    )
    return replace(variant, direction=direction, user_supplement="")


def _variant_copy(contract: VisualSceneContract, owner_request: str) -> tuple[tuple[str, str], ...]:
    """User-facing alternatives anchored in the owner's own words; never invents facts."""
    concept = " ".join(str(owner_request or "").split()).strip()[:240]
    s = str(contract.primary_subject or "").strip() or "главный объект"
    def render(text: str) -> str:
        if not concept:
            text = text.replace("«{concept}»", "исходный смысл запроса")
        return text.format(subject=s, concept=concept, Subject=s.capitalize())

    return tuple((title, render(text)) for title, text in _layout(contract)["copy"])


def fallback_variants(
    *, contract: VisualSceneContract, style: StyleIntent, owner_request: str = ""
) -> tuple[VisualSceneVariant, ...]:
    concept = " ".join(str(owner_request or "").split()).strip()[:700]
    out = []
    for i, (comp, (title, desc)) in enumerate(
        zip(COMPOSITION_ORDER, _variant_copy(contract, owner_request), strict=True), start=1
    ):
        base = safe_direction_for_composition(contract, comp)
        direction = (
            (base.rstrip(".") + ". Preserve this exact owner concept throughout the composition: " + concept + ".")
            if concept
            else base
        )
        score = score_variant(contract=contract, composition=comp, direction=base, style=style, index=i)
        out.append(VisualSceneVariant(f"v{i}", title, desc[:_MAX_DESCRIPTION], direction[:1400], comp, score))
    return tuple(out)


def _parse_variant_items(
    items: object, *, contract: VisualSceneContract, style: StyleIntent
) -> tuple[VisualSceneVariant, ...] | None:
    if not isinstance(items, list) or len(items) != _VARIANT_COUNT:
        return None
    out: list[VisualSceneVariant] = []
    seen: set[str] = set()
    for i, item in enumerate(items, start=1):
        if not isinstance(item, dict) or not {"title", "description", "direction", "composition"} <= set(item):
            return None
        try:
            title, desc = _vclean(item["title"], limit=80), _vclean(item["description"], limit=_MAX_DESCRIPTION)
            ai_dir = _vclean(item["direction"], limit=_MAX_DIRECTION)
        except ValueError:
            return None
        comp = str(item["composition"] or "").strip().lower()
        if comp not in COMPOSITION_ORDER or comp in seen:
            return None
        seen.add(comp)
        guard = safe_direction_for_composition(contract, comp)
        unsafe = any(p in " ".join(ai_dir.casefold().split()) for p in _UNSAFE_DIRECTION)
        direction = (guard if unsafe else ai_dir.rstrip(".") + ". " + guard)[:1400]
        score = score_variant(contract=contract, composition=comp, direction=direction, style=style, index=i)
        out.append(VisualSceneVariant(f"v{i}", title, desc, direction, comp, score, source="ai"))
    return tuple(out)


def _model_json(raw: str, *, strict: bool = False) -> dict[str, Any] | None:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"\s*```$", "", re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE))
    for candidate in (text, text[text.find("{") : text.rfind("}") + 1] if not strict and "{" in text else ""):
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        return value if isinstance(value, dict) else None
    return None


def freeze_visual_scene_bundle(
    *, scene_contract: VisualSceneContract, planner_source: str, variants: tuple[VisualSceneVariant, ...]
) -> str:
    source = str(planner_source or "").strip().lower()
    if source not in {"ai", "deterministic"} or len(variants) != _VARIANT_COUNT:
        raise ValueError("visual_scene_bundle_invalid")
    return json.dumps(
        {
            "version": SCENE_BUNDLE_VERSION,
            "scene_contract": scene_contract.to_mapping(),
            "planner_source": source,
            "variants": [v.to_mapping() for v in variants],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def load_visual_scene_bundle(raw: str) -> tuple[VisualSceneContract, str, tuple[VisualSceneVariant, ...]]:
    try:
        payload: Any = json.loads(str(raw or ""))
    except json.JSONDecodeError as exc:
        raise ValueError("visual_scene_bundle_invalid") from exc
    if (
        not isinstance(payload, dict)
        or set(payload) != {"version", "scene_contract", "planner_source", "variants"}
        or payload["version"] != SCENE_BUNDLE_VERSION
    ):
        raise ValueError("visual_scene_bundle_invalid")
    contract = VisualSceneContract.from_mapping(payload["scene_contract"])
    source = str(payload["planner_source"] or "").strip().lower()
    if source not in {"ai", "deterministic"} or not isinstance(payload["variants"], list):
        raise ValueError("visual_scene_bundle_invalid")
    variants = tuple(VisualSceneVariant.from_mapping(v) for v in payload["variants"])
    if len(variants) != _VARIANT_COUNT:
        raise ValueError("visual_scene_bundle_invalid")
    return contract, source, variants


def variants_enabled(env: Mapping[str, str] | None = None) -> bool:
    return _truthy("VISUAL_SCENE_PLANNER_ENABLED", "1", env) and _truthy("VISUAL_SCENE_VARIANTS_ENABLED", "1", env)


def deterministic_visual_scene_bundle(
    *, request: str, semantic_flags: tuple[str, ...], style_intent: StyleIntent
) -> tuple[VisualSceneContract, str, tuple[VisualSceneVariant, ...]]:
    owner = " ".join(str(request or "").replace("\x00", " ").split()).strip()
    contract = fallback_scene_contract(request=owner, semantic_flags=semantic_flags)
    return contract, "deterministic", fallback_variants(contract=contract, style=style_intent, owner_request=owner)


def _ask(client: ChatClient, payload: dict[str, object]) -> dict[str, Any] | None:
    try:
        raw = client.chat(
            [
                {"role": "system", "content": studio_catalog()["director"]},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
            ],
            temperature=0.55,
            max_tokens=1800,
        )
    except Exception:  # provider failure never blocks generation
        return None
    return _model_json(raw or "")


def build_visual_scene_bundle(
    *,
    request: str,
    semantic_flags: tuple[str, ...],
    style_intent: StyleIntent,
    client: ChatClient | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[VisualSceneContract, str, tuple[VisualSceneVariant, ...]]:
    """One grounded bundle with at most one text-AI call; deterministic contract is the safety net."""
    owner = " ".join(str(request or "").replace("\x00", " ").split()).strip()
    fallback = deterministic_visual_scene_bundle(
        request=owner, semantic_flags=semantic_flags, style_intent=style_intent
    )
    if client is None or not variants_enabled(env):
        return fallback
    value = _ask(
        client,
        {
            "owner_request": owner[:1500],
            "semantic_flags": list(semantic_flags),
            "scene_contract": fallback[0].to_mapping(),
            "style": style_intent.to_mapping(),
        },
    )
    if value is None:
        return fallback
    contract = fallback[0]
    if isinstance(value.get("scene_contract"), dict):
        contract = (
            grounded_scene_contract_from_mapping(
                owner_request=owner, semantic_flags=semantic_flags, value=value["scene_contract"]
            )
            or contract
        )
    variants = _parse_variant_items(value.get("variants"), contract=contract, style=style_intent)
    if variants is None:
        return contract, "deterministic", fallback_variants(contract=contract, style=style_intent, owner_request=owner)
    return contract, "ai", variants


def build_visual_scene_variants(
    *,
    request: str,
    scene_contract: VisualSceneContract,
    style_intent: StyleIntent,
    client: ChatClient | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[VisualSceneVariant, ...]:
    """Exactly five safe presentation alternatives for a fixed contract, one text-AI call."""
    fallback = fallback_variants(contract=scene_contract, style=style_intent, owner_request=request)
    if client is None or not _truthy("VISUAL_SCENE_VARIANTS_ENABLED", "1", env):
        return fallback
    value = _ask(
        client,
        {
            "owner_request": " ".join(str(request or "").split())[:1500],
            "scene_contract": scene_contract.to_mapping(),
            "style": style_intent.to_mapping(),
        },
    )
    parsed = (
        None
        if value is None
        else _parse_variant_items(value.get("variants"), contract=scene_contract, style=style_intent)
    )
    return parsed or fallback


def recommended_scene_variant(variants: tuple[VisualSceneVariant, ...]) -> VisualSceneVariant:
    if len(variants) != _VARIANT_COUNT:
        raise ValueError("visual_scene_variants_invalid")
    return max(variants, key=lambda v: (v.score, -int(v.id[1:])))


def supplement_scene_variant(variant: VisualSceneVariant, supplement: str) -> VisualSceneVariant:
    addition = _vclean(supplement, limit=_MAX_SUPPLEMENT)
    direction = (
        variant.direction.rstrip(".") + ". Owner refinement: " + addition + ". Apply this only where "
        "compatible with the canonical semantic contract; the contract remains mandatory."
    )
    if len(direction) > 1400:
        raise ValueError("visual_scene_supplement_too_long")
    return replace(
        variant,
        direction=direction,
        user_supplement=addition,
        description=(variant.description.rstrip(".") + ". Дополнение пользователя: " + addition)[:_MAX_DESCRIPTION],
    )


@dataclass(frozen=True)
class StudioStyle:
    values: dict[str, str]

    @property
    def composition(self) -> str:
        return self.values.get("composition", "auto")

    @property
    def realism(self) -> str:
        return self.values.get("realism", "auto")

    def to_mapping(self) -> dict[str, object]:
        return dict(self.values)


def infer_style(request: str, saved: dict) -> dict:
    """Explicit request overrides saved defaults. Later manual choices override both."""
    result = {}
    for field, value, patterns in studio_catalog()["inference"]:
        if field not in result and any(re.search(p, request, re.I) for p in patterns):
            result[field] = value
    return {**saved, **result}


def style_summary(values: dict) -> str:
    data = studio_catalog()
    labels = [label for key, label in data["quick"].items() if key in values]
    labels.extend(f"{label} — {data['options'][key][values[key]]}" for key, label in data["fields"].items()
                  if values.get(key, "auto") != "auto")
    return ", ".join(labels) or "авто"
