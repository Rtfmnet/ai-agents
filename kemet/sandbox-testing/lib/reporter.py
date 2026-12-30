"""Markdown A/B comparison report renderer."""

from __future__ import annotations

from typing import Any


def _fmt_status(ok: bool | None) -> str:
    if ok is None:
        return "n/a"
    return "PASS" if ok else "FAIL"


def _fmt_eval_lines(eval_data: dict[str, Any] | None) -> list[str]:
    if not eval_data:
        return ["- Оцінка: немає даних"]
    m = eval_data["metrics"]
    c = eval_data["checks"]
    s = eval_data["score"]
    lines = [
        f"- Автоперевірки: **{s['passed']}/{s['total']}** ({'OK' if s['all_passed'] else 'є зауваження'})",
        f"- Обсяг: {m['words']} слів / {m['chars']} симв. / {m['bullets']} пунктів списку",
        f"- Мова: `{c['detected_lang']}` (очікувано `{c['expected_lang'] or 'any'}` → {_fmt_status(c['lang_ok'])})",
        f"- Без Markdown-таблиць: {_fmt_status(c['no_markdown_table'])}",
        f"- Без сирих ID зон (`DELTA_TEMPLE` тощо): {_fmt_status(c['no_raw_zone_ids'])}"
        + (f" — знайдено: {', '.join(c['raw_zone_ids_found'])}" if c["raw_zone_ids_found"] else ""),
    ]
    if "turn_advice_3_parts_ok" in c:
        lines.append(f"- Формат 3 пунктів поради на хід: {_fmt_status(c['turn_advice_3_parts_ok'])}")
    for item in c.get("must_match", []):
        lines.append(f"- Факт «{item['label']}»: {_fmt_status(item['passed'])}")
    for item in c.get("must_not_match", []):
        lines.append(f"- Заборона «{item['label']}»: {_fmt_status(item['passed'])}")

    diag = eval_data.get("diagnostics") or {}
    if diag:
        flags: list[str] = []
        if diag.get("unsolicited_section_refs"):
            flags.append("номери розділів: " + ", ".join(diag["unsolicited_section_refs"]))
        if diag.get("formula_syntax"):
            flags.append("формули/знаки: " + ", ".join(diag["formula_syntax"]))
        if diag.get("unsolicited_errata_meta"):
            flags.append("згадка еррати без запиту")
        if diag.get("mixed_lang_leak"):
            flags.append("змішування UA/RU літер")
        lines.append(
            "- Канцелярит KB (інфо): " + ("; ".join(flags) if flags else "чисто")
        )
    return lines


def _render_variant_block(label: str, run_item: dict[str, Any] | None) -> list[str]:
    lines = [f"#### {label}"]
    if not run_item:
        lines.append("_Не запускалось._")
        lines.append("")
        return lines

    if run_item.get("error"):
        lines.append(f"- Помилка виконання: `{run_item['error']}`")
        lines.append("")
        return lines

    meta_parts: list[str] = []
    if run_item.get("latency_sec") is not None:
        meta_parts.append(f"час: {run_item['latency_sec']:.2f} с")
    if run_item.get("input_tokens") is not None or run_item.get("output_tokens") is not None:
        meta_parts.append(
            f"токени: in={run_item.get('input_tokens', '?')} / out={run_item.get('output_tokens', '?')}"
        )
    if run_item.get("kb_files_read"):
        meta_parts.append("відкриті KB: " + ", ".join(f"`{p}`" for p in run_item["kb_files_read"]))
    if run_item.get("grounding_urls"):
        meta_parts.append(f"веб-джерела: {len(run_item['grounding_urls'])}")
    if meta_parts:
        lines.append("- Мета: " + " · ".join(meta_parts))

    lines.extend(_fmt_eval_lines(run_item.get("evaluation")))
    lines.append("")

    turns = run_item.get("turns") or []
    if len(turns) <= 1:
        answer = (run_item.get("final_response") or "").strip()
        lines.append("> " + answer.replace("\n", "\n> ") if answer else "_Порожня відповідь._")
    else:
        for idx, t in enumerate(turns, start=1):
            lines.append(f"**Хід {idx} (запит):** {t.get('prompt', '')}")
            ans = (t.get("response") or "").strip()
            lines.append("> " + ans.replace("\n", "\n> ") if ans else "_Порожня відповідь._")
            lines.append("")
    lines.append("")
    return lines


