#!/usr/bin/env python3
"""One-click installer for Omni IM Readonly MCP & Antigravity plugin."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

PLUGIN_DIR_NAME = "omni-im-readonly"
SENSEVOICE_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2"
)
SENSEVOICE_DIR_NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_target_dir() -> Path:
    return Path.home() / ".gemini" / "config" / "plugins" / PLUGIN_DIR_NAME


def default_asr_dir() -> Path:
    return Path.home() / ".omni-im-readonly-mcp" / "asr_models"


def _ignore_pycache(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n == "__pycache__" or n.endswith(".pyc") or n.endswith(".pyo")}


def install_dependencies(python_exe: str, dry_run: bool = False) -> None:
    req = repo_root() / "requirements.txt"
    cmd = [python_exe, "-m", "pip", "install", "-r", str(req)]
    print(f"Installing dependencies: {' '.join(cmd)}")
    if dry_run:
        return
    subprocess.run(cmd, check=True)


def download_asr_model(asr_root: Path, dry_run: bool = False) -> None:
    # Reuse existing SenseVoiceSmall model from wechat-readonly if already present
    for root in (asr_root, Path.home() / ".wechat-readonly-mcp" / "asr_models"):
        cand = root / SENSEVOICE_DIR_NAME
        if (cand / "model.int8.onnx").is_file() and (cand / "tokens.txt").is_file():
            print(f"SenseVoiceSmall int8 model already available at: {cand}")
            return
    print(f"Downloading SenseVoiceSmall int8 (~160 MB) to: {asr_root}")
    if dry_run:
        print(f"[dry-run] Would fetch {SENSEVOICE_URL}")
        return
    asr_root.mkdir(parents=True, exist_ok=True)
    archive = asr_root / "sense-voice-int8.tar.bz2"
    try:
        urllib.request.urlretrieve(SENSEVOICE_URL, archive)
        with tarfile.open(archive, "r:bz2") as tf:
            tf.extractall(asr_root)
        print(f"Extracted ASR model to: {asr_root / SENSEVOICE_DIR_NAME}")
    finally:
        if archive.exists():
            archive.unlink()


def install(
    target: Path,
    python_exe: str,
    *,
    with_deps: bool = False,
    with_asr: bool = False,
    dry_run: bool = False,
) -> None:
    src = repo_root()
    print(f"Source repository : {src}")
    print(f"Target plugin dir : {target}")
    print(f"Python executable : {python_exe}")

    if with_deps:
        install_dependencies(python_exe, dry_run=dry_run)
    if with_asr:
        download_asr_model(default_asr_dir(), dry_run=dry_run)

    if dry_run:
        print("[dry-run] Would copy plugin.json, assets/, rules/, skills/, server/, scripts/auth_helper.py, README*, LICENSE")
        print("[dry-run] Would write mcp_config.json with current Python path")
        return

    target.mkdir(parents=True, exist_ok=True)
    for fname in ("plugin.json", "README.md", "README.zh-CN.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        fp = src / fname
        if fp.is_file():
            shutil.copy2(fp, target / fname)

    for dname in ("assets", "rules", "skills", "server", "scripts"):
        sdir = src / dname
        if sdir.is_dir():
            shutil.copytree(sdir, target / dname, ignore=_ignore_pycache, dirs_exist_ok=True)

    mcp_cfg = {
        "mcpServers": {
            "reader": {
                "command": python_exe,
                "args": [
                    "-u",
                    "${PLUGIN_ROOT}/server/mcp_server.py",
                    "--data-dir",
                    "${PLUGIN_DATA}",
                ],
            }
        }
    }
    (target / "mcp_config.json").write_text(
        json.dumps(mcp_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("\nInstalled Omni IM Readonly (4-in-1: WeChat + QQ + Feishu + WeCom) successfully!")
    print("Next steps:")
    print("  1. Check live status of all 4 platforms: python scripts/auth_helper.py status")
    print("  2. Optional auth setup (Feishu / WeCom / QQ): python scripts/auth_helper.py --help")
    print("  3. Reload Antigravity (or RefreshMcpServers) so omni-im-readonly_reader is active.")


def uninstall(target: Path, dry_run: bool = False) -> None:
    if not target.exists():
        print(f"Nothing to uninstall; directory does not exist: {target}")
        return
    if dry_run:
        print(f"[dry-run] Would remove {target}")
        return
    shutil.rmtree(target)
    print(f"Uninstalled plugin directory: {target}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Install Omni IM Readonly MCP & Antigravity plugin")
    parser.add_argument("--target", default="", help="Override plugin destination directory")
    parser.add_argument("--python", default=sys.executable, help="Python executable for mcp_config.json")
    parser.add_argument("--with-deps", action="store_true", help="Run pip install -r requirements.txt")
    parser.add_argument("--with-asr", action="store_true", help="Download SenseVoiceSmall int8 offline ASR model (~160 MB)")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without modifying files")
    parser.add_argument("--uninstall", action="store_true", help="Remove installed plugin directory")
    args = parser.parse_args()

    target = Path(args.target).expanduser().resolve() if args.target.strip() else default_target_dir()
    if args.uninstall:
        uninstall(target, dry_run=args.dry_run)
    else:
        install(target, python_exe=args.python, with_deps=args.with_deps, with_asr=args.with_asr, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
