"""Shim forwarding wechat_core.voice_engine imports to shared UnifiedVoiceTranscriber."""

from core.voice_engine import UnifiedVoiceTranscriber as LocalVoiceTranscriber

__all__ = ["LocalVoiceTranscriber"]
