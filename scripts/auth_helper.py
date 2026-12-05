#!/usr/bin/env python3
"""Setup & strictly read-only auth helper for Omni IM Readonly MCP (4-in-1).

Supports all 4 platforms strictly read-only (zero send/write/delete permissions):
  - status : Inspect live readiness of WeChat 4.x, QQ (NTQQ), Feishu, and WeCom (企业微信)
  - qq     : Configure optional local NapCatQQ OneBot 11 URL/token or offline archive directory
  - feishu : Interactive browser OAuth (read-only user scopes only) or lark-cli verification
  - wecom  : Configure WeCom (企业微信) wecom-cli / read-only OpenAPI / local WXWork / MsgAudit archive
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
_SERVER = _ROOT / "server"
if str(_SERVER) not in sys.path:
    sys.path.insert(0, str(_SERVER))

from core.config import default_state_dir, load_config, save_config  # noqa: E402
from mcp_server import OmniIMMCPServer  # noqa: E402

# Strictly read-only Feishu user OAuth scopes (zero send/write/delete permissions!)
FEISHU_READONLY_SCOPES = (
    "offline_access "
    "im:chat:readonly "
    "im:message:readonly "
    "im:message.p2p_msg:get_as_user "
    "im:message.group_msg:get_as_user "
    "docx:document:readonly "
    "drive:drive.metadata:readonly "
    "wiki:wiki:readonly"
)


def cmd_status(args: argparse.Namespace) -> int:
    srv = OmniIMMCPServer()
    res = srv._call_tool("im_status", {"platform": args.platform, "refresh": args.refresh})
    print(res["content"][0]["text"])
    return 0


def cmd_qq(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.onebot_url:
        cfg["qq"]["onebot_url"] = args.onebot_url.strip()
    if args.onebot_token is not None:
        cfg["qq"]["onebot_token"] = args.onebot_token.strip()
    if args.uin:
        cfg["qq"]["uin"] = args.uin.strip()
    if args.archive_dir:
        cfg["qq"]["archive_dir"] = args.archive_dir.strip()
    path = save_config(cfg)
    print(f"Saved QQ personal config to {path}")
    srv = OmniIMMCPServer(config=cfg)
    print(json.dumps(srv.adapters["qq"].status(refresh=True), ensure_ascii=False, indent=2))
    return 0


def cmd_feishu(args: argparse.Namespace) -> int:
    cfg = load_config()
    domain = (args.domain or cfg["feishu"].get("domain") or "https://open.feishu.cn").rstrip("/")
    cfg["feishu"]["domain"] = domain
    if args.app_id:
        cfg["feishu"]["app_id"] = args.app_id.strip()
    if args.app_secret:
        cfg["feishu"]["app_secret"] = args.app_secret.strip()
    if args.download_dir:
        dirs = list(cfg["feishu"].get("local_download_dirs") or [])
        if args.download_dir not in dirs:
            dirs.append(args.download_dir)
        cfg["feishu"]["local_download_dirs"] = dirs

    if not args.oauth:
        path = save_config(cfg)
        print(f"Saved Feishu config to {path}")
        print("Tip: Install official `npm i -g @larksuite/cli` + `lark-cli auth login --recommend`,")
        print("or pass `--oauth --app-id <id> --app-secret <secret>` for direct read-only personal OAuth.")
        return 0

    app_id = cfg["feishu"].get("app_id", "").strip()
    app_secret = cfg["feishu"].get("app_secret", "").strip()
    if not app_id or not app_secret:
        print("Error: --app-id and --app-secret are required for --oauth.", file=sys.stderr)
        return 1

    redirect_uri = f"http://127.0.0.1:{args.port}/callback"
    captured: dict[str, str] = {}
    done_evt = threading.Event()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            captured["code"] = (qs.get("code") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<h3>Omni IM Readonly: Feishu authorization received. You can close this tab.</h3>")
            done_evt.set()

        def log_message(self, format: str, *a: Any) -> None:  # noqa: A002
            return

    httpd = http.server.HTTPServer(("127.0.0.1", args.port), _Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    auth_url = (
        f"https://accounts.feishu.cn/open-apis/authen/v1/authorize?"
        + urllib.parse.urlencode({
            "client_id": app_id,
            "redirect_uri": redirect_uri,
            "scope": FEISHU_READONLY_SCOPES,
            "response_type": "code",
        })
    )
    print(f"Make sure your personal Feishu app has Redirect URL: {redirect_uri}")
    print(f"Opening browser for strictly READ-ONLY authorization:\n  {auth_url}\n")
    webbrowser.open(auth_url)

    try:
        if not done_evt.wait(timeout=180):
            print("Timed out waiting for OAuth callback.", file=sys.stderr)
            return 1
    finally:
        httpd.shutdown()

    code = captured.get("code", "")
    if not code:
        print("No authorization code received.", file=sys.stderr)
        return 1

    token_url = f"{domain}/open-apis/authen/v2/oauth/token"
    body = json.dumps({
        "grant_type": "authorization_code",
        "client_id": app_id,
        "client_secret": app_secret,
        "code": code,
        "redirect_uri": redirect_uri,
    }).encode("utf-8")
    req = urllib.request.Request(token_url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    if not payload.get("access_token"):
        print(f"Token exchange failed: {payload}", file=sys.stderr)
        return 1

    token_file = default_state_dir() / "feishu_token.json"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(
        json.dumps(
            {
                "access_token": payload["access_token"],
                "refresh_token": payload.get("refresh_token", ""),
                "expires_at": int(time.time()) + int(payload.get("expires_in") or 7200),
                "scope": payload.get("scope", FEISHU_READONLY_SCOPES),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    try:
        os.chmod(token_file, 0o600)
    except OSError:
        pass
    cfg["feishu"]["token_file"] = str(token_file)
    save_config(cfg)
    print(f"Feishu read-only OAuth token saved securely to {token_file} (0600).")
    return 0


def cmd_wecom(args: argparse.Namespace) -> int:
    cfg = load_config()
    wc = cfg.setdefault("wecom", {})
    if args.backend:
        wc["backend"] = args.backend.strip()
    if args.cli_path:
        wc["cli_path"] = args.cli_path.strip()
    if args.domain:
        wc["domain"] = args.domain.strip().rstrip("/")
    if args.corpid:
        wc["corpid"] = args.corpid.strip()
    if args.corpsecret:
        wc["corpsecret"] = args.corpsecret.strip()
    if args.access_token:
        wc["access_token"] = args.access_token.strip()
    if args.wedrive_space_id:
        spaces = list(wc.get("wedrive_space_ids") or [])
        for sid in args.wedrive_space_id:
            s = sid.strip()
            if s and s not in spaces:
                spaces.append(s)
        wc["wedrive_space_ids"] = spaces
    if args.wxwork_dir:
        wc["wxwork_dir"] = args.wxwork_dir.strip()
    if args.account_id:
        wc["account_id"] = args.account_id.strip()
    if args.archive_dir:
        wc["archive_dir"] = args.archive_dir.strip()
    if args.download_dir:
        dirs = list(wc.get("local_download_dirs") or [])
        if args.download_dir not in dirs:
            dirs.append(args.download_dir)
        wc["local_download_dirs"] = dirs

    path = save_config(cfg)
    print(f"Saved WeCom (企业微信) read-only config to {path}")
    srv = OmniIMMCPServer(config=cfg)
    print(json.dumps(srv.adapters["wecom"].status(refresh=True), ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Setup & strictly read-only auth helper for Omni IM Readonly MCP (4-in-1)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="Inspect live status of WeChat, QQ, Feishu, and WeCom")
    p_st.add_argument("--platform", default="all", choices=["all", "wechat", "qq", "feishu", "wecom"])
    p_st.add_argument("--refresh", action="store_true")
    p_st.set_defaults(func=cmd_status)

    p_qq = sub.add_parser("qq", help="Configure personal QQ (NapCatQQ OneBot 11 / local UIN / archive)")
    p_qq.add_argument("--onebot-url", default="")
    p_qq.add_argument("--onebot-token", default=None)
    p_qq.add_argument("--uin", default="")
    p_qq.add_argument("--archive-dir", default="")
    p_qq.set_defaults(func=cmd_qq)

    p_fs = sub.add_parser("feishu", help="Configure personal Feishu (lark-cli or direct read-only OAuth)")
    p_fs.add_argument("--domain", default="")
    p_fs.add_argument("--app-id", default="")
    p_fs.add_argument("--app-secret", default="")
    p_fs.add_argument("--download-dir", default="")
    p_fs.add_argument("--oauth", action="store_true", help="Run localhost OAuth callback flow (read-only scopes)")
    p_fs.add_argument("--port", type=int, default=3000)
    p_fs.set_defaults(func=cmd_feishu)

    p_wc = sub.add_parser("wecom", help="Configure WeCom / 企业微信 (wecom-cli, read-only OpenAPI, local WXWork, MsgAudit archive)")
    p_wc.add_argument("--backend", default="", choices=["", "auto", "cli", "openapi", "archive", "local"])
    p_wc.add_argument("--cli-path", default="")
    p_wc.add_argument("--domain", default="")
    p_wc.add_argument("--corpid", default="")
    p_wc.add_argument("--corpsecret", default="")
    p_wc.add_argument("--access-token", default="")
    p_wc.add_argument("--wedrive-space-id", action="append", default=[], help="WeDrive space_id to index (repeatable)")
    p_wc.add_argument("--wxwork-dir", default="")
    p_wc.add_argument("--account-id", default="")
    p_wc.add_argument("--archive-dir", default="")
    p_wc.add_argument("--download-dir", default="")
    p_wc.set_defaults(func=cmd_wecom)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
