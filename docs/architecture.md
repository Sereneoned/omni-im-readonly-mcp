# Architecture — Omni IM Readonly MCP (4-in-1 Personal Edition)

```mermaid
flowchart TB
    Agent["AI Agent (Antigravity / Claude Code / Cursor)"]
    MCP["OmniIMMCPServer (JSON-RPC 2.0 stdio — 14 Read-Only Tools)"]
    Core["Shared Core: Normalized Models + Path-Allowlisted File Reader + Offline SenseVoiceSmall ASR"]

    WC["WeChatAdapter\n(Local 4.x SQLCipher4 + V2/WXGF + SILK)"]
    QQ["QQAdapter\n(NapCatQQ OneBot11 RO Allowlist +\nLocal NTQQ File/Pic/Ptt + JSON Archive)"]
    FS["FeishuAdapter\n(Official lark-cli RO Allowlist +\nDirect OpenAPI GET + Local Downloads)"]
    DT["DingTalkAdapter\n(Official dws CLI RO Allowlist +\nDirect OpenAPI GET + Local Cache)"]

    Agent <-->|"MCP stdio (strictly readOnlyHint=true)"| MCP
    MCP --> Core
    MCP --> WC
    MCP --> QQ
    MCP --> FS
    MCP --> DT
```

## Strictly Read-Only by Construction

1. **Zero Write Tools**: None of the 14 MCP tools send, reply, edit, delete, or create messages or documents.
2. **Hardcoded Backend Allowlists**:
   - **QQ OneBot 11**: Only 16 `get_*` actions in `ALLOWED_ONEBOT_ACTIONS` may execute; any `send_*` / `set_*` / `delete_*` raises `ReadOnlyViolationError`.
   - **Feishu `lark-cli`**: Only read-only commands in `ALLOWED_LARK_CLI_COMMANDS` (`auth status`, `im +chat-search`, `im +chat-messages-list`, `im +messages-search`, `im +messages-mget`, `drive +search`, `docs +fetch`, `wiki +node-get`, `api GET /open-apis/...`) may execute; direct OpenAPI uses strictly `GET` for data endpoints and requests only `:readonly` / `:get_as_user` OAuth scopes.
   - **DingTalk `dws`**: Only read-only prefixes in `ALLOWED_DWS_PREFIXES` (`auth status`, `chat list`, `chat message list*`, `chat search`, `doc list/get/read/search`, `todo list`, `calendar list`) may execute; mutating tokens raise `ReadOnlyViolationError`.
   - **WeChat 4.x**: SQLite connections open strictly with `?mode=ro` URI flags against decrypted caches.
3. **Path Traversal Guard**: `im_read_file` resolves symlinks and requires every file path to stay strictly inside one of the 4 adapters' declared allowed roots.
4. **Prompt-Injection Framing**: Every tool response is wrapped in `UNTRUSTED_IM_DATA` metadata.
