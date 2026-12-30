#!/usr/bin/env python3
"""Re-evaluate an existing results.json or initialize a manual/subagent A/B run template."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib.evaluator import evaluate_response
from lib.reporter import render_markdown_report
from lib.sandbox_io import (
    RUNS_DIR,
    SANDBOX_ROOT,
    diff_bundles,
    stage_deployed_sandbox,
    stage_local_sandbox,
)

DEFAULT_SUITE_PATH = SANDBOX_ROOT / "prompts" / "suite.json"


def _configure_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def init_template(run_name: str, suite_path: Path, runner: str) -> Path:
    deployed = stage_deployed_sandbox()
    local = stage_local_sandbox()
    diff = diff_bundles(deployed, local)
    suite = json.loads(suite_path.read_text(encoding="utf-8"))

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_id = f"{stamp}-{run_name}" if run_name else f"{stamp}-manual"
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    cases_out: list[dict[str, Any]] = []
    for case in suite.get("cases", []):
        entry = dict(case)
        entry["deployed"] = {
            "variant": "deployed",
            "turns": [{"prompt": p, "response": ""} for p in case.get("prompts", [])],
            "final_response": "",
            "latency_sec": None,
            "input_tokens": None,
            "output_tokens": None,
            "kb_files_read": None,
            "evaluation": None,
            "error": None,
        }
        entry["local"] = {
            "variant": "local",
            "turns": [{"prompt": p, "response": ""} for p in case.get("prompts", [])],
            "final_response": "",
            "latency_sec": None,
            "input_tokens": None,
            "output_tokens": None,
            "kb_files_read": None,
            "evaluation": None,
            "error": None,
        }
        cases_out.append(entry)

    payload = {
        "meta": {
            "run_id": run_id,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "runner": runner,
            "model": "manual-or-subagent",
            "mode": "isolated-sandbox",
            "temperature": None,
            "dry_run": False,
        },
        "bundles": {"deployed": deployed.summary_dict(), "local": local.summary_dict()},
        "diff": diff,
        "cases": cases_out,
    }
    json_path = run_dir / "results.json"
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return json_path


def evaluate_file(results_path: Path) -> Path:
    payload = json.loads(results_path.read_text(encoding="utf-8"))
    for case in payload.get("cases", []):
        for side in ("deployed", "local"):
            item = case.get(side)
            if not item or item.get("error"):
                continue
            final_text = item.get("final_response") or ""
            if not final_text and item.get("turns"):
                final_text = item["turns"][-1].get("response") or ""
                item["final_response"] = final_text
            if final_text.strip():
                item["evaluation"] = evaluate_response(final_text, case)

    results_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    report_path = results_path.parent / "report.md"
    report_path.write_text(render_markdown_report(payload), encoding="utf-8")
    return report_path


def main(argv: list[str] | None = None) -> int:
    _configure_utf8()

    parser = argparse.ArgumentParser(
        description="Evaluate an A/B results.json and build report.md, or initialize a blank run template."
    )
    parser.add_argument("results_json", nargs="?", type=Path, help="Path to runs/<id>/results.json to evaluate.")
    parser.add_argument("--init-template", default=None, help="Create a blank results.json template with this suffix.")
    parser.add_argument("--runner", default="antigravity-subagents", help="Runner label for --init-template.")
    parser.add_argument("--suite", type=Path, default=DEFAULT_SUITE_PATH, help="Prompt suite for --init-template.")
    args = parser.parse_args(argv)

    if args.init_template is not None:
        json_path = init_template(args.init_template, args.suite.resolve(), args.runner)
        print(f"Created template: {json_path}")
        print(f"Fill responses and run: python evaluate_run.py \"{json_path}\"")
        return 0

    if not args.results_json:
        parser.print_help()
        return 2

    target = args.results_json.resolve()
    if not target.exists():
        print(f"Error: file not found: {target}", file=sys.stderr)
        return 2

    report_path = evaluate_file(target)
    print(f"Updated JSON:   {target}")
    print(f"Updated Report: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
