# Wiki Synthesize

AI-powered knowledge management plugin for Obsidian. Turns your vault into a searchable, self-organizing knowledge base.

## Architecture

```
Your vault (.md files)
    ↓
BM25 retrieval engine          ← local, private, no data leaves your machine
    ↓
LLM (OpenAI-compatible API)    ← DeepSeek / OpenAI / AGNES / etc.
    ↓
wiki/questions/                ← structured Q&A notes with source citations
  + wiki/daily-summary/        ← auto-generated daily summaries
  + wiki/weekly-summary/       ← auto-generated weekly summaries
  + wiki/index.md              ← auto-maintained table of contents
  + wiki/lint-report.md        ← health check reports
```

## Features

| Feature | Command | Description |
|---|---|---|
| **Synthesize** | `Wiki: Synthesize from selection/file` | Select text or right-click a file → BM25 search vault → LLM generates answer → saves to `wiki/questions/` |
| **Daily summary** | `Wiki: Generate daily summary` | Scans files modified in 24h → LLM generates summary |
| **Weekly summary** | `Wiki: Generate weekly summary` | Same, for 7 days |
| **Health check** | `Wiki: Health check` | Finds dead links, orphan notes, empty content, index drift |
| **File ingestion** | `Wiki: Ingest .raw/ files` | Drop PDFs/DOCX/XLSX/HTML files into `.raw/` → auto-extract → LLM generates structured notes |
| **Reindex** | `Wiki: Rebuild search index` | Full rebuild of BM25 index |
| **Auto index** | _(background)_ | Incremental reindex on file save (30s debounce) |

## Requirements

### 1. Python 3.8+

```bash
python --version
pip install -r requirements.txt
```

### 2. LLM API (OpenAI-compatible)

Configure in Obsidian **Settings → Wiki Synthesize**:
- **API URL**: e.g. `https://api.deepseek.com/v1/chat/completions`
- **API Key**: your key
- **Model**: e.g. `deepseek-v4-flash`, `gpt-4o-mini`

Or use [WorkBuddy](https://codebuddy.cn) users can rely on `models.json` auto-detection.

## Installation

### Via BRAT (recommended)

1. Install [BRAT](obsidian://show-plugin?id=obsidian42-brat) from Community Plugins
2. Add repo: `your-username/obsidian-wiki-synthesize`
3. Enable **Wiki Synthesize** in Community Plugins

### Manual

1. Download latest release
2. Extract to `.obsidian/plugins/wiki-synthesize/`
3. Enable in Settings → Community Plugins

## First Run

1. Install Python dependencies: `pip install -r requirements.txt`
2. Configure LLM API in plugin settings
3. Select any text in a note → Right-click → **Wiki Synthesize**
4. First run will automatically build the BM25 index (~30-60s)

## How It Works

```
You select "What's the difference between ISO 27001 and ISO 9001?"
    ↓
Plugin calls Python BM25 search
    ↓ Searches 800+ semantic chunks across your vault
BM25 finds 5 most relevant chunks
    ↓
LLM reads: your ISO 27001 notes + your ISO 9001 notes
    ↓
LLM generates answer with citations:
  "ISO 27001 focuses on information security...
   (Source: [[信息安全/信息安全管理体系 27001/...]])"
    ↓
Saved to wiki/questions/ with frontmatter tags & sources
Index, log, and hot cache auto-updated
```

## File Ingestion

Drop supported files into `.raw/` at your vault root:

- `.md` / `.txt` — direct read
- `.pdf` — text extraction
- `.docx` — text extraction
- `.xlsx` — table extraction
- `.html` / `.htm` — readable content extraction
- `.url` — Windows shortcut, fetches webpage
- `.txt` / `.md` containing a URL — auto-fetches webpage

Then run **`Wiki: Ingest .raw/ files`**. Processed files move to `.raw/processed/`.

## Directory Structure

```
your-vault/
├── .obsidian/plugins/wiki-synthesize/   ← plugin code
├── .vault-meta/                         ← search index (auto-generated)
│   ├── chunks/                          ← 800+ semantic chunks
│   └── bm25/index.json                  ← BM25 inverted index
├── .raw/                                ← drop files here for ingestion
│   └── processed/                       ← ingested files moved here
├── wiki/
│   ├── questions/                       ← synthesized Q&A notes
│   ├── daily-summary/                   ← auto daily summaries
│   ├── weekly-summary/                  ← auto weekly summaries
│   ├── index.md                         ← auto-maintained TOC
│   ├── hot.md                           ← recent context cache
│   └── log.md                           ← change log
└── (your existing notes)
```

## Privacy

- **100% local retrieval**: BM25 index runs on your machine
- **API calls**: Only the question + relevant chunks are sent to your configured LLM API
- **No telemetry**: The plugin makes no network calls except to your configured API

## License

MIT
