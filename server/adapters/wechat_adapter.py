"""WeChat 4.x strictly read-only adapter wrapping the local SQLCipher4 + media + ASR engine."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from adapters.base import BaseIMAdapter
from core.models import format_ts, normalize_message, normalize_session, normalize_timestamp

_WECHAT_CORE_DIR = Path(__file__).resolve().parent / "wechat_core"
if str(_WECHAT_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_WECHAT_CORE_DIR))


class WeChatAdapter(BaseIMAdapter):
    """Local-first strictly read-only adapter for personal WeChat 4.x."""

    platform = "wechat"

    def __init__(self, config: dict[str, Any], state_dir: Path, voice_engine: Any) -> None:
        super().__init__(config, state_dir, voice_engine)
        self._store: Any = None
        self._init_error: str = ""

    def _resolve_wechat_state_dir(self) -> Path:
        configured = str(self.config.get("state_dir") or "").strip()
        if configured:
            return Path(configured).expanduser()
        legacy = Path.home() / ".wechat-readonly-mcp"
        if (legacy / "all_keys.json").is_file() or (legacy / "asr_models").is_dir():
            return legacy
        return self.state_dir / "wechat"

    def _get_store(self) -> Any:
        if self._store is not None:
            return self._store
        try:
            from wechat_store import WeChatReadonlyStore

            account_dir = str(self.config.get("account_dir") or "").strip()
            wc_state = self._resolve_wechat_state_dir()
            store = WeChatReadonlyStore(data_dir=wc_state, account_dir=account_dir)
            # Share the unified voice engine across all four platforms
            store.voice_engine = self.voice_engine
            self._store = store
            self._init_error = ""
            return store
        except Exception as exc:
            self._init_error = str(exc)
            return None

    def status(self, *, refresh: bool = False) -> dict[str, Any]:
        if not self.enabled:
            return {"platform": "wechat", "enabled": False, "ready": False, "mode": "disabled"}
        store = self._get_store()
        if store is None:
            return {
                "platform": "wechat",
                "enabled": True,
                "ready": False,
                "mode": "local_db",
                "error": self._init_error or "WeChat 4.x local store unavailable.",
                "setup_hint": (
                    "Ensure desktop WeChat 4.x is installed & logged in on Windows/macOS, "
                    "and dependencies (pycryptodome, zstandard) are installed."
                ),
            }
        try:
            raw = store.status(refresh_keys=refresh)
            ready = bool(raw.get("ok")) and int(raw.get("databases_unlocked", 0) or 0) > 0
            return {
                "platform": "wechat",
                "enabled": True,
                "ready": ready,
                "mode": "local_db_readonly",
                "capabilities": {
                    "sessions": ready,
                    "messages": ready,
                    "search": ready,
                    "group_members": ready,
                    "files": bool(raw.get("account_dir")),
                    "images": bool(raw.get("account_dir")),
                    "voice_asr": bool(raw.get("asr_ready")),
                    "docs": ready,  # Favorites as personal docs/notes
                    "extras": ["favorites", "biz_messages", "moments", "stats"],
                },
                "details": raw,
            }
        except Exception as exc:
            return {
                "platform": "wechat",
                "enabled": True,
                "ready": False,
                "mode": "local_db_readonly",
                "error": str(exc),
            }

    def list_sessions(
        self,
        *,
        limit: int = 30,
        query: str = "",
        unread_only: bool = False,
        groups_only: bool = False,
    ) -> list[dict[str, Any]]:
        store = self._get_store()
        if not self.enabled or store is None:
            return []
        try:
            raw_resp = store.list_sessions(
                limit=limit,
                query=query,
                unread_only=unread_only,
                groups_only=groups_only,
            )
        except Exception:
            return []
        raw_list = raw_resp.get("sessions", []) if isinstance(raw_resp, dict) else (raw_resp if isinstance(raw_resp, list) else [])
        sessions: list[dict[str, Any]] = []
        for s in raw_list:
            chat_id = str(s.get("chat_id") or "")
            sessions.append(
                normalize_session(
                    platform="wechat",
                    chat_id=chat_id,
                    display_name=str(s.get("display_name") or s.get("name") or chat_id),
                    is_group=bool(s.get("is_group") or chat_id.endswith("@chatroom")),
                    unread_count=int(s.get("unread_count") or s.get("unread") or 0),
                    last_message=str(s.get("last_message") or s.get("summary") or ""),
                    last_timestamp=s.get("last_timestamp") or s.get("sort_timestamp") or s.get("last_time") or 0,
                )
            )
        return sessions

    def resolve_chat(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        store = self._get_store()
        if not self.enabled or store is None:
            return []
        try:
            items = store.resolve_chat(query, limit=limit)
        except Exception:
            return []
        out = []
        for it in items:
            row = dict(it)
            row["platform"] = "wechat"
            out.append(row)
        return out

    def _normalize_wc_message(self, chat_id: str, m: dict[str, Any]) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        for k in ("local_id", "server_id", "quote", "link", "forward_items", "media_dat_path", "image_md5", "voice_text", "voice_duration_sec"):
            if k in m and m[k] not in (None, "", []):
                extra[k] = m[k]
        return normalize_message(
            platform="wechat",
            chat_id=chat_id,
            message_id=m.get("local_id") or m.get("server_id") or "",
            sender_id=str(m.get("sender_id") or ""),
            sender_name=str(m.get("sender_name") or m.get("sender") or ""),
            msg_type=str(m.get("type") or "text"),
            content=str(m.get("content") or m.get("text") or ""),
            timestamp=m.get("timestamp") or m.get("create_time") or m.get("time") or 0,
            is_self=m.get("is_self"),
            file_path=str(m.get("file_path") or ""),
            media_id=str(m.get("image_md5") or ""),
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
        store = self._get_store()
        if store is None:
            raise RuntimeError(self._init_error or "WeChat store is unavailable.")
        raw = store.get_messages(
            chat,
            limit=limit,
            offset=offset,
            period=period,
            start_time=start_time,
            end_time=end_time,
            msg_type=msg_type,
            include_media=include_media,
            transcribe_voice=transcribe_voice,
        )
        cid = str(raw.get("chat_id") or chat)
        msgs = [self._normalize_wc_message(cid, m) for m in raw.get("messages", [])]
        return {
            "platform": "wechat",
            "chat_id": cid,
            "display_name": raw.get("display_name") or cid,
            "total_returned": len(msgs),
            "offset": offset,
            "messages": msgs,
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
        store = self._get_store()
        if not self.enabled or store is None:
            return []
        try:
            raw = store.search_messages(
                keyword,
                chat=chat,
                period=period,
                start_time=start_time,
                end_time=end_time,
                msg_type=msg_type,
                limit=limit,
            )
        except Exception:
            return []
        hits = raw.get("matches", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        out: list[dict[str, Any]] = []
        for h in hits:
            cid = str(h.get("chat_id") or chat)
            item = self._normalize_wc_message(cid, h)
            if h.get("chat_name") or h.get("display_name"):
                item["chat_name"] = h.get("chat_name") or h.get("display_name")
            out.append(item)
        return out

    def get_context(
        self,
        chat: str,
        message_id: str,
        *,
        before: int = 10,
        after: int = 10,
    ) -> dict[str, Any]:
        store = self._get_store()
        if store is None:
            raise RuntimeError(self._init_error or "WeChat store is unavailable.")
        raw = store.get_context(chat, int(message_id), before=before, after=after)
        cid = str(raw.get("chat_id") or chat)
        return {
            "platform": "wechat",
            "chat_id": cid,
            "anchor_message_id": str(message_id),
            "messages": [self._normalize_wc_message(cid, m) for m in raw.get("messages", [])],
        }

    def get_group_members(self, chat: str) -> dict[str, Any]:
        store = self._get_store()
        if store is None:
            raise RuntimeError(self._init_error or "WeChat store is unavailable.")
        raw = store.get_group_members(chat)
        raw["platform"] = "wechat"
        return raw

    def allowed_file_roots(self) -> list[Path]:
        store = self._get_store()
        if store is None:
            return []
        roots: list[Path] = []
        for attr in ("account_dir", "state_dir"):
            val = getattr(store, attr, None)
            if val:
                p = Path(val)
                if p.exists():
                    roots.append(p)
        return roots

    def list_files(
        self,
        *,
        query: str = "",
        extension: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        store = self._get_store()
        if not self.enabled or store is None:
            return []
        try:
            raw = store.list_files(query=query, extension=extension, limit=limit)
        except Exception:
            return []
        items = raw.get("files", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        out = []
        for f in items:
            row = dict(f)
            row["platform"] = "wechat"
            ts = normalize_timestamp(row.get("mtime") or row.get("modified_time") or row.get("modified") or 0)
            row["mtime"] = ts
            row["modified_time"] = row.get("modified_time") or row.get("modified") or format_ts(ts)
            out.append(row)
        return out

    def resolve_file_path(self, path_or_name: str) -> Path | None:
        store = self._get_store()
        if store is None:
            return None
        candidate = Path(path_or_name).expanduser()
        if candidate.is_file():
            for root in self.allowed_file_roots():
                if candidate.resolve().is_relative_to(root.resolve(strict=False)):
                    return candidate.resolve()
        # Match by filename via list_files
        files = self.list_files(query=Path(path_or_name).name, limit=20)
        for f in files:
            fp = f.get("path") or f.get("file_path")
            if fp and Path(fp).is_file():
                return Path(fp).resolve()
        return None

    def get_images(
        self,
        *,
        chat: str = "",
        media_id: str = "",
        path: str = "",
        limit: int = 5,
    ) -> dict[str, Any]:
        store = self._get_store()
        if store is None:
            raise RuntimeError(self._init_error or "WeChat store is unavailable.")
        res = store.get_image(md5=media_id, dat_path=path, chat=chat, limit=limit)
        if isinstance(res, dict):
            res["platform"] = "wechat"
            return res
        return {"platform": "wechat", "images": res}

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
            p = self.resolve_file_path(file_path)
            if p is None:
                raise FileNotFoundError(f"Audio file not found in WeChat roots: {file_path}")
            return {
                "platform": "wechat",
                "transcriptions": [self.voice_engine.transcribe_file(p, namespace="wechat_files")],
            }
        store = self._get_store()
        if store is None:
            raise RuntimeError(self._init_error or "WeChat store is unavailable.")
        lids = [int(x) for x in (message_ids or []) if str(x).isdigit()] or None
        res = store.get_voice_transcripts(
            chat,
            local_ids=lids,
            period=period,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
        )
        res["platform"] = "wechat"
        return res

    def list_docs(self, *, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        """Expose saved WeChat Favorites (收藏) as personal readable notes/docs."""
        store = self._get_store()
        if not self.enabled or store is None:
            return []
        try:
            raw = store.get_favorites(query=query, limit=limit)
        except Exception:
            return []
        items = raw.get("favorites", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        docs = []
        for idx, it in enumerate(items):
            docs.append({
                "platform": "wechat",
                "doc_id": f"fav:{it.get('local_id', idx)}",
                "doc_type": "wechat_favorite",
                "title": it.get("title") or it.get("summary") or f"Favorite #{idx + 1}",
                "url": it.get("url") or "",
                "updated_time": it.get("time") or "",
                "preview": str(it.get("content") or it.get("description") or "")[:240],
            })
        return docs

    def read_doc(
        self,
        doc_id_or_url: str,
        *,
        offset_chars: int = 0,
        max_chars: int = 40_000,
    ) -> dict[str, Any]:
        store = self._get_store()
        if store is None:
            return {"platform": "wechat", "ok": False, "error": "WeChat store unavailable."}
        raw = store.get_favorites(query="", limit=100)
        items = raw.get("favorites", []) if isinstance(raw, dict) else []
        target_id = doc_id_or_url.removeprefix("fav:")
        for it in items:
            if str(it.get("local_id", "")) == target_id or (doc_id_or_url and doc_id_or_url in str(it.get("url", ""))):
                text = "\n\n".join(
                    str(v)
                    for v in (it.get("title"), it.get("url"), it.get("description"), it.get("content"))
                    if v
                )
                return {
                    "platform": "wechat",
                    "ok": True,
                    "doc_id": doc_id_or_url,
                    "title": it.get("title") or "",
                    "text": text[offset_chars : offset_chars + max_chars],
                    "total_chars": len(text),
                }
        return {"platform": "wechat", "ok": False, "error": f"WeChat favorite not found: {doc_id_or_url}"}

    def platform_extra(
        self,
        feature: str,
        *,
        query: str = "",
        chat: str = "",
        period: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        store = self._get_store()
        if store is None:
            raise RuntimeError(self._init_error or "WeChat store is unavailable.")
        feat = feature.strip().lower()
        if feat == "favorites":
            return {"platform": "wechat", "feature": feat, "result": store.get_favorites(query=query, limit=limit)}
        if feat == "biz_messages":
            return {"platform": "wechat", "feature": feat, "result": store.get_biz_messages(query=query, limit=limit)}
        if feat == "moments":
            return {"platform": "wechat", "feature": feat, "result": store.get_moments(query=query, limit=limit)}
        if feat == "stats":
            if not chat:
                raise ValueError("'chat' is required for WeChat stats feature.")
            return {"platform": "wechat", "feature": feat, "result": store.get_stats(chat, period=period)}
        raise ValueError(f"Unsupported WeChat feature '{feature}'. Supported: favorites, biz_messages, moments, stats")
