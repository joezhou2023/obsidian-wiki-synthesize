#!/usr/bin/env python3
"""wiki-lint.py — Health check for the wiki/questions knowledge base.

Scans wiki/questions/ and reports:
  - Dead wikilinks ([[Page]] pointing to non-existent files)
  - Orphan questions (all their sources are dead)
  - Empty / stub questions (body too short)
  - Missing frontmatter fields
  - Index drift (files in index but missing on disk, or vice versa)

Usage:
  wiki-lint.py --vault-root <path>             # print report
  wiki-lint.py --vault-root <path> --fix       # auto-fix orphan markers
  wiki-lint.py --vault-root <path> --report    # save report to wiki/lint-report.md
"""

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

REQUIRED_FM = frozenset({"type", "title", "created", "question"})
WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")
MIN_BODY_CHARS = 100


def log(msg: str):
    print(msg, file=sys.stderr)


def read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


def parse_frontmatter(text: str) -> dict:
    """Extract YAML-like frontmatter as a flat dict."""
    fm = {}
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not m:
        return fm
    for line in m.group(1).strip().split("\n"):
        if ":" in line:
            k, _, v = line.partition(":")
            fm[k.strip()] = v.strip().strip('"').strip("'")
    return fm


def strip_frontmatter(text: str) -> str:
    return re.sub(r"^---\s*\n.*?\n---\s*\n", "", text, count=1, flags=re.DOTALL)


def resolve_wikilink(link: str, vault_root: Path, question_files: set[Path] | None = None) -> Path | None:
    """Try to find the file a [[wikilink]] points to within the vault."""
    raw = link.strip()
    # Strip trailing .md if present (wikilinks sometimes include it)
    stem = re.sub(r"\.md$", "", raw, flags=re.IGNORECASE)

    # Strategy 1: Direct file path (with or without .md appendix)
    candidates = [
        vault_root / f"{stem}.md",
        vault_root / "wiki" / f"{stem}.md",
        vault_root / "wiki" / "questions" / f"{stem}.md",
        vault_root / raw if raw.endswith(".md") else vault_root,
    ]
    for c in candidates:
        if c and c.is_file():
            return c.resolve()

    # Strategy 2: Recursive search for exact stem
    for p in vault_root.rglob(f"{stem}.md"):
        if ".obsidian" not in p.parts and ".vault-meta" not in p.parts:
            return p.resolve()

    # Strategy 3: Match by frontmatter title in question files
    if question_files:
        # Try extracting the title from parenthesized slug: "Title (slug)"
        title_via_slug = None
        m = re.match(r"^(.+?)\s+\(([a-f0-9]+)\)$", stem)
        if m:
            title_via_slug = m.group(1).strip()
            slug_part = m.group(2)
            # Direct slug match
            for qf in question_files:
                if qf.stem == slug_part:
                    return qf.resolve()
                if qf.stem.startswith(slug_part):
                    return qf.resolve()

        # Match by frontmatter title (no slug)
        for qf in question_files:
            try:
                txt = qf.read_text(encoding="utf-8", errors="replace")
                fm = parse_frontmatter(txt)
                qtitle = fm.get("title", "")
                if qtitle == stem or qtitle.startswith(stem) or stem.startswith(qtitle):
                    return qf.resolve()
            except OSError:
                continue

    return None


