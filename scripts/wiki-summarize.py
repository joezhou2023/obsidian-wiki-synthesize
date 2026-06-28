#!/usr/bin/env python3
"""wiki-summarize.py — Daily/weekly summary of vault changes.

Scans .md files modified within a time window, summarizes them via LLM,
and writes the summary to wiki/daily-summary/ or wiki/weekly-summary/.

Usage:
  wiki-summarize.py --vault-root <path> --period daily [--save] [--dry-run]
  wiki-summarize.py --vault-root <path> --period weekly [--save] [--dry-run]
"""

import argparse
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_VAULT_ROOT = Path(__file__).resolve().parent.parent
MODELS_JSON = Path(os.path.expandvars(r"%USERPROFILE%\.workbuddy\models.json"))
LLM_TIMEOUT_SEC = 60

EXCLUDE_DIRS = frozenset({
    ".obsidian", ".vault-meta", "node_modules",
    "wiki/questions", "wiki/daily-summary", "wiki/weekly-summary",
})
EXCLUDE_PREFIXES = frozenset({".", "_"})

STOPWORDS = frozenset("""
a an and are as at be by for from has have he her him his i if in is it its
of on or that the their them they this to was were will with you your
""".split())
TOKEN_RE = re.compile(r"\w[\w'\-]*", re.UNICODE)


def log(msg: str):
    print(msg, file=sys.stderr)


def read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


def tokenize(text: str):
    return [t.lower() for t in TOKEN_RE.findall(text) if t.lower() not in STOPWORDS and len(t) > 1]


def should_skip(p: Path) -> bool:
    for part in p.parts:
        if part in EXCLUDE_DIRS:
            return True
        if any(part.startswith(pre) for pre in EXCLUDE_PREFIXES):
            return True
    return False


def load_models():
    if not MODELS_JSON.exists():
        raise RuntimeError(f"models.json not found: {MODELS_JSON}")
    arr = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    return {m["id"]: m for m in arr}


def openai_compatible_chat(model_id, base_url, api_key, messages, max_tokens=1200):
    payload = {
        "model": model_id,
        "max_tokens": max_tokens,
        "temperature": 0.3,
        "messages": messages,
    }
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        base_url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=LLM_TIMEOUT_SEC) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices", [])
        if not choices:
            raise RuntimeError(f"No choices in response: {data}")
        msg = choices[0].get("message", {})
        content = msg.get("content")
        if not content:
            raise RuntimeError(f"No message.content in response: {data}")
        return content


def synthesize_with_providers(messages):
    # Priority 1: Environment variables (set by Obsidian plugin settings)
    env_url = os.environ.get("WIKI_API_URL", "").strip()
    env_key = os.environ.get("WIKI_API_KEY", "").strip()
    env_model = os.environ.get("WIKI_MODEL", "").strip()
    if env_url and env_key and env_model:
        log(f"LLM using env config: {env_model}")
        return openai_compatible_chat(
            model_id=env_model, base_url=env_url, api_key=env_key, messages=messages,
        )

    # Priority 2: WorkBuddy models.json (legacy)
    models = load_models()
    chain = ["agnes-2.0-flash", "openai", "deepseek-v4-flash"]
    last_err = None
    for mid in chain:
        m = models.get(mid)
        if not m:
            continue
        try:
            content = openai_compatible_chat(
                model_id=mid,
                base_url=m["url"],
                api_key=m.get("apiKey") or "",
                messages=messages,
            )
            log(f"LLM used provider: {mid}")
            return content
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"All providers failed. last_err={last_err}")


def collect_recent_files(vault_root: Path, hours: int):
    """Return list of (relative_path, char_count) for .md files modified within `hours`."""
    now = datetime.datetime.now().timestamp()
    cutoff = now - hours * 3600
    results = []
    for p in vault_root.rglob("*.md"):
        if should_skip(p):
            continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if mtime >= cutoff:
            try:
                rel = p.relative_to(vault_root)
            except ValueError:
                continue
            try:
                txt = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            results.append((rel, len(txt)))
    results.sort(key=lambda x: x[1], reverse=True)
    return results


