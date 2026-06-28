#!/usr/bin/env python3
"""wiki-synthesize.py — Local Q&A synthesis + filing into wiki/questions.

Scope (v0):
- Uses existing retrieval stack (hot/index + optional retrieve.py) to select cited pages.
- Uses DeepSeek OpenAI-compatible chat.completions to synthesize a markdown answer with citations.
- Auto-generates a slug/title and files as wiki/questions/<slug>.md.
- Updates wiki/index.md (Questions section) and wiki/log.md and wiki/hot.md.

Expected env:
- DEEPSEEK_API_KEY (required)

This script is designed to avoid Claude Code dependencies.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import textwrap
import urllib.error
import urllib.request
from pathlib import Path


DEFAULT_VAULT_ROOT = Path(__file__).resolve().parent.parent

# Can be overridden by --vault-root
VAULT_ROOT = DEFAULT_VAULT_ROOT
WIKI_DIR = VAULT_ROOT / "wiki"
HOT_PATH = WIKI_DIR / "hot.md"
INDEX_PATH = WIKI_DIR / "index.md"
LOG_PATH = WIKI_DIR / "log.md"
QUESTIONS_DIR = WIKI_DIR / "questions"

# Provider routing (read from WorkBuddy models.json)
MODELS_JSON = Path(os.path.expandvars(r"%USERPROFILE%\.workbuddy\models.json"))

DEEPSEEK_TIMEOUT_SEC = 60


EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NO_WIKI = 3

STOPWORDS = frozenset("""
  a an and are as at be by for from has have he her him his i if in is it its
  of on or that the their them they this to was were will with you your
