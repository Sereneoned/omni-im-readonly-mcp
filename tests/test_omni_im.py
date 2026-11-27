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
from adapters.dingtalk_adapter import DingTalkAdapter  # noqa: E402
from adapters.feishu_adapter import FeishuAdapter  # noqa: E402
from adapters.qq_adapter import QQAdapter  # noqa: E402
from core.file_reader import read_local_file  # noqa: E402
from core.models import parse_period_or_range  # noqa: E402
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


class TestOmniIMReadonly(unittest.TestCase):
    def test_mcp_schema_is_strictly_readonly(self) -> None:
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

            dt = DingTalkAdapter({"enabled": True}, state, voice)
            with self.assertRaises(ReadOnlyViolationError):
                dt.run_dws(["chat", "send-by-bot"], ["--text", "nope"])
            with self.assertRaises(ReadOnlyViolationError):
                dt.run_dws(["doc", "create"], ["--title", "nope"])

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
    print(json.dumps({"title": "CLI Doc", "markdown": "# From lark-cli"}))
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
                self.assertIn("From lark-cli", fs_cli.read_doc("dox1")["text"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_dingtalk_mock_cli_and_local_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            voice = UnifiedVoiceTranscriber(state)

            dt_data = root / "DingTalk"
            sync_dir = dt_data / "abc123_v3" / "DingpanSync"
            img_dir = dt_data / "abc123_v3" / "ImageFiles"
            sync_dir.mkdir(parents=True)
            img_dir.mkdir(parents=True)
            (sync_dir / "report.md").write_text("# DingTalk Weekly Report", encoding="utf-8")
            (img_dir / "board.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 16)

            dws_path = _make_mock_cli(
                root,
                "mock_dws",
                """
import json, sys
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "user": "PersonalDT"}))
elif args[:2] in (["chat", "+recent-conversations"], ["chat", "+chat-list"], ["chat", "list"]):
    print(json.dumps({"conversations": [{"openConversationId": "cid_dt_1", "title": "Personal Team", "unreadCount": 2, "lastActiveTime": 1764001000000}]}))
elif args[:2] == ["chat", "+chat-messages"] or args[:3] == ["chat", "message", "list"]:
    print(json.dumps({"messages": [{"msgId": "dt_m1", "senderNick": "Me", "content": "DingTalk budget ok", "createAt": 1764001000000}]}))
elif args[:2] in (["chat", "+search-msg"], ["chat", "search"]):
    print(json.dumps({"messages": [{"msgId": "dt_m1", "openConversationId": "cid_dt_1", "senderNick": "Me", "content": "DingTalk budget ok", "createAt": 1764001000000}]}))
elif args[:2] in (["doc", "+list"], ["doc", "list"]):
    print(json.dumps({"docs": [{"nodeId": "dn_1", "name": "DT Note"}]}))
elif args[:2] in (["doc", "+fetch"], ["doc", "read"], ["doc", "get"]):
    print(json.dumps({"content": "DingTalk personal note body"}))
elif args[:2] == ["todo", "list"]:
    print(json.dumps({"tasks": [{"id": "t1", "subject": "Finish release"}]}))
""",
            )
            dt = DingTalkAdapter(
                {"enabled": True, "backend": "cli", "cli_path": dws_path, "local_data_dir": str(dt_data)},
                state,
                voice,
            )
            self.assertTrue(dt.status()["ready"])
            self.assertEqual(dt.list_sessions()[0]["chat_id"], "cid_dt_1")
            self.assertIn("DingTalk budget ok", dt.get_messages("cid_dt_1")["messages"][0]["content"])
            self.assertIn("DingTalk budget ok", dt.search_messages("budget")[0]["content"])
            self.assertEqual(dt.list_docs()[0]["doc_id"], "dn_1")
            self.assertIn("personal note body", dt.read_doc("dn_1")["text"])
            self.assertEqual(dt.platform_extra("todos")["result"]["tasks"][0]["id"], "t1")
            self.assertEqual(dt.list_files()[0]["name"], "report.md")
            self.assertEqual(dt.get_images()["images"][0]["name"], "board.jpg")

    def test_cross_platform_orchestration_path_guard_and_wav_decode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state"
            outside_secret = root / "outside_secret.txt"
            outside_secret.write_text("TOP_SECRET_OUTSIDE", encoding="utf-8")

            # Prepare QQ local zip file with nested text
            tencent = root / "Tencent Files"
            qq_files = tencent / "99999" / "nt_qq" / "nt_data" / "File"
            qq_files.mkdir(parents=True)
            zpath = qq_files / "bundle.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("hello.txt", "Hello from QQ ZIP archive!")

            cfg = {
                "wechat": {"enabled": False},
                "qq": {"enabled": True, "onebot_url": "http://127.0.0.1:9", "tencent_files_dir": str(tencent)},
                "feishu": {"enabled": False},
                "dingtalk": {"enabled": False},
            }
            srv = OmniIMMCPServer(data_dir=state, config=cfg)

            # Allowed file read succeeds
            res = srv._call_tool("im_read_file", {"path_or_name": "bundle.zip", "zip_member": "hello.txt"})
            body = json.loads(res["content"][0]["text"])
            self.assertIn("UNTRUSTED_IM_DATA", body["_notice"])
            self.assertEqual(body["data"]["text"], "Hello from QQ ZIP archive!")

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
