from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS_ROOT = REPO_ROOT / ".harness"
ACTIVE_ROOT = HARNESS_ROOT / "plans" / "active"
INFERENCE_HARNESS_ROOT = REPO_ROOT / "paddleocr-server" / ".harness"
INFERENCE_AGENTS = REPO_ROOT / "paddleocr-server" / "AGENTS.md"
REQUIRED_FIELDS = {"status", "owner", "created", "updated", "scope", "supersedes", "blocked_by"}
LINK_PATTERN = re.compile(r"(?<!!)\[[^]]+\]\(([^)]+)\)")
HEADING_PATTERN = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")
INLINE_LINK_PATTERN = re.compile(r"\[([^\]]+)\]\([^)]+\)")
FENCE_PATTERN = re.compile(r"^ {0,3}(?P<marker>`{3,}|~{3,})(?P<suffix>.*)$")


def _front_matter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8-sig")
    if not text.startswith("---\n"):
        raise ValueError("missing YAML front matter")
    try:
        raw = text.split("---\n", 2)[1]
    except IndexError as exc:
        raise ValueError("unterminated YAML front matter") from exc
    values: dict[str, str] = {}
    for line in raw.splitlines():
        if line and not line.startswith((" ", "-")) and ":" in line:
            key, value = line.split(":", 1)
            values[key.strip()] = value.strip()
    return values


def _check_active_plans(errors: list[str]) -> None:
    index = (ACTIVE_ROOT / "README.md").read_text(encoding="utf-8-sig")
    for path in sorted(ACTIVE_ROOT.glob("*.md")):
        if path.name == "README.md":
            continue
        try:
            metadata = _front_matter(path)
        except ValueError as exc:
            errors.append(f"{path.relative_to(REPO_ROOT)}: {exc}")
            continue
        missing = REQUIRED_FIELDS - metadata.keys()
        if missing:
            errors.append(f"{path.relative_to(REPO_ROOT)}: missing fields {sorted(missing)}")
        if metadata.get("status") != "active":
            errors.append(f"{path.relative_to(REPO_ROOT)}: active plan status must be active")
        filename_date = path.name[:10]
        if metadata.get("created") != filename_date:
            errors.append(f"{path.relative_to(REPO_ROOT)}: created date must match filename")
        if path.name not in index:
            errors.append(f"{path.relative_to(REPO_ROOT)}: missing from active plan index")


def _slugify_heading(heading: str) -> str:
    text = INLINE_LINK_PATTERN.sub(r"\1", heading).strip().lower()
    text = re.sub(r"[`*~]", "", text)
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s+", "-", text).strip("-")


def _heading_anchors(path: Path, cache: dict[Path, set[str]]) -> set[str]:
    if path in cache:
        return cache[path]
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    fence: str | None = None
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        fence_match = FENCE_PATTERN.match(line)
        if fence is not None:
            if (
                fence_match
                and fence_match["marker"].startswith(fence)
                and not fence_match["suffix"].strip(" \t")
            ):
                fence = None
            continue
        if fence_match:
            marker, suffix = fence_match.groups()
            if marker.startswith("~") or "`" not in suffix:
                fence = marker
                continue
        match = HEADING_PATTERN.match(line)
        if not match:
            continue
        slug = _slugify_heading(match.group(1))
        if not slug:
            continue
        index = counts.get(slug, 0)
        counts[slug] = index + 1
        anchors.add(slug if index == 0 else f"{slug}-{index}")
    cache[path] = anchors
    return anchors


def _harness_markdown_files() -> list[Path]:
    files = [REPO_ROOT / "AGENTS.md", *sorted(HARNESS_ROOT.rglob("*.md"))]
    if INFERENCE_AGENTS.exists():
        files.append(INFERENCE_AGENTS)
    if INFERENCE_HARNESS_ROOT.exists():
        files.extend(sorted(INFERENCE_HARNESS_ROOT.rglob("*.md")))
    return files


def _check_links(errors: list[str]) -> None:
    anchor_cache: dict[Path, set[str]] = {}
    for path in _harness_markdown_files():
        text = path.read_text(encoding="utf-8-sig")
        for target in LINK_PATTERN.findall(text):
            stripped_target = target.strip()
            if "://" in stripped_target or stripped_target.startswith("mailto:"):
                continue
            clean_target, _, anchor = stripped_target.partition("#")
            clean_target = clean_target.strip()
            anchor = anchor.strip().lower()
            resolved = path if not clean_target else (path.parent / clean_target).resolve()
            if not resolved.exists():
                errors.append(f"{path.relative_to(REPO_ROOT)}: broken local link {clean_target!r}")
                continue
            if anchor and resolved.is_file() and resolved.suffix.lower() == ".md":
                if anchor not in _heading_anchors(resolved, anchor_cache):
                    errors.append(
                        f"{path.relative_to(REPO_ROOT)}: broken local anchor {stripped_target!r}"
                    )


def validate_harness() -> list[str]:
    errors: list[str] = []
    _check_active_plans(errors)
    _check_links(errors)
    return errors


def main() -> int:
    errors = validate_harness()
    if errors:
        for error in errors:
            print(f"harness validation failed: {error}", file=sys.stderr)
        return 1
    print("harness validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
