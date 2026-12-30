"""Deterministic mobile-skill format and fact-check evaluator."""

from __future__ import annotations

import re
from typing import Any

# Raw internal zone IDs from kb/07-map-2p.md that SKILL.md forbids showing to players
RAW_ZONE_IDS = (
    "NW_N",
    "NW_E",
    "NW_S",
    "NW_OUT",
    "SW_N",
    "SW_SW",
    "SW_SE",
    "SW_OUT",
    "WEST_MARSH",
    "OASIS_3",
    "OBELISK_NW",
    "TEMPLE_2",
    "OBELISK_SW",
    "SANCTUARY",
    "DELTA_NORTH",
    "DELTA_TEMPLE",
)
RAW_ZONE_RE = re.compile(r"\b(" + "|".join(re.escape(z) for z in RAW_ZONE_IDS) + r")\b")
MD_TABLE_RE = re.compile(r"(?m)^\s*\|.+\|\s*\n\s*\|[\s:\-|]+\|\s*$")
BULLET_RE = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+")

UK_MARKERS_RE = re.compile(r"[іїєґІЇЄҐ]")
RU_MARKERS_RE = re.compile(r"[ыэёъЫЭЁЪ]")

# Soft readability diagnostics (informational only; do not affect hard pass/fail score)
SECTION_REF_RE = re.compile(r"\b[1-3]\.[1-6](?:\.[1-8])?\b")
FORMULA_SYNTAX_RE = re.compile(r"(?:\bmax\s*\(|\bmin\s*\(|[≥≤])", re.IGNORECASE)
ERRATA_META_RE = re.compile(r"еррат|эррат|опечатк|помилк[аиу]\s+друк|ошибк[аиу]\s+печат", re.IGNORECASE)
PROMPT_ERRATA_RE = re.compile(r"еррат|эррат|опечатк|друк|печат|помилк|ошибк", re.IGNORECASE)


def detect_language(text: str) -> str:
    """Heuristic UA vs RU language detector based on unique Cyrillic letters."""
    uk_hits = len(UK_MARKERS_RE.findall(text))
    ru_hits = len(RU_MARKERS_RE.findall(text))
    if uk_hits == 0 and ru_hits == 0:
        return "unknown"
    if uk_hits >= ru_hits * 2 and uk_hits >= 2:
        return "ua"
    if ru_hits >= uk_hits * 2 and ru_hits >= 2:
        return "ru"
    if uk_hits > ru_hits:
        return "ua"
    if ru_hits > uk_hits:
        return "ru"
    return "mixed"


def evaluate_response(text: str, case_spec: dict[str, Any]) -> dict[str, Any]:
    """Run deterministic format, mobile-readability, and content checks on a response."""
    clean = (text or "").strip()
    lines = [ln for ln in clean.splitlines() if ln.strip()]
    words = re.findall(r"\S+", clean)
    bullets = BULLET_RE.findall(clean)

    has_md_table = bool(MD_TABLE_RE.search(clean))
    raw_zones_found = sorted(set(RAW_ZONE_RE.findall(clean)))
    detected_lang = detect_language(clean)
    expected_lang = (case_spec.get("lang") or "").lower()

    lang_ok: bool | None = None
    if expected_lang in ("ua", "ru"):
        lang_ok = detected_lang == expected_lang

    checks: dict[str, Any] = {
        "no_markdown_table": not has_md_table,
        "no_raw_zone_ids": len(raw_zones_found) == 0,
        "raw_zone_ids_found": raw_zones_found,
        "expected_lang": expected_lang or None,
        "detected_lang": detected_lang,
        "lang_ok": lang_ok,
    }

    # Check declarative regex assertions defined on the test case
    must_match_groups = case_spec.get("must_match") or []
    must_match_results: list[dict[str, Any]] = []
    for item in must_match_groups:
        label = item.get("label") or item.get("pattern", "")
        pattern = item.get("pattern", "")
        matched = bool(re.search(pattern, clean, flags=re.IGNORECASE))
        must_match_results.append({"label": label, "pattern": pattern, "passed": matched})

    must_not_match = case_spec.get("must_not_match") or []
    must_not_results: list[dict[str, Any]] = []
    for item in must_not_match:
        label = item.get("label") or item.get("pattern", "")
        pattern = item.get("pattern", "")
        violated = bool(re.search(pattern, clean, flags=re.IGNORECASE))
        must_not_results.append({"label": label, "pattern": pattern, "passed": not violated})

    # Optional 3-part turn-advice check
    turn_advice_ok: bool | None = None
    if case_spec.get("expect_turn_advice_format"):
        has_rules = bool(
            re.search(r"правил|легальн|перевір|проверк|дозволен|можно", clean, flags=re.IGNORECASE)
        )
        has_options = bool(
            re.search(r"варіант|вариант|порад|рекоменд|кращ|лучш|хід|ход", clean, flags=re.IGNORECASE)
        )
        has_risk = bool(re.search(r"ризик|риск|загроз|угроз|прихован|скрыт|суперник|соперник", clean, flags=re.IGNORECASE))
        turn_advice_ok = has_rules and has_options and has_risk
        checks["turn_advice_3_parts_ok"] = turn_advice_ok

    checks["must_match"] = must_match_results
    checks["must_not_match"] = must_not_results

    # Aggregate pass count for quick scan
    boolean_flags: list[bool] = [
        checks["no_markdown_table"],
        checks["no_raw_zone_ids"],
    ]
    if lang_ok is not None:
        boolean_flags.append(lang_ok)
    if turn_advice_ok is not None:
        boolean_flags.append(turn_advice_ok)
    boolean_flags.extend(r["passed"] for r in must_match_results)
    boolean_flags.extend(r["passed"] for r in must_not_results)

    passed_count = sum(1 for f in boolean_flags if f)
    total_count = len(boolean_flags)

    # Informational clarity diagnostics (do not affect pass/fail score)
    prompt_text = " ".join(case_spec.get("prompts") or [])
    prompt_sections = set(SECTION_REF_RE.findall(prompt_text))
    unsolicited_sections = sorted(set(SECTION_REF_RE.findall(clean)) - prompt_sections)
    formula_hits = sorted(set(m.group(0).strip() for m in FORMULA_SYNTAX_RE.finditer(clean)))
    unsolicited_errata = bool(ERRATA_META_RE.search(clean)) and not bool(PROMPT_ERRATA_RE.search(prompt_text))
    uk_chars_count = len(UK_MARKERS_RE.findall(clean))
    ru_chars_count = len(RU_MARKERS_RE.findall(clean))
    mixed_lang_leak = (detected_lang == "ru" and uk_chars_count > 0) or (
        detected_lang == "ua" and ru_chars_count > 0
    )

    return {
        "metrics": {
            "chars": len(clean),
            "words": len(words),
            "non_empty_lines": len(lines),
            "bullets": len(bullets),
        },
        "checks": checks,
        "diagnostics": {
            "unsolicited_section_refs": unsolicited_sections,
            "formula_syntax": formula_hits,
            "unsolicited_errata_meta": unsolicited_errata,
            "mixed_lang_leak": mixed_lang_leak,
        },
        "score": {
            "passed": passed_count,
            "total": total_count,
            "all_passed": passed_count == total_count,
        },
    }
