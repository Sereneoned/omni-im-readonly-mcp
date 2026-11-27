"""Base adapter contract and read-only guardrails for Omni IM Readonly MCP."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


class ReadOnlyViolationError(PermissionError):
    """Raised whenever any write/mutating action or command is attempted."""


class BaseIMAdapter(ABC):
    """Strict read-only interface implemented by all four IM platform adapters."""

    platform: str = ""

    def __init__(self, config: dict[str, Any], state_dir: Path, voice_engine: Any) -> None:
        self.config = config
        self.state_dir = state_dir
        self.voice_engine = voice_engine

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("enabled", True))

    @abstractmethod
    def status(self, *, refresh: bool = False) -> dict[str, Any]:
        """Return health, active mode, capabilities, and personal setup guidance."""

    def list_sessions(
        self,
        *,
        limit: int = 30,
        query: str = "",
        unread_only: bool = False,
        groups_only: bool = False,
    ) -> list[dict[str, Any]]:
        return []

    def resolve_chat(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        return []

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
        return {
            "platform": self.platform,
            "chat": chat,
            "messages": [],
            "hint": f"Live message history is not configured for {self.platform}. Check im_status().",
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
        return []

    def get_context(
        self,
        chat: str,
        message_id: str,
        *,
        before: int = 10,
        after: int = 10,
    ) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "chat": chat,
            "message_id": message_id,
            "messages": [],
            "hint": f"Surrounding context lookup is not available for current {self.platform} backend.",
        }

    def get_group_members(self, chat: str) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "chat": chat,
            "members": [],
            "hint": f"Group roster lookup is not available for current {self.platform} backend.",
        }

    def allowed_file_roots(self) -> list[Path]:
        return []

    def list_files(
        self,
        *,
        query: str = "",
        extension: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        return []

    def resolve_file_path(self, path_or_name: str) -> Path | None:
        return None

    def get_images(
        self,
        *,
        chat: str = "",
        media_id: str = "",
        path: str = "",
        limit: int = 5,
    ) -> dict[str, Any]:
        return {"platform": self.platform, "images": []}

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
        return {"platform": self.platform, "transcriptions": []}

    def list_docs(self, *, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        return []

    def read_doc(
        self,
        doc_id_or_url: str,
        *,
        offset_chars: int = 0,
        max_chars: int = 40_000,
    ) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "ok": False,
            "error": f"Cloud doc reading is not configured for {self.platform}.",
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
        raise ValueError(f"Unsupported feature '{feature}' for platform '{self.platform}'")
