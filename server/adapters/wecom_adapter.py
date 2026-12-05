"""WeCom (企业微信 / WXWork) strictly read-only adapter.

Four synergistic read-only layers (zero send/write/delete operations allowed):
1. Official `@wecom/cli` (`wecom-cli`) subprocess wrapper with a HARDCODED read-only command allowlist.
2. Direct WeCom OpenAPI (`qyapi.weixin.qq.com`) client with a HARDCODED read-only endpoint allowlist
   (WeDoc reading, WeDrive space/file listing, customer/app group rosters, contacts/departments).
3. Offline exported chat / Message-Audit archive reader (JSON / JSONL, including standard WeCom
   MsgAudit JSONL format with msgid/from/tolist/roomid/msgtime/msgtype).
4. Zero-config local desktop `WXWork` disk reader (`Documents/WXWork/<account>/{Cache/File,Cache/Image,Cache/Voice,WeDrive}`
   on Windows & `~/Library/Containers/com.tencent.WeWorkMac/Data/Documents/...` on macOS) with
   unified PDF/Office/ZIP extraction, magic-byte image resolution, and offline SenseVoiceSmall ASR!
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from adapters.base import BaseIMAdapter, ReadOnlyViolationError
from core.config import discover_wxwork_root, find_executable
from core.file_reader import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS
from core.models import (
    collapse_ws,
    format_ts,
    normalize_message,
    normalize_session,
    normalize_timestamp,
    parse_period_or_range,
)

# Strictly read-only `@wecom/cli` (`wecom-cli`) command tuples.
# Any mutating command (send, add, create, update, delete, remove, rename, upload, write, reply) is refused.
ALLOWED_WECOM_CLI_COMMANDS: frozenset[tuple[str, ...]] = frozenset({
    ("auth", "show"),
    ("message", "sessions", "list"),
    ("message", "aibot", "sessions", "list"),
    ("message", "history", "list"),
    ("message", "messages", "list"),
    ("message", "search"),
    ("doc", "list"),
    ("doc", "get"),
    ("doc", "read"),
    ("doc", "search"),
    ("sheet", "get"),
    ("smartsheet", "get"),
    ("smartpage", "get"),
    ("disk", "list"),
    ("disk", "search"),
    ("disk", "info"),
    ("disk", "download"),
    ("contact", "users", "search"),
    ("contact", "get_userlist"),
    ("calendar", "schedules", "list"),
    ("calendar", "schedules", "free", "list"),
    ("mail", "list"),
    ("mail", "search"),
    ("mail", "get"),
})

_FORBIDDEN_WECOM_CLI_TOKENS = frozenset({
    "send", "create", "add", "update", "delete", "remove", "rename",
    "upload", "write", "append", "overwrite", "reply", "forward",
    "cancel", "invite", "post", "put", "patch", "set", "move",
})

# Strictly read-only WeCom OpenAPI endpoint -> HTTP method allowlist.
# Note: WeCom OpenAPI specifies POST for several read-only query RPCs (e.g. wedoc/document/get, wedrive/file_list).
ALLOWED_WECOM_OPENAPI_ENDPOINTS: dict[str, str] = {
    "/cgi-bin/gettoken": "GET",
    "/cgi-bin/department/simplelist": "GET",
    "/cgi-bin/department/list": "GET",
    "/cgi-bin/user/simplelist": "GET",
    "/cgi-bin/user/list": "GET",
    "/cgi-bin/user/get": "GET",
    "/cgi-bin/externalcontact/groupchat/list": "POST",
    "/cgi-bin/externalcontact/groupchat/get": "POST",
    "/cgi-bin/appchat/get": "GET",
    "/cgi-bin/wedoc/get_doc_base_info": "POST",
    "/cgi-bin/wedoc/document/get": "POST",
    "/cgi-bin/wedoc/spreadsheet/get_sheet_properties": "POST",
    "/cgi-bin/wedoc/smartsheet/get_sheet": "POST",
    "/cgi-bin/wedoc/smartsheet/get_records": "POST",
    "/cgi-bin/wedrive/space_info": "POST",
    "/cgi-bin/wedrive/file_list": "POST",
    "/cgi-bin/wedrive/file_info": "POST",
    "/cgi-bin/wedrive/file_download": "POST",
    "/cgi-bin/media/get": "GET",
}

_WEDOC_URL_RE = re.compile(r"(?:docid=|/doc/|/sheet/|/smartsheet/)([A-Za-z0-9_-]{6,})")


def _detect_image_magic_ext(header: bytes) -> str:
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if header.startswith(b"RIFF") and len(header) >= 12 and header[8:12] == b"WEBP":
        return ".webp"
    if header.startswith(b"BM"):
        return ".bmp"
    return ""


def _extract_wedoc_text(doc_obj: Any) -> str:
    """Recursively extract readable text/Markdown from WeCom `wedoc/document/get` Node JSON trees."""
    if isinstance(doc_obj, str):
        return doc_obj.strip()
    if not isinstance(doc_obj, dict):
        return ""

    lines: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            s = node.strip()
            if s:
                lines.append(s)
            return
        if isinstance(node, list):
            for el in node:
                _walk(el)
            return
        if not isinstance(node, dict):
            return

        # Direct text fields (WeDoc TextRun / Markdown / content)
        for key in ("text", "content", "markdown"):
            val = node.get(key)
            if isinstance(val, str) and val.strip():
                lines.append(val.strip())

        if isinstance(node.get("text_run"), dict):
            tr = node["text_run"]
            if isinstance(tr.get("content"), str) and tr["content"].strip():
                lines.append(tr["content"].strip())

        # Recurse through structural containers (including official WeDoc Node schema fields)
        for child_key in (
            "document", "main_title", "body", "children", "nodes",
            "paragraph", "paragraphs", "elements", "section",
            "table", "table_row", "table_cell", "rows", "cells", "records", "data",
        ):
            child = node.get(child_key)
            if child is not None:
                _walk(child)

    _walk(doc_obj)
    # Deduplicate consecutive identical fragments while preserving order
    deduped: list[str] = []
    for ln in lines:
        if not deduped or deduped[-1] != ln:
            deduped.append(ln)
    return "\n".join(deduped).strip()


def _extract_wecom_archive_msg_text(raw: dict[str, Any]) -> tuple[str, str]:
    """Parse standard WeCom MsgAudit JSONL or generic exported JSON message into (msg_type, content)."""
    mtype = str(raw.get("msgtype") or raw.get("type") or "text").strip().lower()
    if isinstance(raw.get("content"), str) and raw["content"].strip():
        return mtype, raw["content"].strip()
    if isinstance(raw.get("text"), str) and raw["text"].strip():
        return mtype, raw["text"].strip()
    if isinstance(raw.get("text"), dict):
        return "text", str(raw["text"].get("content") or "").strip()
    if mtype == "markdown" and isinstance(raw.get("markdown"), dict):
        return "text", str(raw["markdown"].get("content") or "").strip()
    if mtype == "image":
        info = raw.get("image") if isinstance(raw.get("image"), dict) else {}
        return "image", f"[Image: {info.get('md5sum') or info.get('sdkfileid') or 'image'}]"
    if mtype == "voice":
        info = raw.get("voice") if isinstance(raw.get("voice"), dict) else {}
        return "voice", f"[Voice: {info.get('play_length', '')}s]"
    if mtype == "file":
        info = raw.get("file") if isinstance(raw.get("file"), dict) else {}
        return "file", f"[File: {info.get('filename') or info.get('fileext') or 'file'}]"
    if mtype == "docmsg":
        info = raw.get("doc") if isinstance(raw.get("doc"), dict) else {}
        return "link", f"[WeDoc] {info.get('title') or ''} {info.get('link_url') or ''}".strip()
    if mtype == "link":
        info = raw.get("link") if isinstance(raw.get("link"), dict) else {}
        return "link", f"[Link] {info.get('title') or ''} {info.get('link_url') or ''}".strip()
    if mtype == "mixed":
        mixed = raw.get("mixed") if isinstance(raw.get("mixed"), dict) else {}
        parts: list[str] = []
        for it in mixed.get("item") or []:
            if isinstance(it, dict):
                sub_type = str(it.get("type") or "")
                sub_body = it.get("content")
                if isinstance(sub_body, str):
                    try:
                        parsed_sub = json.loads(sub_body)
                        if isinstance(parsed_sub, dict) and parsed_sub.get("content"):
                            parts.append(str(parsed_sub["content"]))
                        else:
                            parts.append(f"[{sub_type}]")
                    except Exception:
                        parts.append(sub_body)
        return "text", " ".join(p.strip() for p in parts if p and p.strip())
    return mtype, collapse_ws(str(raw.get("body") or raw.get("summary") or f"[{mtype}]"))


class WeComAdapter(BaseIMAdapter):
    """Strictly read-only 4-layer adapter for WeCom (企业微信 / WXWork)."""

    platform = "wecom"

    def __init__(self, config: dict[str, Any], state_dir: Path, voice_engine: Any) -> None:
        super().__init__(config, state_dir, voice_engine)
        self._cache_dir = state_dir / "wecom_cache"
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._token_file = Path(
            str(config.get("token_file") or (state_dir / "wecom_token.json"))
        ).expanduser()

    # ------------------------------------------------------------------
    # Layer A: Official `@wecom/cli` (`wecom-cli`) strict RO wrapper
    # ------------------------------------------------------------------
    def _cli_bin(self) -> str:
        cands = ("wecom-cli.cmd", "wecom-cli.exe", "wecom-cli") if os.name == "nt" else ("wecom-cli",)
        return find_executable(str(self.config.get("cli_path") or ""), cands)

    def run_wecom_cli(
        self,
        command_parts: tuple[str, ...] | list[str],
        extra_args: list[str] | None = None,
        *,
        timeout: float = 25.0,
    ) -> Any:
        key = tuple(str(p).strip().lower() for p in command_parts if str(p).strip())
        if key not in ALLOWED_WECOM_CLI_COMMANDS:
            raise ReadOnlyViolationError(
                f"Blocked non-readonly wecom-cli command: {' '.join(key)}. "
                "Only strictly read-only WeCom query commands are permitted."
            )
        args_list = list(extra_args or [])
        for tok in args_list:
            low = tok.strip().lower()
            if low in _FORBIDDEN_WECOM_CLI_TOKENS:
                raise ReadOnlyViolationError(f"Blocked forbidden mutating argument in wecom-cli: {tok}")

        cli = self._cli_bin()
        if not cli:
            raise FileNotFoundError("wecom-cli executable not found in PATH.")

        cmd = [cli, *key, *args_list]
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
            raise RuntimeError(stderr or stdout or f"wecom-cli exited with code {proc.returncode}")
        if not stdout:
            return {}
        try:
            return json.loads(stdout)
        except json.JSONDecodeError:
            return {"raw_text": stdout}

    # ------------------------------------------------------------------
    # Layer B: Direct WeCom OpenAPI strict read-only HTTP client
    # ------------------------------------------------------------------
    def _domain(self) -> str:
        return str(self.config.get("domain") or "https://qyapi.weixin.qq.com").rstrip("/")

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

    def _get_access_token(self, *, force_refresh: bool = False) -> str:
        direct = str(self.config.get("access_token") or "").strip()
        if direct and not force_refresh:
            return direct
        if not force_refresh:
            cached = self._load_token_data()
            tok = str(cached.get("access_token") or "").strip()
            exp = float(cached.get("expires_at") or 0)
            if tok and exp > time.time() + 120:
                return tok

        corpid = str(self.config.get("corpid") or "").strip()
        corpsecret = str(self.config.get("corpsecret") or "").strip()
        if not corpid or not corpsecret:
            return direct
        qs = urllib.parse.urlencode({"corpid": corpid, "corpsecret": corpsecret})
        url = f"{self._domain()}/cgi-bin/gettoken?{qs}"
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(payload, dict) and payload.get("errcode", 0) != 0:
            raise RuntimeError(f"WeCom gettoken error {payload.get('errcode')}: {payload.get('errmsg')}")
        tok = str(payload.get("access_token") or "").strip()
        if tok:
            expires_in = int(payload.get("expires_in") or 7200)
            self._save_token_data({"access_token": tok, "expires_at": int(time.time()) + expires_in})
        return tok

    def openapi_call(
        self,
        api_path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        raw_bytes: bool = False,
        timeout: float = 15.0,
        _retried: bool = False,
    ) -> Any:
        """Execute a strictly allow-listed read-only WeCom OpenAPI request."""
        clean_path = "/" + api_path.strip().lstrip("/")
        expected_method = ALLOWED_WECOM_OPENAPI_ENDPOINTS.get(clean_path)
        if not expected_method:
            raise ReadOnlyViolationError(
                f"Blocked non-readonly WeCom OpenAPI endpoint '{clean_path}'. "
                "Omni IM Readonly strictly permits read-only WeCom query endpoints only."
            )
        token = self._get_access_token(force_refresh=_retried)
        if not token:
            raise RuntimeError("WeCom OpenAPI credentials (corpid+corpsecret or access_token) are not configured.")

        qparams = dict(params or {})
        qparams["access_token"] = token
        qs = urllib.parse.urlencode({k: v for k, v in qparams.items() if v not in (None, "")})
        url = f"{self._domain()}{clean_path}?{qs}"

        data_bytes: bytes | None = None
        headers = {"Accept": "application/json"}
        if expected_method == "POST":
            data_bytes = json.dumps(json_body or {}, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=expected_method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            content = resp.read()
            if raw_bytes:
                return content
            payload = json.loads(content.decode("utf-8", errors="replace"))
        if isinstance(payload, dict) and payload.get("errcode", 0) != 0:
            if (
                not _retried
                and payload.get("errcode") in (40014, 42001)
                and str(self.config.get("corpid") or "").strip()
                and str(self.config.get("corpsecret") or "").strip()
            ):
                return self.openapi_call(
                    api_path,
                    params=params,
                    json_body=json_body,
                    raw_bytes=raw_bytes,
                    timeout=timeout,
                    _retried=True,
                )
            raise RuntimeError(f"WeCom API error {payload.get('errcode')}: {payload.get('errmsg')}")
        return payload

    # ------------------------------------------------------------------
    # Layer C & D: Local WXWork desktop directories + offline archives
    # ------------------------------------------------------------------
    def _wxwork_root(self) -> Path | None:
        return discover_wxwork_root(str(self.config.get("wxwork_dir") or ""))

    def _discover_local_accounts(self) -> list[Path]:
        root = self._wxwork_root()
        if root is None:
            return []
        configured_acct = str(self.config.get("account_id") or "").strip()
        accounts: list[Path] = []
        # Windows layout: Documents/WXWork/<16-digit-account-id>/
        # macOS layout:   .../Documents/Profiles/<account-id>/
        scan_bases = [root]
        if (root / "Profiles").is_dir():
            scan_bases.append(root / "Profiles")
        for base in scan_bases:
            try:
                children = sorted(base.iterdir())
            except OSError:
                continue
            for child in children:
                if not child.is_dir():
                    continue
                if configured_acct and child.name != configured_acct:
                    continue
                if re.fullmatch(r"\d{8,}", child.name) or (
                    base.name == "Profiles" and ((child / "Caches").is_dir() or (child / "Messages1").is_dir())
                ):
                    if child not in accounts:
                        accounts.append(child)
        return accounts

    def _local_media_dirs(self, kind: str) -> list[Path]:
        """Return unencrypted local WXWork directories for 'file', 'image', 'voice', or 'wedrive'."""
        dirs: list[Path] = []
        root = self._wxwork_root()
        if kind == "file":
            for raw in self.config.get("local_download_dirs") or []:
                if raw:
                    p = Path(raw).expanduser()
                    if p.is_dir() and p not in dirs:
                        dirs.append(p)
            if root and (root / "WeDrive").is_dir():
                dirs.append(root / "WeDrive")

        for acct in self._discover_local_accounts():
            if kind == "file":
                cands = [
                    acct / "Cache" / "File",
                    acct / "File",
                    acct / "Caches" / "Files",
                    acct / "WeDrive",
                ]
            elif kind == "wedrive":
                cands = [acct / "WeDrive"]
            elif kind == "image":
                cands = [
                    acct / "Cache" / "Image",
                    acct / "Image",
                    acct / "Caches" / "Images",
                ]
            elif kind == "voice":
                cands = [
                    acct / "Cache" / "Voice",
                    acct / "Voice",
                    acct / "Caches" / "Voices",
                ]
            else:
                cands = []
            for c in cands:
                if c.is_dir() and c not in dirs:
                    dirs.append(c)
        return dirs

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
                    raw_rows = [json.loads(line) for line in fp.read_text(encoding="utf-8").splitlines() if line.strip()]
                    # Group WeCom MsgAudit JSONL records by roomid or peer pair
                    grouped: dict[str, dict[str, Any]] = {}
                    for idx, r in enumerate(raw_rows):
                        if not isinstance(r, dict):
                            continue
                        roomid = str(r.get("roomid") or "").strip()
                        if roomid:
                            cid = f"archive:{roomid}"
                            title = str(r.get("room_name") or r.get("chat_name") or roomid)
                            is_grp = True
                        elif r.get("from") or r.get("tolist"):
                            sender = str(r.get("from") or "")
                            tolist = r.get("tolist") if isinstance(r.get("tolist"), list) else []
                            peer = str(tolist[0] if tolist else sender or fp.stem)
                            pair = "_".join(sorted({x for x in (sender, peer) if x})) or fp.stem
                            cid = f"archive:{pair}"
                            title = str(r.get("chat_name") or pair)
                            is_grp = len(tolist) > 1
                        else:
                            cid = f"archive:{fp.stem}"
                            title = fp.stem
                            is_grp = "group" in fp.stem.lower()
                        bucket = grouped.setdefault(
                            cid,
                            {"chat_id": cid, "display_name": title, "is_group": is_grp, "messages": [], "path": str(fp)},
                        )
                        bucket["messages"].append(r)
                    chats.extend(grouped.values())
                else:
                    obj = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(obj, list):
                        chats.append({
                            "chat_id": f"archive:{fp.stem}",
                            "display_name": fp.stem,
                            "is_group": False,
                            "messages": obj,
                            "path": str(fp),
                        })
                    elif isinstance(obj, dict):
                        msgs = obj.get("messages") or obj.get("records") or obj.get("chatdata") or []
                        meta = obj.get("chat") or obj.get("session") or {}
                        title = str(meta.get("name") or obj.get("name") or fp.stem)
                        cid = f"archive:{meta.get('id') or obj.get('chat_id') or obj.get('roomid') or fp.stem}"
                        is_grp = bool(meta.get("is_group") or obj.get("type") == "group" or obj.get("roomid"))
                        chats.append({
                            "chat_id": cid,
                            "display_name": title,
                            "is_group": is_grp,
                            "messages": msgs,
                            "path": str(fp),
                        })
            except Exception:
                continue
        return chats

    def _has_openapi_creds(self) -> bool:
        if str(self.config.get("access_token") or "").strip():
            return True
        if str(self.config.get("corpid") or "").strip() and str(self.config.get("corpsecret") or "").strip():
            return True
        cached = self._load_token_data()
        return bool(str(cached.get("access_token") or "").strip())

    def _use_cli(self) -> bool:
        pref = str(self.config.get("backend") or "auto").lower()
        return pref in ("auto", "cli") and bool(self._cli_bin())

    def _use_openapi(self) -> bool:
        pref = str(self.config.get("backend") or "auto").lower()
        return pref in ("auto", "openapi") and self._has_openapi_creds()

    def _active_backend(self) -> str:
        pref = str(self.config.get("backend") or "auto").lower()
        has_cli = bool(self._cli_bin())
        has_api = self._has_openapi_creds()
        has_arc = bool(self._load_archive_chats())
        if pref == "cli" and has_cli:
            return "cli"
        if pref == "openapi" and has_api:
            return "openapi"
        if pref == "archive" and has_arc:
            return "archive"
        if pref == "local":
            return "local"
        if has_cli:
            return "cli"
        if has_api:
            return "openapi"
        if has_arc:
            return "archive"
        return "local"

    # ------------------------------------------------------------------
    # Public unified adapter methods
    # ------------------------------------------------------------------
    def status(self, *, refresh: bool = False) -> dict[str, Any]:
        if not self.enabled:
            return {"platform": "wecom", "enabled": False, "ready": False, "mode": "disabled"}

        cli = self._cli_bin()
        cli_auth: Any = None
        cli_ok = False
        if self._use_cli():
            try:
                cli_auth = self.run_wecom_cli(("auth", "show"), ["--status"], timeout=5.0)
                if isinstance(cli_auth, dict):
                    raw_txt = str(cli_auth.get("raw_text") or "").strip().lower()
                    cli_ok = bool(
                        cli_auth.get("authorized")
                        or cli_auth.get("authenticated")
                        or raw_txt == "authorized"
                        or ("authorized" in raw_txt and "unauthorized" not in raw_txt)
                    )
            except Exception as exc:
                cli_auth = {"error": str(exc)}

        api_ok = False
        api_error = ""
        if self._use_openapi():
            try:
                tok = self._get_access_token(force_refresh=refresh)
                api_ok = bool(tok)
            except Exception as exc:
                api_error = str(exc)

        accounts = [p.name for p in self._discover_local_accounts()]
        file_dirs = [str(p) for p in self._local_media_dirs("file")]
        img_dirs = [str(p) for p in self._local_media_dirs("image")]
        voice_dirs = [str(p) for p in self._local_media_dirs("voice")]
        wedrive_dirs = [str(p) for p in self._local_media_dirs("wedrive")]
        archive_chats = self._load_archive_chats()

        backend = self._active_backend()
        local_ok = bool(file_dirs or img_dirs or voice_dirs or wedrive_dirs)
        online_ok = cli_ok or api_ok
        ready = online_ok or bool(archive_chats) or local_ok

        mode_parts: list[str] = []
        if cli_ok:
            mode_parts.append("wecom_cli")
        if api_ok:
            mode_parts.append("openapi")
        if archive_chats:
            mode_parts.append("archive")
        if local_ok:
            mode_parts.append("local_wxwork")
        mode = "+".join(mode_parts) if mode_parts else backend

        hint = ""
        if not online_ok:
            hint = (
                "Local WXWork received files, WeDrive synced files, cached images, and voice files work zero-config. "
                "For live WeCom sessions, WeDoc, WeDrive cloud, contacts & mail: "
                "Option A (Recommended): install official `npm i -g @wecom/cli` and run `wecom-cli auth init`; "
                "Option B: run `python scripts/auth_helper.py wecom --corpid <id> --corpsecret <secret>` for direct read-only OpenAPI; "
                "Option C: point `--archive-dir` to exported WeCom / MsgAudit JSONL archives."
            )

        return {
            "platform": "wecom",
            "enabled": True,
            "ready": ready,
            "mode": mode,
            "cli_path": cli,
            "cli_authorized": cli_ok,
            "cli_auth": cli_auth,
            "openapi_ready": api_ok,
            "openapi_error": api_error,
            "local_wxwork_root": str(self._wxwork_root() or ""),
            "local_accounts": accounts,
            "local_dirs": {
                "file": file_dirs,
                "wedrive": wedrive_dirs,
                "image": img_dirs,
                "voice": voice_dirs,
            },
            "archive_chats_loaded": len(archive_chats),
            "capabilities": {
                "sessions": cli_ok or api_ok or bool(archive_chats),
                "messages": cli_ok or bool(archive_chats),
                "search": cli_ok or bool(archive_chats),
                "group_members": api_ok or bool(archive_chats),
                "files": online_ok or bool(file_dirs),
                "images": bool(img_dirs),
                "voice_asr": bool(voice_dirs),
                "docs": cli_ok or api_ok,
                "extras": ["local_accounts", "contacts", "wedrive_files", "calendar", "mail", "auth_status"],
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
        seen_ids: set[str] = set()
        backend = self._active_backend()

        # 1. Official `wecom-cli` sessions
        if self._use_cli():
            raw = None
            for cmd_tuple in (("message", "aibot", "sessions", "list"), ("message", "sessions", "list")):
                try:
                    raw = self.run_wecom_cli(cmd_tuple, ["--json"])
                    if raw:
                        break
                except Exception:
                    continue
            rows = (
                raw.get("sessions")
                or raw.get("items")
                or (raw.get("data", {}) if isinstance(raw.get("data"), dict) else {}).get("sessions")
                or (raw.get("data", {}) if isinstance(raw.get("data"), dict) else {}).get("items")
                or []
                if isinstance(raw, dict)
                else (raw if isinstance(raw, list) else [])
            )
            for s in rows:
                if not isinstance(s, dict):
                    continue
                cid = str(s.get("chat_id") or s.get("chatid") or s.get("session_id") or s.get("id") or "")
                if not cid or cid in seen_ids:
                    continue
                name = str(s.get("name") or s.get("title") or s.get("chat_name") or cid)
                is_grp = bool(s.get("is_group") or str(s.get("chat_type") or s.get("type") or "").lower() == "group")
                if groups_only and not is_grp:
                    continue
                if q and q not in name.lower() and q not in cid.lower():
                    continue
                seen_ids.add(cid)
                sessions.append(
                    normalize_session(
                        platform="wecom",
                        chat_id=cid,
                        display_name=name,
                        is_group=is_grp,
                        unread_count=int(s.get("unread_count") or 0),
                        last_message=str(s.get("last_message") or ""),
                        last_timestamp=s.get("last_timestamp") or s.get("update_time") or 0,
                        extra={"source": "wecom_cli"},
                    )
                )

        # 2. Direct OpenAPI external customer groups (read-only)
        if self._use_openapi():
            try:
                res = self.openapi_call(
                    "/cgi-bin/externalcontact/groupchat/list",
                    json_body={"status_filter": 0, "limit": min(limit, 100)},
                )
                for g in (res.get("group_chat_list") or []) if isinstance(res, dict) else []:
                    cid = str(g.get("chat_id") or "")
                    if not cid or cid in seen_ids:
                        continue
                    name = cid
                    member_count = 0
                    try:
                        detail = self.openapi_call(
                            "/cgi-bin/externalcontact/groupchat/get",
                            json_body={"chat_id": cid, "need_name": 1},
                        )
                        gc = detail.get("group_chat") if isinstance(detail, dict) else {}
                        if isinstance(gc, dict):
                            name = str(gc.get("name") or cid)
                            member_count = len(gc.get("member_list") or [])
                    except Exception:
                        pass
                    if q and q not in name.lower() and q not in cid.lower():
                        continue
                    seen_ids.add(cid)
                    sessions.append(
                        normalize_session(
                            platform="wecom",
                            chat_id=cid,
                            display_name=name,
                            is_group=True,
                            extra={"source": "openapi_customer_group", "member_count": member_count},
                        )
                    )
            except Exception:
                pass

        # 3. Offline exported WeCom / MsgAudit JSON/JSONL archives
        for arc in self._load_archive_chats():
            cid = arc["chat_id"]
            if cid in seen_ids:
                continue
            if groups_only and not arc["is_group"]:
                continue
            if q and q not in arc["display_name"].lower() and q not in cid.lower():
                continue
            last_raw = arc["messages"][-1] if arc["messages"] else {}
            _, last_txt = _extract_wecom_archive_msg_text(last_raw) if isinstance(last_raw, dict) else ("text", "")
            last_ts = last_raw.get("msgtime") or last_raw.get("timestamp") or last_raw.get("time") or 0 if isinstance(last_raw, dict) else 0
            seen_ids.add(cid)
            sessions.append(
                normalize_session(
                    platform="wecom",
                    chat_id=cid,
                    display_name=arc["display_name"],
                    is_group=arc["is_group"],
                    last_message=last_txt,
                    last_timestamp=last_ts,
                    extra={"source": "archive", "message_count": len(arc["messages"])},
                )
            )

        sessions.sort(key=lambda s: int(s.get("last_timestamp") or 0), reverse=True)
        return sessions[:limit]

    def resolve_chat(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        return self.list_sessions(limit=limit, query=query)

    def _resolve_chat_id(self, chat: str) -> str:
        c = chat.strip()
        if c.startswith(("archive:", "wr", "wm")):
            return c
        matches = self.resolve_chat(c, limit=5)
        if matches:
            return matches[0]["chat_id"]
        return c

    def _normalize_archive_msg(self, chat_id: str, idx: int, m: dict[str, Any]) -> dict[str, Any]:
        mtype, text = _extract_wecom_archive_msg_text(m)
        ts = normalize_timestamp(m.get("msgtime") or m.get("timestamp") or m.get("time") or 0)
        sid = str(m.get("from") or m.get("sender_id") or m.get("userid") or "")
        sname = str(m.get("sender_name") or m.get("sender") or sid)
        mid = str(m.get("msgid") or m.get("message_id") or m.get("id") or idx)
        return normalize_message(
            platform="wecom",
            chat_id=chat_id,
            message_id=mid,
            sender_id=sid,
            sender_name=sname,
            msg_type=mtype,
            content=text,
            timestamp=ts,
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

        # 1. Offline archive chat
        for arc in self._load_archive_chats():
            if arc["chat_id"] == cid or arc["display_name"].lower() == chat.strip().lower():
                out_msgs = []
                for idx, m in enumerate(arc["messages"]):
                    if not isinstance(m, dict):
                        continue
                    nm = self._normalize_archive_msg(arc["chat_id"], idx, m)
                    if ts_start and nm["timestamp"] and nm["timestamp"] < ts_start:
                        continue
                    if ts_end and nm["timestamp"] and nm["timestamp"] > ts_end:
                        continue
                    if msg_type and nm["type"] != msg_type:
                        continue
                    out_msgs.append(nm)
                out_msgs.sort(key=lambda x: x["timestamp"], reverse=True)
                page = out_msgs[offset : offset + limit]
                return {
                    "platform": "wecom",
                    "chat_id": arc["chat_id"],
                    "display_name": arc["display_name"],
                    "total_returned": len(page),
                    "offset": offset,
                    "messages": page,
                }

        # 2. Official `wecom-cli` history
        if self._use_cli():
            raw = None
            payload_arg = json.dumps({"chat_id": cid, "limit": min(limit + offset, 100)}, ensure_ascii=False)
            for cmd_tuple in (("message", "history", "list"), ("message", "messages", "list")):
                try:
                    raw = self.run_wecom_cli(cmd_tuple, ["--json", payload_arg])
                    if raw:
                        break
                except Exception:
                    continue
            if raw:
                rows = (
                    raw.get("messages")
                    or raw.get("items")
                    or (raw.get("data", {}) if isinstance(raw.get("data"), dict) else {}).get("messages")
                    or []
                    if isinstance(raw, dict)
                    else (raw if isinstance(raw, list) else [])
                )
                msgs = []
                for idx, rm in enumerate(rows):
                    if not isinstance(rm, dict):
                        continue
                    nm = self._normalize_archive_msg(cid, idx, rm)
                    if ts_start and nm["timestamp"] and nm["timestamp"] < ts_start:
                        continue
                    if ts_end and nm["timestamp"] and nm["timestamp"] > ts_end:
                        continue
                    if msg_type and nm["type"] != msg_type:
                        continue
                    msgs.append(nm)
                msgs.sort(key=lambda x: x["timestamp"], reverse=True)
                page = msgs[offset : offset + limit]
                return {
                    "platform": "wecom",
                    "chat_id": cid,
                    "total_returned": len(page),
                    "offset": offset,
                    "messages": page,
                }

        return {
            "platform": "wecom",
            "chat_id": cid,
            "messages": [],
            "hint": (
                "WeCom live message history requires `wecom-cli` (`npm i -g @wecom/cli && wecom-cli auth init`) "
                "or an exported WeCom / MsgAudit archive in `wecom.archive_dir`. "
                "Note: local WXWork files, WeDrive files, cached images, and voice ASR already work via im_list_files / im_get_image / im_get_voice."
            ),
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
        kw = keyword.strip().lower()
        hits: list[dict[str, Any]] = []

        # 1. Official `wecom-cli message search` if available
        if self._use_cli():
            try:
                q_obj: dict[str, Any] = {"keyword": keyword.strip(), "limit": min(limit, 50)}
                if chat:
                    q_obj["chat_id"] = self._resolve_chat_id(chat)
                raw = self.run_wecom_cli(("message", "search"), ["--json", json.dumps(q_obj, ensure_ascii=False)])
                rows = (
                    raw.get("messages")
                    or raw.get("items")
                    or (raw.get("data", {}) if isinstance(raw.get("data"), dict) else {}).get("messages")
                    or []
                    if isinstance(raw, dict)
                    else (raw if isinstance(raw, list) else [])
                )
                ts_start, ts_end = parse_period_or_range(period, start_time, end_time)
                for idx, rm in enumerate(rows):
                    if not isinstance(rm, dict):
                        continue
                    nm = self._normalize_archive_msg(str(rm.get("chat_id") or rm.get("roomid") or chat), idx, rm)
                    if ts_start and nm["timestamp"] and nm["timestamp"] < ts_start:
                        continue
                    if ts_end and nm["timestamp"] and nm["timestamp"] > ts_end:
                        continue
                    if msg_type and nm["type"] != msg_type:
                        continue
                    hits.append(nm)
            except Exception:
                pass

        # 2. Search offline WeCom / MsgAudit archives
        targets = [chat] if chat else [arc["chat_id"] for arc in self._load_archive_chats()]
        seen_ids = {(h["chat_id"], h["message_id"]) for h in hits}
        for t in targets:
            try:
                res = self.get_messages(
                    t,
                    limit=200,
                    period=period,
                    start_time=start_time,
                    end_time=end_time,
                    msg_type=msg_type,
                )
            except Exception:
                continue
            for m in res.get("messages", []):
                key = (m["chat_id"], m["message_id"])
                if key in seen_ids:
                    continue
                if kw in (m.get("content") or "").lower() or kw in (m.get("sender_name") or "").lower():
                    seen_ids.add(key)
                    hits.append(m)
                    if len(hits) >= limit:
                        break
            if len(hits) >= limit:
                break

        hits.sort(key=lambda x: x["timestamp"], reverse=True)
        return hits[:limit]

    def get_context(
        self,
        chat: str,
        message_id: str,
        *,
        before: int = 10,
        after: int = 10,
    ) -> dict[str, Any]:
        res = self.get_messages(chat, limit=300)
        msgs = list(reversed(res.get("messages", [])))  # chronological ascending
        target_idx = next((i for i, m in enumerate(msgs) if str(m.get("message_id")) == str(message_id)), -1)
        if target_idx < 0:
            return {
                "platform": "wecom",
                "chat_id": res.get("chat_id", chat),
                "message_id": message_id,
                "messages": [],
                "hint": f"Message {message_id} not found in loaded WeCom history.",
            }
        lo = max(0, target_idx - max(0, before))
        hi = min(len(msgs), target_idx + max(0, after) + 1)
        return {
            "platform": "wecom",
            "chat_id": res.get("chat_id", chat),
            "message_id": message_id,
            "messages": msgs[lo:hi],
        }

    def get_group_members(self, chat: str) -> dict[str, Any]:
        cid = self._resolve_chat_id(chat)
        # 1. OpenAPI customer group or appchat roster
        if self._use_openapi():
            try:
                data = self.openapi_call(
                    "/cgi-bin/externalcontact/groupchat/get",
                    json_body={"chat_id": cid, "need_name": 1},
                )
                gc = data.get("group_chat") if isinstance(data, dict) else {}
                if isinstance(gc, dict) and gc.get("member_list") is not None:
                    members = [
                        {
                            "user_id": str(m.get("userid") or ""),
                            "name": str(m.get("name") or m.get("group_nickname") or m.get("userid") or ""),
                            "type": "internal" if int(m.get("type") or 1) == 1 else "external",
                            "role": "owner" if str(m.get("userid") or "") == str(gc.get("owner") or "") else "member",
                        }
                        for m in gc.get("member_list") or []
                        if isinstance(m, dict)
                    ]
                    return {
                        "platform": "wecom",
                        "chat_id": cid,
                        "name": str(gc.get("name") or cid),
                        "member_count": len(members),
                        "members": members,
                    }
            except Exception:
                pass
            try:
                data = self.openapi_call("/cgi-bin/appchat/get", params={"chatid": cid})
                ci = data.get("chat_info") if isinstance(data, dict) else {}
                if isinstance(ci, dict) and ci.get("userlist"):
                    owner = str(ci.get("owner") or "")
                    members = [
                        {"user_id": str(u), "role": "owner" if str(u) == owner else "member"}
                        for u in ci.get("userlist") or []
                    ]
                    return {
                        "platform": "wecom",
                        "chat_id": cid,
                        "name": str(ci.get("name") or cid),
                        "member_count": len(members),
                        "members": members,
                    }
            except Exception:
                pass

        # 2. Extract distinct participants from archive messages
        for arc in self._load_archive_chats():
            if arc["chat_id"] == cid or arc["display_name"].lower() == chat.strip().lower():
                seen: dict[str, dict[str, str]] = {}
                for m in arc["messages"]:
                    if not isinstance(m, dict):
                        continue
                    uid = str(m.get("from") or m.get("sender_id") or "").strip()
                    uname = str(m.get("sender_name") or m.get("sender") or uid).strip()
                    if uid and uid not in seen:
                        seen[uid] = {"user_id": uid, "name": uname, "role": "member"}
                return {
                    "platform": "wecom",
                    "chat_id": arc["chat_id"],
                    "member_count": len(seen),
                    "members": list(seen.values()),
                }

        return super().get_group_members(chat)

    # ------------------------------------------------------------------
    # Files, Images & Offline Voice ASR (Zero-Config Local WXWork + WeDrive)
    # ------------------------------------------------------------------
    def allowed_file_roots(self) -> list[Path]:
        roots = [self._cache_dir]
        for kind in ("file", "wedrive", "image", "voice"):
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
        seen_paths: set[str] = set()
        for root in self._local_media_dirs("file"):
            if not root.is_dir():
                continue
            for p in root.rglob("*"):
                if not p.is_file():
                    continue
                # Skip WXWork hidden internal temp dirs like WeDrive/.Temp
                if any(part.startswith(".") for part in p.relative_to(root).parts):
                    continue
                if ext and p.suffix.lower() != ext:
                    continue
                if q and q not in p.name.lower():
                    continue
                rpath = str(p.resolve())
                if rpath in seen_paths:
                    continue
                seen_paths.add(rpath)
                try:
                    st = p.stat()
                except OSError:
                    continue
                files.append(
                    (
                        st.st_mtime,
                        {
                            "platform": "wecom",
                            "name": p.name,
                            "extension": p.suffix.lower(),
                            "size_bytes": st.st_size,
                            "mtime": int(st.st_mtime),
                            "modified_time": format_ts(st.st_mtime),
                            "path": rpath,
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

    def _materialize_image(self, src: Path) -> Path | None:
        """Return a readable image path (directly if standard extension, or copied with detected magic ext)."""
        if src.suffix.lower() in IMAGE_EXTENSIONS:
            return src.resolve()
        try:
            with src.open("rb") as fh:
                hdr = fh.read(16)
        except OSError:
            return None
        ext = _detect_image_magic_ext(hdr)
        if not ext:
            return None
        digest = hashlib.sha1(str(src.resolve()).encode("utf-8")).hexdigest()[:16]
        dst = self._cache_dir / f"wxwork_img_{digest}{ext}"
        if not dst.is_file():
            shutil.copy2(src, dst)
        return dst.resolve()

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
                mat = self._materialize_image(resolved)
                if mat:
                    return {"platform": "wecom", "images": [{"path": str(mat), "name": mat.name}]}

        needle = media_id.strip().lower()
        found: list[tuple[float, Path]] = []
        for d in self._local_media_dirs("image"):
            for p in d.rglob("*"):
                if not p.is_file():
                    continue
                if needle and needle not in p.name.lower():
                    continue
                if p.suffix.lower() in IMAGE_EXTENSIONS:
                    try:
                        found.append((p.stat().st_mtime, p))
                    except OSError:
                        continue
                elif p.suffix == "":
                    try:
                        st = p.stat()
                        if st.st_size >= 128:
                            with p.open("rb") as fh:
                                if _detect_image_magic_ext(fh.read(16)):
                                    found.append((st.st_mtime, p))
                    except OSError:
                        continue
        found.sort(key=lambda x: x[0], reverse=True)
        out_imgs: list[dict[str, Any]] = []
        for mt, p in found[:limit]:
            mat = self._materialize_image(p)
            if mat is None:
                continue
            out_imgs.append({
                "path": str(mat),
                "name": p.name,
                "modified_time": format_ts(mt),
                "size_bytes": mat.stat().st_size,
            })
        return {"platform": "wecom", "source": "local_wxwork_image", "images": out_imgs}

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
                needle = Path(file_path).name.lower()
                for d in self._local_media_dirs("voice"):
                    for p in d.rglob("*"):
                        if p.is_file() and needle in p.name.lower():
                            resolved = p.resolve()
                            break
                    if resolved:
                        break
            if resolved is None:
                raise FileNotFoundError(f"WeCom audio file not found inside allowed WXWork directories: {file_path}")
            return {
                "platform": "wecom",
                "transcriptions": [self.voice_engine.transcribe_file(resolved, namespace="wecom_voice")],
            }

        ts_start, ts_end = parse_period_or_range(period, start_time, end_time)
        audio_files: list[tuple[float, Path]] = []
        for d in self._local_media_dirs("voice"):
            for p in d.rglob("*"):
                if not p.is_file():
                    continue
                if p.suffix.lower() not in AUDIO_EXTENSIONS and p.suffix != "":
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
        out = []
        for mt, p in audio_files[: min(limit, 10)]:
            res = self.voice_engine.transcribe_file(p, namespace="wecom_voice")
            res["modified_time"] = format_ts(mt)
            out.append(res)
        return {"platform": "wecom", "source": "local_wxwork_voice", "transcriptions": out}

    # ------------------------------------------------------------------
    # Cloud Docs (WeDoc) & WeDrive listing/reading
    # ------------------------------------------------------------------
    def list_docs(self, *, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        docs: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        q = query.strip().lower()

        # 1. Official `wecom-cli doc list / doc search`
        if self._use_cli():
            try:
                if query.strip():
                    raw = self.run_wecom_cli(("doc", "search"), ["--json", json.dumps({"keyword": query.strip()}, ensure_ascii=False)])
                else:
                    raw = self.run_wecom_cli(("doc", "list"), ["--json"])
                rows = (
                    raw.get("docs")
                    or raw.get("items")
                    or raw.get("doc_list")
                    or (raw.get("data", {}) if isinstance(raw.get("data"), dict) else {}).get("items")
                    or []
                    if isinstance(raw, dict)
                    else (raw if isinstance(raw, list) else [])
                )
                for d in rows:
                    if not isinstance(d, dict):
                        continue
                    did = str(d.get("docid") or d.get("doc_id") or d.get("id") or "")
                    if not did or did in seen_ids:
                        continue
                    seen_ids.add(did)
                    docs.append({
                        "platform": "wecom",
                        "doc_id": did,
                        "doc_type": str(d.get("doc_type") or d.get("type") or "wedoc"),
                        "title": str(d.get("title") or d.get("name") or did),
                        "url": str(d.get("url") or ""),
                        "updated_time": format_ts(d.get("update_time") or d.get("mtime") or 0),
                    })
            except Exception:
                pass

        # 2. Direct OpenAPI WeDrive spaces (lists WeDoc/WeSheet/SmartSheet items inside configured space_ids)
        space_ids = [str(s).strip() for s in (self.config.get("wedrive_space_ids") or []) if str(s).strip()]
        if self._use_openapi() and space_ids:
            for sid in space_ids:
                try:
                    res = self.openapi_call(
                        "/cgi-bin/wedrive/file_list",
                        json_body={
                            "spaceid": sid,
                            "fatherid": sid,
                            "sort_type": 6,
                            "start": 0,
                            "limit": min(limit, 100),
                        },
                    )
                    flist = (res.get("file_list") or {}).get("item") or [] if isinstance(res, dict) else []
                    for item in flist:
                        if not isinstance(item, dict):
                            continue
                        ftype = int(item.get("file_type") or 0)
                        if ftype not in (3, 4, 5, 10):  # 3=WeDoc, 4=WeSheet, 5=Form, 10=SmartSheet
                            continue
                        fname = str(item.get("file_name") or "")
                        if q and q not in fname.lower():
                            continue
                        fid = str(item.get("fileid") or "")
                        if not fid or fid in seen_ids:
                            continue
                        seen_ids.add(fid)
                        type_names = {3: "wedoc", 4: "wesheet", 5: "weform", 10: "smartsheet"}
                        docs.append({
                            "platform": "wecom",
                            "doc_id": fid,
                            "doc_type": type_names.get(ftype, "wedoc"),
                            "title": fname,
                            "url": str(item.get("url") or ""),
                            "space_id": sid,
                            "updated_time": format_ts(item.get("mtime") or 0),
                        })
                except Exception:
                    continue

        return docs[:limit]

    def read_doc(
        self,
        doc_id_or_url: str,
        *,
        offset_chars: int = 0,
        max_chars: int = 40_000,
    ) -> dict[str, Any]:
        raw_ref = doc_id_or_url.strip()
        m = _WEDOC_URL_RE.search(raw_ref)
        doc_id = m.group(1) if m else raw_ref

        # 1. Official `wecom-cli doc read / doc get`
        if self._use_cli():
            for cmd_tuple in (("doc", "read"), ("doc", "get")):
                try:
                    raw = self.run_wecom_cli(cmd_tuple, ["--json", json.dumps({"docid": doc_id}, ensure_ascii=False)])
                    text = ""
                    title = ""
                    if isinstance(raw, dict):
                        title = str(raw.get("title") or (raw.get("document") or {}).get("title") or "")
                        text = str(raw.get("markdown") or raw.get("content") or raw.get("raw_text") or "").strip()
                        if not text:
                            text = _extract_wedoc_text(raw)
                    if text:
                        total = len(text)
                        chunk = text[offset_chars : offset_chars + max_chars]
                        return {
                            "platform": "wecom",
                            "ok": True,
                            "doc_id": doc_id,
                            "title": title,
                            "total_chars": total,
                            "offset_chars": offset_chars,
                            "returned_chars": len(chunk),
                            "has_more": (offset_chars + len(chunk)) < total,
                            "text": chunk,
                        }
                except Exception:
                    continue

        # 2. Direct OpenAPI `wedoc/document/get`
        if self._use_openapi():
            try:
                data = self.openapi_call("/cgi-bin/wedoc/document/get", json_body={"docid": doc_id})
                doc_node = data.get("document") if isinstance(data, dict) else data
                title = str(doc_node.get("title") or "") if isinstance(doc_node, dict) else ""
                text = _extract_wedoc_text(doc_node)
                total = len(text)
                chunk = text[offset_chars : offset_chars + max_chars]
                return {
                    "platform": "wecom",
                    "ok": True,
                    "doc_id": doc_id,
                    "title": title,
                    "total_chars": total,
                    "offset_chars": offset_chars,
                    "returned_chars": len(chunk),
                    "has_more": (offset_chars + len(chunk)) < total,
                    "text": chunk,
                }
            except Exception as exc:
                return {"platform": "wecom", "ok": False, "doc_id": doc_id, "error": str(exc)}

        return {
            "platform": "wecom",
            "ok": False,
            "doc_id": doc_id,
            "error": "WeCom WeDoc reading requires `wecom-cli` (`@wecom/cli`) or OpenAPI `corpid`+`corpsecret` with WeDoc read permissions.",
        }

    # ------------------------------------------------------------------
    # Platform-specific strictly read-only extras
    # ------------------------------------------------------------------
    def platform_extra(
        self,
        feature: str,
        *,
        query: str = "",
        chat: str = "",
        period: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        f = feature.strip().lower()
        if f == "local_accounts":
            return {
                "platform": "wecom",
                "feature": f,
                "wxwork_root": str(self._wxwork_root() or ""),
                "accounts": [p.name for p in self._discover_local_accounts()],
                "file_dirs": [str(p) for p in self._local_media_dirs("file")],
                "wedrive_dirs": [str(p) for p in self._local_media_dirs("wedrive")],
                "image_dirs": [str(p) for p in self._local_media_dirs("image")],
                "voice_dirs": [str(p) for p in self._local_media_dirs("voice")],
            }
        if f == "contacts":
            if self._use_cli():
                if query.strip():
                    res = self.run_wecom_cli(
                        ("contact", "users", "search"),
                        ["--json", json.dumps({"keywords": [query.strip()], "search_mode": "list"}, ensure_ascii=False)],
                    )
                else:
                    res = self.run_wecom_cli(("contact", "get_userlist"), ["{}"])
                return {"platform": "wecom", "feature": f, "source": "wecom_cli", "result": res}
            if self._use_openapi():
                depts = self.openapi_call("/cgi-bin/department/simplelist")
                users_res = self.openapi_call("/cgi-bin/user/simplelist", params={"department_id": 1, "fetch_child": 1})
                users = users_res.get("userlist") or [] if isinstance(users_res, dict) else []
                if query.strip():
                    ql = query.strip().lower()
                    users = [u for u in users if ql in str(u.get("name", "")).lower() or ql in str(u.get("userid", "")).lower()]
                return {
                    "platform": "wecom",
                    "feature": f,
                    "source": "openapi",
                    "departments": (depts.get("department_id") or []) if isinstance(depts, dict) else [],
                    "users": users[:limit],
                }
            raise RuntimeError("WeCom contacts lookup requires `wecom-cli` or OpenAPI credentials.")
        if f == "wedrive_files":
            if self._use_cli():
                cmd_tuple = ("disk", "search") if query.strip() else ("disk", "list")
                payload = {"keyword": query.strip(), "limit": limit} if query.strip() else {"limit": limit}
                res = self.run_wecom_cli(cmd_tuple, ["--json", json.dumps(payload, ensure_ascii=False)])
                return {"platform": "wecom", "feature": f, "source": "wecom_cli", "result": res}
            space_ids = [chat.strip()] if chat.strip() else [str(s).strip() for s in (self.config.get("wedrive_space_ids") or []) if str(s).strip()]
            if self._use_openapi() and space_ids:
                items = []
                for sid in space_ids:
                    res = self.openapi_call(
                        "/cgi-bin/wedrive/file_list",
                        json_body={"spaceid": sid, "fatherid": sid, "sort_type": 6, "start": 0, "limit": min(limit, 100)},
                    )
                    for it in (res.get("file_list") or {}).get("item") or []:
                        if query.strip() and query.strip().lower() not in str(it.get("file_name", "")).lower():
                            continue
                        items.append(it)
                return {"platform": "wecom", "feature": f, "source": "openapi", "files": items[:limit]}
            # Fallback to locally synced WeDrive folders
            local_wd: list[dict[str, Any]] = []
            for d in self._local_media_dirs("wedrive"):
                for p in d.rglob("*"):
                    if p.is_file() and not any(part.startswith(".") for part in p.relative_to(d).parts):
                        if query.strip() and query.strip().lower() not in p.name.lower():
                            continue
                        local_wd.append({"name": p.name, "path": str(p.resolve()), "size_bytes": p.stat().st_size})
            return {"platform": "wecom", "feature": f, "source": "local_wedrive", "files": local_wd[:limit]}
        if f == "calendar":
            if not self._use_cli():
                raise RuntimeError("WeCom calendar lookup requires official `wecom-cli` (`@wecom/cli`).")
            res = self.run_wecom_cli(("calendar", "schedules", "list"), ["--json", json.dumps({"limit": limit})])
            return {"platform": "wecom", "feature": f, "result": res}
        if f == "mail":
            if not self._use_cli():
                raise RuntimeError("WeCom mail lookup requires official `wecom-cli` (`@wecom/cli`).")
            cmd_tuple = ("mail", "search") if query.strip() else ("mail", "list")
            payload = {"keyword": query.strip(), "limit": limit} if query.strip() else {"limit": limit}
            res = self.run_wecom_cli(cmd_tuple, ["--json", json.dumps(payload, ensure_ascii=False)])
            return {"platform": "wecom", "feature": f, "result": res}
        if f == "auth_status":
            st = self.status(refresh=True)
            return {
                "platform": "wecom",
                "feature": f,
                "mode": st["mode"],
                "cli_authorized": st["cli_authorized"],
                "openapi_ready": st["openapi_ready"],
                "local_accounts": st["local_accounts"],
            }
        raise ValueError(
            f"Unsupported WeCom feature '{feature}'. Supported: local_accounts, contacts, wedrive_files, calendar, mail, auth_status"
        )
