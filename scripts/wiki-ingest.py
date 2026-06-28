#!/usr/bin/env python3
"""wiki-ingest.py — Ingest files from .raw/ into the vault.

Supported formats:
  .md / .txt    — direct read
  .pdf          — text extraction (pypdf)
  .docx         — text extraction (python-docx)
  .xlsx         — text + table extraction (openpyxl)
  URL           — fetch webpage and extract readable content (requests + html2text)

Workflow:
  1. Scan .raw/ for unprocessed files
  2. Extract text content
  3. LLM generates structured note (title, summary, key points, suggested category)
  4. Write note to vault
  5. Move source to .raw/processed/

Usage:
  wiki-ingest.py --vault-root <path> [--dry-run] [--auto-categorize]
"""

import argparse
import datetime
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

# Optional import guards
PDF_OK = DOCX_OK = XLSX_OK = HTTP_OK = HTML_OK = False

try:
    import pypdf
    PDF_OK = True
except ImportError:
    pass

try:
    import docx
    DOCX_OK = True
except ImportError:
    pass

try:
    import openpyxl
    XLSX_OK = True
except ImportError:
    pass

try:
    import requests
    HTTP_OK = True
except ImportError:
    pass

try:
    import html2text
    HTML_OK = True
except ImportError:
    pass

MODELS_JSON = Path(os.path.expandvars(r"%USERPROFILE%\.workbuddy\models.json"))
LLM_TIMEOUT_SEC = 120
MAX_INPUT_CHARS = 15000

RAW_DIR_NAME = ".raw"
PROCESSED_DIR_NAME = "processed"


def log(msg: str):
    print(msg, file=sys.stderr)


def load_models():
    if not MODELS_JSON.exists():
        raise RuntimeError(f"models.json not found: {MODELS_JSON}")
    arr = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    return {m["id"]: m for m in arr}


def openai_compatible_chat(model_id, base_url, api_key, messages, max_tokens=1500):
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
    # Priority 1: Env vars (set by Obsidian plugin settings)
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
                model_id=mid, base_url=m["url"],
                api_key=m.get("apiKey") or "",
                messages=messages,
            )
            log(f"LLM used provider: {mid}")
            return content
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"All providers failed. last_err={last_err}")


def extract_text(file_path: Path) -> tuple[str, str]:
    """Extract text content from a file. Returns (text_content, source_label)."""
    ext = file_path.suffix.lower()

    if ext == ".url":
        # Windows .url shortcut — read the URL
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"URL=(.+)", text)
            url = m.group(1).strip() if m else ""
            if url:
                return fetch_url(url), f"URL: {url}"
        except OSError:
            pass
        return "", ""

    if ext in (".html", ".htm"):
        # Local HTML file — extract readable text with html2text
        if not HTML_OK:
            return "", "HTML support requires: pip install html2text"
        try:
            raw_html = file_path.read_text(encoding="utf-8", errors="replace")
            converter = html2text.HTML2Text()
            converter.body_width = 0
            converter.ignore_links = False
            converter.ignore_images = True
            text = converter.handle(raw_html)
            text = re.sub(r"\n{4,}", "\n\n", text).strip()
            return text, f"HTML: {file_path.name}"
        except Exception as e:
            return "", f"HTML error: {e}"

    # Check for URL-only content: if a .txt/.md file contains only a URL
    if ext in (".md", ".txt"):
        raw = file_path.read_text(encoding="utf-8", errors="replace").strip()
        if re.match(r"^https?://\S+$", raw):
            return fetch_url(raw), f"URL: {raw}"
        return raw, f"File: {file_path.name}"

    if ext == ".pdf":
        if not PDF_OK:
            return "", "PDF support requires: pip install pypdf"
        try:
            reader = pypdf.PdfReader(file_path)
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
            return text, f"PDF: {file_path.name}"
        except Exception as e:
            return "", f"PDF error: {e}"

    if ext == ".docx":
        if not DOCX_OK:
            return "", "DOCX support requires: pip install python-docx"
        try:
            doc = docx.Document(file_path)
            text = "\n".join(p.text for p in doc.paragraphs)
            return text, f"DOCX: {file_path.name}"
        except Exception as e:
            return "", f"DOCX error: {e}"

    if ext == ".xlsx":
        if not XLSX_OK:
            return "", "XLSX support requires: pip install openpyxl"
        try:
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            lines = []
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                lines.append(f"--- Sheet: {sheet_name} ---")
                for row in ws.iter_rows(values_only=True):
                    vals = [str(v) if v is not None else "" for v in row]
                    lines.append(" | ".join(vals))
                lines.append("")
            wb.close()
            return "\n".join(lines), f"XLSX: {file_path.name}"
        except Exception as e:
            return "", f"XLSX error: {e}"

    return "", f"Unsupported format: {ext}"


def fetch_url(url: str) -> str:
    """Fetch a URL and extract readable text content."""
    if not HTTP_OK:
        return "URL fetching requires: pip install requests html2text"
    if not HTML_OK:
        return "HTML parsing requires: pip install html2text"

    try:
        resp = requests.get(url, timeout=30, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        })
        resp.raise_for_status()
        # Try to detect encoding
        if resp.encoding and resp.encoding.lower() != "utf-8":
            resp.encoding = resp.apparent_encoding or "utf-8"
        converter = html2text.HTML2Text()
        converter.body_width = 0
        converter.ignore_links = False
        converter.ignore_images = True
        text = converter.handle(resp.text)
        # Clean up excessive whitespace
        text = re.sub(r"\n{4,}", "\n\n", text)
        return text.strip()[:MAX_INPUT_CHARS]
    except Exception as e:
        return f"Error fetching URL: {e}"