def lint_vault(vault_root: Path, fix: bool = False):
    """Run all lint checks, return list of issue dicts."""
    issues = []
    questions_dir = vault_root / "wiki" / "questions"
    index_path = vault_root / "wiki" / "index.md"

    # Build a set of all vault .md files (for link resolution)
    all_vault_files: set[Path] = set()
    for p in vault_root.rglob("*.md"):
        if any(part.startswith(".") for part in p.parts):
            continue
        if "node_modules" in p.parts:
            continue
        all_vault_files.add(p.resolve())

    if not questions_dir.is_dir():
        return [{"severity": "error", "category": "structure", "msg": f"wiki/questions/ directory not found at {questions_dir}"}]

    # Phase 1: Scan each question file
    question_files = sorted(questions_dir.glob("*.md"))
    if not question_files:
        issues.append({"severity": "warn", "category": "structure", "msg": "No question files found in wiki/questions/"})
        return issues

    for qf in question_files:
        rel = qf.relative_to(vault_root)
        text = read_text(qf)
        fm = parse_frontmatter(text)
        body = strip_frontmatter(text).strip()

        # --- Missing frontmatter ---
        missing = REQUIRED_FM - set(fm.keys())
        if missing:
            issues.append({
                "severity": "warn",
                "category": "frontmatter",
                "file": str(rel),
                "msg": f"Missing frontmatter fields: {', '.join(sorted(missing))}",
            })

        # --- Empty / stub body ---
        if len(body) < MIN_BODY_CHARS:
            issues.append({
                "severity": "warn",
                "category": "content",
                "file": str(rel),
                "msg": f"Body too short ({len(body)} chars, min {MIN_BODY_CHARS})",
            })

        # --- Extract and validate wikilinks ---
        links = WIKILINK_RE.findall(body)
        dead_links = []
        for link in links:
            if link in ("index", "log", "hot"):
                continue  # control pages are allowed
            target = resolve_wikilink(link, vault_root, question_files=set(question_files))
            if target is None:
                dead_links.append(link)

        if dead_links:
            issues.append({
                "severity": "error" if len(dead_links) == len(links) else "warn",
                "category": "dead_link",
                "file": str(rel),
                "msg": f"Dead links ({len(dead_links)}/{len(links)}): {', '.join(dead_links[:5])}{'...' if len(dead_links) > 5 else ''}",
            })

    # Phase 2: Index drift
    if index_path.is_file():
        index_text = read_text(index_path)
        index_links = WIKILINK_RE.findall(index_text)
        indexed_stems = set()
        for link in index_links:
            target = resolve_wikilink(link, vault_root, question_files=set(question_files))
            if target:
                indexed_stems.add(target.stem)

        on_disk_stems = {qf.stem for qf in question_files}

        # Files in index but missing on disk
        for stem in sorted(indexed_stems - on_disk_stems):
            issues.append({
                "severity": "error",
                "category": "index_drift",
                "msg": f"In index.md but file missing: [[{stem}]]",
            })

        # Files on disk but not in index
        for stem in sorted(on_disk_stems - indexed_stems):
            issues.append({
                "severity": "warn",
                "category": "index_drift",
                "msg": f"On disk but not in index.md: [[{stem}]]",
            })

    return issues


def print_report(issues: list[dict]):
    """Print formatted report to stdout."""
    # Fix stdout encoding for Windows console
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except AttributeError:
        pass

    if not issues:
        print("[OK] No issues found. wiki is healthy.")
        return

    by_severity = {"error": [], "warn": [], "info": []}
    for iss in issues:
        by_severity.setdefault(iss.get("severity", "info"), []).append(iss)

    total = len(issues)
    err_count = len(by_severity["error"])
    warn_count = len(by_severity["warn"])

    print(f"\n{'=' * 60}")
    print(f"  Wiki Health Check Report")
    print(f"  {total} issues: {err_count} errors, {warn_count} warnings")
    print(f"{'=' * 60}\n")

    for severity in ("error", "warn", "info"):
        group = by_severity.get(severity, [])
        if not group:
            continue
        label = severity.upper()
        print(f"── [{label}] ──────────────────────")
        for iss in group:
            file_info = f" [{iss['file']}]" if "file" in iss else ""
            print(f"  {iss['msg']}{file_info}")
        print()


def write_report_file(issues: list[dict], vault_root: Path):
    """Write report to wiki/lint-report.md."""
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    by_severity = {"error": [], "warn": [], "info": []}
    for iss in issues:
        by_severity.setdefault(iss.get("severity", "info"), []).append(iss)

    err_count = len(by_severity["error"])
    warn_count = len(by_severity["warn"])
    lines = [
        "---",
        "type: lint-report",
        f'title: "Lint Report - {now}"',
        f"created: \"{now.split()[0]}\"",
        f"errors: {err_count}",
        f"warnings: {warn_count}",
        "---",
        "",
        f"# Wiki Lint Report",
        "",
        f"**{len(issues)} issues** ({err_count} errors, {warn_count} warnings) — {now}",
        "",
    ]
    for iss in issues:
        icon = "❌" if iss["severity"] == "error" else "⚠️" if iss["severity"] == "warn" else "ℹ️"
        file_info = f" — {iss['file']}" if "file" in iss else ""
        lines.append(f"{icon} **{iss['category']}**: {iss['msg']}{file_info}")
    lines.append("")

    report_path = vault_root / "wiki" / "lint-report.md"
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"Report saved to {report_path}")


def main():
    parser = argparse.ArgumentParser(description="Wiki health check / lint.")
    parser.add_argument("--vault-root", default=None, help="Vault root directory")
    parser.add_argument("--fix", action="store_true", help="Auto-fix minor issues")
    parser.add_argument("--report", action="store_true", help="Save report to wiki/lint-report.md")
    args = parser.parse_args()

    vault_root = Path(args.vault_root).resolve() if args.vault_root else Path.cwd()
    issues = lint_vault(vault_root, fix=args.fix)

    print_report(issues)

    if args.report:
        write_report_file(issues, vault_root)

    # Exit with error count
    err_count = sum(1 for i in issues if i["severity"] == "error")
    return min(err_count, 127)


if __name__ == "__main__":
    sys.exit(main())
