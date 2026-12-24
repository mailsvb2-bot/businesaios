"""Deterministic meaning markers of an owner-authored visual request (ported from ClientPlatform)."""

from __future__ import annotations

import re

_TRANSFORMATION_RE = re.compile(
    r"(?:"
    r"превращ|станов|меняет(?:ся)?|изменяет(?:ся)?|до\s*(?:и|/|→|->)\s*после|"
    r"transform|turns?\s+into|becomes?|changes?\s+from|before\s*(?:and|/|→|->)\s*after"
    r")",
    re.IGNORECASE,
)
_OBJECT_REPLACEMENT_RE = re.compile(
    r"(?:"
    r"\bзамен\w*|\bпоменя\w*|\bсмен\w*|"
    r"\breplac(?:e|es|ed|ing|ement)\b|\bswap(?:s|ped|ping)?\b"
    r")",
    re.IGNORECASE,
)
_ABSTRACT_REPLACEMENT_TARGET_RE = re.compile(
    r"^\s*(?:"
    r"(?:цвет|цвета|цвету|цветом|цвете)\b(?:\s+(?:фона|фон)\b)?|"
    r"(?:стиль|стиля|стилю|стилем|стиле)\b|"
    r"(?:настроение|настроения|настроению|настроением|настроении)\b|"
    r"(?:тон|тона|тону|тоном|тоне)\b|"
    r"(?:фон|фона|фону|фоном|фоне)\b|"
    r"(?:освещение|освещения|освещению|освещением|освещении)\b|"
    r"(?:контраст|контраста|контрасту|контрастом|контрасте)\b|"
    r"(?:композиция|композиции|композицию|композицией)\b|"
    r"(?:шрифт|шрифта|шрифту|шрифтом|шрифте)\b|"
    r"(?:текст|текста|тексту|текстом|тексте)\b|"
    r"(?:ракурс|ракурса|ракурсу|ракурсом|ракурсе)\b|"
    r"(?:формат|формата|формату|форматом|формате)\b|"
    r"(?:палитра|палитры|палитру|палитрой)\b|"
    r"(?:атмосфера|атмосферы|атмосферу|атмосферой)\b|"
    r"(?:the\s+)?(?:visual\s+)?(?:color|style|mood|tone|background|lighting|"
    r"contrast|composition|font|text|angle|format|palette)\b"
    r")",
    re.IGNORECASE,
)

_PRESENTATION_CHANGE_RE = re.compile(
    r"(?:"
    r"\b(?:поменя|смен|измен|замен|перерис|стилиз|сдела|примен)\w*\b"
    r"[^.!?;,]{0,120}\b(?:стил|палитр|фон|освещен|контраст|композици|"
    r"ракурс|атмосфер|рисовк|визуальн\w*\s+подач)\w*|"
    r"\b(?:сдела|перерис|стилиз)\w*\b[^.!?;,]{0,120}\bв\s+стиле\b|"
    r"\b(?:change|switch|replace|restyle|redraw|stylize|render|make)\w*\b"
    r"[^.!?;,]{0,120}\b(?:style|palette|background|lighting|contrast|"
    r"composition|camera\s+angle|mood|tone|rendering)\b|"
    r"\b(?:style|palette|background|lighting|contrast|composition|mood|tone|rendering)\b"
    r"[^.!?;,]{0,80}\b(?:changes?|becomes?|transitions?|switches?)\b"
    r")",
    re.IGNORECASE,
)
_PRESENTATION_MEDIA_TRANSFORMATION_RE = re.compile(
    r"(?:"
    r"\b(?:изображен|картинк|визуал)\w*\b[^.!?;,]{0,80}"
    r"\b(?:станов|превращ|меня|переход)\w*\b[^.!?;,]{0,80}"
    r"\b(?:акварел|масля\w*\s+живопис|карандаш|скетч|комикс|аниме|"
    r"фотореал|иллюстрац|вектор|пиксел|3d)\w*|"
    r"\b(?:image|picture|visual)\b[^.!?;,]{0,80}"
    r"\b(?:becomes?|turns?|changes?|transitions?)\b[^.!?;,]{0,80}"
    r"\b(?:watercolor|oil\s+painting|pencil|sketch|comic|anime|"
    r"photoreal|illustration|vector|pixel\s+art|3d)\b"
    r")",
    re.IGNORECASE,
)
_PRESENTATION_TRANSITION_RE = re.compile(
    r"(?:"
    r"\bпостепенн\w*|\bпереход\w*|\bморф\w*|"
    r"\bслева\s+направо\b|\bсправа\s+налево\b|"
    r"\bgradual\w*|\btransition\w*|\bmorph\w*|"
    r"\bleft[-\s]+to[-\s]+right\b|\bright[-\s]+to[-\s]+left\b"
    r")",
    re.IGNORECASE,
)

