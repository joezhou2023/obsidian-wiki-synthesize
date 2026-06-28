/*
  Wiki Synthesize (Local)
  Self-contained Obsidian plugin: select text/file → LLM synthesis → file into wiki/questions.

  Vault root: auto-detected from current vault, overridable in settings.
  All scripts bundled inside the plugin directory.
*/

const { Plugin, PluginSettingTab, Setting, Notice, MarkdownView } = require('obsidian');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');

/* ────────── Settings ────────── */

const DEFAULT_SETTINGS = {
  vaultRoot: '',               // '' = auto-detect
  apiUrl: '',                  // e.g. https://api.deepseek.com/v1/chat/completions
  apiKey: '',                  // API key
  model: 'deepseek-v4-flash',  // model name
};

/* ────────── Main Plugin ────────── */

class WikiSynthesizePlugin extends Plugin {
  async onload() {
    await this.loadSettings();

    // Auto-detect vault root if not overridden in settings
    let detectedRoot = '';
    try {
      detectedRoot = await this.app.vault.adapter.getBasePath();
    } catch (_) {
      detectedRoot = '';
    }
    this.vaultRoot = this.settings.vaultRoot || detectedRoot;

    // Derive plugin directory from vault root (manifest.dir is unreliable for local plugins)
    const PLUGIN_ID = 'wiki-synthesize-button';
    const PLUGIN_DIR = path.join(this.vaultRoot, '.obsidian', 'plugins', PLUGIN_ID);

    // Paths
    const WIKI_SYNTH_PATH = path.join(PLUGIN_DIR, 'scripts', 'wiki-synthesize.py');
    const WIKI_SUMMARIZE_PATH = path.join(PLUGIN_DIR, 'scripts', 'wiki-summarize.py');
    const WIKI_LINT_PATH = path.join(PLUGIN_DIR, 'scripts', 'wiki-lint.py');
    const WIKI_INGEST_PATH = path.join(PLUGIN_DIR, 'scripts', 'wiki-ingest.py');
    const PREP_RETRIEVAL_PATH = path.join(PLUGIN_DIR, 'run-prep-retrieval.js');

    /* ── Retrieval readiness check ── */

    const ensureRetrievalReady = () => {
      const bm25Index = path.join(this.vaultRoot, '.vault-meta', 'bm25', 'index.json');
      const chunksDir = path.join(this.vaultRoot, '.vault-meta', 'chunks');
      return fs.existsSync(bm25Index) && fs.existsSync(chunksDir);
    };

    /* ── Node runner (for run-prep-retrieval.js) ── */

    const runNode = (scriptPath, args) =>
      new Promise((resolve, reject) => {
        const child = spawn('node', [scriptPath, ...args], { windowsHide: true });
        let stdout = '', stderr = '';
        child.stdout.on('data', (d) => { stdout += d.toString(); });
        child.stderr.on('data', (d) => { stderr += d.toString(); });
        child.on('error', reject);
        child.on('close', (code) => {
          if (code === 0) resolve({ stdout, stderr });
          else reject(new Error(`exit code=${code}\nSTDERR=${stderr}\nSTDOUT=${stdout}`));
        });
      });

    /* ── Python runner ── */

    const runPython = (scriptPath, args) =>
      new Promise((resolve, reject) => {
        const env = Object.assign({}, process.env);
        // Pass API settings as environment variables for Python scripts
        if (this.settings.apiUrl) env['WIKI_API_URL'] = this.settings.apiUrl;
        if (this.settings.apiKey) env['WIKI_API_KEY'] = this.settings.apiKey;
        if (this.settings.model) env['WIKI_MODEL'] = this.settings.model;
        const child = spawn('python', [scriptPath, ...args], { windowsHide: true, env });
        let stdout = '', stderr = '';
        child.stdout.on('data', (d) => { stdout += d.toString(); });
        child.stderr.on('data', (d) => { stderr += d.toString(); });
        child.on('error', reject);
        child.on('close', (code) => {
          if (code === 0) resolve({ stdout, stderr });
          else reject(new Error(`exit code=${code}\nSTDERR=${stderr}\nSTDOUT=${stdout}`));
        });
      });

    /* ── Prepare retrieval index ── */

    const runPrepRetrieval = async () => {
      new Notice('正在准备检索索引...');
      await runNode(PREP_RETRIEVAL_PATH, [this.vaultRoot]);
    };

    const runIncrementalPrep = async (filePath) => {
      await runNode(PREP_RETRIEVAL_PATH, [this.vaultRoot, filePath]);
    };

    /* ── Incremental reindex on file save ── */

    let pendingIncFiles = new Set();
    let incTimer = null;
    const INC_DEBOUNCE_MS = 30000;  // wait 30s after last save

    const flushIncremental = async () => {
      if (pendingIncFiles.size === 0) return;
      const files = [...pendingIncFiles];
      pendingIncFiles.clear();
      new Notice(`正在增量更新索引 (${files.length} 个文件)...`);
      for (const f of files) {
        try {
          await runIncrementalPrep(f);
        } catch (e) {
          console.warn(`[wiki-synth] inc prep failed for ${f}:`, e.message);
        }
      }
    };

    const scheduleIncrementalReindex = (filePath) => {
      if (!ensureRetrievalReady()) return;  // never been indexed → full prep on first use
      pendingIncFiles.add(filePath);
      if (incTimer) clearTimeout(incTimer);
      incTimer = setTimeout(flushIncremental, INC_DEBOUNCE_MS);
    };

    // Watch file changes: when a .md is saved, schedule incremental reindex
    this.registerEvent(this.app.vault.on('modify', (file) => {
      if (file?.extension === 'md') {
        scheduleIncrementalReindex(file.path);
      }
    }));

    /* ── Synthesize ── */

    /** Try multiple strategies to get the current editor selection. */
    const getSelection = () => {
      // Strategy 0: Browser native window.getSelection() — most reliable
      try {
        const domSel = window.getSelection().toString().trim();
        if (domSel.length > 0) return domSel;
      } catch (_) {}

      // Strategy 1: MarkdownView → editor.getSelection()
      try {
        const view = this.app.workspace.getActiveViewOfType(MarkdownView);
        if (view?.editor?.getSelection) {
          const s = view.editor.getSelection().trim();
          if (s.length > 0) return s;
        }
      } catch (_) {}

      // Strategy 2: activeEditor (broader compatibility)
      try {
        const ae = this.app.workspace.activeEditor;
        if (ae?.editor?.getSelection) {
          const s = ae.editor.getSelection().trim();
          if (s.length > 0) return s;
        }
      } catch (_) {}

      // Strategy 3: iterate leaves to find an editor with selection
      try {
        for (const leaf of this.app.workspace.getLeavesOfType('markdown')) {
          const view = leaf.view;
          if (view?.editor?.getSelection) {
            const s = view.editor.getSelection().trim();
            if (s.length > 0) return s;
          }
        }
      } catch (_) {}

      // Strategy 4: CodeMirror 6 internal state
      try {
        for (const leaf of this.app.workspace.getLeavesOfType('markdown')) {
          const cm = leaf.view?.editor?.cm;
          if (cm?.state) {
            const sel = cm.state.selection.main;
            const text = cm.state.sliceDoc(sel.from, sel.to).trim();
            if (text.length > 0) return text;
          }
        }
      } catch (_) {}

      return '';
    };

    const getActiveFileName = () => {
      try {
        const file = this.app.workspace.getActiveFile();
        if (file) return file.basename.trim();
      } catch (_) {}
      // Fallback: get from any markdown leaf
      try {
        const leaves = this.app.workspace.getLeavesOfType('markdown');
        if (leaves.length > 0 && leaves[0].view?.file?.basename) {
          return leaves[0].view.file.basename.trim();
        }
      } catch (_) {}
      return '';
    };

    const getQuestion = () => getSelection() || getActiveFileName();

    const runSynthesize = (question) =>
      runPython(WIKI_SYNTH_PATH, [
        question,
        '--vault-root', this.vaultRoot,
        '--mode', 'standard',
        '--save'
      ]);

    const openSavedFile = (result) => {
      // Parse python output for "-> wiki/questions/slug.md" pattern
      const m = /->\s+(wiki\/questions\/[\w\-]+\.md)/.exec(result.stdout || '');
      if (m) {
        const relPath = m[1];
        try {
          this.app.workspace.openLinkText(relPath.replace(/\.md$/, ''), '', true);
        } catch (_) {
          // fallback: try vault root path
          try {
            const abs = path.join(this.vaultRoot, relPath);
            this.app.vault.adapter.exists(relPath).then(exists => {
              if (exists) this.app.workspace.openLinkText(relPath.replace(/\.md$/, ''), '', true);
            });
          } catch (_2) {}
        }
      }
    };

    const handleSynthesize = async () => {
      const question = getQuestion();
      console.debug('[wiki-synth] getQuestion result:', question ? `"${question.slice(0,40)}..."` : 'EMPTY');
      if (!question || question.length < 2) {
        new Notice('未获取到问题：请先选中文本，或确保当前文件名可用');
        return;
      }
      new Notice('正在生成并写回（本地执行）...');
      try {
        if (!ensureRetrievalReady()) {
          new Notice('检索索引未就绪，正在先准备...');
          try { await runPrepRetrieval(); }
          catch (prepErr) { console.warn('[wiki-synth] prep failed:', prepErr.message); new Notice('跳过检索直接合成'); }
        }
        const result = await runSynthesize(question);
        openSavedFile(result);
        new Notice('完成：已生成/更新 wiki/questions');
      } catch (e) {
        console.error(e);
        new Notice(`执行失败：${e.message.slice(0, 100)}`);
      }
    };

    /* ── Commands ── */

    this.addCommand({
      id: 'wiki-synthesize-button-run',
      name: 'Wiki：从选区/文件名合成并写回',
      callback: () => handleSynthesize()
    });

    this.addCommand({
      id: 'wiki-synthesize-rebuild-index',
      name: 'Wiki：重建检索索引（全量）',
      callback: () => runPrepRetrieval().then(() => new Notice('索引重建完成')).catch(e => {
        console.error(e);
        new Notice(`重建失败：${e.message.slice(0, 100)}`);
      })
    });

    this.addCommand({
      id: 'wiki-summarize-daily',
      name: 'Wiki：生成每日摘要',
      callback: () => {
        new Notice('正在生成每日摘要...');
        runPython(WIKI_SUMMARIZE_PATH, ['--vault-root', this.vaultRoot, '--period', 'daily', '--save'])
          .then(() => new Notice('每日摘要已生成'))
          .catch(e => { console.error(e); new Notice(`摘要失败：${e.message.slice(0, 100)}`); });
      }
    });

    this.addCommand({
      id: 'wiki-summarize-weekly',
      name: 'Wiki：生成每周摘要',
      callback: () => {
        new Notice('正在生成每周摘要...');
        runPython(WIKI_SUMMARIZE_PATH, ['--vault-root', this.vaultRoot, '--period', 'weekly', '--save'])
          .then(() => new Notice('每周摘要已生成'))
          .catch(e => { console.error(e); new Notice(`摘要失败：${e.message.slice(0, 100)}`); });
      }
    });

    this.addCommand({
      id: 'wiki-lint-run',
      name: 'Wiki：健康检查（死链/孤儿/空内容）',
      callback: () => {
        new Notice('正在执行健康检查...');
        runPython(WIKI_LINT_PATH, ['--vault-root', this.vaultRoot, '--report'])
          .then((res) => {
            const lines = (res.stdout || '').split('\n').filter(l => l.trim()).slice(-10).join('\n');
            new Notice('健康检查完成，查看 wiki/lint-report.md');
            console.log('[wiki-lint] report:\n' + lines);
          })
          .catch(e => { console.error(e); new Notice(`检查失败：${e.message.slice(0, 100)}`); });
      }
    });

    this.addCommand({
      id: 'wiki-ingest-raw',
      name: 'Wiki：吸收 .raw/ 中的文件',
      callback: () => {
        new Notice('正在吸收文件...');
        runPython(WIKI_INGEST_PATH, ['--vault-root', this.vaultRoot])
          .then(() => new Notice('吸收完成，检查 Ingested/ 目录'))
          .catch(e => { console.error(e); new Notice(`吸收失败：${e.message.slice(0, 100)}`); });
      }
    });

    this.addCommand({
      id: 'wiki-synthesize-prep-retrieval',
      name: 'Wiki：准备检索索引（扫描全库）',
      callback: () => runPrepRetrieval().then(() => new Notice('检索索引准备完成')).catch(e => {
        console.error(e);
        new Notice(`准备失败：${e.message.slice(0, 100)}`);
      })
    });

    /* ── Editor right-click menu (capture selection synchronously) ── */

    this.registerEvent(this.app.workspace.on('editor-menu', (menu, editorView) => {
      let capturedSel = editorView?.editor?.getSelection?.()?.trim?.() || '';
      // Fallback: browser native selection (works across all versions)
      if (!capturedSel) {
        try { capturedSel = window.getSelection().toString().trim(); } catch (_) {}
      }
      console.debug('[wiki-synth] editor-menu captured selection:', capturedSel ? `"${capturedSel.slice(0,40)}..."` : 'EMPTY');
      menu.addItem((item) => {
        item.setTitle('Wiki：合成选区并写回');
        item.setIcon('sparkle');
        item.onClick(async () => {
          if (capturedSel.length < 2) {
            new Notice('请先选中文本再右键');
            return;
          }
          new Notice('正在生成并写回（本地执行）...');
          try {
            if (!ensureRetrievalReady()) {
              new Notice('检索索引未就绪，正在先准备...');
              try { await runPrepRetrieval(); }
              catch (prepErr) { console.warn('[wiki-synth] prep failed:', prepErr.message); new Notice('跳过检索直接合成'); }
            }
            const res = await runSynthesize(capturedSel);
            openSavedFile(res);
            new Notice('完成：已生成/更新 wiki/questions');
          } catch (e) {
            console.error(e);
            new Notice(`执行失败：${e.message.slice(0, 100)}`);
          }
        });
      });
    }));

    /* ── File explorer right-click menu (capture filename synchronously) ── */

    this.registerEvent(this.app.workspace.on('file-menu', (menu, file) => {
      if (!file || file.extension !== 'md') return;
      const capturedBase = file.basename.trim();
      menu.addItem((item) => {
        item.setTitle('Wiki：合成并写回（本地）');
        item.setIcon('sparkle');
        item.onClick(async () => {
          // Re-check selection at click time (user may have selected text since)
          const sel = getSelection();
          const question = sel.length > 0 ? sel : capturedBase;
          if (question.length < 2) {
            new Notice('未获取到问题');
            return;
          }
          new Notice('正在生成并写回（本地执行）...');
          try {
            if (!ensureRetrievalReady()) {
              new Notice('检索索引未就绪，正在先准备...');
              try { await runPrepRetrieval(); }
              catch (prepErr) { console.warn('[wiki-synth] prep failed:', prepErr.message); new Notice('跳过检索直接合成'); }
            }
            const res = await runSynthesize(question);
            openSavedFile(res);
            new Notice('完成：已生成/更新 wiki/questions');
          } catch (e) {
            console.error(e);
            new Notice(`执行失败：${e.message.slice(0, 100)}`);
          }
        });
      });
    }));

    /* ── Settings tab ── */

    this.addSettingTab(new WikiSynthesizeSettingTab(this.app, this));
  }