def build_ingest_prompt(text: str, source_label: str):
    """Prompt LLM to generate a structured vault note from extracted text."""
    truncated = text[:MAX_INPUT_CHARS]
    system = (
        "You are a knowledge curator for an Obsidian vault. "
        "Read the following source material and produce a well-structured markdown note. "
        "Include: a title, a brief summary, key takeaways (bullet points), and "
        "suggested categories/tags. Use Chinese. "
        "Keep the total note under 500 words. "
        "Format as:\n\n"
        "## Summary\n...\n\n"
        "## Key Takeaways\n- ...\n\n"
        "## Suggested Tags\n- ...\n\n"
        "## Suggested Category\n...\n"
    )
    user = f"Source: {source_label}\n\nContent:\n{truncated}\n\nProduce the note."
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def parse_note_from_llm(text: str) -> dict:
    """Parse LLM output into structured note components."""
    result = {
        "title": "Ingested Note",
        "summary": "",
        "body": text,
        "tags": ["ingested"],
        "category": "",
    }

    # Try to extract title from first heading
    m = re.search(r"^#+\s+(.+)", text, re.MULTILINE)
    if m:
        result["title"] = m.group(1).strip()

    # Extract tags from Suggested Tags section
    m = re.search(r"##\s+Suggested Tags\s*\n(.+?)(?:\n##|\Z)", text, re.DOTALL)
    if m:
        tags = re.findall(r"[-*]\s*(.+?)$", m.group(1), re.MULTILINE)
        if tags:
            result["tags"] = [t.strip().strip("-").strip() for t in tags if t.strip()]

    # Extract category
    m = re.search(r"##\s+Suggested Category\s*\n(.+)", text, re.DOTALL)
    if m:
        cat = m.group(1).strip().strip("-").strip()
        if cat and cat != "...":
            result["category"] = cat

    return result


def write_note(note: dict, vault_root: Path, source_path: Path):
    """Write generated note to vault, return path."""
    now = datetime.datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    slug = re.sub(r"[\\/:*?\"<>|]+", "-", note["title"].strip().lower())
    slug = re.sub(r"\s+", "-", slug)[:60]

    # Determine target directory with sanitized category
    category = note.get("category", "").strip()
    # Clean up: remove extra spaces, backslash issues, invalid chars
    category = re.sub(r"\s*[\\/]+\s*", "/", category)
    category = re.sub(r"[:\"<>|?*]", "", category)
    category = category.strip(" .")
    if category and category.lower() not in ("", "none", "unsure", "..."):
        target_dir = vault_root / category
    else:
        target_dir = vault_root / "Ingested"

    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"{slug}.md"

    # Avoid overwriting
    counter = 1
    while out_path.exists():
        out_path = target_dir / f"{slug}-{counter}.md"
        counter += 1

    fm = (
        "---\n"
        f"type: ingest\n"
        f'title: "{note["title"]}"\n'
        f'created: "{date_str}"\n'
        f'tags: [{", ".join(note["tags"])}]\n'
        f'source: "{source_path.name}"\n'
        "---\n\n"
    )
    body = note["body"]
    out_path.write_text(fm + body + "\n", encoding="utf-8")
    return out_path


def scan_raw_dir(vault_root: Path) -> list[Path]:
    """Return list of files in .raw/ that need processing."""
    raw_dir = vault_root / RAW_DIR_NAME
    if not raw_dir.is_dir():
        return []
    processed_dir = raw_dir / PROCESSED_DIR_NAME
    processed_dir.mkdir(parents=True, exist_ok=True)

    SUPPORTED = {".md", ".txt", ".pdf", ".docx", ".xlsx", ".url", ".html", ".htm"}
    files = []
    for p in sorted(raw_dir.iterdir()):
        if p.is_dir() or p.name.startswith("."):
            continue
        if p.suffix.lower() in SUPPORTED:
            files.append(p)
    return files


def main():
    parser = argparse.ArgumentParser(description="Ingest files from .raw/ into vault.")
    parser.add_argument("--vault-root", default=None, help="Vault root directory")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be done")
    parser.add_argument("--file", help="Process a single file instead of scanning .raw/")
    args = parser.parse_args()

    vault_root = Path(args.vault_root).resolve() if args.vault_root else Path.cwd()

    if args.file:
        files = [Path(args.file)]
    else:
        files = scan_raw_dir(vault_root)

    if not files:
        log("No files to ingest.")
        return

    log(f"Found {len(files)} file(s) to ingest.")

    processed_dir = vault_root / RAW_DIR_NAME / PROCESSED_DIR_NAME

    for fp in files:
        log(f"\n{'='*50}")
        log(f"Processing: {fp.name}")

        text, source_label = extract_text(fp)
        if not text.strip():
            log(f"  SKIP: {source_label}")
            continue
        if text.startswith("XLSX support requires") or text.startswith("PDF support requires"):
            log(f"  SKIP: {text}")
            continue

        if args.dry_run:
            log(f"  [DRY RUN] Would process: {source_label} ({len(text)} chars extracted)")
            continue

        # Generate note
        messages = build_ingest_prompt(text, source_label)
        try:
            llm_output = synthesize_with_providers(messages)
        except RuntimeError as e:
            log(f"  ERROR: LLM failed: {e}")
            continue

        note = parse_note_from_llm(llm_output)
        try:
            out_path = write_note(note, vault_root, fp)
            log(f"  Written: {out_path}")
        except OSError as e:
            log(f"  ERROR writing note: {e}")
            continue

        # Move source to processed/
        if fp.exists():
            try:
                dest = processed_dir / fp.name
                shutil.move(str(fp), str(dest))
                log(f"  Moved to: {dest}")
            except OSError as e:
                log(f"  WARN: could not move source: {e}")

    log(f"\nDone. Files processed: {len(files)}")


if __name__ == "__main__":
    sys.exit(main())