_PRESENTATION_NOUN_CHANGE_RE = re.compile(
    r"(?:"
    r"\b(?:стил|палитр|фон|освещен|контраст|композици|ракурс|атмосфер|"
    r"рисовк|визуальн\w*\s+подач)\w*\b[^.!?;,]{0,80}"
    r"\b(?:меня|измен|станов|переход|превращ)\w*\b|"
    r"\b(?:style|palette|background|lighting|contrast|composition|"
    r"camera\s+angle|mood|tone|rendering)\b[^.!?;,]{0,80}"
    r"\b(?:changes?|becomes?|transitions?|switches?|turns?)\b"
    r")",
    re.IGNORECASE,
)
_PRESENTATION_OPERATION_RE = re.compile(
    r"(?:"
    r"\b(?:поменя|смен|измен|замен|перерис|стилиз|примен)\w*\b|"
    r"\b(?:change|switch|replace|restyle|redraw|stylize|render)\w*\b"
    r")",
    re.IGNORECASE,
)
_PRESENTATION_GOVERNOR_RE = re.compile(
    r"(?:"
    r"\b(?:стил|палитр|фон|освещен|контраст|композици|ракурс|атмосфер|"
    r"рисовк|визуальн\w*\s+подач|изображен|картинк|визуал|портрет)\w*\b|"
    r"\b(?:style|palette|background|lighting|contrast|composition|"
    r"camera\s+angle|mood|tone|rendering|image|picture|visual|portrait)\b"
    r")",
    re.IGNORECASE,
)


def _presentation_change_spans(request: str) -> tuple[tuple[int, int], ...]:
    spans: list[tuple[int, int]] = []
    for match in _PRESENTATION_CHANGE_RE.finditer(request):
        start, end = match.span()
        operations = tuple(
            _PRESENTATION_OPERATION_RE.finditer(request[start:end])
        )
        if operations and operations[-1].start() > 0:
            start += operations[-1].start()
        spans.append((start, end))
    for pattern in (
        _PRESENTATION_MEDIA_TRANSFORMATION_RE,
        _PRESENTATION_NOUN_CHANGE_RE,
    ):
        spans.extend(match.span() for match in pattern.finditer(request))
    for match in _OBJECT_REPLACEMENT_RE.finditer(request):
        tail = request[match.end() :]
        target = _ABSTRACT_REPLACEMENT_TARGET_RE.match(tail)
        if target is not None:
            spans.append((match.start(), match.end() + target.end()))
    if not spans:
        return ()
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _span_is_presentation_change(
    request: str,
    start: int,
    presentation_spans: tuple[tuple[int, int], ...],
) -> bool:
    # A physical transformation token is presentation-only only when a presentation
    # governor actually precedes it inside the matched operation. This prevents a
    # broad "make ... and render ... style" span from swallowing "become happy".
    for left, right in presentation_spans:
        if not left <= start < right:
            continue
        if _PRESENTATION_GOVERNOR_RE.search(request[left:start]):
            return True
    return False


def _subject_transformation_requested(
    request: str,
    *,
    presentation_spans: tuple[tuple[int, int], ...],
) -> bool:
    return any(
        not _span_is_presentation_change(
            request,
            match.start(),
            presentation_spans,
        )
        for match in _TRANSFORMATION_RE.finditer(request)
    )


def _presentation_transition_requested(
    request: str,
    *,
    presentation_spans: tuple[tuple[int, int], ...],
) -> bool:
    for start, end in presentation_spans:
        fragment = request[start:end]
        if _PRESENTATION_TRANSITION_RE.search(fragment):
            return True
        prefix_start = max(
            request.rfind(",", 0, start),
            request.rfind(";", 0, start),
            request.rfind(".", 0, start),
            request.rfind("!", 0, start),
            request.rfind("?", 0, start),
        ) + 1
        prefix = request[prefix_start:start]
        # Transition words from a preceding physical-change clause must not leak
        # across a coordinating conjunction into a later static style operation.
        prefix = re.split(r"\b(?:and|и)\b", prefix, flags=re.IGNORECASE)[-1]
        if len(prefix) <= 48 and _PRESENTATION_TRANSITION_RE.search(prefix):
            return True
    return False