  async loadSettings() {
    this.settings = Object.assign({}, DEFAULT_SETTINGS, await this.loadData());
  }

  async saveSettings() {
    await this.saveData(this.settings);
    // Re-derive vaultRoot
    try {
      const detected = await this.app.vault.adapter.getBasePath();
      this.vaultRoot = this.settings.vaultRoot || detected;
    } catch (_) {
      this.vaultRoot = this.settings.vaultRoot || '';
    }
  }
}

/* ────────── Settings Tab ────────── */

class WikiSynthesizeSettingTab extends PluginSettingTab {
  constructor(app, plugin) {
    super(app, plugin);
    this.plugin = plugin;
  }

  display() {
    const { containerEl } = this;
    containerEl.empty();

    containerEl.createEl('h2', { text: 'Wiki Synthesize 设置' });

    // ── Vault ──
    containerEl.createEl('h3', { text: '📁 Vault' });
    new Setting(containerEl)
      .setName('Vault 根路径')
      .setDesc(createFragment((el) => {
        el.createSpan({ text: '留空则自动检测当前 vault 路径。' });
      }))
      .addText((text) => {
        text.setPlaceholder('自动检测')
          .setValue(this.plugin.settings.vaultRoot)
          .onChange(async (value) => {
            this.plugin.settings.vaultRoot = value.trim();
            await this.plugin.saveSettings();
          });
      });

    new Setting(containerEl)
      .setName('当前生效路径')
      .setDesc('实际使用的 vault 路径')
      .addText((text) => {
        text.setValue(this.plugin.vaultRoot || '(未检测到)').setDisabled(true);
      });

    // ── LLM API ──
    containerEl.createEl('h3', { text: '🤖 LLM API 配置' });
    containerEl.createEl('p', {
      text: '需要 OpenAI 兼容的 API。留空则尝试读取 WorkBuddy 的 models.json。',
      attr: { style: 'font-size:0.9em; color:var(--text-muted);' }
    });

    new Setting(containerEl)
      .setName('API 地址')
      .setDesc('例如 https://api.deepseek.com/v1/chat/completions')
      .addText((text) => {
        text.setPlaceholder('https://api.deepseek.com/v1/chat/completions')
          .setValue(this.plugin.settings.apiUrl)
          .onChange(async (v) => { this.plugin.settings.apiUrl = v.trim(); await this.plugin.saveSettings(); });
      });

    new Setting(containerEl)
      .setName('API Key')
      .setDesc('API 密钥')
      .addText((text) => {
        text.setPlaceholder('sk-...')
          .setValue(this.plugin.settings.apiKey)
          .onChange(async (v) => { this.plugin.settings.apiKey = v.trim(); await this.plugin.saveSettings(); });
      });

    new Setting(containerEl)
      .setName('模型')
      .setDesc('例如 deepseek-v4-flash, gpt-4o-mini 等')
      .addText((text) => {
        text.setPlaceholder('deepseek-v4-flash')
          .setValue(this.plugin.settings.model)
          .onChange(async (v) => { this.plugin.settings.model = v.trim() || 'deepseek-v4-flash'; await this.plugin.saveSettings(); });
      });

    // ── Notes ──
    containerEl.createEl('hr');
    containerEl.createEl('p', {
      text: '注意事项：',
      attr: { style: 'font-weight:bold; margin-bottom:4px;' }
    });
    const notes = containerEl.createEl('ul');
    notes.createEl('li', { text: '需要 Python 3 在系统 PATH 中（python --version 验证）。' });
    notes.createEl('li', { text: '运行前安装依赖：' });
    const code = notes.createEl('li').createEl('code', { text: 'pip install pypdf python-docx openpyxl requests html2text' });
    notes.createEl('li', { text: '首次合成会自动准备检索索引，新增笔记会自动增量更新。' });
    notes.createEl('li', { text: '如果 LLM 调用失败，请检查 models.json 中的 API key 和 endpoint 有效性。' });
  }
}

/* ────────── Export ────────── */

module.exports = WikiSynthesizePlugin;
