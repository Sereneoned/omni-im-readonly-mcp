"""Comprehensive unit, security, mock E2E, and MCP stdio tests for Omni IM Readonly MCP."""

from __future__ import annotations

import http.server
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
import zipfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_DIR = REPO_ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from adapters.base import ReadOnlyViolationError  # noqa: E402
from adapters.feishu_adapter import FeishuAdapter  # noqa: E402
from adapters.qq_adapter import QQAdapter  # noqa: E402
from adapters.wecom_adapter import WeComAdapter  # noqa: E402
from core.file_reader import read_local_file  # noqa: E402
from core.models import PLATFORMS, parse_period_or_range  # noqa: E402
from core.voice_engine import UnifiedVoiceTranscriber  # noqa: E402
from mcp_server import OmniIMMCPServer, _tool_definitions  # noqa: E402


def _make_mock_cli(tmp_dir: Path, name: str, script_body: str) -> str:
    """Create a cross-platform runnable mock CLI script (.cmd on Windows, sh on POSIX)."""
    py_script = tmp_dir / f"{name}_impl.py"
    py_script.write_text(script_body, encoding="utf-8")
    if os.name == "nt":
        wrapper = tmp_dir / f"{name}.cmd"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n', encoding="utf-8")
        return str(wrapper)
    wrapper = tmp_dir / name
    wrapper.write_text(f'#!/usr/bin/env sh\nexec "{sys.executable}" "{py_script}" "$@"\n', encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return str(wrapper)


class _OneBotMockHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        action = self.path.strip("/")
        if action == "get_login_info":
            data: Any = {"user_id": 10001, "nickname": "PersonalUser"}
        elif action == "get_friend_list":
            data = [{"user_id": 20002, "nickname": "Alice", "remark": "Alice-Dev"}]
        elif action == "get_group_list":
            data = [{"group_id": 888888, "group_name": "Project Alpha", "member_count": 5}]
        elif action == "get_group_member_list":
            data = [
                {"user_id": 10001, "nickname": "PersonalUser", "card": "Me", "role": "owner"},
                {"user_id": 20002, "nickname": "Alice", "card": "Alice", "role": "member"},
            ]
        elif action == "get_group_msg_history":
            data = {
                "messages": [
                    {
                        "message_id": 501,
                        "time": 1764000100,
                        "sender": {"user_id": 20002, "nickname": "Alice", "card": "Alice"},
                        "message": [
                            {"type": "text", "data": {"text": "Quarterly budget PDF uploaded "}},
                            {"type": "at", "data": {"qq": "10001", "name": "Me"}},
                        ],
                    },
                    {
                        "message_id": 502,
                        "time": 1764000200,
                        "sender": {"user_id": 10001, "nickname": "PersonalUser"},
                        "message": [{"type": "file", "data": {"file": "budget_2026.pdf", "file_id": "f1"}}],
                    },
                ]
            }
        elif action == "get_group_root_files":
            data = {"files": [{"file_name": "budget_2026.pdf", "file_size": 102400}]}
        elif action == "get_forward_msg":
            data = {"messages": [{"sender": {"nickname": "Alice"}, "content": "Forwarded note"}]}
        else:
            self.send_response(404)
            self.end_headers()
            return

        payload = json.dumps({"status": "ok", "retcode": 0, "data": data}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _FeishuOpenAPIMockHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.headers.get("Authorization") != "Bearer test_user_tok":
            self.send_response(401)
            self.end_headers()
            return
        if self.path.startswith("/open-apis/im/v1/chats/oc_123/members"):
            data: Any = {"items": [{"member_id": "ou_1", "name": "Bob"}]}
        elif self.path.startswith("/open-apis/im/v1/chats"):
            data = {"items": [{"chat_id": "oc_123", "name": "Personal Notes Group", "chat_mode": "group"}]}
        elif self.path.startswith("/open-apis/im/v1/messages"):
            data = {
                "items": [
                    {
                        "message_id": "om_999",
                        "chat_id": "oc_123",
                        "msg_type": "text",
                        "create_time": "1764000500000",
                        "sender": {"id": "ou_1", "name": "Bob"},
                        "body": {"content": json.dumps({"text": "Feishu budget milestone confirmed"})},
                    }
                ]
            }
        elif self.path.startswith("/open-apis/docx/v1/documents/doxcnABC/raw_content"):
            data = {"content": "# Personal Roadmap\nAll milestones on track."}
        elif self.path.startswith("/open-apis/drive/v1/files"):
            data = {"files": [{"token": "doxcnABC", "name": "Personal Roadmap", "type": "docx", "url": "https://feishu.cn/docx/doxcnABC"}]}
        elif self.path.startswith("/open-apis/wiki/v2/spaces"):
            data = {"items": [{"space_id": "sp_1", "name": "My Personal Wiki"}]}
        else:
            self.send_response(404)
            self.end_headers()
            return

        payload = json.dumps({"code": 0, "msg": "ok", "data": data}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _WeComOpenAPIMockHandler(http.server.BaseHTTPRequestHandler):
    def _send_json(self, obj: dict[str, Any], status: int = 200) -> None:
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/cgi-bin/gettoken"):
            self._send_json({"errcode": 0, "errmsg": "ok", "access_token": "wecom_tok_123", "expires_in": 7200})
            return
        if "access_token=wecom_tok_123" not in self.path:
            self._send_json({"errcode": 40014, "errmsg": "invalid access_token"})
            return
        if self.path.startswith("/cgi-bin/department/simplelist"):
            self._send_json({"errcode": 0, "errmsg": "ok", "department_id": [{"id": 1, "parentid": 0}]})
        elif self.path.startswith("/cgi-bin/user/simplelist"):
            self._send_json({"errcode": 0, "errmsg": "ok", "userlist": [{"userid": "u_alice", "name": "Alice"}]})
        elif self.path.startswith("/cgi-bin/appchat/get"):
            self._send_json({"errcode": 0, "errmsg": "ok", "chat_info": {"chatid": "app_1", "name": "AppGroup", "owner": "u_alice", "userlist": ["u_alice", "u_bob"]}})
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _ = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        if "access_token=wecom_tok_123" not in self.path:
            self._send_json({"errcode": 40014, "errmsg": "invalid access_token"})
            return
        if self.path.startswith("/cgi-bin/externalcontact/groupchat/list"):
            self._send_json({"errcode": 0, "errmsg": "ok", "group_chat_list": [{"chat_id": "wr_cust_1", "status": 0}]})
        elif self.path.startswith("/cgi-bin/externalcontact/groupchat/get"):
            self._send_json({
                "errcode": 0,
                "errmsg": "ok",
                "group_chat": {
                    "chat_id": "wr_cust_1",
                    "name": "VIP Customer Group",
                    "owner": "u_alice",
                    "member_list": [
                        {"userid": "u_alice", "name": "Alice", "type": 1},
                        {"userid": "wm_ext_1", "name": "ClientBob", "type": 2},
                    ],
                },
            })
        elif self.path.startswith("/cgi-bin/wedrive/file_list"):
            self._send_json({
                "errcode": 0,
                "errmsg": "ok",
                "file_list": {
                    "item": [
                        {
                            "fileid": "doc_we_1",
                            "file_name": "Q4 Launch Plan",
                            "file_type": 3,
                            "url": "https://doc.weixin.qq.com/doc/doc_we_1",
                            "mtime": 1764001000,
                        },
                        {
                            "fileid": "bin_we_2",
                            "file_name": "DesignDeck.pdf",
                            "file_type": 2,
                            "mtime": 1764001100,
                        },
                    ]
                },
            })
        elif self.path.startswith("/cgi-bin/wedoc/document/get"):
            self._send_json({
                "errcode": 0,
                "errmsg": "ok",
                "document": {
                    "title": "Q4 Launch Plan",
                    "body": {
                        "children": [
                            {"paragraph": {"elements": [{"text_run": {"content": "Milestone 1: WeCom 4-in-1 shipped."}}]}}
                        ]
                    },
                },
            })
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class TestOmniIMReadonly(unittest.TestCase):
    def test_mcp_schema_is_strictly_readonly(self) -> None:
        self.assertEqual(PLATFORMS, ("wechat", "qq", "feishu", "wecom"))
        tools = _tool_definitions()
        self.assertEqual(len(tools), 14)
        forbidden = ("send", "delete", "write", "create", "update", "reply", "remove", "post")
        for t in tools:
            name = t["name"].lower()
            for word in forbidden:
                self.assertNotIn(word, name, f"Tool {name} must not look mutating")
            ann = t.get("annotations", {})
            self.assertTrue(ann.get("readOnlyHint"), f"Tool {name} missing readOnlyHint=True")
            self.assertFalse(ann.get("destructiveHint"), f"Tool {name} must have destructiveHint=False")
            plat_prop = t.get("inputSchema", {}).get("properties", {}).get("platform", {})
            if "enum" in plat_prop:
                self.assertIn("wecom", plat_prop["enum"], f"Tool {name} platform enum missing wecom")

    def test_readonly_guardrails_reject_all_write_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            voice = UnifiedVoiceTranscriber(state)

            qq = QQAdapter({"enabled": True, "onebot_url": "http://127.0.0.1:9"}, state, voice)
            with self.assertRaises(ReadOnlyViolationError):
                qq.call_onebot("send_group_msg", {"group_id": 1, "message": "nope"})
            with self.assertRaises(ReadOnlyViolationError):
                qq.call_onebot("delete_msg", {"message_id": 1})

            fs = FeishuAdapter({"enabled": True}, state, voice)
            with self.assertRaises(ReadOnlyViolationError):
                fs.run_lark_cli("im", "+messages-send", ["--chat-id", "oc_1", "--text", "nope"])
            with self.assertRaises(ReadOnlyViolationError):
                fs.run_lark_cli("api", "POST", ["/open-apis/im/v1/messages"])
            with self.assertRaises(ReadOnlyViolationError):
                fs.run_lark_cli("docs", "+create", ["--title", "nope"])

            wc = WeComAdapter({"enabled": True, "access_token": "tok"}, state, voice)
            with self.assertRaises(ReadOnlyViolationError):
                wc.run_wecom_cli(("message", "send"), ["--text", "nope"])
            with self.assertRaises(ReadOnlyViolationError):
                wc.run_wecom_cli(("doc", "delete"), ["--docid", "d1"])
            with self.assertRaises(ReadOnlyViolationError):
                wc.run_wecom_cli(("disk", "upload"), ["--file", "a.txt"])
            with self.assertRaises(ReadOnlyViolationError):
                wc.run_wecom_cli(("mail", "send"), ["--to", "a@b.com"])
            with self.assertRaises(ReadOnlyViolationError):
                wc.run_wecom_cli(("doc", "list"), ["delete"])
            with self.assertRaises(ReadOnlyViolationError):
                wc.openapi_call("/cgi-bin/message/send", json_body={"touser": "@all"})
            with self.assertRaises(ReadOnlyViolationError):
                wc.openapi_call("/cgi-bin/wedoc/create_doc", json_body={"doc_name": "nope"})
            with self.assertRaises(ReadOnlyViolationError):
                wc.openapi_call("/cgi-bin/wedrive/file_delete", json_body={"fileid": ["f1"]})

    def test_qq_onebot_local_files_and_archive(self) -> None:
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OneBotMockHandler)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                state = root / "state"
                voice = UnifiedVoiceTranscriber(state)

                # Create fake NTQQ local File / Pic folders + offline JSON archive
                tencent = root / "Tencent Files"
                file_dir = tencent / "123456" / "nt_qq" / "nt_data" / "File"
                pic_dir = tencent / "123456" / "nt_qq" / "nt_data" / "Pic"
                file_dir.mkdir(parents=True)
                pic_dir.mkdir(parents=True)
                (file_dir / "notes.txt").write_text("QQ local design spec content", encoding="utf-8")
                (pic_dir / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

                archive_dir = root / "archives"
                archive_dir.mkdir()
                (archive_dir / "old_chat.json").write_text(
                    json.dumps({
                        "chat": {"id": "old1", "name": "Old Archive", "is_group": False},
                        "messages": [{"id": 1, "sender": "OldFriend", "content": "Archived budget memo", "timestamp": 1763900000}],
                    }),
                    encoding="utf-8",
                )

                qq = QQAdapter(
                    {
                        "enabled": True,
                        "onebot_url": f"http://127.0.0.1:{port}",
                        "tencent_files_dir": str(tencent),
                        "archive_dir": str(archive_dir),
                    },
                    state,
                    voice,
                )
                st = qq.status(refresh=True)
                self.assertTrue(st["onebot_connected"])
                self.assertEqual(st["mode"], "onebot11+local_ntqq")
                self.assertEqual(st["local_uins"], ["123456"])

                sessions = qq.list_sessions(limit=20)
                ids = {s["chat_id"] for s in sessions}
                self.assertIn("group:888888", ids)
                self.assertIn("private:20002", ids)
                self.assertIn("archive:old1", ids)

                hist = qq.get_messages("Project Alpha")
                self.assertEqual(len(hist["messages"]), 2)
                self.assertIn("Quarterly budget PDF", hist["messages"][1]["content"])

                hits = qq.search_messages("budget")
                self.assertGreaterEqual(len(hits), 2)

                members = qq.get_group_members("group:888888")
                self.assertEqual(members["member_count"], 2)

                gfiles = qq.platform_extra("group_files", chat="group:888888")
                self.assertEqual(gfiles["result"]["files"][0]["file_name"], "budget_2026.pdf")

                fwd = qq.platform_extra("forward_msg", query="fwd_1")
                self.assertEqual(fwd["result"]["messages"][0]["content"], "Forwarded note")

                local_files = qq.list_files(extension="txt")
                self.assertEqual(len(local_files), 1)
                self.assertEqual(local_files[0]["name"], "notes.txt")

                imgs = qq.get_images(limit=3)
                self.assertEqual(len(imgs["images"]), 1)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_feishu_openapi_and_mock_cli(self) -> None:
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FeishuOpenAPIMockHandler)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                state = root / "state"
                voice = UnifiedVoiceTranscriber(state)

                # 1. Direct OpenAPI backend
                fs_api = FeishuAdapter(
                    {
                        "enabled": True,
                        "backend": "openapi",
                        "domain": f"http://127.0.0.1:{port}",
                        "user_access_token": "test_user_tok",
                    },
                    state,
                    voice,
                )
                self.assertTrue(fs_api.status()["ready"])
                chats = fs_api.list_sessions()
                self.assertEqual(chats[0]["chat_id"], "oc_123")
                msgs = fs_api.get_messages("oc_123")
                self.assertIn("Feishu budget milestone confirmed", msgs["messages"][0]["content"])
                docs = fs_api.list_docs()
                self.assertEqual(docs[0]["doc_id"], "doxcnABC")
                doc_text = fs_api.read_doc("https://feishu.cn/docx/doxcnABC")
                self.assertTrue(doc_text["ok"])
                self.assertIn("Personal Roadmap", doc_text["text"])
                wiki = fs_api.platform_extra("wiki_spaces")
                self.assertEqual(wiki["result"]["items"][0]["space_id"], "sp_1")

                # 2. Mock lark-cli backend
                cli_path = _make_mock_cli(
                    root,
                    "mock_lark_cli",
                    """
import json, sys
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print(json.dumps({"authenticated": True, "user": "me"}))
elif args[:2] in (["im", "+chat-list"], ["im", "+chat-search"]):
    print(json.dumps({"items": [{"chat_id": "oc_cli_1", "name": "CLI Chat", "chat_mode": "group"}]}))
elif args[:2] == ["im", "+messages-search"]:
    print(json.dumps({"items": [{"message_id": "om_cli", "chat_id": "oc_cli_1", "msg_type": "text", "create_time": "1764000900000", "body": {"content": "{\\"text\\": \\"CLI budget hit\\"}"}}]}))
elif args[:2] == ["docs", "+fetch"]:
    print(json.dumps({"ok": True, "data": {"document": {"content": "<title>CLI Doc</title>\\n\\n# From lark-cli"}}}))
""",
                )
                fs_cli = FeishuAdapter(
                    {"enabled": True, "backend": "cli", "cli_path": cli_path},
                    state,
                    voice,
                )
                self.assertTrue(fs_cli.status()["ready"])
                self.assertEqual(fs_cli.list_sessions()[0]["chat_id"], "oc_cli_1")
                self.assertIn("CLI budget hit", fs_cli.search_messages("budget")[0]["content"])
                doc_out = fs_cli.read_doc("dox1")
                self.assertEqual(doc_out["title"], "CLI Doc")
                self.assertTrue(doc_out["text"].startswith("# From lark-cli"))
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_wecom_openapi_mock_cli_local_wxwork_and_msgaudit_archive(self) -> None:
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _WeComOpenAPIMockHandler)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                state = root / "state"
                voice = UnifiedVoiceTranscriber(state)

                # Prepare fake local WXWork directory + WeDrive + extensionless PNG + MsgAudit JSONL
                wxwork = root / "WXWork"
                acct = wxwork / "1688850000000001"
                (acct / "Cache" / "File").mkdir(parents=True)
                (acct / "Cache" / "Image").mkdir(parents=True)
                (acct / "Cache" / "Voice").mkdir(parents=True)
                (acct / "WeDrive" / "Team").mkdir(parents=True)
                (acct / "WeDrive" / ".Temp").mkdir(parents=True)

                (acct / "Cache" / "File" / "weekly_report.txt").write_text("WeCom local report", encoding="utf-8")
                (acct / "WeDrive" / "Team" / "roadmap.txt").write_text("WeDrive synced roadmap", encoding="utf-8")
                (acct / "WeDrive" / ".Temp" / "hidden.txt").write_text("should be ignored", encoding="utf-8")
                (acct / "Cache" / "Image" / "chart.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 160)
                (acct / "Cache" / "Image" / "raw_png_blob").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 160)

                arc_dir = root / "msgaudit"
                arc_dir.mkdir()
                msgaudit_rows = [
                    {
                        "msgid": "m1",
                        "from": "u_alice",
                        "sender_name": "Alice",
                        "roomid": "wr_eng_1",
                        "room_name": "Engineering Sync",
                        "msgtime": 1764001000000,
                        "msgtype": "text",
                        "text": {"content": "Kickoff budget review"},
                    },
                    {
                        "msgid": "m2",
                        "from": "u_bob",
                        "sender_name": "Bob",
                        "roomid": "wr_eng_1",
                        "room_name": "Engineering Sync",
                        "msgtime": 1764001060000,
                        "msgtype": "docmsg",
                        "doc": {"title": "Q4 Launch Plan", "link_url": "https://doc.weixin.qq.com/doc/doc_we_1"},
                    },
                    {
                        "msgid": "m3",
                        "from": "u_alice",
                        "sender_name": "Alice",
                        "roomid": "wr_eng_1",
                        "room_name": "Engineering Sync",
                        "msgtime": 1764001120000,
                        "msgtype": "mixed",
                        "mixed": {"item": [{"type": "text", "content": json.dumps({"content": "All budget items approved"})}]},
                    },
                ]
                (arc_dir / "audit.jsonl").write_text(
                    "\n".join(json.dumps(r, ensure_ascii=False) for r in msgaudit_rows) + "\n",
                    encoding="utf-8",
                )

                # 1. OpenAPI + Local WXWork + MsgAudit archive
                wc_api = WeComAdapter(
                    {
                        "enabled": True,
                        "backend": "openapi",
                        "domain": f"http://127.0.0.1:{port}",
                        "corpid": "ww_test",
                        "corpsecret": "sec_test",
                        "wedrive_space_ids": ["sp_main"],
                        "wxwork_dir": str(wxwork),
                        "archive_dir": str(arc_dir),
                    },
                    state,
                    voice,
                )
                st = wc_api.status(refresh=True)
                self.assertTrue(st["ready"])
                self.assertTrue(st["openapi_ready"])
                self.assertEqual(st["local_accounts"], ["1688850000000001"])
                self.assertEqual(st["archive_chats_loaded"], 1)

                sessions = wc_api.list_sessions(limit=20)
                s_ids = {s["chat_id"] for s in sessions}
                self.assertIn("wr_cust_1", s_ids)
                self.assertIn("archive:wr_eng_1", s_ids)

                members = wc_api.get_group_members("wr_cust_1")
                self.assertEqual(members["member_count"], 2)
                self.assertEqual(members["members"][0]["role"], "owner")

                arc_msgs = wc_api.get_messages("Engineering Sync")
                self.assertEqual(len(arc_msgs["messages"]), 3)
                self.assertIn("All budget items approved", arc_msgs["messages"][0]["content"])

                ctx = wc_api.get_context("archive:wr_eng_1", "m2", before=1, after=1)
                self.assertEqual([m["message_id"] for m in ctx["messages"]], ["m1", "m2", "m3"])

                arc_hits = wc_api.search_messages("budget")
                self.assertEqual(len(arc_hits), 2)

                arc_members = wc_api.get_group_members("archive:wr_eng_1")
                self.assertEqual(arc_members["member_count"], 2)

                docs = wc_api.list_docs()
                self.assertEqual(len(docs), 1)
                self.assertEqual(docs[0]["doc_id"], "doc_we_1")

                doc_res = wc_api.read_doc("https://doc.weixin.qq.com/doc/doc_we_1")
                self.assertTrue(doc_res["ok"])
                self.assertEqual(doc_res["title"], "Q4 Launch Plan")
                self.assertIn("WeCom 4-in-1 shipped", doc_res["text"])

                contacts = wc_api.platform_extra("contacts", query="alice")
                self.assertEqual(contacts["users"][0]["userid"], "u_alice")

                wd_files = wc_api.platform_extra("wedrive_files")
                self.assertEqual(len(wd_files["files"]), 2)

                local_files = wc_api.list_files()
                local_names = {f["name"] for f in local_files}
                self.assertEqual(local_names, {"weekly_report.txt", "roadmap.txt"})  # .Temp/hidden.txt excluded

                imgs = wc_api.get_images(limit=5)
                self.assertEqual(len(imgs["images"]), 2)
                mat_paths = [Path(im["path"]) for im in imgs["images"]]
                self.assertTrue(any(p.suffix == ".png" and p.name.startswith("wxwork_img_") for p in mat_paths))

                # 2. Mock official `@wecom/cli` (`wecom-cli`) backend
                cli_path = _make_mock_cli(
                    root,
                    "mock_wecom_cli",
                    """
import json, sys
args = sys.argv[1:]
if args[:2] == ["auth", "show"]:
    print("authorized")
elif args[:4] == ["message", "aibot", "sessions", "list"]:
    print(json.dumps({"sessions": [{"chat_id": "wc_cli_1", "name": "WeCom CLI Group", "is_group": True}]}))
elif args[:3] == ["message", "history", "list"]:
    print(json.dumps({"messages": [{"msgid": "mc1", "from": "u1", "msgtime": 1764002000000, "msgtype": "text", "text": {"content": "CLI WeCom budget ok"}}]}))
elif args[:2] == ["message", "search"]:
    print(json.dumps({"messages": [{"msgid": "mc1", "chat_id": "wc_cli_1", "from": "u1", "msgtime": 1764002000000, "msgtype": "text", "text": {"content": "CLI WeCom budget ok"}}]}))
elif args[:2] == ["doc", "list"]:
    print(json.dumps({"docs": [{"docid": "cli_doc_1", "title": "CLI WeDoc"}]}))
elif args[:2] == ["doc", "read"]:
    print(json.dumps({"title": "CLI WeDoc", "markdown": "# CLI WeDoc Body"}))
elif args[:3] == ["contact", "users", "search"]:
    print(json.dumps({"users": [{"userid": "u_cli", "name": "Alice CLI"}]}))
elif args[:2] == ["disk", "list"]:
    print(json.dumps({"files": [{"fileid": "f_cli", "name": "Proposal.docx"}]}))
elif args[:3] == ["calendar", "schedules", "list"]:
    print(json.dumps({"schedules": [{"summary": "Release Review"}]}))
elif args[:2] == ["mail", "search"]:
    print(json.dumps({"mails": [{"subject": "Budget Approval"}]}))
""",
                )
                wc_cli = WeComAdapter(
                    {"enabled": True, "backend": "cli", "cli_path": cli_path, "wxwork_dir": str(root / "empty_wxwork")},
                    state,
                    voice,
                )
                st_cli = wc_cli.status()
                self.assertTrue(st_cli["ready"])
                self.assertTrue(st_cli["cli_authorized"])
                self.assertEqual(wc_cli.list_sessions()[0]["chat_id"], "wc_cli_1")
                self.assertIn("CLI WeCom budget ok", wc_cli.get_messages("wc_cli_1")["messages"][0]["content"])
                self.assertIn("CLI WeCom budget ok", wc_cli.search_messages("budget")[0]["content"])
                self.assertEqual(wc_cli.list_docs()[0]["doc_id"], "cli_doc_1")
                self.assertEqual(wc_cli.read_doc("cli_doc_1")["text"], "# CLI WeDoc Body")
                self.assertEqual(wc_cli.platform_extra("contacts", query="alice")["result"]["users"][0]["userid"], "u_cli")
                self.assertEqual(wc_cli.platform_extra("wedrive_files")["result"]["files"][0]["name"], "Proposal.docx")
                self.assertEqual(wc_cli.platform_extra("calendar")["result"]["schedules"][0]["summary"], "Release Review")
                self.assertEqual(wc_cli.platform_extra("mail", query="budget")["result"]["mails"][0]["subject"], "Budget Approval")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_cross_platform_orchestration_path_guard_and_wav_decode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            outside_secret = root / "outside_secret.txt"
            outside_secret.write_text("TOP_SECRET_OUTSIDE", encoding="utf-8")

            # Prepare QQ local zip file + WeCom WeDrive text file
            tencent = root / "Tencent Files"
            qq_files = tencent / "99999" / "nt_qq" / "nt_data" / "File"
            qq_files.mkdir(parents=True)
            zpath = qq_files / "bundle.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("hello.txt", "Hello from QQ ZIP archive!")

            wxwork = root / "WXWork"
            wecom_wd = wxwork / "1688850000000002" / "WeDrive" / "Specs"
            wecom_wd.mkdir(parents=True)
            (wecom_wd / "wecom_spec.txt").write_text("Hello from WeCom WeDrive!", encoding="utf-8")

            cfg = {
                "wechat": {"enabled": False},
                "qq": {"enabled": True, "onebot_url": "http://127.0.0.1:9", "tencent_files_dir": str(tencent)},
                "feishu": {"enabled": False},
                "wecom": {"enabled": True, "backend": "local", "wxwork_dir": str(wxwork)},
            }
            srv = OmniIMMCPServer(data_dir=state, config=cfg)

            # Cross-platform im_list_files aggregates both QQ and WeCom files
            flist_res = srv._call_tool("im_list_files", {"platform": "all"})
            flist_body = json.loads(flist_res["content"][0]["text"])
            found_names = {f["name"] for f in flist_body["data"]["files"]}
            self.assertEqual(found_names, {"bundle.zip", "wecom_spec.txt"})

            # Allowed file reads succeed on both QQ ZIP and WeCom WeDrive
            res = srv._call_tool("im_read_file", {"path_or_name": "bundle.zip", "zip_member": "hello.txt"})
            body = json.loads(res["content"][0]["text"])
            self.assertIn("UNTRUSTED_IM_DATA", body["_notice"])
            self.assertEqual(body["data"]["text"], "Hello from QQ ZIP archive!")

            wres = srv._call_tool("im_read_file", {"path_or_name": "wecom_spec.txt", "platform": "wecom"})
            wbody = json.loads(wres["content"][0]["text"])
            self.assertEqual(wbody["data"]["text"], "Hello from WeCom WeDrive!")

            # Outside path traversal is strictly blocked
            with self.assertRaises(ValueError):
                srv._call_tool("im_read_file", {"path_or_name": str(outside_secret)})

            # Test pure WAV decode in UnifiedVoiceTranscriber
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 1600)
            samples, dur = srv.voice_engine.decode_audio_bytes_to_samples(buf.getvalue(), sample_rate=16000)
            self.assertEqual(len(samples), 1600)
            self.assertAlmostEqual(dur, 0.1, places=2)

            # Period parser sanity check
            s_ts, e_ts = parse_period_or_range(period="7d")
            self.assertIsNotNone(s_ts)
            self.assertIsNotNone(e_ts)
            self.assertGreater(e_ts, s_ts)

    def test_wechat_hd_image_variant_priority(self) -> None:
        import hashlib
        from PIL import Image
        sys.path.insert(0, str(SERVER_DIR / "adapters" / "wechat_core"))
        import wechat_store as ws

        def _png(w: int, h: int) -> bytes:
            b = io.BytesIO()
            Image.new("RGB", (w, h), (15, 90, 200)).save(b, format="PNG")
            return b.getvalue()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            acct = root / "wxid_test_1234"
            cid = "wxid_peer"
            img_dir = acct / "msg" / "attach" / hashlib.md5(cid.encode()).hexdigest() / "2026-11" / "Img"
            img_dir.mkdir(parents=True)
            (acct / "db_storage").mkdir(parents=True)
            (img_dir / "pic_t.dat").write_bytes(_png(120, 90))
            (img_dir / "pic.dat").write_bytes(_png(800, 600))
            (img_dir / "pic_h.dat").write_bytes(_png(2400, 1800))

            store = ws.WeChatReadonlyStore(data_dir=root / "state", account_dir=str(acct))
            res = store.get_image(chat=cid, limit=3)
            self.assertEqual(res["count"], 1)
            item = res["images"][0]
            self.assertTrue(item["ok"])
            self.assertEqual(item["resolution_tier"], "original_hd")
            self.assertEqual((item["width"], item["height"]), (2400, 1800))
            self.assertEqual(item["available_tiers"], ["original_hd", "standard", "thumbnail"])

    def test_mcp_stdio_end_to_end_both_framings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ)
            env["OMNI_IM_STATE_DIR"] = td
            proc = subprocess.Popen(
                [sys.executable, "-u", str(SERVER_DIR / "mcp_server.py"), "--data-dir", td],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
            assert proc.stdin and proc.stdout and proc.stderr
            try:
                # 1. Newline-delimited initialize
                proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n").encode("utf-8"))
                proc.stdin.flush()
                line = proc.stdout.readline().decode("utf-8")
                init_resp = json.loads(line)
                self.assertEqual(init_resp["result"]["serverInfo"]["name"], "omni-im-readonly")

                # 2. LSP Content-Length tools/list
                req = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).encode("utf-8")
                proc.stdin.write(f"Content-Length: {len(req)}\r\n\r\n".encode("ascii") + req)
                proc.stdin.flush()
                hdr = proc.stdout.readline().decode("ascii").strip()
                self.assertTrue(hdr.lower().startswith("content-length:"))
                nbytes = int(hdr.split(":", 1)[1].strip())
                proc.stdout.readline()  # blank line
                tools_resp = json.loads(proc.stdout.read(nbytes).decode("utf-8"))
                self.assertEqual(len(tools_resp["result"]["tools"]), 14)
            finally:
                proc.stdin.close()
                proc.wait(timeout=5)
                proc.stdout.close()
                proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
