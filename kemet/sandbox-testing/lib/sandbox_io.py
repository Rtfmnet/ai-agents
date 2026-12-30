"""Sandbox staging, zip extraction, diffing, and kemet2 packaging."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SANDBOX_ROOT = Path(__file__).resolve().parent.parent
PROJECT_ROOT = SANDBOX_ROOT.parent
MOBILE_DIR = PROJECT_ROOT / "mobile"
KB_DIR = PROJECT_ROOT / "kb"
DEPLOY_DIR = MOBILE_DIR / "deployment"
DEPLOYED_ZIP_DEFAULT = DEPLOY_DIR / "kemet-skill-v1.0.zip"
BASELINE_DIR = SANDBOX_ROOT / "baseline"
BASELINE_ZIP = BASELINE_DIR / "kemet-skill.zip"
BASELINE_MANIFEST = BASELINE_DIR / "manifest.json"
SANDBOXES_DIR = SANDBOX_ROOT / "sandboxes"
ARTIFACTS_DIR = SANDBOX_ROOT / "artifacts"
RUNS_DIR = SANDBOX_ROOT / "runs"

GEMINI_MAX_NAME_LEN = 64
GEMINI_MAX_DESC_LEN = 1024
GEMINI_MAX_FILES = 100
GEMINI_MAX_BYTES = 100 * 1024 * 1024


@dataclass
class SkillBundle:
    variant: str
    root_dir: Path
    source_label: str
    source_sha256: str | None
    skill_md_raw: str
    name: str
    description: str
    body: str
    kb_files: dict[str, str]
    file_hashes: dict[str, str]

    def summary_dict(self) -> dict[str, Any]:
        return {
            "variant": self.variant,
            "root_dir": str(self.root_dir),
            "source_label": self.source_label,
            "source_sha256": self.source_sha256,
            "skill_name": self.name,
            "description_len": len(self.description),
            "skill_body_chars": len(self.body),
            "kb_file_count": len(self.kb_files),
            "kb_total_chars": sum(len(v) for v in self.kb_files.values()),
            "file_hashes": self.file_hashes,
        }


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def parse_skill_frontmatter(raw_text: str) -> tuple[str, str, str]:
    """Parse YAML frontmatter (name, description) and return (name, description, body)."""
    normalized = raw_text.replace("\r\n", "\n")
    match = re.match(r"^---\n(.*?)\n---\n?(.*)$", normalized, flags=re.DOTALL)
    if not match:
        return "", "", normalized.strip()

    header, body = match.group(1), match.group(2).strip()
    name = ""
    description = ""

    for line in header.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("name:"):
            name = _unquote_yaml(stripped[len("name:") :].strip())
        elif stripped.startswith("description:"):
            description = _unquote_yaml(stripped[len("description:") :].strip())

    return name, description, body


def _unquote_yaml(val: str) -> str:
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        inner = val[1:-1]
        if val[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner
    return val


def resolve_deployed_zip(explicit_zip: Path | None = None) -> tuple[Path, str]:
    """Return (zip_path, label) for the deployed baseline version."""
    if explicit_zip is not None:
        resolved = explicit_zip.resolve()
        if not resolved.exists():
            raise FileNotFoundError(f"Explicit deployed zip not found: {resolved}")
        return resolved, f"custom:{resolved}"

    if BASELINE_ZIP.exists():
        return BASELINE_ZIP, "sandbox-testing/baseline/kemet-skill.zip (pinned baseline)"

    if not DEPLOYED_ZIP_DEFAULT.exists():
        raise FileNotFoundError(
            f"Deployed zip not found at {DEPLOYED_ZIP_DEFAULT}. "
            "Run mobile/build.ps1 or pass --deployed-zip."
        )
    return DEPLOYED_ZIP_DEFAULT, f"mobile/deployment/{DEPLOYED_ZIP_DEFAULT.name}"


def freeze_baseline(source_zip: Path | None = None) -> dict[str, Any]:
    """Copy the current deployed zip into sandbox-testing/baseline/ so rebuilds won't overwrite it."""
    src = (source_zip or DEPLOYED_ZIP_DEFAULT).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Cannot freeze baseline; missing {src}")

    BASELINE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, BASELINE_ZIP)

    manifest = {
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_path": str(src),
        "source_mtime_utc": datetime.fromtimestamp(src.stat().st_mtime, tz=timezone.utc).isoformat(),
        "sha256": sha256_file(BASELINE_ZIP),
        "size_bytes": BASELINE_ZIP.stat().st_size,
    }
    BASELINE_MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def unfreeze_baseline() -> bool:
    """Remove pinned baseline snapshot so tests compare directly against mobile/deployment/kemet-skill.zip."""
    removed = False
    for path in (BASELINE_ZIP, BASELINE_MANIFEST):
        if path.exists():
            path.unlink()
            removed = True
    return removed


