# Wiki Synthesize

AI 驱动的 Obsidian 知识管理插件。把你的 vault 变成一个可检索、自组织的知识库。

## 架构

```
你的笔记 (.md 文件)
    ↓
BM25 检索引擎            ← 本地运行，数据不离机
    ↓
LLM（OpenAI 兼容 API）   ← DeepSeek / OpenAI / AGNES 等
    ↓
wiki/questions/          ← 结构化问答笔记，带来源引用
  + wiki/daily-summary/  ← 自动生成的每日摘要
  + wiki/weekly-summary/ ← 自动生成的每周摘要
  + wiki/index.md        ← 自动维护的目录
  + wiki/lint-report.md  ← 健康检查报告
```

## 功能

| 功能 | 命令 | 说明 |
|---|---|---|
| **合成问答** | `Wiki: Synthesize from selection/file` | 选中文本或右键文件 → BM25 搜索 vault → LLM 生成答案 → 保存到 `wiki/questions/` |
| **每日摘要** | `Wiki: Generate daily summary` | 扫描 24 小时内修改的文件 → LLM 生成摘要 |
| **每周摘要** | `Wiki: Generate weekly summary` | 同上，范围为 7 天 |
| **健康检查** | `Wiki: Health check` | 发现死链、孤儿笔记、空内容、索引漂移 |
| **文件吸收** | `Wiki: Ingest .raw/ files` | 把 PDF/DOCX/XLSX/HTML 丢入 `.raw/` → 自动提取 → LLM 生成结构化笔记 |
| **重建索引** | `Wiki: Rebuild search index` | 全量重建 BM25 索引 |
| **自动索引** | _后台运行_ | 保存文件时增量更新索引（30 秒防抖） |

## 环境要求

### 1. Python 3.8+

```bash
python --version
pip install -r requirements.txt
```

### 2. LLM API（OpenAI 兼容）

在 **Obsidian 设置 → Wiki Synthesize** 中配置：
- **API 地址**：如 `https://api.deepseek.com/v1/chat/completions`
- **API Key**：你的密钥
- **模型**：如 `deepseek-v4-flash`、`gpt-4o-mini`

WorkBuddy 用户可依赖 `models.json` 自动检测，无需额外配置。

## 安装

### 通过 BRAT（推荐）

1. 从社区插件安装 [BRAT](obsidian://show-plugin?id=obsidian42-brat)
2. 添加仓库：`your-username/obsidian-wiki-synthesize`
3. 在第三方插件中启用 **Wiki Synthesize**

### 手动安装

1. 下载最新 Release
2. 解压到 `.obsidian/plugins/wiki-synthesize/`
3. 在设置 → 第三方插件中启用

## 首次使用

1. 安装 Python 依赖：`pip install -r requirements.txt`
2. 在插件设置中配置 LLM API
3. 在任何笔记中选中文本 → 右键 → **Wiki Synthesize**
4. 首次运行会自动构建 BM25 索引（约 30-60 秒）

## 工作原理

```
你选中 "ISO 27001 和 ISO 9001 有什么区别？"
    ↓
插件调用 Python BM25 检索
    ↓ 搜索你 vault 中 800+ 语义块
BM25 找到最相关的 5 个块
    ↓
LLM 读取你的 ISO 27001 笔记 + ISO 9001 笔记
    ↓
LLM 生成带引用的答案：
  "ISO 27001 专注于信息安全...
   (Source: [[信息安全/信息安全管理体系 27001/...]])"
    ↓
保存到 wiki/questions/，自动更新 index、log、hot cache
```

## 文件吸收

把以下类型文件丢入 vault 根目录下的 `.raw/` 文件夹：

- `.md` / `.txt` — 直接读取
- `.pdf` — 文本提取
- `.docx` — 文本提取
- `.xlsx` — 表格提取
- `.html` / `.htm` — 正文提取
- `.url` — Windows 快捷方式，自动抓取网页
- `.txt` / `.md` 中只包含一个 URL — 自动抓取网页

然后运行 **`Wiki: Ingest .raw/ files`**。处理完的文件将移至 `.raw/processed/`。

## 目录结构

```
your-vault/
├── .obsidian/plugins/wiki-synthesize/   ← 插件代码
├── .vault-meta/                         ← 检索索引（自动生成）
│   ├── chunks/                          ← 800+ 语义块
│   └── bm25/index.json                  ← BM25 倒排索引
├── .raw/                                ← 待吸收文件
│   └── processed/                       ← 已处理文件
├── wiki/
│   ├── questions/                       ← 合成问答笔记
│   ├── daily-summary/                   ← 每日摘要
│   ├── weekly-summary/                  ← 每周摘要
│   ├── index.md                         ← 自动维护目录
│   ├── hot.md                           ← 近期上下文缓存
│   └── log.md                           ← 变更日志
└── (你的现有笔记)
```

## 隐私说明

- **100% 本地检索**：BM25 索引在本地运行
- **API 调用**：仅问题内容和相关块被发送到你配置的 LLM API
- **无遥测**：除你配置的 API 外，插件不发起任何网络请求

## 许可

MIT
