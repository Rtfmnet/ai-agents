#!/usr/bin/env python3
"""Run A/B Gemini Skills simulation comparing deployed (A) vs local (B) Kemet mobile agent."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib.evaluator import evaluate_response
from lib.reporter import render_markdown_report
from lib.sandbox_io import (
    PROJECT_ROOT,
    RUNS_DIR,
    SANDBOX_ROOT,
    SkillBundle,
    diff_bundles,
    stage_deployed_sandbox,
    stage_local_sandbox,
)

DEFAULT_SUITE_PATH = SANDBOX_ROOT / "prompts" / "suite.json"
DEFAULT_MODEL = "gemini-3.5-flash"
MAX_TOOL_ROUNDS = 12
MAX_RATE_LIMIT_RETRIES = 4
BASE_RETRY_WAIT_SEC = 12.0


def _configure_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _load_env() -> None:
    env_path = SANDBOX_ROOT / ".env"
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)
    except ImportError:
        # Simple fallback parser if python-dotenv is absent
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


def _resolve_image_path(raw: str) -> Path:
    p = Path(raw)
    if p.is_absolute() and p.exists():
        return p
    for base in (Path.cwd(), SANDBOX_ROOT, PROJECT_ROOT):
        candidate = (base / p).resolve()
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"Image not found: {raw}")


def _build_system_instruction(bundle: SkillBundle, mode: str) -> str:
    kb_list = "\n".join(f"- `{rel}`" for rel in sorted(bundle.kb_files))
    if mode == "full":
        kb_blocks = []
        for rel in sorted(bundle.kb_files):
            kb_blocks.append(f"=== FILE: {rel} ===\n{bundle.kb_files[rel].strip()}\n=== END FILE: {rel} ===")
        joined_kb = "\n\n".join(kb_blocks)
        return (
            f"You are running inside Google Gemini with the active skill `{bundle.name}`.\n"
            f"Follow the skill instructions strictly. All attached `kb/` files are provided below.\n\n"
            f"<SKILL_INSTRUCTIONS>\n{bundle.body}\n</SKILL_INSTRUCTIONS>\n\n"
            f"<ATTACHED_KB_FILES>\n{joined_kb}\n</ATTACHED_KB_FILES>"
        )

    # tools mode: simulate on-demand KB file reading like an agentic skill runtime
    return (
        f"You are running inside Google Gemini with the active skill `{bundle.name}`.\n"
        f"Follow the skill instructions strictly.\n"
        f"Your attached skill files are:\n{kb_list}\n\n"
        f"Before answering any game question, call `read_kb_file(path)` to read the relevant `kb/*.md` file(s). "
        f"Do not guess rules without reading the relevant file(s) first.\n\n"
        f"<SKILL_INSTRUCTIONS>\n{bundle.body}\n</SKILL_INSTRUCTIONS>"
    )


def _normalize_kb_path(requested: str, bundle: SkillBundle) -> str | None:
    cleaned = requested.strip().replace("\\", "/").lstrip("./")
    if cleaned in bundle.kb_files:
        return cleaned
    if f"kb/{cleaned}" in bundle.kb_files:
        return f"kb/{cleaned}"
    return None


def _build_user_parts(prompt: str, images: list[Path], types_mod: Any) -> list[Any]:
    parts: list[Any] = [types_mod.Part.from_text(text=prompt)]
    for img_path in images:
        mime, _ = mimetypes.guess_type(str(img_path))
        mime = mime or "image/jpeg"
        parts.append(types_mod.Part.from_bytes(data=img_path.read_bytes(), mime_type=mime))
    return parts


def _generate_with_retry(
    client: Any,
    model: str,
    contents: Any,
    config: Any,
    delay_sec: float = 0.0,
) -> Any:
    """Call Gemini generate_content with gentle backoff for Free Tier 429/RESOURCE_EXHAUSTED."""
    if delay_sec > 0:
        time.sleep(delay_sec)
    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        try:
            return client.models.generate_content(model=model, contents=contents, config=config)
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}".lower()
            is_transient = any(
                tok in msg
                for tok in (
                    "429",
                    "503",
                    "unavailable",
                    "high demand",
                    "resource_exhausted",
                    "rate limit",
                    "rate_limit",
                    "too many requests",
                )
            )
            if not is_transient or attempt >= MAX_RATE_LIMIT_RETRIES:
                raise
            wait = BASE_RETRY_WAIT_SEC * (attempt + 1)
            print(f"    [API transient error] pausing {wait:.0f}s before retry {attempt + 1}/{MAX_RATE_LIMIT_RETRIES}...")
            time.sleep(wait)
    raise RuntimeError("Unreachable retry state")


def _extract_response_text(resp: Any) -> str:
    """Extract only visible text parts cleanly without triggering SDK non-text part warnings."""
    cands = getattr(resp, "candidates", None) or []
    if cands:
        content = getattr(cands[0], "content", None)
        parts = getattr(content, "parts", None) or []
        texts = [
            p.text
            for p in parts
            if getattr(p, "text", None) and not getattr(p, "thought", False)
        ]
        if texts:
            return "".join(texts).strip()
    return (getattr(resp, "text", None) or "").strip()


def _extract_grounding_urls(resp: Any) -> list[str]:
    urls: list[str] = []
    cands = getattr(resp, "candidates", None) or []
    for cand in cands:
        gm = getattr(cand, "grounding_metadata", None)
        chunks = getattr(gm, "grounding_chunks", None) or []
        for ch in chunks:
            web = getattr(ch, "web", None)
            uri = getattr(web, "uri", None) if web else None
            if uri and uri not in urls:
                urls.append(uri)
    return urls


def _run_bundle_case(
    client: Any,
    types_mod: Any,
    bundle: SkillBundle,
    case: dict[str, Any],
    model: str,
    mode: str,
    temperature: float | None,
    dry_run: bool,
    web_search: bool = False,
    delay_sec: float = 0.0,
) -> dict[str, Any]:
    system_instruction = _build_system_instruction(bundle, mode)
    prompts: list[str] = case["prompts"]
    image_paths = [_resolve_image_path(p) for p in (case.get("images") or [])]

    if dry_run:
        approx_tokens = len(system_instruction) // 4 + sum(len(p) for p in prompts) // 4
        turns = [
            {
                "prompt": p,
                "response": (
                    f"[DRY-RUN] Variant={bundle.variant} ({bundle.name}), mode={mode}, model={model}, "
                    f"system_chars={len(system_instruction)}, approx_prompt_tokens~{approx_tokens}, "
                    f"images={len(image_paths) if idx == 0 else 0}."
                ),
            }
            for idx, p in enumerate(prompts)
        ]
        return {
            "variant": bundle.variant,
            "turns": turns,
            "final_response": turns[-1]["response"],
            "latency_sec": 0.0,
            "input_tokens": approx_tokens,
            "output_tokens": 0,
            "kb_files_read": sorted(bundle.kb_files) if mode == "full" else [],
            "evaluation": evaluate_response(turns[-1]["response"], case),
            "error": None,
        }

    tools_cfg: list[Any] = []
    if mode == "tools":
        tools_cfg.append(
            types_mod.Tool(
                function_declarations=[
                    types_mod.FunctionDeclaration(
                        name="list_kb_files",
                        description="List all attached kb/*.md files available in this Kemet skill.",
                        parameters=types_mod.Schema(type=types_mod.Type.OBJECT, properties={}),
                    ),
                    types_mod.FunctionDeclaration(
                        name="read_kb_file",
                        description="Read the full text of an attached kb/*.md file (e.g. 'kb/02-rules-core.md').",
                        parameters=types_mod.Schema(
                            type=types_mod.Type.OBJECT,
                            properties={
                                "path": types_mod.Schema(
                                    type=types_mod.Type.STRING,
                                    description="Relative path such as 'kb/00-edition-and-scope.md'.",
                                )
                            },
                            required=["path"],
                        ),
                    ),
                ]
            )
        )
    if web_search:
        tools_cfg.append(types_mod.Tool(google_search=types_mod.GoogleSearch()))

    cfg_kwargs: dict[str, Any] = {"system_instruction": system_instruction}
    if temperature is not None:
        cfg_kwargs["temperature"] = temperature
    if tools_cfg:
        cfg_kwargs["tools"] = tools_cfg
    config = types_mod.GenerateContentConfig(**cfg_kwargs)

    contents: list[Any] = []
    turns_out: list[dict[str, str]] = []
    kb_files_read: list[str] = []
    grounding_urls: list[str] = []
    total_in = 0
    total_out = 0
    has_token_stats = False
    t0 = time.perf_counter()

    try:
        for turn_idx, prompt in enumerate(prompts):
            turn_images = image_paths if turn_idx == 0 else []
            user_parts = _build_user_parts(prompt, turn_images, types_mod)
            contents.append(types_mod.Content(role="user", parts=user_parts))

            answer_text = ""
            for _round in range(MAX_TOOL_ROUNDS):
                resp = _generate_with_retry(client, model, contents, config, delay_sec=delay_sec)
                for u in _extract_grounding_urls(resp):
                    if u not in grounding_urls:
                        grounding_urls.append(u)
                usage = getattr(resp, "usage_metadata", None)
                if usage is not None:
                    has_token_stats = True
                    total_in += getattr(usage, "prompt_token_count", 0) or 0
                    total_out += getattr(usage, "candidates_token_count", 0) or 0

                func_calls = getattr(resp, "function_calls", None) or []
                if mode == "tools" and func_calls:
                    cand = resp.candidates[0] if resp.candidates else None
                    if cand and cand.content:
                        contents.append(cand.content)

                    response_parts = []
                    for fc in func_calls:
                        fn_name = fc.name
                        fn_args = dict(fc.args or {})
                        if fn_name == "list_kb_files":
                            fn_result = {"files": sorted(bundle.kb_files)}
                        elif fn_name == "read_kb_file":
                            req_path = str(fn_args.get("path", ""))
                            norm = _normalize_kb_path(req_path, bundle)
                            if norm is None:
                                fn_result = {
                                    "error": f"Unknown file '{req_path}'. Available: {sorted(bundle.kb_files)}"
                                }
                            else:
                                if norm not in kb_files_read:
                                    kb_files_read.append(norm)
                                fn_result = {"path": norm, "content": bundle.kb_files[norm]}
                        else:
                            fn_result = {"error": f"Unsupported tool: {fn_name}"}

                        response_parts.append(
                            types_mod.Part.from_function_response(name=fn_name, response=fn_result)
                        )
                    contents.append(types_mod.Content(role="user", parts=response_parts))
                    continue

                answer_text = _extract_response_text(resp)
                cand = resp.candidates[0] if resp.candidates else None
                if cand and cand.content:
                    contents.append(cand.content)
                else:
                    contents.append(
                        types_mod.Content(role="model", parts=[types_mod.Part.from_text(text=answer_text)])
                    )
                break

            turns_out.append({"prompt": prompt, "response": answer_text})

        latency = time.perf_counter() - t0
        final_resp = turns_out[-1]["response"] if turns_out else ""
        return {
            "variant": bundle.variant,
            "turns": turns_out,
            "final_response": final_resp,
            "latency_sec": round(latency, 3),
            "input_tokens": total_in if has_token_stats else None,
            "output_tokens": total_out if has_token_stats else None,
            "kb_files_read": kb_files_read if mode == "tools" else None,
            "grounding_urls": grounding_urls or None,
            "evaluation": evaluate_response(final_resp, case),
            "error": None,
        }
    except Exception as exc:
        latency = time.perf_counter() - t0
        return {
            "variant": bundle.variant,
            "turns": turns_out,
            "final_response": "",
            "latency_sec": round(latency, 3),
            "input_tokens": total_in if has_token_stats else None,
            "output_tokens": total_out if has_token_stats else None,
            "kb_files_read": kb_files_read if mode == "tools" else None,
            "evaluation": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _run_judge(
    client: Any,
    types_mod: Any,
    model: str,
    case: dict[str, Any],
    resp_a: str,
    resp_b: str,
) -> str:
    judge_prompt = (
        "Ти — нейтральний рецензент мобільного асистента для настільної гри Kemet: Blood and Sand (2P).\n"
        "Порівняй дві відповіді на той самий запит гравця за 4 критеріями:\n"
        "1. Точність і відсутність вигадок.\n"
        "2. Зрозумілість для людини (проста жива мова замість сухої бюрократії).\n"
        "3. Мобільний формат (стислість, прості списки, без таблиць, без сирих ID зон).\n"
        "4. Практична користь за столом.\n\n"
        f"Запит гравця: {' | '.join(case['prompts'])}\n"
        f"Фокус перевірки: {case.get('focus', 'загальна якість')}\n\n"
        f"=== ВІДПОВІДЬ A (Deployed) ===\n{resp_a}\n\n"
        f"=== ВІДПОВІДЬ B (Local) ===\n{resp_b}\n\n"
        "Дай коротку відповідь українською (4-6 пунктів списком): головні відмінності, ризики та вердикт (A / B / Рівно)."
    )
    resp = _generate_with_retry(
        client,
        model,
        judge_prompt,
        types_mod.GenerateContentConfig(temperature=0.1),
    )
    return _extract_response_text(resp)


def _load_cases(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.prompt:
        return [
            {
                "id": "adhoc_prompt",
                "title": "Разовий запит із CLI",
                "lang": args.lang or "",
                "tags": ["adhoc"],
                "focus": "Порівняння відповідей на довільний запит",
                "prompts": [args.prompt],
                "images": args.image or [],
            }
        ]

    suite_path = args.suite.resolve()
    if not suite_path.exists():
        raise FileNotFoundError(f"Prompt suite not found: {suite_path}")
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    cases: list[dict[str, Any]] = suite.get("cases", [])

    if args.cases:
        wanted = {c.strip() for c in args.cases.split(",") if c.strip()}
        cases = [c for c in cases if c.get("id") in wanted]
    if args.tag:
        wanted_tags = {t.strip().lower() for t in args.tag.split(",") if t.strip()}
        cases = [c for c in cases if wanted_tags & {t.lower() for t in (c.get("tags") or [])}]
    if not cases:
        raise ValueError("No test cases matched your filter (--cases / --tag).")
    return cases


def _save_run(run_dir: Path, payload: dict[str, Any]) -> tuple[Path, Path]:
    run_dir.mkdir(parents=True, exist_ok=True)
    json_path = run_dir / "results.json"
    md_path = run_dir / "report.md"
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown_report(payload), encoding="utf-8")
    return json_path, md_path


def _run_interactive(
    client: Any,
    types_mod: Any,
    deployed: SkillBundle,
    local: SkillBundle,
    diff: dict[str, Any],
    args: argparse.Namespace,
    model: str,
) -> int:
    print("=== Interactive Kemet Mobile A/B Sandbox ===")
    print(f"Model: {model} | Mode: {args.mode} | Dry-run: {args.dry_run}")
    print(f"A (deployed): {deployed.source_label}")
    print(f"B (local):    {local.source_label}")
    print("Commands: /exit (save & quit), /image <path> (attach photo to next prompt)")
    print("")

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-interactive"
    case_results: list[dict[str, Any]] = []
    pending_images: list[str] = []
    idx = 0

    while True:
        try:
            user_line = input("Prompt > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("")
            break
        if not user_line:
            continue
        if user_line.lower() in ("/exit", "/quit", "exit", "quit"):
            break
        if user_line.startswith("/image "):
            img = user_line[len("/image ") :].strip().strip('"')
            try:
                resolved = _resolve_image_path(img)
                pending_images.append(str(resolved))
                print(f"  [Attached image for next prompt: {resolved}]")
            except FileNotFoundError as exc:
                print(f"  [Error] {exc}")
            continue

        idx += 1
        case = {
            "id": f"interactive_{idx:02d}",
            "title": f"Інтерактивний запит #{idx}",
            "lang": args.lang or "",
            "tags": ["interactive"],
            "focus": "Інтерактивне порівняння A vs B",
            "prompts": [user_line],
            "images": list(pending_images),
        }
        pending_images.clear()

        res_a = (
            _run_bundle_case(
                client, types_mod, deployed, case, model, args.mode, args.temperature, args.dry_run,
                web_search=args.web_search, delay_sec=args.delay,
            )
            if args.only in (None, "deployed")
            else None
        )
        res_b = (
            _run_bundle_case(
                client, types_mod, local, case, model, args.mode, args.temperature, args.dry_run,
                web_search=args.web_search, delay_sec=args.delay,
            )
            if args.only in (None, "local")
            else None
        )

        print("\n--- A (DEPLOYED) ---")
        print(res_a["error"] if res_a and res_a["error"] else (res_a["final_response"] if res_a else "(skipped)"))
        print("\n--- B (LOCAL) ---")
        print(res_b["error"] if res_b and res_b["error"] else (res_b["final_response"] if res_b else "(skipped)"))
        print("\n" + "=" * 60 + "\n")

        entry: dict[str, Any] = dict(case)
        entry["deployed"] = res_a
        entry["local"] = res_b
        case_results.append(entry)

    if case_results:
        payload = {
            "meta": {
                "run_id": run_id,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "runner": "gemini-api",
                "model": model,
                "mode": args.mode,
                "temperature": args.temperature,
                "dry_run": args.dry_run,
            },
            "bundles": {"deployed": deployed.summary_dict(), "local": local.summary_dict()},
            "diff": diff,
            "cases": case_results,
        }
        _, md_path = _save_run(RUNS_DIR / run_id, payload)
        print(f"Saved session report: {md_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    _configure_utf8()
    _load_env()

    parser = argparse.ArgumentParser(
        description="Run A/B simulation of Kemet mobile skill (deployed vs local) via Gemini API."
    )
    parser.add_argument("--suite", type=Path, default=DEFAULT_SUITE_PATH, help="Path to prompt suite JSON.")
    parser.add_argument("--cases", default=None, help="Comma-separated case IDs from suite to run.")
    parser.add_argument("--tag", default=None, help="Comma-separated tags to filter cases (e.g. errata,images).")
    parser.add_argument("--prompt", default=None, help="Run a single ad-hoc prompt instead of suite.")
    parser.add_argument("--image", action="append", default=[], help="Attach image file(s) to --prompt.")
    parser.add_argument("--lang", default=None, choices=["ua", "ru"], help="Expected language for --prompt.")
    parser.add_argument("--interactive", action="store_true", help="Start interactive side-by-side A/B REPL.")
    parser.add_argument(
        "--model",
        default=os.environ.get("GEMINI_MODEL", DEFAULT_MODEL),
        help=f"Gemini model ID (default: env GEMINI_MODEL or {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--mode",
        choices=["full", "tools"],
        default="full",
        help="Simulation mode: 'full' (all kb/*.md attached) or 'tools' (on-demand read_kb_file tool calls).",
    )
    parser.add_argument(
        "--only",
        choices=["deployed", "local"],
        default=None,
        help="Run only one side (useful while iterating quickly).",
    )
    parser.add_argument("--temperature", type=float, default=0.2, help="Sampling temperature (default: 0.2).")
    parser.add_argument("--web-search", action="store_true", help="Enable Google Search grounding (best with --mode full).")
    parser.add_argument("--delay", type=float, default=0.0, help="Optional pause (seconds) before each API call (Free Tier friendly).")
    parser.add_argument("--deployed-zip", type=Path, default=None, help="Override deployed zip path.")
    parser.add_argument("--judge", action="store_true", help="Ask Gemini to compare A vs B after each case.")
    parser.add_argument("--dry-run", action="store_true", help="Validate sandboxes & pipeline with zero API calls.")
    parser.add_argument("--run-name", default=None, help="Optional suffix for runs/<timestamp>-<name>/ folder.")
    args = parser.parse_args(argv)

    # Always refresh isolated sandboxes first so B matches live local files
    deployed = stage_deployed_sandbox(args.deployed_zip)
    local = stage_local_sandbox()
    diff = diff_bundles(deployed, local)

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    client = None
    types_mod = None

    if not args.dry_run:
        if not api_key:
            print("Error: GEMINI_API_KEY is not set.", file=sys.stderr)
            print("Options:", file=sys.stderr)
            print(f"  1. Copy {SANDBOX_ROOT / '.env.example'} to {SANDBOX_ROOT / '.env'} and set GEMINI_API_KEY.", file=sys.stderr)
            print("  2. Run with --dry-run to validate sandboxes/suite offline.", file=sys.stderr)
            print("  3. Or run A/B in Antigravity via isolated subagents (see sandbox-testing/README.md).", file=sys.stderr)
            return 2

        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            print(f"Error: google-genai SDK not installed ({exc}). Run: pip install google-genai", file=sys.stderr)
            return 2

        client = genai.Client(api_key=api_key)
        types_mod = types

    if args.interactive:
        return _run_interactive(client, types_mod, deployed, local, diff, args, args.model)

    if args.web_search and args.mode == "tools":
        print("[Note] Gemini API may restrict combining custom function tools with Google Search; use --mode full with --web-search if needed.")

    cases = _load_cases(args)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = f"-{args.run_name}" if args.run_name else ("-dryrun" if args.dry_run else "")
    run_id = f"{stamp}{suffix}"

    print(f"=== Kemet Mobile A/B Run: {run_id} ===")
    print(f"Model: {args.model} | Mode: {args.mode} | Cases: {len(cases)} | Dry-run: {args.dry_run}")
    print(f"A (deployed): {deployed.source_label}")
    print(f"B (local):    {local.source_label}")
    if not diff["has_changes"]:
        print("[Note] deployed and local are currently identical (expected before local edits).")
    else:
        print(f"Changed files: {', '.join(diff['modified'] + diff['added'] + diff['removed'])}")
    print("")

    case_results: list[dict[str, Any]] = []
    for i, case in enumerate(cases, start=1):
        cid = case["id"]
        print(f"[{i}/{len(cases)}] {cid} — {case.get('title', cid)}")

        res_a = (
            _run_bundle_case(
                client, types_mod, deployed, case, args.model, args.mode, args.temperature, args.dry_run,
                web_search=args.web_search, delay_sec=args.delay,
            )
            if args.only in (None, "deployed")
            else None
        )
        res_b = (
            _run_bundle_case(
                client, types_mod, local, case, args.model, args.mode, args.temperature, args.dry_run,
                web_search=args.web_search, delay_sec=args.delay,
            )
            if args.only in (None, "local")
            else None
        )

        if res_a:
            sc_a = res_a["evaluation"]["score"] if res_a.get("evaluation") else None
            st_a = f"{sc_a['passed']}/{sc_a['total']}" if sc_a else f"ERR: {res_a.get('error')}"
            print(f"  A (deployed): {st_a} | {res_a.get('latency_sec')}s")
        if res_b:
            sc_b = res_b["evaluation"]["score"] if res_b.get("evaluation") else None
            st_b = f"{sc_b['passed']}/{sc_b['total']}" if sc_b else f"ERR: {res_b.get('error')}"
            print(f"  B (local):    {st_b} | {res_b.get('latency_sec')}s")

        judge_text = None
        if args.judge and not args.dry_run and res_a and res_b and not res_a.get("error") and not res_b.get("error"):
            try:
                judge_text = _run_judge(
                    client, types_mod, args.model, case, res_a["final_response"], res_b["final_response"]
                )
            except Exception as exc:
                judge_text = f"Помилка судді: {type(exc).__name__}: {exc}"

        entry = dict(case)
        entry["deployed"] = res_a
        entry["local"] = res_b
        if judge_text:
            entry["judge"] = judge_text
        case_results.append(entry)

    payload = {
        "meta": {
            "run_id": run_id,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "runner": "gemini-api",
            "model": args.model,
            "mode": args.mode,
            "temperature": args.temperature,
            "dry_run": args.dry_run,
        },
        "bundles": {
            "deployed": deployed.summary_dict(),
            "local": local.summary_dict(),
        },
        "diff": diff,
        "cases": case_results,
    }

    json_path, md_path = _save_run(RUNS_DIR / run_id, payload)
    print("")
    print(f"Saved JSON:   {json_path}")
    print(f"Saved Report: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