def _clean_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def stage_deployed_sandbox(explicit_zip: Path | None = None) -> SkillBundle:
    """Unpack deployed kemet-skill.zip into sandbox-testing/sandboxes/deployed/."""
    zip_path, label = resolve_deployed_zip(explicit_zip)
    target_dir = SANDBOXES_DIR / "deployed"
    _clean_dir(target_dir)

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Unsafe zip entry path: {info.filename}")
            dest = target_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(info.filename))

    return load_bundle_from_dir(
        variant="deployed",
        root_dir=target_dir,
        source_label=label,
        source_sha256=sha256_file(zip_path),
    )


def stage_local_sandbox() -> SkillBundle:
    """Stage live local mobile/SKILL.md + kb/*.md (matching mobile/build.ps1) into sandboxes/local/."""
    skill_src = MOBILE_DIR / "SKILL.md"
    if not skill_src.exists():
        raise FileNotFoundError(f"Missing local skill file: {skill_src}")
    if not KB_DIR.exists():
        raise FileNotFoundError(f"Missing local kb directory: {KB_DIR}")

    kb_sources = sorted(
        p for p in KB_DIR.iterdir() if p.is_file() and p.suffix.lower() == ".md" and p.name != "README.md"
    )
    if not kb_sources:
        raise FileNotFoundError(f"No knowledge base .md files found in {KB_DIR}")

    target_dir = SANDBOXES_DIR / "local"
    target_kb = target_dir / "kb"
    _clean_dir(target_dir)
    target_kb.mkdir(parents=True, exist_ok=True)

    shutil.copy2(skill_src, target_dir / "SKILL.md")
    for src in kb_sources:
        shutil.copy2(src, target_kb / src.name)

    return load_bundle_from_dir(
        variant="local",
        root_dir=target_dir,
        source_label="mobile/SKILL.md + kb/*.md (live workspace)",
        source_sha256=None,
    )


def load_bundle_from_dir(
    variant: str,
    root_dir: Path,
    source_label: str,
    source_sha256: str | None = None,
) -> SkillBundle:
    """Load an already-staged sandbox directory into a SkillBundle."""
    skill_path = root_dir / "SKILL.md"
    if not skill_path.exists():
        raise FileNotFoundError(f"Missing SKILL.md inside {root_dir}")

    skill_raw = skill_path.read_text(encoding="utf-8")
    name, description, body = parse_skill_frontmatter(skill_raw)

    kb_files: dict[str, str] = {}
    file_hashes: dict[str, str] = {"SKILL.md": sha256_file(skill_path)}

    kb_dir = root_dir / "kb"
    if kb_dir.exists():
        for path in sorted(p for p in kb_dir.iterdir() if p.is_file()):
            rel = f"kb/{path.name}"
            kb_files[rel] = path.read_text(encoding="utf-8")
            file_hashes[rel] = sha256_file(path)

    return SkillBundle(
        variant=variant,
        root_dir=root_dir,
        source_label=source_label,
        source_sha256=source_sha256,
        skill_md_raw=skill_raw,
        name=name,
        description=description,
        body=body,
        kb_files=kb_files,
        file_hashes=file_hashes,
    )