def render_markdown_report(payload: dict[str, Any]) -> str:
    """Render full side-by-side Markdown report from a structured results payload."""
    meta = payload.get("meta", {})
    diff = payload.get("diff", {})
    bundles = payload.get("bundles", {})
    cases = payload.get("cases", [])

    lines: list[str] = [
        f"# Kemet Mobile Skill A/B Report — {meta.get('run_id', 'unknown')}",
        "",
        "## Параметри прогону",
        f"- Дата (UTC): `{meta.get('created_at_utc', '')}`",
        f"- Рушій / модель: `{meta.get('runner', 'gemini-api')}` · `{meta.get('model', 'n/a')}`",
        f"- Режим симуляції: `{meta.get('mode', 'full')}` (temperature={meta.get('temperature', 'default')})",
        f"- Dry-run: `{meta.get('dry_run', False)}`",
        f"- Версія A (deployed): `{bundles.get('deployed', {}).get('source_label', 'n/a')}`",
        f"- Версія B (local): `{bundles.get('local', {}).get('source_label', 'n/a')}`",
        "",
        "## Різниця між A (deployed) та B (local)",
    ]

    if not diff.get("has_changes"):
        lines.append("- Змін між `deployed` і `local` поки немає (ідентичні файли).")
    else:
        if diff.get("added"):
            lines.append("- Додано: " + ", ".join(f"`{x}`" for x in diff["added"]))
        if diff.get("removed"):
            lines.append("- Видалено: " + ", ".join(f"`{x}`" for x in diff["removed"]))
        if diff.get("modified"):
            lines.append("- Змінено: " + ", ".join(f"`{x}`" for x in diff["modified"]))
        for rel, patch in (diff.get("unified_diffs") or {}).items():
            lines.extend(["", f"### Diff: `{rel}`", "```diff", patch.rstrip(), "```"])

    # High-level summary across cases
    a_pass = a_tot = b_pass = b_tot = 0
    for c in cases:
        ev_a = (c.get("deployed") or {}).get("evaluation")
        ev_b = (c.get("local") or {}).get("evaluation")
        if ev_a:
            a_pass += ev_a["score"]["passed"]
            a_tot += ev_a["score"]["total"]
        if ev_b:
            b_pass += ev_b["score"]["passed"]
            b_tot += ev_b["score"]["total"]

    lines.extend(
        [
            "",
            "## Зведення автоперевірок",
            f"- Кількість тест-кейсів: **{len(cases)}**",
            f"- A (deployed): **{a_pass}/{a_tot}** пройдених перевірок",
            f"- B (local): **{b_pass}/{b_tot}** пройдених перевірок",
            "",
            "## Результати по кейсах",
        ]
    )

    for idx, c in enumerate(cases, start=1):
        case_id = c.get("id", f"case_{idx}")
        title = c.get("title") or case_id
        tags = ", ".join(c.get("tags") or [])
        lines.extend(
            [
                "",
                f"### {idx}. `{case_id}` — {title}",
                f"- Теги: {tags or '—'}",
            ]
        )
        if c.get("focus"):
            lines.append(f"- Що перевіряємо: {c['focus']}")
        if c.get("images"):
            lines.append("- Зображення: " + ", ".join(f"`{p}`" for p in c["images"]))

        prompts = c.get("prompts") or []
        if len(prompts) == 1:
            lines.append(f"- Запит: {prompts[0]}")
        else:
            for ti, pr in enumerate(prompts, start=1):
                lines.append(f"- Запит #{ti}: {pr}")

        lines.append("")
        lines.extend(_render_variant_block("Версія A — Deployed (попередня)", c.get("deployed")))
        lines.extend(_render_variant_block("Версія B — Local (нова)", c.get("local")))

        if c.get("judge"):
            lines.append("#### Порівняння судді (Gemini Judge)")
            lines.append(c["judge"].strip())
            lines.append("")

        lines.extend(
            [
                "#### Нотатка тестувальника",
                "- Переможець: `[ ] A (deployed)  [ ] B (local)  [ ] Рівно`",
                "- Коментар: _..._",
                "",
                "---",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"
