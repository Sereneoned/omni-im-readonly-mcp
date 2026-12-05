"""Zero-dependency JSON-RPC 2.0 stdio MCP server unifying WeChat 4.x, QQ (NTQQ), Feishu, and WeCom (strictly read-only)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_SERVER_DIR = Path(__file__).resolve().parent
if str(_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVER_DIR))

from adapters.base import BaseIMAdapter  # noqa: E402
from adapters.feishu_adapter import FeishuAdapter  # noqa: E402
from adapters.qq_adapter import QQAdapter  # noqa: E402
from adapters.wechat_adapter import WeChatAdapter  # noqa: E402
from adapters.wecom_adapter import WeComAdapter  # noqa: E402
from core.config import default_state_dir, load_config  # noqa: E402
from core.file_reader import read_local_file, validate_allowed_path  # noqa: E402
from core.models import PLATFORMS, wrap_untrusted  # noqa: E402
from core.voice_engine import UnifiedVoiceTranscriber  # noqa: E402

DEFAULT_PROTOCOL_VERSION = "2025-03-26"
SERVER_VERSION = "1.1.0"


def _tool_definitions() -> list[dict[str, Any]]:
    ro = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True}
    platform_all_enum = ["all", *PLATFORMS]
    platform_one_enum = list(PLATFORMS)

    return [
        {
            "name": "im_status",
            "title": "Check All 4 IM Platforms Status",
            "description": (
                "Inspect health, active backends, local media/WeDrive roots, offline SenseVoice ASR readiness, "
                "and setup hints across WeChat 4.x, QQ (NTQQ), Feishu, and WeCom (企业微信)."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_all_enum, "default": "all"},
                    "refresh": {"type": "boolean", "default": False, "description": "Re-probe bridges or refresh local keys."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "im_list_sessions",
            "title": "List Unified IM Sessions",
            "description": (
                "List recent DMs and group chats across WeChat, QQ, Feishu, and WeCom (企业微信) merged into one timeline "
                "(or filtered to a single platform)."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_all_enum, "default": "all"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 30},
                    "query": {"type": "string", "description": "Optional substring filter on chat name or ID."},
                    "unread_only": {"type": "boolean", "default": False},
                    "groups_only": {"type": "boolean", "default": False},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "im_resolve_chat",
            "title": "Resolve Contact or Group Across IMs",
            "description": "Fuzzy-match a person, remark, nickname, or group name across WeChat, QQ, Feishu, and WeCom (企业微信).",
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Name, remark, nickname, or partial ID to resolve."},
                    "platform": {"type": "string", "enum": platform_all_enum, "default": "all"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        {
            "name": "im_get_messages",
            "title": "Read Chat Messages",
            "description": (
                "Read normalized messages from a specific chat on WeChat, QQ, Feishu, or WeCom (企业微信), "
                "with period filters, pagination, media paths, and optional offline voice transcription."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_one_enum},
                    "chat": {"type": "string", "description": "chat_id or display name on the target platform."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 300, "default": 50},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "period": {"type": "string", "description": "today, yesterday, this_week, last_week, 6h, 7d, 2w, or YYYY-MM-DD."},
                    "start_time": {"type": "string", "description": "YYYY-MM-DD[ HH:MM[:SS]]."},
                    "end_time": {"type": "string", "description": "YYYY-MM-DD[ HH:MM[:SS]]."},
                    "msg_type": {"type": "string", "description": "Optional filter (text, image, voice, file, link, forward, quote, etc.)."},
                    "include_media": {"type": "boolean", "default": True},
                    "transcribe_voice": {"type": "boolean", "default": False},
                },
                "required": ["platform", "chat"],
                "additionalProperties": False,
            },
        },
        {
            "name": "im_search_messages",
            "title": "Cross-Platform Message Search",
            "description": (
                "Search chat messages by keyword across ALL 4 platforms simultaneously (WeChat + QQ + Feishu + WeCom) "
                "or scoped to one platform/chat."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "Case-insensitive keyword to search."},
                    "platform": {"type": "string", "enum": platform_all_enum, "default": "all"},
                    "chat": {"type": "string", "description": "Optional chat_id or name (requires specific platform)."},
                    "period": {"type": "string"},
                    "start_time": {"type": "string"},
                    "end_time": {"type": "string"},
                    "msg_type": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 150, "default": 30},
                },
                "required": ["keyword"],
                "additionalProperties": False,
            },
        },
        {
            "name": "im_get_context",
            "title": "Get Surrounding Message Context",
            "description": "Fetch surrounding messages before and after a specific message_id inside a chat.",
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_one_enum},
                    "chat": {"type": "string"},
                    "message_id": {"type": "string"},
                    "before": {"type": "integer", "minimum": 0, "maximum": 50, "default": 10},
                    "after": {"type": "integer", "minimum": 0, "maximum": 50, "default": 10},
                },
                "required": ["platform", "chat", "message_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "im_get_group_members",
            "title": "List Group Chat Members",
            "description": "List members and roles/owners for a group chat on WeChat, QQ, Feishu, or WeCom (企业微信).",
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_one_enum},
                    "chat": {"type": "string"},
                },
                "required": ["platform", "chat"],
                "additionalProperties": False,
            },
        },
        {
            "name": "im_list_files",
            "title": "List Received Files Across All IMs",
            "description": (
                "List and search local received files across WeChat, QQ (NTQQ File/FileRecv), Feishu downloads, "
                "and WeCom (WXWork Cache/File & local WeDrive), sorted newest first."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_all_enum, "default": "all"},
                    "query": {"type": "string", "description": "Optional filename substring filter."},
                    "extension": {"type": "string", "description": "Optional extension filter (pdf, docx, xlsx, pptx, zip, py, etc.)."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "im_read_file",
            "title": "Read Received IM File Content",
            "description": (
                "Extract full text from any allowed received IM file (PDF, DOCX, XLSX, PPTX, TXT, MD, JSON, CSV, HTML, "
                "source code, or ZIP archive entries) with safe path allow-listing and pagination."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path_or_name": {"type": "string", "description": "Absolute path from im_list_files/im_get_messages OR exact/partial filename."},
                    "platform": {"type": "string", "enum": platform_all_enum, "default": "all"},
                    "offset_chars": {"type": "integer", "minimum": 0, "default": 0},
                    "max_chars": {"type": "integer", "minimum": 100, "maximum": 200000, "default": 40000},
                    "zip_member": {"type": "string", "description": "For .zip files: omit to list entries, or pass entry name to read inside."},
                },
                "required": ["path_or_name"],
                "additionalProperties": False,
            },
        },
        {
            "name": "im_get_image",
            "title": "Resolve & Decode IM Images",
            "description": (
                "Resolve or decode images (WeChat V2/WXGF .dat -> jpg/png, QQ local NTQQ Pic / OneBot, "
                "Feishu caches, WeCom WXWork Cache/Image) into local image paths inspectable via read_file."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_one_enum},
                    "chat": {"type": "string", "default": ""},
                    "media_id": {"type": "string", "default": "", "description": "Image MD5, file key, or filename filter."},
                    "path": {"type": "string", "default": "", "description": "Explicit local image or .dat path."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 12, "default": 5},
                },
                "required": ["platform"],
                "additionalProperties": False,
            },
        },
        {
            "name": "im_get_voice",
            "title": "Offline Voice-to-Text Across All IMs",
            "description": (
                "Transcribe voice messages offline via local SenseVoiceSmall ASR "
                "(WeChat SILK v3, QQ NTQQ .amr/SILK v3, Feishu audio, and WeCom WXWork Cache/Voice). Strictly read-only & cached."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_one_enum},
                    "chat": {"type": "string", "default": ""},
                    "message_ids": {"type": "array", "items": {"type": "string"}},
                    "file_path": {"type": "string", "default": "", "description": "Optional specific local audio file path or name."},
                    "period": {"type": "string", "default": ""},
                    "start_time": {"type": "string", "default": ""},
                    "end_time": {"type": "string", "default": ""},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                },
                "required": ["platform"],
                "additionalProperties": False,
            },
        },
        {
            "name": "im_list_docs",
            "title": "List Personal Cloud Docs & Saved Notes",
            "description": (
                "List or search cloud documents & notes across Feishu Drive/Docs/Wiki, "
                "WeCom WeDoc/WeDrive, and WeChat Favorites (收藏)."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_all_enum, "default": "all"},
                    "query": {"type": "string", "default": ""},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "im_read_doc",
            "title": "Read Personal Cloud Doc or Saved Note",
            "description": "Read a Feishu Doc/Wiki URL or token, a WeCom WeDoc ID/URL, or a WeChat Favorite ID.",
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_one_enum},
                    "doc_id_or_url": {"type": "string"},
                    "offset_chars": {"type": "integer", "minimum": 0, "default": 0},
                    "max_chars": {"type": "integer", "minimum": 100, "maximum": 200000, "default": 40000},
                },
                "required": ["platform", "doc_id_or_url"],
                "additionalProperties": False,
            },
        },
        {
            "name": "im_platform_extra",
            "title": "Platform-Specific Read-Only Features",
            "description": (
                "Access platform-specific read-only extras: "
                "WeChat (`favorites`, `biz_messages`, `moments`, `stats`), "
                "QQ (`local_accounts`, `group_files`, `forward_msg`), "
                "Feishu (`wiki_spaces`, `auth_status`), "
                "WeCom (`local_accounts`, `contacts`, `wedrive_files`, `calendar`, `mail`, `auth_status`)."
            ),
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "enum": platform_one_enum},
                    "feature": {"type": "string"},
                    "query": {"type": "string", "default": ""},
                    "chat": {"type": "string", "default": ""},
                    "period": {"type": "string", "default": ""},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                },
                "required": ["platform", "feature"],
                "additionalProperties": False,
            },
        },
    ]


class OmniIMMCPServer:
    """Unified strictly read-only MCP server orchestrating WeChat, QQ, Feishu, and WeCom adapters."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        config: dict[str, Any] | None = None,
        adapters: dict[str, BaseIMAdapter] | None = None,
    ) -> None:
        self.state_dir = (data_dir or default_state_dir()).expanduser()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config = config if config is not None else load_config(self.state_dir)
        self.voice_engine = UnifiedVoiceTranscriber(self.state_dir)
        if adapters is not None:
            self.adapters = adapters
        else:
            self.adapters = {
                "wechat": WeChatAdapter(self.config.get("wechat", {}), self.state_dir, self.voice_engine),
                "qq": QQAdapter(self.config.get("qq", {}), self.state_dir, self.voice_engine),
                "feishu": FeishuAdapter(self.config.get("feishu", {}), self.state_dir, self.voice_engine),
                "wecom": WeComAdapter(self.config.get("wecom", {}), self.state_dir, self.voice_engine),
            }

    def _target_adapters(self, platform: str = "all") -> list[BaseIMAdapter]:
        p = (platform or "all").strip().lower()
        if p == "all":
            return [self.adapters[k] for k in PLATFORMS if k in self.adapters and self.adapters[k].enabled]
        if p not in self.adapters:
            raise ValueError(f"Unknown platform '{platform}'. Expected one of: {', '.join(PLATFORMS)}")
        return [self.adapters[p]]

    def _one_adapter(self, platform: str) -> BaseIMAdapter:
        p = (platform or "").strip().lower()
        if p not in self.adapters:
            raise ValueError(f"Unknown platform '{platform}'. Expected one of: {', '.join(PLATFORMS)}")
        return self.adapters[p]

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "im_status":
            platform = str(args.get("platform", "all"))
            refresh = bool(args.get("refresh", False))
            per_platform = {ad.platform: ad.status(refresh=refresh) for ad in self._target_adapters(platform)}
            data: Any = {
                "server": "omni-im-readonly",
                "version": SERVER_VERSION,
                "state_dir": str(self.state_dir),
                "voice_asr": self.voice_engine.is_ready(),
                "platforms": per_platform,
            }

        elif name == "im_list_sessions":
            platform = str(args.get("platform", "all"))
            limit = int(args.get("limit", 30))
            query = str(args.get("query", ""))
            unread_only = bool(args.get("unread_only", False))
            groups_only = bool(args.get("groups_only", False))
            merged: list[dict[str, Any]] = []
            for ad in self._target_adapters(platform):
                merged.extend(
                    ad.list_sessions(
                        limit=limit,
                        query=query,
                        unread_only=unread_only,
                        groups_only=groups_only,
                    )
                )
            merged.sort(key=lambda s: int(s.get("last_timestamp") or 0), reverse=True)
            data = {"count": len(merged[:limit]), "sessions": merged[:limit]}

        elif name == "im_resolve_chat":
            platform = str(args.get("platform", "all"))
            query = str(args["query"])
            limit = int(args.get("limit", 10))
            candidates: list[dict[str, Any]] = []
            for ad in self._target_adapters(platform):
                candidates.extend(ad.resolve_chat(query, limit=limit))
            data = {"query": query, "count": len(candidates[:limit]), "candidates": candidates[:limit]}

        elif name == "im_get_messages":
            ad = self._one_adapter(str(args["platform"]))
            data = ad.get_messages(
                str(args["chat"]),
                limit=int(args.get("limit", 50)),
                offset=int(args.get("offset", 0)),
                period=str(args.get("period", "")),
                start_time=str(args.get("start_time", "")),
                end_time=str(args.get("end_time", "")),
                msg_type=str(args.get("msg_type", "")),
                include_media=bool(args.get("include_media", True)),
                transcribe_voice=bool(args.get("transcribe_voice", False)),
            )

        elif name == "im_search_messages":
            platform = str(args.get("platform", "all"))
            keyword = str(args["keyword"])
            chat = str(args.get("chat", ""))
            limit = int(args.get("limit", 30))
            hits: list[dict[str, Any]] = []
            for ad in self._target_adapters(platform):
                hits.extend(
                    ad.search_messages(
                        keyword,
                        chat=chat,
                        period=str(args.get("period", "")),
                        start_time=str(args.get("start_time", "")),
                        end_time=str(args.get("end_time", "")),
                        msg_type=str(args.get("msg_type", "")),
                        limit=limit,
                    )
                )
            hits.sort(key=lambda m: int(m.get("timestamp") or 0), reverse=True)
            data = {"keyword": keyword, "count": len(hits[:limit]), "matches": hits[:limit]}

        elif name == "im_get_context":
            ad = self._one_adapter(str(args["platform"]))
            data = ad.get_context(
                str(args["chat"]),
                str(args["message_id"]),
                before=int(args.get("before", 10)),
                after=int(args.get("after", 10)),
            )

        elif name == "im_get_group_members":
            ad = self._one_adapter(str(args["platform"]))
            data = ad.get_group_members(str(args["chat"]))

        elif name == "im_list_files":
            platform = str(args.get("platform", "all"))
            limit = int(args.get("limit", 50))
            all_files: list[dict[str, Any]] = []
            for ad in self._target_adapters(platform):
                all_files.extend(
                    ad.list_files(
                        query=str(args.get("query", "")),
                        extension=str(args.get("extension", "")),
                        limit=limit,
                    )
                )
            all_files.sort(key=lambda f: int(f.get("mtime") or 0), reverse=True)
            data = {"count": len(all_files[:limit]), "files": all_files[:limit]}

        elif name == "im_read_file":
            platform = str(args.get("platform", "all"))
            target_str = str(args["path_or_name"])
            adapters_to_try = self._target_adapters(platform)
            allowed_roots: list[Path] = []
            resolved_path: Path | None = None
            owner_platform = ""
            for ad in adapters_to_try:
                allowed_roots.extend(ad.allowed_file_roots())
                if resolved_path is None:
                    cand = ad.resolve_file_path(target_str)
                    if cand is not None:
                        resolved_path = cand
                        owner_platform = ad.platform
            if resolved_path is None:
                # Check if user passed an absolute path inside any allowed root
                p = Path(target_str).expanduser()
                if p.is_file():
                    resolved_path = validate_allowed_path(p, allowed_roots)
                else:
                    raise FileNotFoundError(f"File not found inside allowed IM directories: {target_str}")
            else:
                resolved_path = validate_allowed_path(resolved_path, allowed_roots)
            data = read_local_file(
                resolved_path,
                offset_chars=int(args.get("offset_chars", 0)),
                max_chars=int(args.get("max_chars", 40_000)),
                zip_member=str(args.get("zip_member", "")),
            )
            if owner_platform:
                data["platform"] = owner_platform

        elif name == "im_get_image":
            ad = self._one_adapter(str(args["platform"]))
            data = ad.get_images(
                chat=str(args.get("chat", "")),
                media_id=str(args.get("media_id", "")),
                path=str(args.get("path", "")),
                limit=int(args.get("limit", 5)),
            )

        elif name == "im_get_voice":
            ad = self._one_adapter(str(args["platform"]))
            data = ad.get_voice(
                chat=str(args.get("chat", "")),
                message_ids=[str(x) for x in (args.get("message_ids") or [])],
                file_path=str(args.get("file_path", "")),
                period=str(args.get("period", "")),
                start_time=str(args.get("start_time", "")),
                end_time=str(args.get("end_time", "")),
                limit=int(args.get("limit", 10)),
            )

        elif name == "im_list_docs":
            platform = str(args.get("platform", "all"))
            query = str(args.get("query", ""))
            limit = int(args.get("limit", 20))
            docs: list[dict[str, Any]] = []
            for ad in self._target_adapters(platform):
                docs.extend(ad.list_docs(query=query, limit=limit))
            data = {"count": len(docs[:limit]), "docs": docs[:limit]}

        elif name == "im_read_doc":
            ad = self._one_adapter(str(args["platform"]))
            data = ad.read_doc(
                str(args["doc_id_or_url"]),
                offset_chars=int(args.get("offset_chars", 0)),
                max_chars=int(args.get("max_chars", 40_000)),
            )

        elif name == "im_platform_extra":
            ad = self._one_adapter(str(args["platform"]))
            data = ad.platform_extra(
                str(args["feature"]),
                query=str(args.get("query", "")),
                chat=str(args.get("chat", "")),
                period=str(args.get("period", "")),
                limit=int(args.get("limit", 20)),
            )

        else:
            raise ValueError(f"Unknown tool: {name}")

        return {
            "content": [{"type": "text", "text": json.dumps(wrap_untrusted(data), ensure_ascii=False, indent=2)}],
        }

    def handle_request(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        if req_id is None:
            return None

        def ok(result: dict[str, Any]) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        def err(code: int, message: str) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

        try:
            if method == "initialize":
                ver = str(params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION)
                return ok({
                    "protocolVersion": ver,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "omni-im-readonly", "version": SERVER_VERSION},
                })
            if method == "ping":
                return ok({})
            if method == "tools/list":
                return ok({"tools": _tool_definitions()})
            if method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments")
                if not isinstance(tool_args, dict):
                    tool_args = {}
                try:
                    return ok(self._call_tool(tool_name, tool_args))
                except Exception as exc:
                    return ok({
                        "isError": True,
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                    })
            return err(-32601, f"Method not found: {method}")
        except Exception as exc:
            return err(-32603, str(exc))


