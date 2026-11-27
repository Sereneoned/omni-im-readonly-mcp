"""Personal DingTalk strictly read-only adapter.

Three synergistic personal layers:
1. Official `dws` CLI (`DingTalk-Real-AI/dingtalk-workspace-cli`) subprocess wrapper
   with a HARDCODED read-only subcommand allowlist.
2. Optional direct DingTalk OpenAPI read-only GET client (`user_access_token`).
3. Zero-config local DingTalk disk reader (`AppData/Roaming/DingTalk/<hash>_v3/{AudioFiles,ImageFiles,DTIMChatImageFiles,DingpanSync}`)
   with shared PDF/Office/ZIP parsing & offline SenseVoiceSmall voice transcription!
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from adapters.base import BaseIMAdapter, ReadOnlyViolationError
from core.config import discover_dingtalk_data_dir, find_executable
from core.file_reader import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS
from core.models import (
    format_ts,
    normalize_message,
    normalize_session,
    parse_period_or_range,
)

# Strictly read-only `dws` command prefixes (aligned with dingtalk-workspace-cli v1.0.70+).
ALLOWED_DWS_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("auth", "status"),
    ("chat", "+chat-list"),
    ("chat", "+recent-conversations"),
    ("chat", "+unread-chats"),
    ("chat", "+my-groups"),
    ("chat", "+chat-search"),
    ("chat", "+chat-members-list"),
    ("chat", "+chat-messages"),
    ("chat", "+search-msg"),
    ("chat", "+at-me"),
    ("chat", "+flag-list"),
    ("chat", "+messages-mget"),
    ("chat", "+messages-resource-download"),
    ("chat", "message", "list-unread-conversations"),
    ("chat", "message", "list"),
    ("chat", "search"),
    ("chat", "list"),
    ("chat", "members"),
    ("doc", "+list"),
    ("doc", "+find-doc"),
    ("doc", "+search"),
    ("doc", "+fetch"),
    ("doc", "+inspect"),
    ("doc", "list"),
    ("doc", "get"),
    ("doc", "read"),
    ("doc", "info"),
    ("doc", "search"),
    ("todo", "list"),
    ("calendar", "list"),
)

_FORBIDDEN_DWS_TOKENS = frozenset({
    "send", "send-by-bot", "create", "update", "delete", "remove",
    "reply", "edit", "post", "put", "patch", "add", "approve", "reject",
})


class DingTalkAdapter(BaseIMAdapter):
    """Strictly read-only personal adapter for DingTalk."""

    platform = "dingtalk"

    def __init__(self, config: dict[str, Any], state_dir: Path, voice_engine: Any) -> None:
        super().__init__(config, state_dir, voice_engine)
        self._cache_dir = state_dir / "dingtalk_cache"
        self._cache_dir.mkdir(parents=True, exist_ok=True)

    def _cli_bin(self) -> str:
        cands = ("dws.cmd", "dws.exe", "dws") if os.name == "nt" else ("dws",)
        return find_executable(str(self.config.get("cli_path") or ""), cands)

    def _local_account_dirs(self) -> list[Path]:
        root = discover_dingtalk_data_dir(str(self.config.get("local_data_dir") or ""))
        if root is None:
            return []
        dirs = [p for p in sorted(root.iterdir()) if p.is_dir() and p.name.endswith("_v3")]
        return dirs

    def _local_media_dirs(self, kind: str) -> list[Path]:
        dirs: list[Path] = []
        sub_map = {
            "file": ("DingpanSync", "QuickTransFiles", "FileRecv"),
            "pic": ("DTIMChatImageFiles", "ImageFiles"),
            "audio": ("AudioFiles",),
        }
        for acc in self._local_account_dirs():
            for sub in sub_map.get(kind, ()):
                c = acc / sub
                if c.is_dir() and c not in dirs:
                    dirs.append(c)
        if kind == "file":
            for extra in self.config.get("local_download_dirs") or []:
                if extra:
                    p = Path(extra).expanduser()
                    if p.is_dir() and p not in dirs:
                        dirs.append(p)
        return dirs

    # ------------------------------------------------------------------
    # Layer A: Official `dws` CLI strict read-only subprocess wrapper
    # ------------------------------------------------------------------
    def run_dws(self, subcommand_tokens: list[str], extra_args: list[str] | None = None, *, timeout: float = 25.0) -> Any:
        prefix = tuple(t.strip() for t in subcommand_tokens)
        if prefix not in ALLOWED_DWS_PREFIXES:
            raise ReadOnlyViolationError(
                f"Blocked non-readonly dws command: {' '.join(prefix)}. "
                "Omni IM Readonly strictly allows read-only query subcommands only."
            )
        args_list = list(extra_args or [])
        for tok in (*prefix, *args_list):
            if tok.strip().lower() in _FORBIDDEN_DWS_TOKENS:
                raise ReadOnlyViolationError(f"Blocked forbidden mutating token in dws command: {tok}")

        cli = self._cli_bin()
        if not cli:
            raise FileNotFoundError("dws CLI executable not found in PATH.")

        cmd = [cli, *prefix, *args_list]
        if "--format" not in cmd and "-f" not in cmd:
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
            raise RuntimeError(stderr or stdout or f"dws exited with code {proc.returncode}")
        if not stdout:
            return {}
        try:
            return json.loads(stdout)
        except json.JSONDecodeError:
            return {"raw_text": stdout}

    # ------------------------------------------------------------------
    # Layer B: Direct DingTalk OpenAPI read-only GET client (optional)
    # ------------------------------------------------------------------
    def _user_token(self) -> str:
        return str(self.config.get("user_access_token") or "").strip()

    def openapi_get(self, api_path: str, params: dict[str, Any] | None = None) -> Any:
        if not api_path.startswith("/v1.0/"):
            raise ReadOnlyViolationError(f"Invalid DingTalk OpenAPI path: {api_path}")
        token = self._user_token()
        if not token:
            raise RuntimeError("DingTalk user_access_token is not configured.")
        q = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")})
        url = f"https://api.dingtalk.com{api_path}" + (f"?{q}" if q else "")
        req = urllib.request.Request(
            url,
            headers={"x-acs-dingtalk-access-token": token, "Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def _active_backend(self) -> str:
        pref = str(self.config.get("backend") or "auto").lower()
        has_cli = bool(self._cli_bin())
        has_token = bool(self._user_token())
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
            return {"platform": "dingtalk", "enabled": False, "ready": False, "mode": "disabled"}

        cli = self._cli_bin()
        cli_auth: Any = None
        if cli:
            try:
                cli_auth = self.run_dws(["auth", "status"], timeout=5.0)
            except Exception as exc:
                cli_auth = {"error": str(exc)}
        has_token = bool(self._user_token())
        file_dirs = [str(p) for p in self._local_media_dirs("file")]
        pic_dirs = [str(p) for p in self._local_media_dirs("pic")]
        audio_dirs = [str(p) for p in self._local_media_dirs("audio")]
        backend = self._active_backend()
        cli_ok = False
        if backend == "cli" and isinstance(cli_auth, dict) and "error" not in cli_auth:
            if "authenticated" in cli_auth:
                cli_ok = bool(cli_auth.get("authenticated"))
            elif "loggedIn" in cli_auth:
                cli_ok = bool(cli_auth.get("loggedIn"))
            else:
                cli_ok = True
        online_ready = cli_ok or (backend == "openapi" and has_token)
        ready = online_ready or bool(file_dirs or pic_dirs or audio_dirs)

        hint = ""
        if not online_ready:
            hint = (
                "Local DingTalk image/file/audio caches are auto-discovered. "
                "For live personal DingTalk chats, docs, todos, and calendar (using your own free personal team, "
                "no company admin required), install DingTalk official `dws` CLI (`DingTalk-Real-AI/dingtalk-workspace-cli`) "
                "and run `dws auth login --device`."
            )

        return {
            "platform": "dingtalk",
            "enabled": True,
            "ready": ready,
            "mode": backend,
            "cli_path": cli,
            "cli_auth": cli_auth,
            "has_user_token": has_token,
            "local_dirs": {"file": file_dirs, "pic": pic_dirs, "audio": audio_dirs},
            "capabilities": {
                "sessions": cli_ok,
                "messages": cli_ok,
                "search": cli_ok,
                "group_members": cli_ok,
                "files": online_ready or bool(file_dirs),
                "images": online_ready or bool(pic_dirs),
                "voice_asr": online_ready or bool(audio_dirs),
                "docs": online_ready,
                "extras": ["todos", "calendar", "auth_status"],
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
        if not self.enabled or self._active_backend() != "cli":
            return []
        q = query.strip().lower()
        sessions: list[dict[str, Any]] = []
        raw: Any = None
        if unread_only:
            cmd_chain = [["chat", "+unread-chats"], ["chat", "message", "list-unread-conversations"]]
        elif query:
            cmd_chain = [["chat", "+chat-search"], ["chat", "+chat-list"], ["chat", "list"]]
        else:
            cmd_chain = [["chat", "+recent-conversations"], ["chat", "+chat-list"], ["chat", "list"], ["chat", "message", "list-unread-conversations"]]
        for sub in cmd_chain:
            try:
                extra = ["--query", query] if sub == ["chat", "+chat-search"] and query else []
                raw = self.run_dws(sub, extra)
                if raw:
                    break
            except Exception:
                continue
        if raw is None:
            return []
        rows = raw.get("conversations") or raw.get("items") or raw.get("chats") or [] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        for c in rows:
            cid = str(c.get("openConversationId") or c.get("conversationId") or c.get("chatId") or c.get("id") or "")
            if not cid:
                continue
            name = str(c.get("title") or c.get("name") or cid)
            if q and q not in name.lower() and q not in cid.lower():
                continue
            is_grp = bool(c.get("isGroup", True))
            if groups_only and not is_grp:
                continue
            sessions.append(
                normalize_session(
                    platform="dingtalk",
                    chat_id=cid,
                    display_name=name,
                    is_group=is_grp,
                    unread_count=int(c.get("unreadCount") or 0),
                    last_message=str(c.get("lastMessage") or ""),
                    last_timestamp=c.get("lastActiveTime") or c.get("updateTime") or 0,
                )
            )
        return sessions[:limit]

    def resolve_chat(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        return self.list_sessions(limit=limit, query=query)

    def _normalize_dt_msg(self, chat_id: str, m: dict[str, Any]) -> dict[str, Any]:
        return normalize_message(
            platform="dingtalk",
            chat_id=str(m.get("openConversationId") or m.get("conversationId") or chat_id),
            message_id=str(m.get("msgId") or m.get("messageId") or m.get("id") or ""),
            sender_id=str(m.get("senderId") or m.get("senderStaffId") or ""),
            sender_name=str(m.get("senderNick") or m.get("senderName") or m.get("sender") or ""),
            msg_type=str(m.get("msgType") or m.get("type") or "text"),
            content=str(m.get("content") or m.get("text") or ""),
            timestamp=m.get("createAt") or m.get("createTime") or m.get("timestamp") or 0,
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
        if self._active_backend() != "cli":
            return {
                "platform": "dingtalk",
                "chat_id": chat,
                "messages": [],
                "hint": "Install DingTalk official `dws` CLI and run `dws auth login --device` to read chat messages.",
            }
        ts_start, ts_end = parse_period_or_range(period, start_time, end_time)
        try:
            raw = self.run_dws(["chat", "+chat-messages"], ["--group", chat, "--limit", str(min(limit + offset, 100))])
        except Exception:
            raw = {}
        if not raw:
            raw = self.run_dws(["chat", "message", "list"], ["--group", chat, "--limit", str(min(limit + offset, 100))])
        rows = raw.get("messages") or raw.get("items") or [] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        msgs = []
        for rm in rows:
            nm = self._normalize_dt_msg(chat, rm)
            if ts_start and nm["timestamp"] and nm["timestamp"] < ts_start:
                continue
            if ts_end and nm["timestamp"] and nm["timestamp"] > ts_end:
                continue
            if msg_type and nm["type"] != msg_type:
                continue
            msgs.append(nm)
        msgs.sort(key=lambda x: x["timestamp"], reverse=True)
        return {
            "platform": "dingtalk",
            "chat_id": chat,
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
        if not self.enabled or not keyword.strip() or self._active_backend() != "cli":
            return []
        ts_start, ts_end = parse_period_or_range(period, start_time, end_time)
        try:
            raw = self.run_dws(["chat", "+search-msg"], ["--query", keyword])
        except Exception:
            raw = {}
        if not raw:
            try:
                raw = self.run_dws(["chat", "search"], ["--query", keyword])
            except Exception:
                return []
        rows = raw.get("messages") or raw.get("items") or [] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        out = []
        for rm in rows:
            nm = self._normalize_dt_msg(chat, rm)
            if chat and nm["chat_id"] != chat:
                continue
            if ts_start and nm["timestamp"] and nm["timestamp"] < ts_start:
                continue
            if ts_end and nm["timestamp"] and nm["timestamp"] > ts_end:
                continue
            if msg_type and nm["type"] != msg_type:
                continue
            out.append(nm)
        return out[:limit]

    def allowed_file_roots(self) -> list[Path]:
        roots = [self._cache_dir]
        for kind in ("file", "pic", "audio"):
            for d in self._local_media_dirs(kind):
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
        for root in self._local_media_dirs("file"):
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
                            "platform": "dingtalk",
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
                return {"platform": "dingtalk", "images": [{"path": str(resolved), "name": resolved.name}]}
        found: list[tuple[float, Path]] = []
        needle = media_id.strip().lower()
        for root in self._local_media_dirs("pic"):
            for p in root.rglob("*"):
                if not p.is_file() or p.suffix.lower() not in IMAGE_EXTENSIONS:
                    continue
                if needle and needle not in p.name.lower():
                    continue
                try:
                    found.append((p.stat().st_mtime, p))
                except OSError:
                    continue
        found.sort(key=lambda x: x[0], reverse=True)
        return {
            "platform": "dingtalk",
            "source": "local_dingtalk_cache",
            "images": [
                {"path": str(p.resolve()), "name": p.name, "modified_time": format_ts(mt), "size_bytes": p.stat().st_size}
                for mt, p in found[:limit]
            ],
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
                raise FileNotFoundError(f"DingTalk audio file not found: {file_path}")
            return {
                "platform": "dingtalk",
                "transcriptions": [self.voice_engine.transcribe_file(resolved, namespace="dingtalk_voice")],
            }
        found: list[tuple[float, Path]] = []
        for root in self._local_media_dirs("audio"):
            for p in root.rglob("*"):
                if p.is_file() and (p.suffix.lower() in AUDIO_EXTENSIONS or p.stat().st_size > 128):
                    found.append((p.stat().st_mtime, p))
        found.sort(key=lambda x: x[0], reverse=True)
        out = [self.voice_engine.transcribe_file(p, namespace="dingtalk_voice") for _, p in found[: min(limit, 10)]]
        return {"platform": "dingtalk", "source": "local_dingtalk_audio", "transcriptions": out}

    def list_docs(self, *, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        if not self.enabled or self._active_backend() != "cli":
            return []
        raw: Any = None
        cmd_chain = (
            [(["doc", "+find-doc"], ["--query", query]), (["doc", "+search"], ["--query", query]), (["doc", "search"], ["--query", query])]
            if query
            else [(["doc", "+list"], []), (["doc", "list"], [])]
        )
        for sub, extra in cmd_chain:
            try:
                raw = self.run_dws(sub, extra)
                if raw:
                    break
            except Exception:
                continue
        if raw is None:
            return []
        rows = raw.get("docs") or raw.get("items") or raw.get("nodes") or [] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        out = []
        for d in rows[:limit]:
            out.append({
                "platform": "dingtalk",
                "doc_id": str(d.get("nodeId") or d.get("docId") or d.get("id") or ""),
                "doc_type": str(d.get("type") or "dingtalk_doc"),
                "title": str(d.get("name") or d.get("title") or ""),
                "url": str(d.get("url") or ""),
                "updated_time": format_ts(d.get("modifiedTime") or d.get("updateTime") or 0),
            })
        return out

    def read_doc(
        self,
        doc_id_or_url: str,
        *,
        offset_chars: int = 0,
        max_chars: int = 40_000,
    ) -> dict[str, Any]:
        if self._active_backend() != "cli":
            return {"platform": "dingtalk", "ok": False, "error": "DingTalk dws CLI not configured."}
        raw: Any = None
        last_err: Exception | None = None
        for sub in (["doc", "+fetch"], ["doc", "read"], ["doc", "get"]):
            try:
                raw = self.run_dws(sub, [doc_id_or_url])
                if raw:
                    break
            except Exception as exc:
                last_err = exc
        if raw is None:
            raise last_err or RuntimeError(f"Failed to read DingTalk doc: {doc_id_or_url}")
        text = (
            str(raw.get("content") or raw.get("markdown") or raw.get("raw_text") or json.dumps(raw, ensure_ascii=False))
            if isinstance(raw, dict)
            else str(raw)
        )
        chunk = text[offset_chars : offset_chars + max_chars]
        return {
            "platform": "dingtalk",
            "ok": True,
            "doc_id": doc_id_or_url,
            "total_chars": len(text),
            "offset_chars": offset_chars,
            "returned_chars": len(chunk),
            "has_more": offset_chars + len(chunk) < len(text),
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
            return {"platform": "dingtalk", "feature": feat, "result": self.status(refresh=True)}
        if feat == "todos":
            if self._active_backend() == "cli":
                return {"platform": "dingtalk", "feature": feat, "result": self.run_dws(["todo", "list"])}
            if self._active_backend() == "openapi":
                return {"platform": "dingtalk", "feature": feat, "result": self.openapi_get("/v1.0/todo/users/me/tasks")}
            return {"platform": "dingtalk", "feature": feat, "error": "DingTalk online backend not configured."}
        if feat == "calendar":
            if self._active_backend() == "cli":
                return {"platform": "dingtalk", "feature": feat, "result": self.run_dws(["calendar", "list"])}
            if self._active_backend() == "openapi":
                return {"platform": "dingtalk", "feature": feat, "result": self.openapi_get("/v1.0/calendar/users/me/calendars/primary/events")}
            return {"platform": "dingtalk", "feature": feat, "error": "DingTalk online backend not configured."}
        raise ValueError(f"Unsupported DingTalk feature '{feature}'. Supported: auth_status, todos, calendar")