def build_summary_prompt(files, vault_root: Path, period_label: str):
    """Build prompt listing recently modified files for LLM summarization."""
    if not files:
        return None

    file_list = []
    total_chars = 0
    MAX_INPUT_CHARS = 12000
    for rel, char_count in files:
        abs_path = vault_root / rel
        try:
            content = abs_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            content = ""
        snippet = content[:800].strip()
        if not snippet:
            continue
        if total_chars + len(snippet) > MAX_INPUT_CHARS:
            file_list.append(f"- [[{rel.stem}]] ({char_count} chars, truncated)")
            break
        file_list.append(f"- [[{rel.stem}]] ({char_count} chars)\n  ```\n  {snippet[:400]}\n  ```")
        total_chars += len(snippet)

    file_block = "\n\n".join(file_list)

    system = (
        "You are a vault knowledge curator. "
        "Read the recently modified files below and produce a concise markdown summary "
        "of what was learned, noting key topics, patterns, and questions. "
        "Group related files together. Use wikilinks to reference files. "
        f"Write under 400 words. Write in Chinese."
    )
    user = (
        f"Below are files modified in the past {period_label} in this Obsidian vault.\n\n"
        f"{file_block}\n\n"
        "Produce a markdown summary."
    )

    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def write_summary(vault_root: Path, period: str, summary_md: str, file_count: int):
    """Write summary to wiki/daily-summary/ or wiki/weekly-summary/, and update log/hot."""
    now = datetime.datetime.now()
    if period == "daily":
        folder = vault_root / "wiki" / "daily-summary"
        filename = f"{now.strftime('%Y-%m-%d')}.md"
        header_date = now.strftime("%Y-%m-%d %A")
        period_tag = "daily"
    else:
        iso_year, iso_week, _ = now.isocalendar()
        folder = vault_root / "wiki" / "weekly-summary"
        filename = f"{iso_year}-W{iso_week:02d}.md"
        header_date = f"{iso_year} Week {iso_week}"
        period_tag = "weekly"

    folder.mkdir(parents=True, exist_ok=True)
    out_path = folder / filename

    fm = (
        "---\n"
        f"type: {period_tag}-summary\n"
        f"title: \"{period_tag.capitalize()} Summary - {header_date}\"\n"
        f"created: \"{now.strftime('%Y-%m-%d')}\"\n"
        f"file_count: {file_count}\n"
        "---\n\n"
    )
    content = fm + summary_md.strip() + "\n"
    out_path.write_text(content, encoding="utf-8")
    rel_path = f"wiki/{period_tag}-summary/{filename}"
    log(f"Written: {rel_path} ({file_count} files)")

    # Update log.md
    log_path = vault_root / "wiki" / "log.md"
    if log_path.is_file():
        entry = (
            f"## [{now.strftime('%Y-%m-%d')}] {period_tag}-summary | {filename}\n"
            f"- Files: {file_count}\n"
            f"- Location: {rel_path}\n\n"
        )
        body = read_text(log_path)
        log_path.write_text(entry + body, encoding="utf-8")

    # Update hot.md
    hot_path = vault_root / "wiki" / "hot.md"
    hot = (
        "---\n"
        "type: meta\n"
        'title: "Hot Cache"\n'
        f"updated: \"{now.strftime('%Y-%m-%dT%H:%M:%S')}\"\n"
        "---\n\n"
        "# Recent Context\n\n"
        f"## Last {period_tag.capitalize()} Summary\n"
        f"[{header_date}]({rel_path})\n\n"
        f"## Changed Files ({file_count})\n"
        f"Generated on {now.strftime('%Y-%m-%d')}\n"
    )
    try:
        hot_path.write_text(hot, encoding="utf-8")
    except OSError:
        pass

    return rel_path


def main():
    parser = argparse.ArgumentParser(description="Daily/weekly vault summary.")
    parser.add_argument("--vault-root", default=str(DEFAULT_VAULT_ROOT))
    parser.add_argument("--period", choices=["daily", "weekly"], default="daily")
    parser.add_argument("--save", action="store_true", help="Write summary file")
    parser.add_argument("--dry-run", action="store_true", help="Print summary, do not write")
    args = parser.parse_args()

    vault_root = Path(args.vault_root).resolve()
    hours = 24 if args.period == "daily" else 168
    period_label = "24 hours" if args.period == "daily" else "7 days"

    files = collect_recent_files(vault_root, hours)
    if not files:
        log(f"No files modified in the past {period_label}.")
        return

    log(f"Found {len(files)} modified files in the past {period_label}.")
    messages = build_summary_prompt(files, vault_root, period_label)
    if messages is None:
        log("No processable files found.")
        return

    summary_md = synthesize_with_providers(messages)

    if args.dry_run or not args.save:
        # Safely print (bypass Windows console encoding issues)
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        print(summary_md)
        return

    write_summary(vault_root, args.period, summary_md, len(files))


if __name__ == "__main__":
    sys.exit(main())