def _read_stdio_message(stdin_buf: Any) -> tuple[dict[str, Any] | None, str]:
    while True:
        line = stdin_buf.readline()
        if not line:
            return None, "newline"
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stdin_buf.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stdin_buf.read(length)
            if not body:
                return None, "lsp"
            return json.loads(body.decode("utf-8")), "lsp"
        return json.loads(stripped.decode("utf-8")), "newline"


def _write_stdio_message(stdout_buf: Any, payload: dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framing == "lsp":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stdout_buf.write(header + encoded)
    else:
        stdout_buf.write(encoded + b"\n")
    stdout_buf.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Omni IM Readonly MCP Server (WeChat + QQ + Feishu + WeCom)")
    parser.add_argument("--data-dir", default="", help="Persistent state/cache directory")
    args = parser.parse_args()
    data_dir = Path(args.data_dir) if args.data_dir.strip() else None
    server = OmniIMMCPServer(data_dir=data_dir)
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    while True:
        try:
            msg, framing = _read_stdio_message(stdin_buf)
        except Exception as exc:
            sys.stderr.write(f"[omni-im-readonly] parse error: {exc}\n")
            sys.stderr.flush()
            continue
        if msg is None:
            break
        resp = server.handle_request(msg)
        if resp is not None:
            _write_stdio_message(stdout_buf, resp, framing)


if __name__ == "__main__":
    main()
