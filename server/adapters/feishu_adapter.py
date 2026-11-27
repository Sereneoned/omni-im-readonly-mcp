"""Personal Feishu / Lark strictly read-only adapter.

Supports three clean personal layers (no company/enterprise org admin required —
works with a free personal team / personal Feishu account):
1. Official `lark-cli` (`@larksuite/cli`) subprocess wrapper with a HARDCODED read-only command allowlist.
2. Direct Feishu OpenAPI (`user_access_token` + OAuth refresh_token) with strict HTTP GET-only data access.
3. Zero-config local Feishu/Lark download & exported Markdown directory scanning.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from adapters.base import BaseIMAdapter, ReadOnlyViolationError
from core.config import discover_feishu_download_dirs, find_executable
from core.file_reader import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS
from core.models import (
    collapse_ws,
    format_ts,
    normalize_message,
    normalize_session,
    parse_period_or_range,
)

# Strictly read-only `lark-cli` (domain, subcommand) allowlist (aligned with @larksuite/cli v1.0.100+).
ALLOWED_LARK_CLI_COMMANDS: frozenset[tuple[str, str]] = frozenset({
    ("auth", "status"),
    ("im", "+chat-list"),
    ("im", "+chat-search"),
    ("im", "+chat-members-list"),
    ("im", "+chat-messages-list"),
    ("im", "+messages-search"),
    ("im", "+messages-mget"),
    ("im", "+messages-resources-download"),
    ("im", "+threads-messages-list"),
    ("im", "+flag-list"),
    ("drive", "+search"),
    ("docs", "+fetch"),
    ("wiki", "+node-get"),
    ("api", "GET"),
})

_FORBIDDEN_CLI_TOKENS = frozenset({
    "send", "create", "update", "delete", "remove", "patch", "put", "post",
    "+messages-send", "+create", "+delete", "+update", "+reply", "+move",
})

_DOC_URL_RE = re.compile(r"/(?:docx|docs|wiki)/([A-Za-z0-9_-]+)")


def _extract_feishu_msg_text(msg_type: str, raw_body: Any) -> str:
    """Parse Feishu message JSON content (text, post, interactive, file, image, audio)."""
    if isinstance(raw_body, dict):
        content_obj = raw_body.get("content", raw_body)
    else:
        content_obj = raw_body

    if isinstance(content_obj, str):
        try:
            parsed = json.loads(content_obj)
        except Exception:
            return content_obj.strip()
    elif isinstance(content_obj, dict):
        parsed = content_obj
    else:
        return str(content_obj or "").strip()

    if not isinstance(parsed, dict):
        return str(parsed)

    if msg_type == "text" or "text" in parsed:
        return str(parsed.get("text") or "").strip()
    if msg_type == "post":
        lines: list[str] = []
        title = parsed.get("title")
        if title:
            lines.append(str(title))
        for block in parsed.get("content", []) or []:
            if isinstance(block, list):
                seg_texts = [
                    str(el.get("text") or el.get("href") or f"[{el.get('tag', '')}]")
                    for el in block
                    if isinstance(el, dict)
                ]
                if seg_texts:
                    lines.append("".join(seg_texts))
        return "\n".join(lines).strip()
    if msg_type == "file":
        return f"[File: {parsed.get('file_name') or parsed.get('file_key') or 'attachment'}]"
    if msg_type == "image":
        return f"[Image: {parsed.get('image_key') or 'image'}]"
    if msg_type == "audio":
        return f"[Voice: {parsed.get('file_key') or 'audio'} ({parsed.get('duration', '')}ms)]"
    if msg_type == "interactive":
        title = ""
        header = parsed.get("header")
        if isinstance(header, dict):
            t = header.get("title")
            title = t.get("content", "") if isinstance(t, dict) else str(t or "")
        return collapse_ws(f"[Card] {title} {parsed.get('title') or ''}")
    return json.dumps(parsed, ensure_ascii=False)[:400]


class FeishuAdapter(BaseIMAdapter):
    """Strictly read-only personal adapter for Feishu / Lark."""

    platform = "feishu"

    def __init__(self, config: dict[str, Any], state_dir: Path, voice_engine: Any) -> None:
        super().__init__(config, state_dir, voice_engine)
        self._cache_dir = state_dir / "feishu_cache"
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._token_file = Path(
            str(config.get("token_file") or (state_dir / "feishu_token.json"))
        ).expanduser()

    def _cli_bin(self) -> str:
        cands = ("lark-cli.cmd", "lark-cli.exe", "lark-cli") if os.name == "nt" else ("lark-cli",)
        return find_executable(str(self.config.get("cli_path") or ""), cands)

    def _domain(self) -> str:
        return str(self.config.get("domain") or "https://open.feishu.cn").rstrip("/")

    # ------------------------------------------------------------------
    # Layer A: Official `lark-cli` strict read-only subprocess wrapper
    # ------------------------------------------------------------------
    def run_lark_cli(self, domain: str, subcommand: str, extra_args: list[str] | None = None, *, timeout: float = 25.0) -> Any:
        key = (domain.strip(), subcommand.strip())
        if key not in ALLOWED_LARK_CLI_COMMANDS:
            raise ReadOnlyViolationError(
                f"Blocked non-readonly lark-cli command: {' '.join(key)}. "
                "Only strictly read-only query commands are permitted."
            )
        args_list = list(extra_args or [])
        for tok in args_list:
            low = tok.strip().lower()
            if low in _FORBIDDEN_CLI_TOKENS:
                raise ReadOnlyViolationError(f"Blocked forbidden mutating argument in lark-cli: {tok}")
        if key == ("api", "GET"):
            if not args_list or not str(args_list[0]).startswith("/open-apis/"):
                raise ReadOnlyViolationError("Raw lark-cli api GET must target an /open-apis/ path.")

        cli = self._cli_bin()
        if not cli:
            raise FileNotFoundError("lark-cli executable not found in PATH.")

        cmd = [cli, key[0], key[1], *args_list]
        profile = str(self.config.get("cli_profile") or "").strip()
        if profile and "--profile" not in cmd:
            cmd.extend(["--profile", profile])
        if key[0] != "auth" and "--format" not in cmd and "--json" not in cmd:
            cmd.extend(["--format", "json"])

        env = dict(os.environ)
        cli_dir = str(Path(cli).resolve().parent)
        if cli_dir not in env.get("PATH", ""):
            env["PATH"] = cli_dir + os.pathsep + env.get("PATH", "")

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            check=False,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if proc.returncode != 0:
            raise RuntimeError(stderr or stdout or f"lark-cli exited with code {proc.returncode}")
        if not stdout:
            return {}
        try:
            return json.loads(stdout)
        except json.JSONDecodeError:
            return {"raw_text": stdout}

    # ------------------------------------------------------------------
    # Layer B: Direct Feishu OpenAPI read-only HTTP client (user_access_token)
    # ------------------------------------------------------------------
    def _load_token_data(self) -> dict[str, Any]:
        if self._token_file.is_file():
            try:
                data = json.loads(self._token_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _save_token_data(self, data: dict[str, Any]) -> None:
        self._token_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._token_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._token_file)
        try:
            os.chmod(self._token_file, 0o600)
        except OSError:
            pass

    def _get_user_access_token(self) -> str:
        direct = str(self.config.get("user_access_token") or "").strip()
        if direct:
            return direct
        data = self._load_token_data()
        token = str(data.get("access_token") or data.get("user_access_token") or "").strip()
        expires_at = float(data.get("expires_at") or 0)
        refresh_tok = str(data.get("refresh_token") or "").strip()
        if token and (not expires_at or expires_at > time.time() + 120):
            return token
        if refresh_tok and self.config.get("app_id") and self.config.get("app_secret"):
            refreshed = self._refresh_oauth_token(refresh_tok)
            if refreshed:
                return refreshed
        return token

    def _refresh_oauth_token(self, refresh_token: str) -> str:
        url = f"{self._domain()}/open-apis/authen/v2/oauth/token"
        body = json.dumps({
            "grant_type": "refresh_token",
            "client_id": str(self.config.get("app_id") or ""),
            "client_secret": str(self.config.get("app_secret") or ""),
            "refresh_token": refresh_token,
        }).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=12.0) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            access_token = str(payload.get("access_token") or "")
            if access_token:
                expires_in = int(payload.get("expires_in") or 7200)
                new_data = {
                    "access_token": access_token,
                    "refresh_token": str(payload.get("refresh_token") or refresh_token),
                    "expires_at": int(time.time()) + expires_in,
                }
                self._save_token_data(new_data)
                return access_token
        except Exception:
            pass
        return ""

    def openapi_get(self, api_path: str, params: dict[str, Any] | None = None, *, raw_bytes: bool = False) -> Any:
        """Strictly HTTP GET against Feishu OpenAPI using user_access_token."""
        if not api_path.startswith("/open-apis/"):
            raise ReadOnlyViolationError(f"Invalid Feishu OpenAPI path: {api_path}")
        token = self._get_user_access_token()
        if not token:
            raise RuntimeError("Feishu user_access_token is not configured.")
        query_str = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")})
        url = f"{self._domain()}{api_path}" + (f"?{query_str}" if query_str else "")
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            content = resp.read()
            if raw_bytes:
                return content
            payload = json.loads(content.decode("utf-8", errors="replace"))
        if isinstance(payload, dict) and payload.get("code", 0) != 0:
            raise RuntimeError(f"Feishu API error {payload.get('code')}: {payload.get('msg')}")
        return payload.get("data", payload) if isinstance(payload, dict) else payload

    def _active_backend(self) -> str:
        pref = str(self.config.get("backend") or "auto").lower()
        has_cli = bool(self._cli_bin())
        has_token = bool(self._get_user_access_token())
        if pref == "cli" and has_cli:
            return "cli"
        if pref == "openapi" and has_token:
            return "openapi"
        if pref == "local":
            return "local"
        if has_cli:
            return "cli"
        if has_token:
            return "openapi"
        return "local"

    # ------------------------------------------------------------------
    # Public unified adapter methods
    # ------------------------------------------------------------------
    def status(self, *, refresh: bool = False) -> dict[str, Any]:
        if not self.enabled:
            return {"platform": "feishu", "enabled": False, "ready": False, "mode": "disabled"}

        cli = self._cli_bin()
        cli_auth: Any = None
        if cli:
            try:
                cli_auth = self.run_lark_cli("auth", "status", timeout=5.0)
            except Exception as exc:
                cli_auth = {"error": str(exc)}
        has_token = bool(self._get_user_access_token())
        local_dirs = [str(p) for p in discover_feishu_download_dirs(self.config.get("local_download_dirs"))]
        backend = self._active_backend()
        cli_user_ok = False
        if backend == "cli" and isinstance(cli_auth, dict) and "error" not in cli_auth:
            idents = cli_auth.get("identities")
            if isinstance(idents, dict) and isinstance(idents.get("user"), dict):
                cli_user_ok = bool(idents["user"].get("available"))
            elif "authenticated" in cli_auth:
                cli_user_ok = bool(cli_auth.get("authenticated"))
            else:
                cli_user_ok = True
        online_ready = cli_user_ok or (backend == "openapi" and has_token)
        ready = online_ready or bool(local_dirs)

        hint = ""
        if not online_ready:
            hint = (
                "Personal Feishu setup (no company admin required — works with your own free personal team): "
                "Option A (Recommended): install `npm i -g @larksuite/cli`, then run `lark-cli config init --new` "
                "and `lark-cli auth login --recommend`. "
                "Option B: run `python scripts/auth_helper.py feishu` for direct personal OAuth."
            )

        return {
            "platform": "feishu",
            "enabled": True,
            "ready": ready,
            "mode": backend,
            "cli_path": cli,
            "cli_auth": cli_auth,
            "has_user_token": has_token,
            "local_dirs": local_dirs,
            "capabilities": {
                "sessions": online_ready,
                "messages": online_ready,
                "search": online_ready,
                "group_members": online_ready,
                "files": online_ready or bool(local_dirs),
                "images": online_ready or bool(local_dirs),
                "voice_asr": online_ready or bool(local_dirs),
                "docs": online_ready,
                "extras": ["wiki_spaces", "auth_status"],
            },
            "setup_hint": hint,
        }

    def list_sessions(
        self,
        *,
        limit: int = 30,
        query: str = "",
        unread_only: bool = False,
        groups_only: bool = False,
    ) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        backend = self._active_backend()
        items: list[dict[str, Any]] = []

        if backend == "cli":
            try:
                if query:
                    args = ["--query", query, "--as", "user", "--page-size", str(min(limit, 50))]
                    raw = self.run_lark_cli("im", "+chat-search", args)
                else:
                    types_arg = "group" if groups_only else "p2p,group"
                    args = ["--types", types_arg, "--sort", "active_time", "--as", "user", "--page-size", str(min(limit, 50))]
                    try:
                        raw = self.run_lark_cli("im", "+chat-list", args)
                    except Exception:
                        raw = {}
                    if not raw:
                        raw = self.run_lark_cli("im", "+chat-search", ["--as", "user", "--page-size", str(min(limit, 50))])
                data_obj = raw.get("data", {}) if isinstance(raw, dict) and isinstance(raw.get("data"), dict) else {}
                rows = (
                    raw.get("items")
                    or raw.get("chats")
                    or data_obj.get("chats")
                    or data_obj.get("items")
                    or []
                    if isinstance(raw, dict)
                    else (raw if isinstance(raw, list) else [])
                )
                for c in rows:
                    cid = str(c.get("chat_id") or "")
                    if not cid:
                        continue
                    mode = str(c.get("chat_mode") or "group")
                    is_grp = mode != "p2p"
                    if groups_only and not is_grp:
                        continue
                    items.append(
                        normalize_session(
                            platform="feishu",
                            chat_id=cid,
                            display_name=str(c.get("name") or c.get("description") or cid),
                            is_group=is_grp,
                            extra={
                                "chat_mode": mode,
                                "external": bool(c.get("external")),
                                "owner_id": c.get("owner_id", ""),
                                "chat_app_link": c.get("chat_app_link", ""),
                            },
                        )
                    )
            except Exception:
                pass
        elif backend == "openapi":
            try:
                data = self.openapi_get("/open-apis/im/v1/chats", {"page_size": min(limit, 100)})
                q = query.strip().lower()
                for c in data.get("items", []) if isinstance(data, dict) else []:
                    cid = str(c.get("chat_id") or "")
                    name = str(c.get("name") or cid)
                    if q and q not in name.lower() and q not in cid.lower():
                        continue
                    is_grp = str(c.get("chat_mode") or "group") != "p2p"
                    if groups_only and not is_grp:
                        continue
                    items.append(
                        normalize_session(
                            platform="feishu",
                            chat_id=cid,
                            display_name=name,
                            is_group=is_grp,
                            extra={"description": c.get("description", "")},
                        )
                    )
            except Exception:
                pass

        return items[:limit]

    def resolve_chat(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        return self.list_sessions(limit=limit, query=query)

    def _resolve_chat_id(self, chat: str) -> str:
        c = chat.strip()
        if c.startswith("oc_"):
            return c
        matches = self.resolve_chat(c, limit=5)
        if matches:
            return matches[0]["chat_id"]
        return c

    def _normalize_feishu_msg(self, chat_id: str, m: dict[str, Any]) -> dict[str, Any]:
        mtype = str(m.get("msg_type") or "text")
        sender = m.get("sender") if isinstance(m.get("sender"), dict) else {}
        sid = str(sender.get("id") or m.get("sender_id") or "")
        i18n = sender.get("sender_i18n_names") if isinstance(sender.get("sender_i18n_names"), dict) else {}
        sname = str(sender.get("name") or i18n.get("zh_cn") or m.get("sender_name") or sid)
        content = _extract_feishu_msg_text(mtype, m.get("body") or m.get("content") or "")
        extra: dict[str, Any] = {}
        if m.get("chat_name"):
            extra["chat_name"] = str(m["chat_name"])
        if m.get("message_app_link"):
            extra["message_app_link"] = str(m["message_app_link"])
        if m.get("resources"):
            extra["resources"] = m["resources"]
        if m.get("parent_id"):
            extra["reply_to_id"] = str(m["parent_id"])
        norm_type = "voice" if mtype == "audio" else ("appmsg" if mtype == "interactive" else mtype)
        return normalize_message(
            platform="feishu",
            chat_id=str(m.get("chat_id") or chat_id),
            message_id=str(m.get("message_id") or ""),
            sender_id=sid,
            sender_name=sname,
            msg_type=norm_type,
            content=content,
            timestamp=m.get("create_time") or m.get("timestamp") or 0,
            extra=extra,
        )

    def get_messages(
        self,
        chat: str,
        *,
        limit: int = 50,
        offset: int = 0,
        period: str = "",
        start_time: str = "",
        end_time: str = "",
        msg_type: str = "",
        include_media: bool = True,
        transcribe_voice: bool = False,
    ) -> dict[str, Any]:
        cid = self._resolve_chat_id(chat)
        ts_start, ts_end = parse_period_or_range(period, start_time, end_time)
        backend = self._active_backend()
        raw_items: list[dict[str, Any]] = []

        if backend == "cli":
            args = ["--chat-id", cid, "--as", "user", "--page-size", str(min(limit + offset, 50)), "--no-reactions"]
            if include_media and transcribe_voice:
                args.append("--download-resources")
            raw = self.run_lark_cli("im", "+chat-messages-list", args)
            data_obj = raw.get("data", {}) if isinstance(raw, dict) and isinstance(raw.get("data"), dict) else {}
            raw_items = (
                raw.get("items")
                or raw.get("messages")
                or data_obj.get("messages")
                or data_obj.get("items")
                or []
                if isinstance(raw, dict)
                else (raw if isinstance(raw, list) else [])
            )
        elif backend == "openapi":
            params: dict[str, Any] = {
                "container_id_type": "chat",
                "container_id": cid,
                "page_size": min(limit + offset, 50),
                "sort_type": "ByCreateTimeDesc",
            }
            if ts_start:
                params["start_time"] = str(ts_start)
            if ts_end:
                params["end_time"] = str(ts_end)
            data = self.openapi_get("/open-apis/im/v1/messages", params)
            raw_items = data.get("items", []) if isinstance(data, dict) else []
        else:
            return {
                "platform": "feishu",
                "chat_id": cid,
                "messages": [],
                "hint": "Feishu online backend not configured yet. Run `lark-cli auth login` or `scripts/auth_helper.py feishu`.",
            }

        msgs = []
        for rm in raw_items:
            nm = self._normalize_feishu_msg(cid, rm)
            if ts_start and nm["timestamp"] and nm["timestamp"] < ts_start:
                continue
            if ts_end and nm["timestamp"] and nm["timestamp"] > ts_end:
                continue
            if msg_type and nm["type"] != msg_type:
                continue
            msgs.append(nm)
        msgs.sort(key=lambda x: x["timestamp"], reverse=True)
        return {
            "platform": "feishu",
            "chat_id": cid,
            "total_returned": len(msgs[offset : offset + limit]),
            "offset": offset,
            "messages": msgs[offset : offset + limit],
        }

    def search_messages(
        self,
        keyword: str,
        *,
        chat: str = "",
        period: str = "",
        start_time: str = "",
        end_time: str = "",
        msg_type: str = "",
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        if not self.enabled or not keyword.strip():
            return []
        backend = self._active_backend()
        ts_start, ts_end = parse_period_or_range(period, start_time, end_time)

        if backend == "cli":
            try:
                args = ["--query", keyword, "--as", "user", "--page-size", str(min(limit, 50)), "--no-reactions"]
                if chat:
                    args.extend(["--chat-id", self._resolve_chat_id(chat)])
                raw = self.run_lark_cli("im", "+messages-search", args)
                data_obj = raw.get("data", {}) if isinstance(raw, dict) and isinstance(raw.get("data"), dict) else {}
                rows = (
                    raw.get("items")
                    or raw.get("messages")
                    or data_obj.get("messages")
                    or data_obj.get("items")
                    or []
                    if isinstance(raw, dict)
                    else (raw if isinstance(raw, list) else [])
                )
                out = []
                for rm in rows:
                    nm = self._normalize_feishu_msg(str(rm.get("chat_id") or chat), rm)
                    if ts_start and nm["timestamp"] and nm["timestamp"] < ts_start:
                        continue
                    if ts_end and nm["timestamp"] and nm["timestamp"] > ts_end:
                        continue
                    if msg_type and nm["type"] != msg_type:
                        continue
                    out.append(nm)
                return out[:limit]
            except Exception:
                return []

        if backend == "openapi":
            # Filter across target chat or recent chats via GET /open-apis/im/v1/messages
            targets = [self._resolve_chat_id(chat)] if chat else [s["chat_id"] for s in self.list_sessions(limit=10)]
            kw = keyword.lower()
            hits: list[dict[str, Any]] = []
            for cid in targets:
                try:
                    res = self.get_messages(cid, limit=50, period=period, start_time=start_time, end_time=end_time, msg_type=msg_type)
                    for m in res.get("messages", []):
                        if kw in (m.get("content") or "").lower():
                            hits.append(m)
                            if len(hits) >= limit:
                                return hits
                except Exception:
                    continue
            return hits
        return []

    def get_group_members(self, chat: str) -> dict[str, Any]:
        cid = self._resolve_chat_id(chat)
        if self._active_backend() == "openapi":
            data = self.openapi_get(f"/open-apis/im/v1/chats/{urllib.parse.quote(cid)}/members", {"page_size": 100})
            items = data.get("items", []) if isinstance(data, dict) else []
            return {"platform": "feishu", "chat_id": cid, "member_count": len(items), "members": items}
        if self._active_backend() == "cli":
            try:
                raw = self.run_lark_cli("im", "+chat-members-list", ["--chat-id", cid, "--as", "user"])
                users = raw.get("users") or raw.get("items") or raw.get("data", {}).get("items", []) if isinstance(raw, dict) else []
                return {"platform": "feishu", "chat_id": cid, "member_count": len(users), "members": users}
            except Exception:
                raw = self.run_lark_cli("api", "GET", [f"/open-apis/im/v1/chats/{cid}/members"])
                items = raw.get("data", {}).get("items", []) if isinstance(raw, dict) else []
                return {"platform": "feishu", "chat_id": cid, "member_count": len(items), "members": items}
        return super().get_group_members(chat)

    def allowed_file_roots(self) -> list[Path]:
        roots = [self._cache_dir]
        for d in discover_feishu_download_dirs(self.config.get("local_download_dirs")):
            if d not in roots:
                roots.append(d)
        return roots

    def list_files(
        self,
        *,
        query: str = "",
        extension: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        q = query.strip().lower()
        ext = extension.strip().lower()
        if ext and not ext.startswith("."):
            ext = "." + ext
        results: list[tuple[float, dict[str, Any]]] = []
        for root in self.allowed_file_roots():
            if not root.is_dir():
                continue
            for p in root.rglob("*"):
                if not p.is_file():
                    continue
                if ext and p.suffix.lower() != ext:
                    continue
                if q and q not in p.name.lower():
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                results.append(
                    (
                        st.st_mtime,
                        {
                            "platform": "feishu",
                            "name": p.name,
                            "extension": p.suffix.lower(),
                            "size_bytes": st.st_size,
                            "mtime": int(st.st_mtime),
                            "modified_time": format_ts(st.st_mtime),
                            "path": str(p.resolve()),
                        },
                    )
                )
        results.sort(key=lambda x: x[0], reverse=True)
        return [x[1] for x in results[:limit]]

    def resolve_file_path(self, path_or_name: str) -> Path | None:
        cand = Path(path_or_name).expanduser()
        if cand.is_file():
            res = cand.resolve()
            if any(res.is_relative_to(r.resolve(strict=False)) for r in self.allowed_file_roots()):
                return res
        needle = Path(path_or_name).name.lower()
        for f in self.list_files(query=needle, limit=20):
            return Path(f["path"])
        return None

    def get_images(
        self,
        *,
        chat: str = "",
        media_id: str = "",
        path: str = "",
        limit: int = 5,
    ) -> dict[str, Any]:
        if path:
            resolved = self.resolve_file_path(path)
            if resolved:
                return {"platform": "feishu", "images": [{"path": str(resolved), "name": resolved.name}]}
        found: list[tuple[float, Path]] = []
        for root in self.allowed_file_roots():
            if not root.is_dir():
                continue
            for p in root.rglob("*"):
                if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS:
                    found.append((p.stat().st_mtime, p))
        found.sort(key=lambda x: x[0], reverse=True)
        return {
            "platform": "feishu",
            "images": [{"path": str(p.resolve()), "name": p.name, "modified_time": format_ts(mt)} for mt, p in found[:limit]],
        }

    def get_voice(
        self,
        *,
        chat: str = "",
        message_ids: list[str] | None = None,
        file_path: str = "",
        period: str = "",
        start_time: str = "",
        end_time: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        if file_path:
            resolved = self.resolve_file_path(file_path)
            if resolved is None:
                raise FileNotFoundError(f"Feishu audio file not found: {file_path}")
            return {
                "platform": "feishu",
                "transcriptions": [self.voice_engine.transcribe_file(resolved, namespace="feishu_voice")],
            }
        found: list[tuple[float, Path]] = []
        for root in self.allowed_file_roots():
            if not root.is_dir():
                continue
            for p in root.rglob("*"):
                if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS:
                    found.append((p.stat().st_mtime, p))
        found.sort(key=lambda x: x[0], reverse=True)
        out = [self.voice_engine.transcribe_file(p, namespace="feishu_voice") for _, p in found[: min(limit, 10)]]
        return {"platform": "feishu", "transcriptions": out}

    def list_docs(self, *, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        backend = self._active_backend()
        docs: list[dict[str, Any]] = []
        if backend == "cli":
            try:
                # drive +search is user-only (no --as flag) and caps page-size at 20
                args = ["--page-size", str(min(limit, 20)), "--sort", "edit_time"]
                if query.strip():
                    args.extend(["--query", query.strip()[:30]])
                raw = self.run_lark_cli("drive", "+search", args)
                data_obj = raw.get("data", {}) if isinstance(raw, dict) and isinstance(raw.get("data"), dict) else {}
                rows = (
                    data_obj.get("results")
                    or data_obj.get("files")
                    or data_obj.get("items")
                    or raw.get("results")
                    or raw.get("items")
                    or raw.get("files")
                    or []
                    if isinstance(raw, dict)
                    else (raw if isinstance(raw, list) else [])
                )
                for f in rows:
                    meta = f.get("result_meta") if isinstance(f.get("result_meta"), dict) else f
                    raw_title = str(f.get("title_highlighted") or f.get("name") or f.get("title") or "")
                    clean_title = re.sub(r"</?h>", "", raw_title)
                    docs.append({
                        "platform": "feishu",
                        "doc_id": str(meta.get("token") or meta.get("docs_token") or meta.get("document_id") or ""),
                        "doc_type": str(meta.get("doc_types") or meta.get("type") or f.get("entity_type") or "docx"),
                        "title": clean_title,
                        "url": str(meta.get("url") or ""),
                        "owner": str(meta.get("owner_name") or ""),
                        "updated_time": str(meta.get("update_time_iso") or format_ts(meta.get("update_time") or meta.get("modified_time") or 0)),
                    })
            except Exception:
                pass
        elif backend == "openapi":
            try:
                data = self.openapi_get("/open-apis/drive/v1/files", {"page_size": min(limit, 50)})
                q = query.strip().lower()
                for f in data.get("files", []) if isinstance(data, dict) else []:
                    title = str(f.get("name") or "")
                    if q and q not in title.lower():
                        continue
                    docs.append({
                        "platform": "feishu",
                        "doc_id": str(f.get("token") or ""),
                        "doc_type": str(f.get("type") or "docx"),
                        "title": title,
                        "url": str(f.get("url") or ""),
                        "updated_time": format_ts(f.get("modified_time") or 0),
                    })
            except Exception:
                pass
        return docs[:limit]

    def read_doc(
        self,
        doc_id_or_url: str,
        *,
        offset_chars: int = 0,
        max_chars: int = 40_000,
    ) -> dict[str, Any]:
        doc_id = doc_id_or_url.strip()
        m = _DOC_URL_RE.search(doc_id)
        if m:
            doc_id = m.group(1)

        backend = self._active_backend()
        text = ""
        title = doc_id
        if backend == "cli":
            raw = self.run_lark_cli("docs", "+fetch", ["--doc", doc_id_or_url, "--as", "user", "--doc-format", "markdown"])
            if isinstance(raw, dict):
                inner = raw.get("data") if isinstance(raw.get("data"), dict) else raw
                doc_obj = inner.get("document") if isinstance(inner.get("document"), dict) else inner
                title = str(doc_obj.get("title") or inner.get("title") or raw.get("title") or title)
                text = str(
                    doc_obj.get("markdown")
                    or doc_obj.get("content")
                    or inner.get("markdown")
                    or inner.get("content")
                    or raw.get("markdown")
                    or raw.get("content")
                    or raw.get("raw_text")
                    or json.dumps(inner, ensure_ascii=False)
                )
                m_title = re.match(r"^\s*<title>([^<]+)</title>\s*", text)
                if m_title:
                    if title == doc_id or not title:
                        title = m_title.group(1).strip()
                    text = text[m_title.end() :].lstrip()
            else:
                text = str(raw)
        elif backend == "openapi":
            data = self.openapi_get(f"/open-apis/docx/v1/documents/{urllib.parse.quote(doc_id)}/raw_content")
            text = str(data.get("content") or "") if isinstance(data, dict) else str(data)
        else:
            return {"platform": "feishu", "ok": False, "error": "Feishu online backend not configured."}

        total = len(text)
        chunk = text[offset_chars : offset_chars + max_chars]
        return {
            "platform": "feishu",
            "ok": True,
            "doc_id": doc_id,
            "title": title,
            "total_chars": total,
            "offset_chars": offset_chars,
            "returned_chars": len(chunk),
            "has_more": offset_chars + len(chunk) < total,
            "text": chunk,
        }

    def platform_extra(
        self,
        feature: str,
        *,
        query: str = "",
        chat: str = "",
        period: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        feat = feature.strip().lower()
        if feat == "auth_status":
            return {"platform": "feishu", "feature": feat, "result": self.status(refresh=True)}
        if feat == "wiki_spaces":
            if self._active_backend() == "openapi":
                data = self.openapi_get("/open-apis/wiki/v2/spaces", {"page_size": min(limit, 50)})
                return {"platform": "feishu", "feature": feat, "result": data}
            if self._active_backend() == "cli":
                raw = self.run_lark_cli("api", "GET", ["/open-apis/wiki/v2/spaces"])
                return {"platform": "feishu", "feature": feat, "result": raw}
            return {"platform": "feishu", "feature": feat, "error": "Feishu online backend not configured."}
        raise ValueError(f"Unsupported Feishu feature '{feature}'. Supported: auth_status, wiki_spaces")