_SEQUENCE_RE = re.compile(
    r"(?:сначала|затем|потом|после|вначале|в\s+конце|"
    r"first|then|after|finally|at\s+the\s+end)",
    re.IGNORECASE,
)
_LISTENING_RE = re.compile(
    r"(?:\bслуша\w*|\bнаушник\w*|\bаудиосес\w*|\bподкаст\w*|"
    r"\blisten(?:s|ing)?\b|\bheadphones?\b|\bearbuds?\b|\bpodcasts?\b)",
    re.IGNORECASE,
)
_WATCHING_RE = re.compile(
    r"(?:\bсмотр\w*|\bпросматрива\w*|\bэкран\w*|"
    r"\bwatch(?:es|ing)?\b|\bviewing\b|\bscreens?\b)",
    re.IGNORECASE,
)
_READING_RE = re.compile(
    r"(?:\bчит\w*|\bкниг\w*|\bread(?:s|ing)?\b|\bbooks?\b|\barticles?\b)",
    re.IGNORECASE,
)
_USING_RE = re.compile(
    r"(?:\bиспользу\w*|\bпользу\w*|\bприменя\w*|\bработа\w*\s+с\b|"
    r"\buses?\b|\busing\b|\binteracts?\s+with\b)",
    re.IGNORECASE,
)
_HOLDING_RE = re.compile(
    r"(?:\bдерж\w*|\bнес[её]\w*|\bбер[её]\w*|"
    r"\bhold(?:s|ing)?\b|\bcarr(?:y|ies|ying)\b)",
    re.IGNORECASE,
)
_EATING_RE = re.compile(
    r"(?:\bест\b|\bедят\b|\bкуша\w*|\bпь[её]\w*|\bвыпива\w*|"
    r"\beat(?:s|ing)?\b|\bdrink(?:s|ing)?\b)",
    re.IGNORECASE,
)
_GENERIC_ACTION_RE = re.compile(
    r"(?:"
    r"\bбеж\w*|\bид[её]т\b|\bидут\b|\bтанцу\w*|\bулыба\w*|\bплач\w*|"
    r"\bговор\w*|\bпиш\w*|\bрису\w*|\bработа(?:ет|ют|ющий|ющая|ющее|ющие)\w*|"
    r"\bигра(?:ет|ют|ющий|ющая|ющее|ющие)\w*|\bобнима\w*|"
    r"\bоткрыва\w*|\bзакрыва\w*|\bмо[её]т\w*|\bчинит\w*|\bремонтиру\w*|"
    r"\bготовит\w*|\bедет\b|\bедут\b|\bлетит\b|\bлетят\b|"
    r"\brun(?:s|ning)?\b|\bwalk(?:s|ing)?\b|\bdanc(?:e|es|ing)\b|"
    r"\bsmil(?:e|es|ing)\b|\bcr(?:y|ies|ying)\b|\bspeak(?:s|ing)?\b|"
    r"\bwrit(?:e|es|ing)\b|\bdraw(?:s|ing)?\b|\bwork(?:s|ing)?\b|"
    r"\bplay(?:s|ing)?\b|\bhug(?:s|ging)?\b|\bopen(?:s|ing)?\b|"
    r"\bclos(?:e|es|ing)\b|\bwash(?:es|ing)?\b|\brepair(?:s|ing)?\b|"
    r"\bcook(?:s|ing)?\b|\bdriv(?:e|es|ing)\b|\bfl(?:y|ies|ying)\b"
    r")",
    re.IGNORECASE,
)
_VISIBLE_STATE_RE = re.compile(
    r"(?:"
    r"\bдобр\w*|\bзл\w*|\bспокойн\w*|\bтревож\w*|\bсчастлив\w*|"
    r"\bгруст\w*|\bпушист\w*|\bмягк\w*|\bколюч\w*|\bгрязн\w*|"
    r"\bчист\w*|\bблестящ\w*|\bуверенн\w*|\bиспуган\w*|"
    r"\bkind\b|\bgentle\b|\bcalm\b|\bangry\b|\bhappy\b|\bsad\b|"
    r"\bfluffy\b|\bsoft\b|\bprickly\b|\bdirty\b|\bclean\b|"
    r"\bshiny\b|\bconfident\b|\bafraid\b"
    r")",
    re.IGNORECASE,
)
_COMPARISON_RE = re.compile(
    r"(?:слева|справа|две\s+части|сравнен|до\s+и\s+после|"
    r"left|right|split|comparison|before\s+and\s+after)",
    re.IGNORECASE,
)
_TEXT_REQUEST_RE = re.compile(
    r"(?:текст\s+на\s+(?:картинк|изображен)|надпись|подпись|"
    r"caption|text\s+on\s+(?:image|picture)|written\s+text)",
    re.IGNORECASE,
)

