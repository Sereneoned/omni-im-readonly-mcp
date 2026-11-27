# Architecture — Omni IM Readonly MCP (3-in-1 Personal Edition)

```mermaid
flowchart TB
    Agent["AI Agent (Antigravity / Claude Code / Cursor)"]
    MCP["OmniIMMCPServer (JSON-RPC 2.0 stdio — 14 Read-Only Tools)"]
    Core["Shared Core: Normalized Models + Path-Allowlisted File Reader + Offline SenseVoiceSmall ASR"]

    WC["WeChatAdapter\n(Local 4.x SQLCipher4 + V2/WXGF + SILK)"]
    QQ["QQAdapter\n(NapCatQQ OneBot11 RO Allowlist +\nLocal NTQQ File/Pic/Ptt + JSON Archive)"]
    FS["FeishuAdapter\n(Official lark-cli v1.0.100 RO Allowlist +\nDirect OpenAPI GET + Local Downloads)"]

    Agent <-->|"MCP stdio (strictly readOnlyHint=true)"| MCP
    MCP --> Core
    MCP --> WC
    MCP --> QQ
    MCP --> FS
```

## Why Strictly 3-in-1 (Personal Edition)?

We deliberately focus on **WeChat + QQ + Feishu** because all three work cleanly for **pure personal accounts without asking any company/school IT administrator for whitelist approval**:
- **WeChat 4.x**: 100% local read-only SQLCipher4 + media decoding + offline SenseVoiceSmall ASR.
- **QQ (NTQQ)**: 100% personal — zero-config local `nt_data/{File,Pic,Ptt}` (received docs, images, and `\x02#!SILK_V3` offline voice ASR!) plus optional local NapCatQQ OneBot 11 read-only bridge & offline JSON archive.
- **Feishu (飞书)**: 100% personal via official `lark-cli` (`@larksuite/cli`) DPoP user auth — verified to read both personal chats and **external shared groups, external DMs, and cross-tenant shared Cloud Docs & Wikis** with zero company admin approval!

## Strictly Read-Only by Construction

1. **Zero Write Tools**: None of the 14 MCP tools send, reply, edit, delete, or create messages or documents.
2. **Hardcoded Backend Allowlists**:
   - **QQ OneBot 11**: Only 16 `get_*` actions in `ALLOWED_ONEBOT_ACTIONS` may execute; any `send_*` / `set_*` / `delete_*` raises `ReadOnlyViolationError`.
   - **Feishu `lark-cli`**: Only read-only commands in `ALLOWED_LARK_CLI_COMMANDS` (`auth status`, `im +chat-list`, `im +chat-search`, `im +chat-members-list`, `im +chat-messages-list`, `im +messages-search`, `im +messages-mget`, `drive +search`, `docs +fetch`, `wiki +node-get`, `api GET /open-apis/...`) may execute; direct OpenAPI uses strictly `GET` for data endpoints and requests only `:readonly` / `:get_as_user` OAuth scopes.
   - **WeChat 4.x**: SQLite connections open strictly with `?mode=ro` URI flags against decrypted caches.
3. **Path Traversal Guard**: `im_read_file` resolves symlinks and requires every file path to stay strictly inside one of the 3 adapters' declared allowed roots.
4. **Prompt-Injection Framing**: Every tool response is wrapped in `UNTRUSTED_IM_DATA` metadata.
