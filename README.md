# Omni IM Readonly MCP (4-in-1: WeChat + QQ + Feishu + WeCom)

[简体中文](./README.zh-CN.md) | English

![Omni IM Readonly MCP Cover](./docs/cover.jpg)

A **strictly read-only 4-in-1 MCP Server & Antigravity Plugin** unifying **WeChat 4.x + QQ (NTQQ) + Feishu (飞书) + WeCom (企业微信)** behind **14 clean MCP tools**, with shared **PDF / DOCX / XLSX / PPTX / ZIP / code parsing**, **image resolution & WeChat V2/WXGF decoding**, **offline SenseVoiceSmall voice transcription**, **Feishu Cloud Docs / Wiki Markdown reading**, and **WeCom WeDoc / WeDrive reading**.

![4-in-1 Architecture](./docs/architecture.jpg)

Evolved directly from [`wechat-readonly-mcp`](https://github.com/Sereneoned/wechat-readonly-mcp). Personal WeChat / QQ / Feishu work with zero company admin approval, and WeCom adds zero-config local `WXWork` / `WeDrive` disk reading plus official `@wecom/cli`, read-only OpenAPI, and MsgAudit JSONL support.

---

## Why 4-in-1 Instead of 4 Separate MCPs?

- **One cross-platform search**: *"Did someone send that requirement doc, error screenshot, or meeting decision in WeChat, QQ, Feishu, or WeCom?"* -> `im_search_messages(keyword="...", platform="all", period="7d")` and `im_list_files(platform="all")`.
- **One shared multimodal & offline ASR pipeline**: Parses PDF/Word/Excel/PPT/ZIP/code and transcribes **WeChat SILK v3**, **QQ NTQQ `.amr` (`\x02#!SILK_V3`)**, **Feishu audio**, and **WeCom local voice caches** completely offline with `SenseVoiceSmall` (automatically reusing `~/.wechat-readonly-mcp/asr_models` if already installed).
- **Cloud Docs across Feishu & WeCom**: Reads personal & cross-tenant **Feishu Cloud Docs / Sheets / Wikis** (`lark-cli` DPoP auth, zero org admin) AND **WeCom WeDoc / WeDrive** (`@wecom/cli` or OpenAPI `wedoc`/`wedrive` read-only allowlist) through unified `im_list_docs` / `im_read_doc`.
- **Strictly Read-Only by Construction**: Zero `send` / `reply` / `delete` / `create` tools; hardcoded read-only allowlists across OneBot 11, `lark-cli`, `wecom-cli`, and WeCom OpenAPI, plus `UNTRUSTED_IM_DATA` prompt-injection framing.

---

## Platform Matrix (4-in-1)

| Platform | Primary Live Backend | Zero-Config Local Layer (Day 1) | Read Capabilities |
|---|---|---|---|
| **WeChat 4.x** | Built-in local read-only SQLCipher4 + media engine | Local DBs, received files, V2/WXGF images, SILK voice | Full chats, search, context, group members, received files, full-resolution decoded images (auto-prefers `_h.dat` original HD > `.dat` standard > `_t.dat` thumbnail with zero downsampling; requires `av`/`ffmpeg` for WXGF), offline ASR, favorites, official accounts, moments |
| **QQ (NTQQ)** | Local **NapCatQQ (OneBot 11 HTTP)** with strict 16-action `get_*` allowlist + offline JSON archive | Auto-scans `Documents/Tencent Files/<uin>/nt_qq/nt_data/{File,Pic,Ptt}` | Full live/archived chats, group members, group files, merged forwards, plus **zero-config local received files, images, and offline SILK `.amr` voice ASR** |
| **Feishu (飞书)** | Official **`lark-cli` (`@larksuite/cli`)** RO allowlist OR direct **OpenAPI `user_access_token`** (100% personal — zero org admin!) | Local Feishu/Lark download & Markdown export folders | Personal & external chats/groups, cross-group message search, group members, **Cloud Docs / Wiki (clean Markdown), Drive search**, files, images, audio |
| **WeCom (企业微信)** | Official **`wecom-cli` (`@wecom/cli`)** RO allowlist OR direct **WeCom OpenAPI** (19-endpoint RO allowlist) + **MsgAudit JSONL / JSON archive** | Auto-scans `Documents/WXWork/<account>/{Cache/File,Cache/Image,Cache/Voice,WeDrive}` (Win) & `WeWorkMac/.../Profiles/<account>` (macOS) | **Day-1 zero-config local received files, locally synced WeDrive docs, cached images (incl. extensionless magic-byte PNG/JPG/WEBP), and local voice ASR**; plus via `wecom-cli` / OpenAPI / MsgAudit archive: sessions, message history/search, customer/app group rosters, **WeDoc & WeDrive**, contacts, calendar, and mail |

> **Honest WeCom Capability Boundary**: Unlike personal WeChat 4.x, WeCom desktop SQLite databases (`Data/*.db`) are encrypted and intentionally **not** memory-hooked or cracked. Local received files, synced `WeDrive` files, cached images, and voice work out of the box with zero configuration, while live WeCom sessions, WeDoc, WeDrive cloud, contacts, calendar, and mail use compliant official `@wecom/cli`, read-only OpenAPI, or exported/MsgAudit archives.

---

## Quick Start

### 1. Install Dependencies & Antigravity Plugin

```bash
git clone https://github.com/Sereneoned/omni-im-readonly-mcp.git
cd omni-im-readonly-mcp
python scripts/install.py --with-deps --with-asr
```

### 2. Enable Personal Feishu (2 minutes, Zero Company Admin)

```bash
npm install -g @larksuite/cli@latest --allow-scripts=@larksuite/cli
lark-cli config init --new --lang zh_cn
lark-cli auth login --domain im,docs,drive,wiki
```

*(Alternatively, run `python scripts/auth_helper.py feishu --oauth --app-id cli_xxx --app-secret yyy` for direct personal read-only OAuth.)*

### 3. Enable WeCom / 企业微信 (Local Files/WeDrive/Images/Voice Work Out of the Box!)

- **Zero-config Day 1**: Local `Documents/WXWork` received files, locally synced `WeDrive` folders, cached images, and voice files are auto-discovered immediately.
- **Option A (Recommended — Official `@wecom/cli`)**:
  ```bash
  npm install -g @wecom/cli
  wecom-cli auth init
  wecom-cli auth show --status
  ```
- **Option B (Direct Read-Only OpenAPI — WeDoc / WeDrive / Customer Groups / Contacts)**:
  ```bash
  python scripts/auth_helper.py wecom --corpid ww_xxx --corpsecret yyy --wedrive-space-id s_xxx
  ```
- **Option C (Offline WeCom / MsgAudit JSONL Archives)**:
  ```bash
  python scripts/auth_helper.py wecom --archive-dir "/path/to/wecom_msgaudit_jsonl"
  ```

### 4. Optional: Live QQ Chat History (Local Files/Images/Voice Work Out of the Box!)

- Local QQ NT `nt_data/File`, `Pic`, and `Ptt` (`.amr` SILK v3 voice) work **immediately with zero config**.
- For live QQ chat text history & group files, start local NapCatQQ with OneBot 11 HTTP (`http://127.0.0.1:3000`) and run:
  ```bash
  python scripts/auth_helper.py qq --onebot-url http://127.0.0.1:3000 --onebot-token "<optional>"
  ```

### 5. Verify All 4 Platforms Live

```bash
python scripts/auth_helper.py status
python -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](./LICENSE) and [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md).