def validate_gemini_limits(bundle: SkillBundle) -> list[str]:
    """Check Gemini Skills packaging constraints; returns list of issues (empty = valid)."""
    issues: list[str] = []
    if not bundle.name:
        issues.append("SKILL.md frontmatter missing `name`")
    elif len(bundle.name) > GEMINI_MAX_NAME_LEN:
        issues.append(f"name too long ({len(bundle.name)} > {GEMINI_MAX_NAME_LEN})")

    if not bundle.description:
        issues.append("SKILL.md frontmatter missing `description`")
    elif len(bundle.description) > GEMINI_MAX_DESC_LEN:
        issues.append(f"description too long ({len(bundle.description)} > {GEMINI_MAX_DESC_LEN})")

    all_files = sorted(p for p in bundle.root_dir.rglob("*") if p.is_file())
    if len(all_files) > GEMINI_MAX_FILES:
        issues.append(f"too many files ({len(all_files)} > {GEMINI_MAX_FILES})")

    total_bytes = sum(p.stat().st_size for p in all_files)
    if total_bytes > GEMINI_MAX_BYTES:
        issues.append(f"bundle too large ({total_bytes} B > {GEMINI_MAX_BYTES} B)")

    return issues


def diff_bundles(deployed: SkillBundle, local: SkillBundle) -> dict[str, Any]:
    """Compare deployed vs local bundles file-by-file and generate unified diffs."""
    all_keys = sorted(set(deployed.file_hashes) | set(local.file_hashes))
    added: list[str] = []
    removed: list[str] = []
    modified: list[str] = []
    unchanged: list[str] = []
    unified_diffs: dict[str, str] = {}

    def _get_text(bundle: SkillBundle, key: str) -> str:
        if key == "SKILL.md":
            return bundle.skill_md_raw.replace("\r\n", "\n")
        return bundle.kb_files[key].replace("\r\n", "\n")

    for key in all_keys:
        in_a = key in deployed.file_hashes
        in_b = key in local.file_hashes
        if in_a and not in_b:
            removed.append(key)
        elif in_b and not in_a:
            added.append(key)
        else:
            text_a = _get_text(deployed, key)
            text_b = _get_text(local, key)
            if text_a == text_b:
                unchanged.append(key)
            else:
                modified.append(key)
                diff_lines = difflib.unified_diff(
                    text_a.splitlines(keepends=True),
                    text_b.splitlines(keepends=True),
                    fromfile=f"deployed/{key}",
                    tofile=f"local/{key}",
                    n=2,
                )
                unified_diffs[key] = "".join(diff_lines)

    return {
        "has_changes": bool(added or removed or modified),
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchanged": unchanged,
        "unified_diffs": unified_diffs,
    }


def build_kemet2_zip(local_bundle: SkillBundle, skill_name: str = "kemet2") -> Path:
    """Package local sandbox as a parallel Gemini test skill (default: kemet2-skill.zip)."""
    if not re.match(r"^[a-z0-9][a-z0-9_-]{0,63}$", skill_name):
        raise ValueError(f"Invalid Gemini skill name: {skill_name!r}")

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = ARTIFACTS_DIR / f"{skill_name}-skill.zip"

    raw_skill = local_bundle.skill_md_raw.replace("\r\n", "\n")
    replaced, count = re.subn(
        r"(?m)^name:\s*.*$",
        f"name: {skill_name}",
        raw_skill,
        count=1,
    )
    if count != 1:
        raise ValueError("Could not rewrite `name:` in SKILL.md frontmatter")

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SKILL.md", replaced.encode("utf-8"))
        for rel in sorted(local_bundle.kb_files):
            file_path = local_bundle.root_dir / rel
            # Force forward slashes for cross-platform Gemini zip readers
            zf.write(file_path, arcname=rel.replace("\\", "/"))

    return zip_path
