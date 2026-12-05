"""Personal configuration management and local IM environment auto-discovery."""

from __future__ import annotations

import copy
import json
import os
import shutil
from pathlib import Path
from typing import Any


DEFAULT_CONFIG: dict[str, Any] = {
    "wechat": {
        "enabled": True,
        "account_dir": "",
        "state_dir": "",
    },
    "qq": {
        "enabled": True,
        "onebot_url": "http://127.0.0.1:3000",
        "onebot_token": "",
        "uin": "",
        "tencent_files_dir": "",
        "archive_dir": "",
    },
    "feishu": {
        "enabled": True,
        "backend": "auto",  # auto | cli | openapi | local
        "cli_path": "",
        "cli_profile": "",
        "domain": "https://open.feishu.cn",
        "app_id": "",
        "app_secret": "",
        "user_access_token": "",
        "token_file": "",
        "local_download_dirs": [],
    },
    "wecom": {
        "enabled": True,
        "backend": "auto",  # auto | cli | openapi | archive | local
        "cli_path": "",
        "domain": "https://qyapi.weixin.qq.com",
        "corpid": "",
        "corpsecret": "",
        "access_token": "",
        "token_file": "",
        "wedrive_space_ids": [],
        "wxwork_dir": "",
        "account_id": "",
        "archive_dir": "",
        "local_download_dirs": [],
    },
}


def default_state_dir() -> Path:
    env_dir = os.environ.get("OMNI_IM_STATE_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".omni-im-readonly-mcp"


def default_config_path(state_dir: Path | None = None) -> Path:
    env_cfg = os.environ.get("OMNI_IM_CONFIG", "").strip()
    if env_cfg:
        return Path(env_cfg).expanduser()
    return (state_dir or default_state_dir()) / "config.json"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(state_dir: Path | None = None) -> dict[str, Any]:
    """Load personal config merged with defaults, global fallback, and environment overrides."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    candidates: list[Path] = [default_state_dir() / "config.json"]
    primary_path = default_config_path(state_dir)
    if primary_path not in candidates:
        candidates.append(primary_path)
    for cfg_path in candidates:
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg = _deep_merge(cfg, loaded)
            except Exception:
                pass

    # Environment variable overrides (convenient for CI, MCP env blocks, or quick switches)
    env_map = [
        (("wechat", "account_dir"), "OMNI_WECHAT_ACCOUNT_DIR"),
        (("qq", "onebot_url"), "OMNI_QQ_ONEBOT_URL"),
        (("qq", "onebot_token"), "OMNI_QQ_ONEBOT_TOKEN"),
        (("qq", "uin"), "OMNI_QQ_UIN"),
        (("qq", "tencent_files_dir"), "OMNI_QQ_TENCENT_DIR"),
        (("qq", "archive_dir"), "OMNI_QQ_ARCHIVE_DIR"),
        (("feishu", "backend"), "OMNI_FEISHU_BACKEND"),
        (("feishu", "cli_path"), "OMNI_FEISHU_CLI"),
        (("feishu", "cli_profile"), "OMNI_FEISHU_PROFILE"),
        (("feishu", "domain"), "OMNI_FEISHU_DOMAIN"),
        (("feishu", "app_id"), "OMNI_FEISHU_APP_ID"),
        (("feishu", "app_secret"), "OMNI_FEISHU_APP_SECRET"),
        (("feishu", "user_access_token"), "OMNI_FEISHU_USER_TOKEN"),
        (("wecom", "backend"), "OMNI_WECOM_BACKEND"),
        (("wecom", "cli_path"), "OMNI_WECOM_CLI"),
        (("wecom", "domain"), "OMNI_WECOM_DOMAIN"),
        (("wecom", "corpid"), "OMNI_WECOM_CORPID"),
        (("wecom", "corpsecret"), "OMNI_WECOM_CORPSECRET"),
        (("wecom", "access_token"), "OMNI_WECOM_ACCESS_TOKEN"),
        (("wecom", "wxwork_dir"), "OMNI_WECOM_WXWORK_DIR"),
        (("wecom", "account_id"), "OMNI_WECOM_ACCOUNT_ID"),
        (("wecom", "archive_dir"), "OMNI_WECOM_ARCHIVE_DIR"),
    ]
    for (section, key), env_name in env_map:
        val = os.environ.get(env_name, "").strip()
        if val:
            cfg[section][key] = val

    return cfg


def save_config(cfg: dict[str, Any], state_dir: Path | None = None) -> Path:
    cfg_path = default_config_path(state_dir)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, cfg_path)
    try:
        os.chmod(cfg_path, 0o600)
    except OSError:
        pass
    return cfg_path


def find_executable(configured: str, candidates: tuple[str, ...]) -> str:
    if configured:
        p = Path(configured).expanduser()
        if p.is_file():
            return str(p)
        found = shutil.which(configured)
        if found:
            return found
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found

    # Fallback scan for common user-level npm / CLI bin folders not always present in GUI MCP PATH
    extra_dirs: list[Path] = []
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        if appdata:
            extra_dirs.append(Path(appdata) / "npm")
        if localappdata:
            progs = Path(localappdata) / "Programs"
            if progs.is_dir():
                for child in progs.iterdir():
                    if child.is_dir():
                        extra_dirs.append(child)
                        for sub in child.glob("node-*"):
                            if sub.is_dir():
                                extra_dirs.append(sub)
        extra_dirs.append(Path.home() / ".local" / "bin")
    else:
        extra_dirs.extend([
            Path.home() / ".local" / "bin",
            Path.home() / ".npm-global" / "bin",
            Path("/usr/local/bin"),
            Path("/opt/homebrew/bin"),
        ])

    for d in extra_dirs:
        if not d.is_dir():
            continue
        for name in candidates:
            cand = d / name
            if cand.is_file():
                return str(cand)
    return ""


def discover_tencent_files_dir(configured: str = "") -> Path | None:
    if configured:
        p = Path(configured).expanduser()
        if p.is_dir():
            return p
    home = Path.home()
    candidates = [
        home / "Documents" / "Tencent Files",
        home / "OneDrive" / "Documents" / "Tencent Files",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    return None


def discover_feishu_download_dirs(configured: list[str] | None = None) -> list[Path]:
    roots: list[Path] = []
    for raw in configured or []:
        if raw:
            p = Path(raw).expanduser()
            if p.is_dir() and p not in roots:
                roots.append(p)
    home = Path.home()
    for cand in (
        home / "Documents" / "Feishu",
        home / "Documents" / "Lark",
        home / "Downloads" / "Feishu",
        home / "Downloads" / "Lark",
    ):
        if cand.is_dir() and cand not in roots:
            roots.append(cand)
    return roots


def discover_wxwork_root(configured: str = "") -> Path | None:
    """Auto-discover local WeCom (企业微信 / WXWork) desktop data directory on Windows & macOS."""
    if configured:
        p = Path(configured).expanduser()
        if p.is_dir():
            return p
    home = Path.home()
    candidates = [
        home / "Documents" / "WXWork",
        home / "OneDrive" / "Documents" / "WXWork",
        home / "Library" / "Containers" / "com.tencent.WeWorkMac" / "Data" / "Documents",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    return None
