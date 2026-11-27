"""Unified offline voice transcription engine (SILK v3 + AMR/OPUS/MP3/WAV -> SenseVoiceSmall)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import threading
import wave
from pathlib import Path
from typing import Any

from core.config import default_state_dir


class UnifiedVoiceTranscriber:
    """Thread-safe offline voice decoder + SenseVoiceSmall ASR with persistent per-namespace cache.

    Supports:
    - Tencent SILK v3 (WeChat `media_0.db` blobs & QQ NT `.amr` files starting with `\\x02#!SILK_V3`)
    - Standard PCM WAV files (pure stdlib `wave` + `numpy`)
    - OPUS, OGG, AMR-NB/WB, MP3, M4A, AAC, FLAC (via PyAV or `ffmpeg` -> 16 kHz mono PCM)
    """

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.cache_dir = state_dir / "voice_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._recognizer: Any = None
        self._mem_cache: dict[str, dict[str, Any]] = {}

    def _find_model_dir(self) -> Path | None:
        # Share ASR models seamlessly across ~/.omni-im-readonly-mcp and ~/.wechat-readonly-mcp
        roots = [
            self.state_dir / "asr_models",
            default_state_dir() / "asr_models",
            Path.home() / ".wechat-readonly-mcp" / "asr_models",
        ]
        seen: set[Path] = set()
        for root in roots:
            if not root.is_dir() or root in seen:
                continue
            seen.add(root)
            for child in sorted(root.iterdir(), reverse=True):
                if child.is_dir() and (child / "tokens.txt").is_file():
                    if (child / "model.int8.onnx").is_file() or (child / "model.onnx").is_file():
                        return child
        return None

    def is_ready(self) -> dict[str, Any]:
        model_dir = self._find_model_dir()
        has_pysilk = False
        has_sherpa = False
        has_av = False
        try:
            import pysilk  # noqa: F401
            has_pysilk = True
        except Exception:
            pass
        try:
            import sherpa_onnx  # noqa: F401
            has_sherpa = True
        except Exception:
            pass
        try:
            import av  # noqa: F401
            has_av = True
        except Exception:
            pass
        ffmpeg_bin = shutil.which("ffmpeg") or ""
        return {
            "ready": bool(model_dir and has_sherpa),
            "silk_ready": bool(model_dir and has_sherpa and has_pysilk),
            "general_audio_ready": bool(model_dir and has_sherpa and (has_av or ffmpeg_bin)),
            "has_pysilk": has_pysilk,
            "has_sherpa_onnx": has_sherpa,
            "has_pyav": has_av,
            "has_ffmpeg": bool(ffmpeg_bin),
            "model_dir": str(model_dir) if model_dir else "",
            "cached_transcriptions": self.cached_entry_count(),
        }

    def _ensure_recognizer(self) -> Any:
        with self._lock:
            if self._recognizer is not None:
                return self._recognizer
            model_dir = self._find_model_dir()
            if not model_dir:
                raise RuntimeError(
                    "Local SenseVoiceSmall ASR model not found under ~/.omni-im-readonly-mcp/asr_models/ "
                    "or ~/.wechat-readonly-mcp/asr_models/. Run `python scripts/install.py --with-asr`."
                )
            import sherpa_onnx

            model_file = model_dir / "model.int8.onnx"
            if not model_file.is_file():
                model_file = model_dir / "model.onnx"
            threads = max(2, min((os.cpu_count() or 4) // 2, 6))
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model_file),
                tokens=str(model_dir / "tokens.txt"),
                num_threads=threads,
                use_itn=True,
                language="auto",
            )
            return self._recognizer

    def _ns_cache_path(self, namespace: str) -> Path:
        h = hashlib.md5(namespace.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{h}.json"

    def load_cache(self, namespace: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            if namespace in self._mem_cache:
                return self._mem_cache[namespace]
            p = self._ns_cache_path(namespace)
            if p.is_file():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        self._mem_cache[namespace] = data
                        return data
                except Exception:
                    pass
            self._mem_cache[namespace] = {}
            return self._mem_cache[namespace]

    def _save_cache(self, namespace: str, data: dict[str, dict[str, Any]]) -> None:
        p = self._ns_cache_path(namespace)
        tmp = str(p) + f".tmp.{os.getpid()}"
        Path(tmp).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    # Compatibility aliases for vendored WeChatReadonlyStore
    def load_chat_cache(self, chat_id: str) -> dict[str, dict[str, Any]]:
        return self.load_cache(f"wechat:{chat_id}")

    def get_cached_entry(self, chat_id: str, local_id: int) -> dict[str, Any] | None:
        return self.load_chat_cache(chat_id).get(str(local_id))

    def cached_entry_count(self) -> int:
        total = 0
        for p in self.cache_dir.glob("*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    total += len(data)
            except Exception:
                pass
        return total

    @staticmethod
    def is_silk_header(blob: bytes) -> bool:
        return blob.startswith(b"#!SILK_V3") or blob.startswith(b"\x02#!SILK_V3")

    @staticmethod
    def decode_silk_to_samples(blob: bytes, sample_rate: int = 16000) -> tuple[Any, float]:
        import numpy as np
        import pysilk

        if not blob:
            return np.zeros(0, dtype=np.float32), 0.0
        pcm_buf = io.BytesIO()
        try:
            pysilk.decode(io.BytesIO(blob), pcm_buf, sample_rate)
        except Exception:
            if blob.startswith(b"\x02#!SILK_V3"):
                pcm_buf = io.BytesIO()
                pysilk.decode(io.BytesIO(blob[1:]), pcm_buf, sample_rate)
            else:
                raise
        pcm_bytes = pcm_buf.getvalue()
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        duration = round(len(samples) / float(sample_rate), 2)
        return samples, duration

    @staticmethod
    def decode_audio_bytes_to_samples(
        blob: bytes,
        *,
        hint_path: Path | None = None,
        sample_rate: int = 16000,
    ) -> tuple[Any, float]:
        """Decode SILK v3, WAV, or generic audio (OPUS/OGG/AMR/MP3/M4A) into 16 kHz float32 PCM."""
        import numpy as np

        if not blob:
            return np.zeros(0, dtype=np.float32), 0.0

        # 1. Tencent SILK v3 (WeChat & QQ .amr)
        if UnifiedVoiceTranscriber.is_silk_header(blob):
            return UnifiedVoiceTranscriber.decode_silk_to_samples(blob, sample_rate)

        # 2. Plain PCM WAV (fast pure-Python path)
        if blob[:4] == b"RIFF" and blob[8:12] == b"WAVE":
            try:
                with wave.open(io.BytesIO(blob), "rb") as wf:
                    ch = wf.getnchannels()
                    sw = wf.getsampwidth()
                    sr = wf.getframerate()
                    frames = wf.readframes(wf.getnframes())
                if sw == 2 and sr == sample_rate:
                    arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
                    if ch > 1:
                        arr = arr.reshape(-1, ch).mean(axis=1)
                    return arr, round(len(arr) / float(sample_rate), 2)
            except Exception:
                pass

        # 3. PyAV in-memory decode + resample
        try:
            import av

            container = av.open(io.BytesIO(blob))
            resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=sample_rate)
            chunks: list[bytes] = []
            for frame in container.decode(audio=0):
                for out_frame in resampler.resample(frame):
                    chunks.append(bytes(out_frame.planes[0]))
            container.close()
            pcm = b"".join(chunks)
            samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            return samples, round(len(samples) / float(sample_rate), 2)
        except Exception:
            pass

        # 4. Fallback to system ffmpeg subprocess
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            raise RuntimeError("Cannot decode audio format: neither PyAV nor ffmpeg is available.")
        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(hint_path) if hint_path and hint_path.is_file() else "pipe:0",
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "pipe:1",
        ]
        stdin_data = None if (hint_path and hint_path.is_file()) else blob
        proc = subprocess.run(cmd, input=stdin_data, capture_output=True, timeout=60, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg decode failed: {proc.stderr.decode('utf-8', errors='replace')[:300]}")
        samples = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        return samples, round(len(samples) / float(sample_rate), 2)

    def _run_asr(self, samples: Any, sample_rate: int = 16000) -> str:
        if len(samples) == 0:
            return ""
        rec = self._ensure_recognizer()
        stream = rec.create_stream()
        stream.accept_waveform(sample_rate, samples)
        rec.decode_stream(stream)
        return (stream.result.text or "").strip()

    def transcribe_file(self, audio_path: Path, *, namespace: str = "files") -> dict[str, Any]:
        """Transcribe a local audio file (QQ .amr/SILK, Feishu .opus, DingTalk .amr/.ogg, WAV, MP3)."""
        resolved = audio_path.resolve(strict=True)
        stat = resolved.stat()
        cache_key = hashlib.sha256(f"{resolved}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8")).hexdigest()[:24]
        cache = self.load_cache(namespace)
        hit = cache.get(cache_key)
        if hit and isinstance(hit.get("text"), str):
            return {
                "path": str(resolved),
                "name": resolved.name,
                "text": hit["text"],
                "duration_sec": hit.get("duration_sec", 0.0),
                "cached": True,
            }
        blob = resolved.read_bytes()
        with self._lock:
            samples, dur = self.decode_audio_bytes_to_samples(blob, hint_path=resolved, sample_rate=16000)
            text = self._run_asr(samples, 16000)
            cache[cache_key] = {
                "path": str(resolved),
                "name": resolved.name,
                "text": text,
                "duration_sec": dur,
            }
            self._save_cache(namespace, cache)
            return {
                "path": str(resolved),
                "name": resolved.name,
                "text": text,
                "duration_sec": dur,
                "cached": False,
            }

    def transcribe_items(
        self,
        chat_id: str,
        items: list[tuple[int, int, int, bytes]],
    ) -> dict[int, dict[str, Any]]:
        """Compatibility method for WeChatReadonlyStore: (local_id, svr_id, create_time, silk_blob)."""
        ns = f"wechat:{chat_id}"
        cache = self.load_cache(ns)
        results: dict[int, dict[str, Any]] = {}
        to_decode: list[tuple[int, int, int, bytes]] = []

        for lid, svr_id, ct, blob in items:
            hit = cache.get(str(lid))
            if hit and isinstance(hit.get("text"), str):
                results[lid] = {
                    "text": hit["text"],
                    "duration_sec": hit.get("duration_sec", 0.0),
                    "cached": True,
                }
            else:
                to_decode.append((lid, svr_id, ct, blob))

        if not to_decode:
            return results

        dirty = False
        with self._lock:
            for lid, svr_id, ct, blob in to_decode:
                try:
                    samples, dur = self.decode_audio_bytes_to_samples(blob, sample_rate=16000)
                    text = self._run_asr(samples, 16000)
                    cache[str(lid)] = {
                        "text": text,
                        "duration_sec": dur,
                        "create_time": ct,
                        "svr_id": str(svr_id),
                    }
                    results[lid] = {"text": text, "duration_sec": dur, "cached": False}
                    dirty = True
                except Exception as exc:
                    results[lid] = {"text": "", "duration_sec": 0.0, "cached": False, "error": str(exc)}
            if dirty:
                self._save_cache(ns, cache)
        return results
