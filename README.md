# Omni IM Readonly MCP (4-in-1 Personal Edition)

[简体中文](./README.zh-CN.md) | English

A **personal-first, strictly read-only 4-in-1 MCP Server & Antigravity Plugin** unifying **WeChat 4.x + QQ (NTQQ) + Feishu (飞书) + DingTalk (钉钉)** behind **14 clean MCP tools**, with shared **PDF / DOCX / XLSX / PPTX / ZIP / code parsing**, **image resolution & WeChat V2/WXGF decoding**, and **offline SenseVoiceSmall voice transcription**.

No company IT admin required. Every platform uses the **most stable, highest-coverage personal path** — with zero write tools and hardcoded read-only allowlists.

---

## Why 4-in-1 Instead of 4 Separate MCPs?

- **One cross-platform search**: *"Where did someone send that PDF / error screenshot / meeting decision last week — WeChat, QQ, Feishu, or DingTalk?"* -> `im_search_messages(keyword="...", platform="all", period="7d")`.
- **Shared multimodal pipeline**: One local engine parses PDF/Office/ZIP/code and transcribes **WeChat SILK v3**, **QQ NTQQ `.amr` (SILK v3)**, and **Feishu/DingTalk audio** completely offline with `SenseVoiceSmall` (reusing existing `~/.wechat-readonly-mcp/asr_models` automatically).
- **Strictly Read-Only by Construction**: Zero `send` / `reply` / `delete` / `create` tools; hardcoded read-only allowlists for OneBot 11, `lark-cli`, and `dws`, plus `UNTRUSTED_IM_DATA` prompt-injection framing.
- **Graceful Degradation**: Works out of the box for whichever apps you have configured or installed locally — unconfigured platforms report clean setup hints in `im_status` without breaking others.

---

## Platform Matrix (Personal Edition — Most Stable & Highest Information)

| Platform | Primary Live Backend | Zero-Config Local Layer (Day 1) | Read Capabilities |
|---|---|---|---|
| **WeChat 4.x** | Built-in local read-only SQLCipher4 + media engine | Local DBs, received files, V2/WXGF images, SILK voice | Full chats, search, context, group members, files, images, offline ASR, favorites, official accounts, moments |
| **QQ (NTQQ)** | Local **NapCatQQ (OneBot 11 HTTP)** with strict 16-action `get_*` allowlist + offline JSON archive | Auto-scans `Documents/Tencent Files/<uin>/nt_qq/nt_data/{File,Pic,Ptt}` | Full live/archived chats, group members, group files, merged forwards, **local received files, images, and offline SILK `.amr` voice ASR** |
| **Feishu (飞书)** | Official **`lark-cli` (`@larksuite/cli`)** RO allowlist OR direct **OpenAPI `user_access_token`** (free personal team, zero company admin) | Local Feishu/Lark download & Markdown export folders | Chats, history, search, group members, **Cloud Docs (Markdown), Drive, Wiki**, files, images, audio |
| **DingTalk (钉钉)** | Official **`dws` CLI** RO allowlist OR direct **OpenAPI GET** (free personal team) | Auto-scans `AppData/Roaming/DingTalk/<hash>_v3/{AudioFiles,ImageFiles,DTIMChatImageFiles,DingpanSync}` | Chats, unread conversations, search, **DingTalk Docs, Todos, Calendar**, local files, images, audio |

---

## Quick Start

### 1. Install Dependencies & Antigravity Plugin

```bash
git clone https://github.com/Sereneoned/omni-im-readonly-mcp.git
cd omni-im-readonly-mcp
python scripts/install.py --with-deps --with-asr
```

*(If you already installed `wechat-readonly-mcp`, `--with-asr` automatically reuses your existing SenseVoiceSmall model — zero duplicate 160 MB download!)*

### 2. Check All 4 Platforms Live

```bash
python scripts/auth_helper.py status
```

### 3. Optional Personal Backend Setup (Pick Only What You Use)

- **WeChat 4.x**: Zero extra config — auto-detects WeChat 4.x on Windows/macOS.
- **QQ (NTQQ)**:
  - Local `nt_data/File`, `Pic`, and `Ptt` (`.amr` SILK v3 voice) work **immediately with zero setup**.
  - For full live chat history & group files, start local NapCatQQ with OneBot 11 HTTP (`http://127.0.0.1:3000`) and run:
    ```bash
    python scripts/auth_helper.py qq --onebot-url http://127.0.0.1:3000 --onebot-token "<optional>"
    ```
- **Feishu (Personal Free Team — No Company Admin Needed)**:
  - **Recommended (Official CLI)**:
    ```bash
    npm install -g @larksuite/cli
    lark-cli config init --new
    lark-cli auth login --recommend
    ```
  - **Alternative (Direct Personal Read-Only OAuth)**:
    ```bash
    python scripts/auth_helper.py feishu --oauth --app-id cli_xxx --app-secret yyy
    ```
- **DingTalk (Personal Free Team)**:
  - Install official `dws` CLI (`DingTalk-Real-AI/dingtalk-workspace-cli`) and run `dws auth login --device`.

---

## Testing

```bash
python -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](./LICENSE) and [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md).