_PORTRAIT_RE = re.compile(
    r"(?:\bпортрет\w*|\bхедшот\w*|\bportrait\b|\bheadshot\b)",
    re.IGNORECASE,
)
# A state change ("становится добрым") is one scene. A storyboard is only the
# layout the owner actually asked for: staged chronology, before/after, or an
# explicit from-to pair. Bare "после" is not enough: it often means "after a
# shower", not "draw three panels".
_EXPLICIT_STORYBOARD_RE = re.compile(
    r"(?:"
    r"\bсначала\b|\bзатем\b|\bпотом\b|\bвначале\b|\bв\s+конце\b|"
    r"\bв\s+финальн\w*|"
    r"\bfirst\b|\bthen\b|\bfinally\b|\bat\s+the\s+end\b|"
    r"до\s*(?:и|/|→|->)\s*после|"
    r"\bbefore\s*(?:and|/|→|->)\s*after\b|"
    r"\bколлаж\w*|\bтриптих\w*|\bсториборд\w*|\bstoryboard\b"
    r")",
    re.IGNORECASE,
)
_FROM_TO_STORYBOARD_RE = re.compile(
    r"(?:"
    r"\b(?:меня\w*|изменя\w*)\b[^.!?;]{0,80}?\bиз\s+\S.{0,80}?\s+\bв\s+\S|"
    r"\b(?:меня\w*|изменя\w*)\b[^.!?;]{0,80}?\bс\s+\S.{0,80}?\s+\bна\s+\S|"
    r"\bchanges?\s+from\s+\S.{0,80}?\s+to\s+\S"
    r")",
    re.IGNORECASE,
)


def semantic_flags(request: str) -> tuple[str, ...]:
    """Meaning markers of an owner's request in the closed vocabulary the scene planner and the image QA understand."""
    request = " ".join(str(request or "").split())
    presentation_spans = _presentation_change_spans(request)
    subject_transformation = _subject_transformation_requested(
        request,
        presentation_spans=presentation_spans,
    )
    checks = (
        ("sequence", _SEQUENCE_RE),
        ("listening", _LISTENING_RE),
        ("watching", _WATCHING_RE),
        ("reading", _READING_RE),
        ("using", _USING_RE),
        ("holding", _HOLDING_RE),
        ("eating_or_drinking", _EATING_RE),
        ("generic_action", _GENERIC_ACTION_RE),
        ("comparison", _COMPARISON_RE),
        ("explicit_text", _TEXT_REQUEST_RE),
        ("portrait", _PORTRAIT_RE),
    )
    flags = [name for name, pattern in checks if pattern.search(request)]
    if subject_transformation:
        flags.insert(0, "transformation")
    presentation_change = bool(presentation_spans)
    if presentation_change:
        flags.append("presentation_change")
        if _presentation_transition_requested(
            request,
            presentation_spans=presentation_spans,
        ):
            flags.append("presentation_transition")
    replacement_matches = tuple(_OBJECT_REPLACEMENT_RE.finditer(request))
    physical_replacement = any(
        not _ABSTRACT_REPLACEMENT_TARGET_RE.match(request[match.end() :])
        for match in replacement_matches
    )
    if physical_replacement:
        # Classify the target governed by each replacement operator instead of using
        # a finite object allowlist. This keeps arbitrary physical nouns (pipe, car,
        # flower, street lamp, etc.) in replacement mode while "change the style",
        # "background color replacement" and similar presentation edits stay out.
        # In mixed requests, any physical replacement is preserved even if another
        # clause also changes an abstract presentation property.
        insert_at = 1 if "transformation" in flags else 0
        flags.insert(insert_at, "object_replacement")
    # Descriptive words such as "calm" may refer only to visual style in a static
    # request. Treat them as state evidence only when the owner actually asks for
    # a transformation, so autopilot does not invent a character-state narrative.
    if subject_transformation and _VISIBLE_STATE_RE.search(request):
        flags.append("visible_state")
    if "transformation" in flags and (
        _EXPLICIT_STORYBOARD_RE.search(request)
        or _FROM_TO_STORYBOARD_RE.search(request)
    ):
        flags.append("storyboard")
    return tuple(flags)


__all__ = ["semantic_flags"]
