"""Personal QQ (NTQQ) strictly read-only adapter.

Three synergistic personal layers (zero org account needed):
1. Live OneBot 11 HTTP API (e.g. local NapCatQQ) with a HARDCODED read-only action allowlist.
2. Offline exported chat archive reader (JSON / JSONL / QChatExporter exports).
3. Zero-config local NTQQ disk reader (`Tencent Files/<uin>/nt_qq/nt_data/{File,Pic,Ptt}` & `FileRecv`)
   with unified PDF/Office/ZIP extraction and offline SILK v3 -> SenseVoiceSmall voice transcription!
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from adapters.base import BaseIMAdapter, ReadOnlyViolationError
from core.config import discover_tencent_files_dir
from core.file_reader import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS
from core.models import (
    collapse_ws,
    format_ts,
    normalize_message,
    normalize_session,
    normalize_timestamp,
    parse_period_or_range,
)

# Strictly read-only OneBot 11 + NapCatQQ action allowlist.
# Any write/mutating action (send_*, delete_*, set_*, kick_*, ban_*, upload_*) is refused.
ALLOWED_ONEBOT_ACTIONS: frozenset[str] = frozenset({
    "get_login_info",
    "get_version_info",
    "get_friend_list",
    "get_group_list",
    "get_group_info",
    "get_group_member_list",
    "get_group_member_info",
    "get_friend_msg_history",
    "get_group_msg_history",
    "get_msg",
    "get_forward_msg",
    "get_group_root_files",
    "get_group_files_by_folder",
    "get_group_file_url",
    "get_image",
    "get_record",
})

_CQ_TAG_RE = re.compile(r"\[CQ:([a-zA-Z0-9_-]+)(?:,([^\]]*))?\]")


def _parse_onebot_segments(raw_msg: Any) -> tuple[str, str, dict[str, Any]]:
    """Normalize OneBot 11 message array or CQ-code string into (msg_type, text, media_extra)."""
    parts: list[str] = []
    extra: dict[str, Any] = {}
    detected_type = "text"

    if isinstance(raw_msg, list):
        for seg in raw_msg:
            if not isinstance(seg, dict):
                continue
            stype = str(seg.get("type") or "")
            data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
            if stype == "text":
                parts.append(str(data.get("text") or ""))
            elif stype == "at":
                target = data.get("name") or data.get("qq") or ""
                parts.append(f"@{target}")
            elif stype == "reply":
                extra["reply_to_id"] = str(data.get("id") or "")
                parts.append(f"[Reply #{extra['reply_to_id']}]")
            elif stype == "image":
                detected_type = "image" if detected_type == "text" else detected_type
                url = str(data.get("url") or data.get("file") or "")
                extra.setdefault("images", []).append({"file": str(data.get("file") or ""), "url": url})
                parts.append(f"[Image: {data.get('summary') or data.get('file') or 'image'}]")
            elif stype == "record":
                detected_type = "voice"
                extra["voice_file"] = str(data.get("file") or "")
                extra["voice_url"] = str(data.get("url") or data.get("path") or "")
                parts.append(f"[Voice: {extra['voice_file'] or 'audio'}]")
            elif stype == "file":
                detected_type = "file"
                fname = str(data.get("file") or data.get("name") or "file")
                extra["file_name"] = fname
                extra["file_id"] = str(data.get("file_id") or "")
                extra["file_url"] = str(data.get("url") or "")
                parts.append(f"[File: {fname}]")
            elif stype == "forward":
                detected_type = "forward"
                extra["forward_id"] = str(data.get("id") or "")
                parts.append(f"[Merged Forward #{extra['forward_id']}]")
            elif stype == "video":
                detected_type = "video"
                parts.append(f"[Video: {data.get('file') or 'video'}]")
            elif stype == "json":
                detected_type = "appmsg"
                raw_json = str(data.get("data") or "")
                try:
                    parsed = json.loads(raw_json)
                    prompt = parsed.get("prompt") or parsed.get("desc") or raw_json[:200]
                except Exception:
                    prompt = raw_json[:200]
                parts.append(f"[Card] {prompt}")
            elif stype == "face":
                parts.append(f"[Emoji:{data.get('id', '')}]")
            else:
                parts.append(f"[{stype}]")
        return detected_type, "".join(parts).strip(), extra

    # String / CQ code fallback
    text = str(raw_msg or "")
    for m in _CQ_TAG_RE.finditer(text):
        t = m.group(1)
        if t in {"image", "record", "file", "video", "forward"}:
            detected_type = "voice" if t == "record" else t
    return detected_type, text.strip(), extra


class QQAdapter(BaseIMAdapter):
    """Strictly read-only adapter for personal QQ (NTQQ + NapCatQQ OneBot 11 + local media/archives)."""

    platform = "qq"

    def __init__(self, config: dict[str, Any], state_dir: Path, voice_engine: Any) -> None:
        super().__init__(config, state_dir, voice_engine)
        self._cache_dir = state_dir / "qq_cache"
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._onebot_online_cache: bool | None = None
        self._self_uin: str = ""

    # ------------------------------------------------------------------
    # Local NTQQ folder discovery (strictly unencrypted File / Pic / Ptt)
    # ------------------------------------------------------------------
    def _tencent_root(self) -> Path | None:
        return discover_tencent_files_dir(str(self.config.get("tencent_files_dir") or ""))

    def _discover_local_uins(self) -> list[Path]:
        root = self._tencent_root()
        if root is None:
            return []
        configured_uin = str(self.config.get("uin") or "").strip()
        uins: list[Path] = []
        for child in sorted(root.iterdir()):
            if not child.is_dir() or not child.name.isdigit():
                continue
            if configured_uin and child.name != configured_uin:
                continue
            uins.append(child)
        return uins

    def _local_media_dirs(self, kind: str) -> list[Path]:
        """Return unencrypted NTQQ user directories for 'file', 'pic', or 'ptt'."""
        dirs: list[Path] = []
        for uin_dir in self._discover_local_uins():
            if kind == "file":
                cands = [
                    uin_dir / "nt_qq" / "nt_data" / "File",
                    uin_dir / "FileRecv",
                    uin_dir / "nt_qq" / "nt_data" / "dataline",
                ]
            elif kind == "pic":
                cands = [uin_dir / "nt_qq" / "nt_data" / "Pic"]
            elif kind == "ptt":
                cands = [uin_dir / "nt_qq" / "nt_data" / "Ptt"]
            else:
                cands = []
            for c in cands:
                if c.is_dir() and c not in dirs:
                    dirs.append(c)
        return dirs

    # ------------------------------------------------------------------
    # Strictly read-only OneBot 11 HTTP client (NapCatQQ)
    # ------------------------------------------------------------------
    def _onebot_url(self) -> str:
        return str(self.config.get("onebot_url") or "http://127.0.0.1:3000").rstrip("/")

    def call_onebot(self, action: str, params: dict[str, Any] | None = None, *, timeout: float = 8.0) -> Any:
        """Execute a strictly read-only OneBot 11 HTTP action against local NapCatQQ."""
        clean_action = action.strip().lstrip("/")
        if clean_action not in ALLOWED_ONEBOT_ACTIONS:
            raise ReadOnlyViolationError(
                f"Blocked non-readonly QQ OneBot action '{clean_action}'. "
                "Omni IM Readonly strictly allows read-only query actions only."
            )
        url = f"{self._onebot_url()}/{clean_action}"
        body = json.dumps(params or {}, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        token = str(self.config.get("onebot_token") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        # Never route local loopback OneBot calls through system HTTP proxies
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(payload, dict):
            if payload.get("status") == "failed":
                raise RuntimeError(payload.get("message") or payload.get("wording") or f"OneBot error on {clean_action}")
            if "data" in payload:
                return payload["data"]
        return payload

    def _probe_onebot(self, *, force: bool = False) -> dict[str, Any] | None:
        if not force and self._onebot_online_cache is False:
            return None
        try:
            info = self.call_onebot("get_login_info", timeout=2.0)
            self._onebot_online_cache = True
            if isinstance(info, dict):
                self._self_uin = str(info.get("user_id") or "")
                return info
            return {}
        except Exception:
            self._onebot_online_cache = False
            return None

    # ------------------------------------------------------------------
    # Optional offline exported QQ chat archive reader (JSON / JSONL)
    # ------------------------------------------------------------------
    def _archive_dir(self) -> Path | None:
        raw = str(self.config.get("archive_dir") or "").strip()
        if not raw:
            return None
        p = Path(raw).expanduser()
        return p if p.is_dir() else None

    def _load_archive_chats(self) -> list[dict[str, Any]]:
        adir = self._archive_dir()
        if adir is None:
            return []
        chats: list[dict[str, Any]] = []
        for fp in sorted(adir.glob("*.json")) + sorted(adir.glob("*.jsonl")):
            try:
                if fp.suffix == ".jsonl":
                    msgs = [json.loads(line) for line in fp.read_text(encoding="utf-8").splitlines() if line.strip()]
                    title = fp.stem
                    cid = f"archive:{fp.stem}"
                    is_group = "group" in fp.stem.lower()
                else:
                    obj = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(obj, list):
                        msgs = obj
                        title = fp.stem
                        cid = f"archive:{fp.stem}"
                        is_group = False
                    elif isinstance(obj, dict):
                        msgs = obj.get("messages") or obj.get("records") or []
                        chat_meta = obj.get("chat") or obj.get("session") or {}
                        title = str(chat_meta.get("name") or obj.get("name") or fp.stem)
                        cid = f"archive:{chat_meta.get('id') or obj.get('chat_id') or fp.stem}"
                        is_group = bool(chat_meta.get("is_group") or obj.get("type") == "group")
                    else:
                        continue
                chats.append({"chat_id": cid, "display_name": title, "is_group": is_group, "messages": msgs, "path": str(fp)})
            except Exception:
                continue
        return chats

    # ------------------------------------------------------------------
    # Public unified adapter methods
    # ------------------------------------------------------------------
    def status(self, *, refresh: bool = False) -> dict[str, Any]:
        if not self.enabled:
            return {"platform": "qq", "enabled": False, "ready": False, "mode": "disabled"}

        login = self._probe_onebot(force=True if refresh else True)
        onebot_ok = login is not None
        uins = [p.name for p in self._discover_local_uins()]
        file_dirs = [str(p) for p in self._local_media_dirs("file")]
        pic_dirs = [str(p) for p in self._local_media_dirs("pic")]
        ptt_dirs = [str(p) for p in self._local_media_dirs("ptt")]
        archive_chats = self._load_archive_chats()

        mode = "onebot11+local_ntqq" if onebot_ok else ("archive+local_ntqq" if archive_chats else "local_ntqq_media_only")
        ready = onebot_ok or bool(archive_chats) or bool(file_dirs or pic_dirs or ptt_dirs)

        hint = ""
        if not onebot_ok:
            hint = (
                "Local QQ NT received files, images, and SILK voice messages are ALREADY readable offline. "
                "To enable live personal QQ chat history & group files, start NapCatQQ with OneBot 11 HTTP "
                f"enabled at {self._onebot_url()} (or set qq.archive_dir for exported JSON archives)."
            )

        return {
            "platform": "qq",
            "enabled": True,
            "ready": ready,
            "mode": mode,
            "onebot_connected": onebot_ok,
            "onebot_url": self._onebot_url(),
            "login_info": login or {},
            "local_uins": uins,
            "local_dirs": {"file": file_dirs, "pic": pic_dirs, "ptt": ptt_dirs},
            "archive_chats_loaded": len(archive_chats),
            "capabilities": {
                "sessions": onebot_ok or bool(archive_chats),
                "messages": onebot_ok or bool(archive_chats),
                "search": onebot_ok or bool(archive_chats),
                "group_members": onebot_ok,
                "files": onebot_ok or bool(file_dirs),
                "images": onebot_ok or bool(pic_dirs),
                "voice_asr": bool(ptt_dirs) or onebot_ok,
                "docs": False,
                "extras": ["group_files", "forward_msg", "local_accounts"],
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
        q = query.strip().lower()
        sessions: list[dict[str, Any]] = []

        if self._probe_onebot(force=True) is not None:
            try:
                groups = self.call_onebot("get_group_list") or []
                for g in groups:
                    gid = str(g.get("group_id") or "")
                    name = str(g.get("group_name") or gid)
                    if q and q not in name.lower() and q not in gid:
                        continue
                    sessions.append(
                        normalize_session(
                            platform="qq",
                            chat_id=f"group:{gid}",
                            display_name=name,
                            is_group=True,
                            extra={"member_count": g.get("member_count"), "max_member_count": g.get("max_member_count")},
                        )
                    )
            except Exception:
                pass
            if not groups_only:
                try:
                    friends = self.call_onebot("get_friend_list") or []
                    for f in friends:
                        uid = str(f.get("user_id") or "")
                        remark = str(f.get("remark") or "").strip()
                        nick = str(f.get("nickname") or "").strip()
                        name = remark or nick or uid
                        hay = f"{remark} {nick} {uid}".lower()
                        if q and q not in hay:
                            continue
                        sessions.append(
                            normalize_session(
                                platform="qq",
                                chat_id=f"private:{uid}",
                                display_name=name,
                                is_group=False,
                                extra={"nickname": nick, "remark": remark},
                            )
                        )
                except Exception:
                    pass

        for arc in self._load_archive_chats():
            if groups_only and not arc["is_group"]:
                continue
            if q and q not in arc["display_name"].lower() and q not in arc["chat_id"].lower():
                continue
            last_msg = arc["messages"][-1] if arc["messages"] else {}
            sessions.append(
                normalize_session(
                    platform="qq",
                    chat_id=arc["chat_id"],
                    display_name=arc["display_name"],
                    is_group=arc["is_group"],
                    last_message=str(last_msg.get("content") or last_msg.get("text") or ""),
                    last_timestamp=last_msg.get("timestamp") or last_msg.get("time") or 0,
                    extra={"source": "archive", "message_count": len(arc["messages"])},
                )
            )

        return sessions[:limit]

    def resolve_chat(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        return self.list_sessions(limit=limit, query=query)

    def _resolve_target(self, chat: str) -> tuple[str, str]:
        """Return (kind, id) where kind in {'group', 'private', 'archive'}."""
        c = chat.strip()
        if c.startswith("group:"):
            return "group", c.split(":", 1)[1]
        if c.startswith("private:") or c.startswith("friend:"):
            return "private", c.split(":", 1)[1]
        if c.startswith("archive:"):
            return "archive", c
        matches = self.resolve_chat(c, limit=5)
        if matches:
            cid = matches[0]["chat_id"]
            if cid.startswith("group:"):
                return "group", cid.split(":", 1)[1]
            if cid.startswith("private:"):
                return "private", cid.split(":", 1)[1]
            if cid.startswith("archive:"):
                return "archive", cid
        if c.isdigit():
            return "group", c
        raise ValueError(f"Could not resolve QQ chat '{chat}'. Use group:<id>, private:<uin>, or a known name.")

    def _normalize_ob_msg(self, chat_id: str, raw: dict[str, Any], *, transcribe_voice: bool = False) -> dict[str, Any]:
        sender = raw.get("sender") if isinstance(raw.get("sender"), dict) else {}
        sid = str(sender.get("user_id") or raw.get("user_id") or "")
        sname = str(sender.get("card") or sender.get("nickname") or sid)
        mtype, text, extra = _parse_onebot_segments(raw.get("message") or raw.get("raw_message") or "")
        if transcribe_voice and mtype == "voice" and extra.get("voice_file"):
            vt = self._try_transcribe_onebot_record(extra["voice_file"], extra.get("voice_url", ""))
            if vt:
                extra["voice_text"] = vt.get("text", "")
                extra["voice_duration_sec"] = vt.get("duration_sec", 0.0)
                if extra["voice_text"]:
                    text = f"[Voice] {extra['voice_text']}"
        return normalize_message(
            platform="qq",
            chat_id=chat_id,
            message_id=raw.get("message_id") or raw.get("message_seq") or "",
            sender_id=sid,
            sender_name=sname,
            msg_type=mtype,
            content=text,
            timestamp=raw.get("time") or 0,
            is_self=(sid == self._self_uin) if self._self_uin else None,
            extra=extra,
        )

    def _try_transcribe_onebot_record(self, file_ref: str, url: str = "") -> dict[str, Any] | None:
        # 1. Check local file path directly if NapCat returned one
        if file_ref and Path(file_ref).is_file():
            try:
                return self.voice_engine.transcribe_file(Path(file_ref), namespace="qq_voice")
            except Exception:
                pass
        # 2. Ask OneBot get_record for local file path
        try:
            rec = self.call_onebot("get_record", {"file": file_ref, "out_format": "wav"})
            if isinstance(rec, dict):
                local_f = rec.get("file") or rec.get("path") or ""
                if local_f and Path(local_f).is_file():
                    return self.voice_engine.transcribe_file(Path(local_f), namespace="qq_voice")
        except Exception:
            pass
        # 3. Search local NTQQ Ptt directory by filename
        if file_ref:
            fname = Path(file_ref).name
            for d in self._local_media_dirs("ptt"):
                for match in d.rglob(fname):
                    if match.is_file():
                        return self.voice_engine.transcribe_file(match, namespace="qq_voice")
        return None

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
        kind, target = self._resolve_target(chat)
        ts_start, ts_end = parse_period_or_range(period, start_time, end_time)

        if kind == "archive":
            for arc in self._load_archive_chats():
                if arc["chat_id"] == target:
                    out_msgs = []
                    for idx, m in enumerate(arc["messages"]):
                        ts = normalize_timestamp(m.get("timestamp") or m.get("time") or 0)
                        if ts_start and ts and ts < ts_start:
                            continue
                        if ts_end and ts and ts > ts_end:
                            continue
                        mt = str(m.get("type") or "text")
                        if msg_type and mt != msg_type:
                            continue
                        out_msgs.append(
                            normalize_message(
                                platform="qq",
                                chat_id=target,
                                message_id=m.get("message_id") or m.get("id") or idx,
                                sender_id=str(m.get("sender_id") or m.get("uin") or ""),
                                sender_name=str(m.get("sender_name") or m.get("sender") or ""),
                                msg_type=mt,
                                content=str(m.get("content") or m.get("text") or ""),
                                timestamp=ts,
                            )
                        )
                    out_msgs.sort(key=lambda x: x["timestamp"], reverse=True)
                    page = out_msgs[offset : offset + limit]
                    return {"platform": "qq", "chat_id": target, "display_name": arc["display_name"], "messages": page}
            raise FileNotFoundError(f"QQ archive not found: {target}")

        # Live OneBot 11 history
        fetch_count = min(max(limit + offset, 20), 200)
        if kind == "group":
            res = self.call_onebot("get_group_msg_history", {"group_id": int(target), "count": fetch_count})
            cid = f"group:{target}"
        else:
            res = self.call_onebot("get_friend_msg_history", {"user_id": int(target), "count": fetch_count})
            cid = f"private:{target}"

        raw_list = res.get("messages", []) if isinstance(res, dict) else (res if isinstance(res, list) else [])
        msgs = []
        for rm in raw_list:
            nm = self._normalize_ob_msg(cid, rm, transcribe_voice=transcribe_voice)
            if ts_start and nm["timestamp"] and nm["timestamp"] < ts_start:
                continue
            if ts_end and nm["timestamp"] and nm["timestamp"] > ts_end:
                continue
            if msg_type and nm["type"] != msg_type:
                continue
            msgs.append(nm)
        msgs.sort(key=lambda x: x["timestamp"], reverse=True)
        return {
            "platform": "qq",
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
        if not self.enabled:
            return []
        kw = keyword.strip().lower()
        if not kw:
            return []
        hits: list[dict[str, Any]] = []

        if chat:
            targets = [chat]
        else:
            # Search archive chats + top 12 live OneBot chats
            targets = [s["chat_id"] for s in self.list_sessions(limit=12)]

        for t in targets:
            try:
                res = self.get_messages(
                    t,
                    limit=100,
                    period=period,
                    start_time=start_time,
                    end_time=end_time,
                    msg_type=msg_type,
                )
            except Exception:
                continue
            for m in res.get("messages", []):
                if kw in (m.get("content") or "").lower() or kw in (m.get("sender_name") or "").lower():
                    hits.append(m)
                    if len(hits) >= limit:
                        return hits
        hits.sort(key=lambda x: x["timestamp"], reverse=True)
        return hits[:limit]

    def get_group_members(self, chat: str) -> dict[str, Any]:
        kind, target = self._resolve_target(chat)
        if kind != "group":
            raise ValueError("get_group_members requires a QQ group chat.")
        raw = self.call_onebot("get_group_member_list", {"group_id": int(target)}) or []
        members = [
            {
                "user_id": str(m.get("user_id") or ""),
                "nickname": str(m.get("nickname") or ""),
                "card": str(m.get("card") or ""),
                "role": str(m.get("role") or "member"),
            }
            for m in raw
            if isinstance(m, dict)
        ]
        return {"platform": "qq", "chat_id": f"group:{target}", "member_count": len(members), "members": members}

    def allowed_file_roots(self) -> list[Path]:
        roots = [self._cache_dir]
        for kind in ("file", "pic", "ptt"):
            for d in self._local_media_dirs(kind):
                if d not in roots:
                    roots.append(d)
        adir = self._archive_dir()
        if adir and adir not in roots:
            roots.append(adir)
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

        files: list[tuple[float, dict[str, Any]]] = []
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
                files.append(
                    (
                        st.st_mtime,
                        {
                            "platform": "qq",
                            "name": p.name,
                            "extension": p.suffix.lower(),
                            "size_bytes": st.st_size,
                            "mtime": int(st.st_mtime),
                            "modified_time": format_ts(st.st_mtime),
                            "path": str(p.resolve()),
                        },
                    )
                )
        files.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in files[:limit]]

    def resolve_file_path(self, path_or_name: str) -> Path | None:
        cand = Path(path_or_name).expanduser()
        if cand.is_file():
            resolved = cand.resolve()
            if any(resolved.is_relative_to(r.resolve(strict=False)) for r in self.allowed_file_roots()):
                return resolved
        needle = Path(path_or_name).name.lower()
        for f in self.list_files(query=needle, limit=30):
            fp = Path(f["path"])
            if fp.name.lower() == needle or needle in fp.name.lower():
                return fp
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
                return {"platform": "qq", "images": [{"path": str(resolved), "name": resolved.name}]}

        if media_id and self._probe_onebot(force=True) is not None:
            try:
                info = self.call_onebot("get_image", {"file": media_id})
                return {"platform": "qq", "images": [info]}
            except Exception:
                pass

        if chat and self._probe_onebot(force=True) is not None:
            res = self.get_messages(chat, limit=60, msg_type="image")
            imgs = []
            for m in res.get("messages", []):
                for im in m.get("images", []):
                    imgs.append({"message_id": m["message_id"], "time": m["time"], **im})
                    if len(imgs) >= limit:
                        return {"platform": "qq", "chat_id": res["chat_id"], "images": imgs}
            if imgs:
                return {"platform": "qq", "chat_id": res["chat_id"], "images": imgs}

        # Zero-config local NTQQ Pic directory (newest images)
        found: list[tuple[float, Path]] = []
        needle = media_id.strip().lower()
        for d in self._local_media_dirs("pic"):
            for p in d.rglob("*"):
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
            "platform": "qq",
            "source": "local_ntqq_pic",
            "images": [
                {
                    "path": str(p.resolve()),
                    "name": p.name,
                    "modified_time": format_ts(mt),
                    "size_bytes": p.stat().st_size,
                }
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
        # 1. Direct local audio path (e.g. from Ptt/ or File/)
        if file_path:
            resolved = self.resolve_file_path(file_path)
            if resolved is None:
                # Also search Ptt directories by filename
                needle = Path(file_path).name.lower()
                for d in self._local_media_dirs("ptt"):
                    for p in d.rglob("*"):
                        if p.is_file() and needle in p.name.lower():
                            resolved = p.resolve()
                            break
                    if resolved:
                        break
            if resolved is None:
                raise FileNotFoundError(f"QQ audio file not found inside allowed QQ directories: {file_path}")
            return {
                "platform": "qq",
                "transcriptions": [self.voice_engine.transcribe_file(resolved, namespace="qq_ptt")],
            }

        # 2. Live OneBot chat voice messages
        if chat and self._probe_onebot(force=True) is not None:
            res = self.get_messages(
                chat,
                limit=limit,
                period=period,
                start_time=start_time,
                end_time=end_time,
                msg_type="voice",
                transcribe_voice=True,
            )
            return {
                "platform": "qq",
                "chat_id": res["chat_id"],
                "transcriptions": [
                    {
                        "message_id": m["message_id"],
                        "time": m["time"],
                        "sender_name": m["sender_name"],
                        "text": m.get("voice_text", ""),
                        "duration_sec": m.get("voice_duration_sec", 0.0),
                    }
                    for m in res.get("messages", [])
                ],
            }

        # 3. Zero-config local NTQQ Ptt (.amr SILK v3) newest voice files
        ts_start, ts_end = parse_period_or_range(period, start_time, end_time)
        audio_files: list[tuple[float, Path]] = []
        for d in self._local_media_dirs("ptt"):
            for p in d.rglob("*"):
                if not p.is_file() or p.suffix.lower() not in AUDIO_EXTENSIONS:
                    continue
                try:
                    mt = p.stat().st_mtime
                except OSError:
                    continue
                if ts_start and mt < ts_start:
                    continue
                if ts_end and mt > ts_end:
                    continue
                audio_files.append((mt, p))
        audio_files.sort(key=lambda x: x[0], reverse=True)
        results = []
        for mt, p in audio_files[: min(limit, 10)]:
            try:
                tr = self.voice_engine.transcribe_file(p, namespace="qq_ptt")
                tr["modified_time"] = format_ts(mt)
                results.append(tr)
            except Exception as exc:
                results.append({"path": str(p), "name": p.name, "modified_time": format_ts(mt), "error": str(exc)})
        return {"platform": "qq", "source": "local_ntqq_ptt", "transcriptions": results}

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
        if feat == "local_accounts":
            return {
                "platform": "qq",
                "feature": feat,
                "tencent_root": str(self._tencent_root() or ""),
                "uins": [p.name for p in self._discover_local_uins()],
            }
        if feat == "group_files":
            if not chat:
                raise ValueError("'chat' (group:<id> or group name) is required for QQ group_files.")
            kind, gid = self._resolve_target(chat)
            if kind != "group":
                raise ValueError("group_files requires a QQ group chat.")
            res = self.call_onebot("get_group_root_files", {"group_id": int(gid)})
            return {"platform": "qq", "feature": feat, "chat_id": f"group:{gid}", "result": res}
        if feat == "forward_msg":
            if not query:
                raise ValueError("Pass forward_id in 'query' to expand a QQ merged forward message.")
            res = self.call_onebot("get_forward_msg", {"id": query})
            return {"platform": "qq", "feature": feat, "result": res}
        raise ValueError(f"Unsupported QQ feature '{feature}'. Supported: local_accounts, group_files, forward_msg")