""".split())

TOKEN_RE = re.compile(r"\w[\w'\-]*", re.UNICODE)


def log(msg: str):
    print(msg, file=sys.stderr)


def read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


def ensure_dirs():
    if not WIKI_DIR.is_dir():
        log(f"ERR: no wiki dir at {WIKI_DIR}")
        sys.exit(EXIT_NO_WIKI)
    QUESTIONS_DIR.mkdir(parents=True, exist_ok=True)


def tokenize(text: str):
    return [t.lower() for t in TOKEN_RE.findall(text) if t.lower() not in STOPWORDS and len(t) > 1]


def sha1(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def slugify_title(title: str) -> str:
    # stable slug: lowercase, replace spaces with '-', keep alnum/hyphen
    s = title.strip().lower()
    s = re.sub(r"[\\/\\s]+", "-", s)
    s = re.sub(r"[^a-z0-9\-]", "", s)
    s = re.sub(r"-+", "-", s)
    s = s.strip("-")
    if not s:
        s = "question"
    # keep within reasonable length
    return s[:72]


def pick_title_and_slug(question: str) -> tuple[str, str]:
    # title: first sentence-ish from question
    q = question.strip().replace("\n", " ")
    first = re.split(r"[\?\.!]", q, maxsplit=1)[0]
    title = first.strip()
    if not title:
        title = q[:60]
    # add a short hash to avoid collisions
    h = sha1(question)[:6]
    title2 = (title[:64] + " (" + h + ")").strip()
    slug = slugify_title(title[:64] + "-" + h)
    return title2, slug


def _load_models():
    if not MODELS_JSON.exists():
        raise RuntimeError(f"models.json not found: {MODELS_JSON}")
    arr = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    return {m["id"]: m for m in arr}


def openai_compatible_chat(model_id, base_url, api_key, messages, max_tokens=900):
    payload = {
        "model": model_id,
        "max_tokens": max_tokens,
        "temperature": 0.2,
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
    with urllib.request.urlopen(req, timeout=DEEPSEEK_TIMEOUT_SEC) as resp:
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
            model_id=env_model,
            base_url=env_url,
            api_key=env_key,
            messages=messages,
        )

    # Priority 2: WorkBuddy models.json (legacy)
    models = _load_models()
    chain = [
        "agnes-2.0-flash",
        "openai",
        "deepseek-v4-flash",
    ]

    last_err = None
    for mid in chain:
        m = models.get(mid)
        if not m:
            continue
        try:
            msg_content = openai_compatible_chat(
                model_id=mid,
                base_url=m["url"],
                api_key=m.get("apiKey") or "",
                messages=messages,
            )
            log(f"LLM used provider: {mid}")
            return msg_content
        except Exception as e:
            last_err = e
            continue

    raise RuntimeError(f"All providers failed. last_err={last_err}" )



def maybe_retrieve(question: str, top_k: int = 5):
    # Feature-detect wiki-retrieve
    chunks_dir = VAULT_ROOT / ".vault-meta" / "chunks"
    bm25_index = VAULT_ROOT / ".vault-meta" / "bm25" / "index.json"
    if not (chunks_dir.is_dir() and bm25_index.is_file()):
        return []

    # Find bundled bm25-index.py (sibling of retrieval/ under this script's dir)
    bm25_py = Path(__file__).resolve().parent / "retrieval" / "bm25-index.py"
    if not bm25_py.exists():
        log("WARN: bundled bm25-index.py not found")
        return []

    # Use bm25-index.py query directly — no retrieve.py subprocess chain.
    cmd = [
        sys.executable,
        str(bm25_py),
        "--vault-root", str(VAULT_ROOT),
        "query", question,
        "--top", str(top_k * 4),  # get more candidates for dedup
    ]
    try:
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT)
        try:
            hits = json.loads(out)
        except json.JSONDecodeError:
            m = re.search(r"\[[\s\S]*\]$", out.strip())
            if not m:
                log("WARN: bm25 query output not JSON")
                return []
            hits = json.loads(m.group(0))
    except subprocess.CalledProcessError as e:
        log(f"WARN: bm25 query failed: {e.output[:300]}")
        return []

    # Resolve chunk paths to vault page absolute paths
    # Filter: skip control/metadata pages (hot/index/log) and empty pages
    CONTROL_FILES = frozenset({"hot.md", "index.md", "log.md"})
    MIN_BODY_CHARS = 80

    pages = []
    seen = set()
    for h in hits:
        try:
            chunk_p = VAULT_ROOT / h["path"]
            chunk_data = json.loads(chunk_p.read_text(encoding="utf-8"))
            page_path = chunk_data.get("page_path", "")
            if not page_path:
                continue
            # Skip control/metadata files
            filename = Path(page_path).name
            if filename in CONTROL_FILES:
                continue
            abs_path = (VAULT_ROOT / page_path).resolve()
            sp = str(abs_path)
            if sp in seen:
                continue
            seen.add(sp)
            # Skip very short pages (likely empty stubs)
            try:
                raw = chunk_data.get("raw_text", "")
                if len(raw.strip()) < MIN_BODY_CHARS:
                    continue
            except Exception:
                pass
            pages.append(abs_path)
        except (OSError, json.JSONDecodeError, KeyError):
            continue
        if len(pages) >= top_k:
            break

    return pages[:top_k]


def extract_page_snippet(p: Path, max_chars: int = 6000) -> str:
    try:
        txt = read_text(p)
    except OSError:
        return ""
    return txt[:max_chars]


def build_prompt(question: str, hot: str, index: str, cited_pages: list[Path]) -> list[dict]:
    cited_text = []
    for i, p in enumerate(cited_pages, 1):
        rel = p.relative_to(VAULT_ROOT) if p.is_absolute() and p.is_relative_to(VAULT_ROOT) else p
        cited_text.append(f"[CITED {i}] Page: {rel}\n\n{extract_page_snippet(p)}")

    cited_block = "\n\n".join(cited_text) if cited_text else "(No cited pages provided.)"

    if cited_pages:
        system = (
            "You are a knowledge architect for the LLM Wiki. "
            "Use the provided hot cache, index, and cited pages to answer the user question. "
            "Write in declarative present tense. "
            "Every important claim should cite sources using the format: (Source: [[Page Name]]). "
            "Use wikilinks that match the page titles in the cited pages. "
            "Do not fabricate sources not present in cited pages."
        )
    else:
        system = (
            "You are a knowledgeable assistant. "
            "The vault search returned no relevant pages for this question. "
            "Answer based on your own general knowledge. "
            "Label any general-knowledge claims with '(AI knowledge)' instead of wiki citations. "
            "Be helpful and thorough — don't refuse to answer just because no vault pages were found."
        )

    user = (
        f"Hot cache (wiki/hot.md):\n{hot}\n\n"
        f"Index (wiki/index.md):\n{index}\n\n"
        f"Cited pages:\n{cited_block}\n\n"
        f"User question:\n{question}\n\n"
        "Now produce the final answer in markdown."
    )

    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def rebuild_index():
    """Rebuild wiki/index.md from scratch by scanning all questions/*.md.

    Groups by creation date (from frontmatter 'created') and lists
    each question with its title and full question text.
    """
    if not QUESTIONS_DIR.is_dir():
        return

    # Collect all question files with their frontmatter
    entries = []  # (created, title, question, rel_path)
    for fp in sorted(QUESTIONS_DIR.glob("*.md")):
        try:
            txt = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Extract frontmatter
        fm = {}
        m = re.search(r"^---\s*\n(.*?)\n---", txt, re.DOTALL)
        if m:
            for line in m.group(1).strip().split("\n"):
                if ":" in line:
                    k, _, v = line.partition(":")
                    fm[k.strip()] = v.strip().strip('"').strip("'")
        title = fm.get("title", fp.stem)
        created = fm.get("created", "unknown")
        question = fm.get("question", "")
        entries.append((created, title, question, f"questions/{fp.name}"))

    if not entries:
        # Write minimal index
        INDEX_PATH.write_text(
            "---\ntype: index\ntitle: Wiki Index\nupdated: "
            + datetime.datetime.now().strftime("%Y-%m-%d")
            + "\n---\n\n# Wiki Index\n\n_No questions yet._\n",
            encoding="utf-8"
        )
        return

    # Build index content grouped by date
    by_date = {}
    for created, title, question, rel_path in entries:
        by_date.setdefault(created, []).append((title, question, rel_path))

    now_str = datetime.datetime.now().strftime("%Y-%m-%d")
    lines = [
        "---",
        "type: index",
        "title: \"Wiki Index\"",
        f"updated: \"{now_str}\"",
        "tags: [wiki, index]",
        "---",
        "",
        f"# Wiki Index",
        "",
        f"**{len(entries)} questions** · Last updated: {now_str}",
        "",
    ]

    for date in sorted(by_date.keys(), reverse=True):
        lines.append(f"## {date}")
        lines.append("")
        for title, question, rel_path in by_date[date]:
            # Show full question text as list item
            q_short = question[:80].replace("\n", " ").strip()
            lines.append(f"- **[[{title}]]**: {q_short}")
        lines.append("")

    INDEX_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"Index rebuilt: {len(entries)} questions across {len(by_date)} dates")


def append_log(note_title: str, note_path: str, question: str):
    if not LOG_PATH.is_file():
        return
    now = datetime.datetime.now().strftime("%Y-%m-%d")
    entry = (
        f"## [{now}] save | {note_title}\n"
        f"- Type: synthesis\n"
        f"- Location: {note_path}\n"
        f"- From: conversation on {question[:60].replace('\\n', ' ')}\n\n"
    )
    body = read_text(LOG_PATH)
    LOG_PATH.write_text(entry + body, encoding="utf-8")


def update_hot_cache(question: str, note_title: str):
    # Simple overwrite hot.md with last updated block (best-effort minimal)
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    # Keep it small; spec says <500 words.
    hot = (
        "---\n"
        "type: meta\n"
        f"title: " + '"Hot Cache"' + "\n"
        f"updated: {datetime.datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n"
        "---\n\n"
        "# Recent Context\n\n"
        "## Last Updated\n"
        f"{now}. Filed: [[{note_title}]]\n\n"
        "## Key Recent Facts\n"
        f"- Answered: {question[:120].replace('\\n',' ')}\n\n"
        "## Recent Changes\n"
        f"- Created/Updated: [[{note_title}]]\n"
    )
    try:
        HOT_PATH.write_text(hot, encoding="utf-8")
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(description="Local wiki synthesis + filing (DeepSeek).")
    parser.add_argument("question", help="User question")
    parser.add_argument("--vault-root", default=str(DEFAULT_VAULT_ROOT), help="Vault root directory (where wiki/ lives)")
    parser.add_argument("--mode", choices=["standard", "deep"], default="standard")
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--save", action="store_true", help="Write answer back to wiki/questions")
    parser.add_argument("--dry-run", action="store_true", help="Only print answer; do not write files")
    parser.add_argument("--no-hot", action="store_true", help="Skip updating wiki/hot.md")
    parser.add_argument("--update-existing", action="store_true", help="Allow overwriting existing pages (on by default)")
    args = parser.parse_args()

    # Override VAULT_ROOT/WIKI_DIR globals from argv
    global VAULT_ROOT, WIKI_DIR, HOT_PATH, INDEX_PATH, LOG_PATH, QUESTIONS_DIR
    VAULT_ROOT = Path(args.vault_root)
    WIKI_DIR = VAULT_ROOT / "wiki"
    HOT_PATH = WIKI_DIR / "hot.md"
    INDEX_PATH = WIKI_DIR / "index.md"
    LOG_PATH = WIKI_DIR / "log.md"
    QUESTIONS_DIR = WIKI_DIR / "questions"

    ensure_dirs()
    hot = read_text(HOT_PATH) if HOT_PATH.is_file() else ""
    index = read_text(INDEX_PATH) if INDEX_PATH.is_file() else ""

    # Retrieval: candidates used as cited pages.
    cited_pages = []
    if args.mode in ("standard", "deep"):
        cited_pages = maybe_retrieve(args.question, top_k=args.top)

    # Build prompt and synthesize
    messages = build_prompt(args.question, hot, index, cited_pages)
    answer_md = synthesize_with_providers(messages)

    # Fallback: if answer sounds like "cannot answer" (regardless of whether pages were cited),
    # retry with an open general-knowledge prompt. This handles the case where cited pages
    # exist but contain no substantive content relevant to the question.
    REFUSAL_PATTERNS = [
        "无法回答", "cannot answer", "cannot provide", "no information",
        "缺乏相关信息", "没有相关信息", "not enough information",
        "I am not certain", "I'm not certain", "not sure",
        "provided context does not contain", "does not contain information",
    ]
    cited_chars = sum(len(extract_page_snippet(p)) for p in cited_pages)
    is_low_quality = cited_chars < 200  # cited pages are essentially empty

    if (is_low_quality or not cited_pages) and any(p in answer_md.lower() for p in REFUSAL_PATTERNS):
        log("Refusal detected in answer, retrying with general-knowledge prompt...")
        fallback_system = (
            "You are a helpful assistant. Answer the user's question to the best of your "
            "ability using your general knowledge. Do not refuse to answer. "
            "Label any knowledge with '(AI knowledge)' rather than wiki citations. "
            "Be thorough and specific."
        )
        fallback_messages = [
            {"role": "system", "content": fallback_system},
            {"role": "user", "content": args.question},
        ]
        answer_md = synthesize_with_providers(fallback_messages)

    if not args.save:
        print(answer_md)
        return EXIT_OK

    if args.dry_run:
        print("[DRY RUN] Would save answer to:")
        print(f"  Question: {args.question}")
        print(f"  Mode: {args.mode}")
        print(f"  Providers checked: agnes-2.0-flash → openai (pollinations) → deepseek-v4-flash")
        if cited_pages:
            print(f"  Cited pages ({len(cited_pages)}):")
            for p in cited_pages:
                print(f"    {p}")
        print("--- answer preview ---")
        print(answer_md)
        print("--- end preview ---")
        return EXIT_OK

    title, slug = pick_title_and_slug(args.question)
    note_path = f"wiki/questions/{slug}.md"
    out_path = WIKI_DIR / "questions" / f"{slug}.md"

    today = datetime.datetime.now().strftime("%Y-%m-%d")

    # sources: map cited pages to wiki paths
    sources = []
    related = []
    for p in cited_pages:
        try:
            rel = p.relative_to(VAULT_ROOT)
        except Exception:
            rel = p
        # Use page title from filename
        if rel.suffix.lower() == ".md":
            page_title = rel.stem
        else:
            page_title = rel.name
        sources.append(f"[[{page_title}]]")
        related.append(f"[[{page_title}]]")

    fm = {
        "type": "synthesis",
        "title": title,
        "created": today,
        "updated": today,
        "tags": ["question"],
        "status": "developing",
        "question": args.question,
        "answer_quality": "solid",
        "related": sorted(set(related)),
        "sources": sorted(set(sources)),
    }

    # Frontmatter serialization (keep it simple and safe across types)
    def fm_line(key, val):
        if isinstance(val, list):
            # YAML inline list
            items = ", ".join([f"\"{str(x)}\"" for x in val])
            return f"{key}: [{items}]"
        if isinstance(val, str):
            # quote to avoid YAML edge cases
            return f"{key}: \"{val}\""
        return f"{key}: {val}"

    fm_text = "---\n" + "\n".join([fm_line(k, v) for k, v in fm.items()]) + "\n---\n\n"

    # Prefer a simpler frontmatter template if we can
    # (Best effort; if parser fails, still write body.)
    content = fm_text + answer_md + "\n"

    # Write note with optional update on duplicates
    # Heuristic: if any existing wiki/questions/*.md has the same frontmatter `question`, update it.
    def find_existing_by_question(qtext: str):
        try:
            for fp in QUESTIONS_DIR.glob("*.md"):
                try:
                    txt = fp.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                m = re.search(r"^question:\s*\"?([^\n\"]+)\"?\s*$", txt, re.MULTILINE)
                if not m:
                    continue
                if m.group(1).strip() == qtext.strip():
                    return fp
        except OSError:
            return None
        return None

    existing_fp = find_existing_by_question(args.question)

    if existing_fp is not None:
        final_out_path = existing_fp
        final_note_path = f"wiki/questions/{existing_fp.name}"
        final_out_path.write_text(content, encoding="utf-8")
        # Still update hot cache; index/log best-effort.
        update_hot_cache(args.question, title)
        append_log(title, final_note_path, args.question)
        print(f"Updated existing [[{title}]] -> {final_note_path}")
        return EXIT_OK
    final_out_path = out_path
    final_note_path = note_path
    suffix = 1
    while final_out_path.exists():
        final_slug = f"{slug}-{suffix}"
        final_out_path = WIKI_DIR / "questions" / f"{final_slug}.md"
        final_note_path = f"wiki/questions/{final_slug}.md"
        suffix += 1

    final_out_path.write_text(content, encoding="utf-8")

    rebuild_index()
    append_log(title, final_note_path, args.question)
    update_hot_cache(args.question, title)

    print(f"Saved as [[{title}]] -> {final_note_path}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
