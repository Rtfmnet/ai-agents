#!/usr/bin/env python3
"""Prepare isolated A/B sandboxes (deployed vs local), inspect diffs, freeze baseline, or build kemet2 zip."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lib.sandbox_io import (
    BASELINE_MANIFEST,
    BASELINE_ZIP,
    DEPLOYED_ZIP_DEFAULT,
    build_kemet2_zip,
    diff_bundles,
    freeze_baseline,
    sha256_file,
    stage_deployed_sandbox,
    stage_local_sandbox,
    unfreeze_baseline,
    validate_gemini_limits,
)


def _configure_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8()

    parser = argparse.ArgumentParser(
        description="Stage isolated deployed (A) and local (B) sandboxes for Kemet mobile skill A/B testing."
    )
    parser.add_argument(
        "--deployed-zip",
        type=Path,
        default=None,
        help="Optional path to a specific deployed kemet-skill.zip (overrides default/pinned baseline).",
    )
    parser.add_argument(
        "--freeze-baseline",
        action="store_true",
        help="Pin current mobile/deployment/kemet-skill.zip into sandbox-testing/baseline/kemet-skill.zip.",
    )
    parser.add_argument(
        "--unfreeze-baseline",
        action="store_true",
        help="Remove pinned baseline snapshot so A compares directly against mobile/deployment/kemet-skill.zip.",
    )
    parser.add_argument(
        "--show-diff",
        action="store_true",
        help="Print unified diff for modified files between deployed (A) and local (B).",
    )
    parser.add_argument(
        "--build-kemet2",
        action="store_true",
        help="Also build sandbox-testing/artifacts/kemet2-skill.zip from local files for parallel phone testing.",
    )
    parser.add_argument(
        "--kemet2-name",
        default="kemet2",
        help="Skill name for --build-kemet2 (default: kemet2).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON summary.",
    )
    args = parser.parse_args(argv)

    if args.freeze_baseline and args.unfreeze_baseline:
        print("Error: cannot combine --freeze-baseline and --unfreeze-baseline.", file=sys.stderr)
        return 2

    if args.freeze_baseline:
        manifest = freeze_baseline(args.deployed_zip)
        if not args.json:
            print(f"[Baseline frozen] {BASELINE_ZIP}")
            print(f"  sha256: {manifest['sha256']}")
            print(f"  source: {manifest['source_path']}")

    if args.unfreeze_baseline:
        removed = unfreeze_baseline()
        if not args.json:
            print("[Baseline unfrozen]" if removed else "[Baseline] No pinned snapshot existed.")

    deployed = stage_deployed_sandbox(args.deployed_zip)
    local = stage_local_sandbox()
    diff = diff_bundles(deployed, local)

    issues_a = validate_gemini_limits(deployed)
    issues_b = validate_gemini_limits(local)

    kemet2_path: Path | None = None
    if args.build_kemet2:
        kemet2_path = build_kemet2_zip(local, skill_name=args.kemet2_name)

    baseline_notice: str | None = None
    if BASELINE_ZIP.exists() and DEPLOYED_ZIP_DEFAULT.exists() and args.deployed_zip is None:
        if sha256_file(BASELINE_ZIP) != sha256_file(DEPLOYED_ZIP_DEFAULT):
            baseline_notice = (
                "Note: pinned baseline differs from mobile/deployment/kemet-skill.zip "
                "(use --unfreeze-baseline or --freeze-baseline if you deployed a newer zip)."
            )

    if args.json:
        out = {
            "deployed": deployed.summary_dict(),
            "local": local.summary_dict(),
            "diff": diff,
            "limits_issues": {"deployed": issues_a, "local": issues_b},
            "kemet2_zip": str(kemet2_path) if kemet2_path else None,
            "baseline_pinned": BASELINE_ZIP.exists(),
            "baseline_manifest": json.loads(BASELINE_MANIFEST.read_text(encoding="utf-8"))
            if BASELINE_MANIFEST.exists()
            else None,
            "baseline_notice": baseline_notice,
        }
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if not issues_b else 1

    print("=== Kemet Mobile A/B Sandboxes Ready ===")
    print(f"A (deployed): {deployed.root_dir}")
    print(f"  source: {deployed.source_label}")
    if deployed.source_sha256:
        print(f"  zip sha256: {deployed.source_sha256[:16]}...")
    print(f"  skill: name={deployed.name!r}, desc={len(deployed.description)} chars, kb={len(deployed.kb_files)} files")

    print(f"B (local):    {local.root_dir}")
    print(f"  source: {local.source_label}")
    print(f"  skill: name={local.name!r}, desc={len(local.description)} chars, kb={len(local.kb_files)} files")

    if baseline_notice:
        print(f"\n[!] {baseline_notice}")

    if issues_a:
        print("\n[!] Gemini limit issues in A (deployed):")
        for item in issues_a:
            print(f"  - {item}")
    if issues_b:
        print("\n[!] Gemini limit issues in B (local):")
        for item in issues_b:
            print(f"  - {item}")

    print("\n--- Diff (deployed -> local) ---")
    if not diff["has_changes"]:
        print("No differences yet (deployed and local files are identical).")
    else:
        if diff["added"]:
            print("Added:   ", ", ".join(diff["added"]))
        if diff["removed"]:
            print("Removed: ", ", ".join(diff["removed"]))
        if diff["modified"]:
            print("Modified:", ", ".join(diff["modified"]))
        if args.show_diff:
            for rel, patch in diff["unified_diffs"].items():
                print(f"\n>>> {rel}")
                print(patch.rstrip())
        else:
            print("(Run with --show-diff to view exact line-by-line patch.)")

    if kemet2_path:
        print(f"\n[Built parallel test skill] {kemet2_path} ({kemet2_path.stat().st_size} bytes)")
        print(f"  Upload to gemini.google.com -> Customize -> Skills as `{args.kemet2_name}` to A/B test on phone.")

    return 0 if not issues_b else 1


if __name__ == "__main__":
    raise SystemExit(main())
