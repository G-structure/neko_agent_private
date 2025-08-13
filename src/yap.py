#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
src/yap.py — Neko WebRTC TTS broadcaster (12-factor microservice)

What it does
------------
- Connects to a Neko server (same /api/login and /api/ws flow as agent/capture).
- Joins the room as a WebRTC peer and adds one outbound **audio** track.
- Listens to chat for `/yap ...` commands and speaks the text over the room audio.
- Supports streaming mode: `/yap:begin` ... (messages) ... `/yap:end`
- `/yap:stop` cancels queued synthesis and clears the playout buffer.
- Chunked + parallel synthesis with overlap-safe crossfading at frame level.
- Uses **F5-TTS** (preferred) when available; otherwise fails with a clear error.

Tunable via environment variables or CLI flags (12-factor):
- NEKO_WS or (NEKO_URL, NEKO_USER, NEKO_PASS)   — connection
- YAP_REF_AUDIO, YAP_REF_TEXT                   — reference voice & transcript
- YAP_MODEL="F5-TTS"    YAP_VOCODER="vocos-mel-24khz"
- YAP_SR=48000          YAP_CHANNELS=1          — WebRTC audio format
- YAP_CHUNK_CHARS=220   YAP_CONCURRENCY=2       — chunking / parallelism
- YAP_FADE_MS=80        YAP_FRAME_MS=20         — crossfade & RTP frame size
- YAP_CFG=2.0           YAP_STEPS=32            — F5-TTS sampling knobs
- YAP_SPEED=1.0         YAP_RMS=-20.0           — F5-TTS loudness/speed
- YAP_LOGLEVEL=INFO     YAP_LOG_FORMAT=text|json

Example:
  python -m src.yap --neko-url https://host --username alice --password s3cr3t \
    --ref-audio path/to/voice.wav --ref-text "reference transcript"

Dependencies (same shells/images as agent/capture):
  aiortc, av (PyAV), websockets, torch (+ F5-TTS api.py & weights), numpy
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
import logging
import math
import os
import queue
import random
import signal
import sys
import tempfile
import time
import uuid
import wave
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import websockets

# aiortc & PyAV
from aiortc import (
    RTCPeerConnection,
    RTCConfiguration,
    RTCIceCandidate,
    RTCIceServer,
    RTCSessionDescription,
    MediaStreamTrack,
)
from aiortc.sdp import candidate_from_sdp
from av import AudioFrame
from av.audio.resampler import AudioResampler

# ---------- Optional import of F5-TTS API ----------
# Expect an `api.py` providing class F5TTS with `.load_ema_model`, `.load_vocoder_model`, `.infer(...)`
_F5_AVAILABLE = False
try:
    # Local module alongside this service (recommended: vendor api.py or install from your repo)
    from api import F5TTS  # type: ignore

    _F5_AVAILABLE = True
except Exception:  # pragma: no cover - soft failure with clear message later
    _F5_AVAILABLE = False


# =========================
# Configuration (12-factor)
# =========================

def env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name, str(int(default)))
    try:
        return bool(int(v))
    except Exception:
        return v.strip().lower() in {"true", "t", "yes", "y", "on"}


@dataclass
class Settings:
    # Connection
    ws: str
    neko_url: str
    username: str
    password: str

    # Logging
    loglevel: str
    log_format: str  # text|json

    # Audio / RTP
    sample_rate: int
    channels: int
    rtp_frame_ms: int
    fade_ms: int

    # F5-TTS
    use_f5: bool
    model_name: str
    vocoder_name: str
    ref_audio: str
    ref_text: str
    cfg_strength: float
    nfe_step: int
    speed: float
    target_rms: float
    remove_silence: bool

    # Chunking / parallelism
    chunk_chars: int
    concurrency: int
    queue_seconds: float

    # Misc
    seed: Optional[int]

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            # Connection
            ws=os.environ.get("NEKO_WS", "").strip(),
            neko_url=os.environ.get("NEKO_URL", "").strip(),
            username=os.environ.get("NEKO_USER", "").strip(),
            password=os.environ.get("NEKO_PASS", "").strip(),
            # Logging
            loglevel=os.environ.get("YAP_LOGLEVEL", "INFO").upper(),
            log_format=os.environ.get("YAP_LOG_FORMAT", "text").lower(),
            # Audio / RTP
            sample_rate=int(os.environ.get("YAP_SR", "48000")),
            channels=int(os.environ.get("YAP_CHANNELS", "1")),
            rtp_frame_ms=int(os.environ.get("YAP_FRAME_MS", "20")),
            fade_ms=int(os.environ.get("YAP_FADE_MS", "80")),
            # F5-TTS
            use_f5=env_bool("YAP_USE_F5", True),
            model_name=os.environ.get("YAP_MODEL", "F5-TTS"),
            vocoder_name=os.environ.get("YAP_VOCODER", "vocos-mel-24khz"),
            ref_audio=os.environ.get("YAP_REF_AUDIO", "").strip(),
            ref_text=os.environ.get("YAP_REF_TEXT", "").strip(),
            cfg_strength=float(os.environ.get("YAP_CFG", "2.0")),
            nfe_step=int(os.environ.get("YAP_STEPS", "32")),
            speed=float(os.environ.get("YAP_SPEED", "1.0")),
            target_rms=float(os.environ.get("YAP_RMS", "-20.0")),
            remove_silence=env_bool("YAP_REMOVE_SILENCE", True),
            # Chunking / parallelism
            chunk_chars=int(os.environ.get("YAP_CHUNK_CHARS", "220")),
            concurrency=int(os.environ.get("YAP_CONCURRENCY", "2")),
            queue_seconds=float(os.environ.get("YAP_QUEUE_SECONDS", "8.0")),
            # Misc
            seed=int(os.environ["YAP_SEED"]) if os.environ.get("YAP_SEED") else None,
        )


def setup_logging(s: Settings) -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    if s.log_format == "json":
        class _Json(logging.Formatter):
            def format(self, record: logging.LogRecord) -> str:
                data = {
                    "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
                    "lvl": record.levelname,
                    "msg": record.getMessage(),
                    "logger": record.name,
                }
                if record.exc_info:
                    data["exc"] = self.formatException(record.exc_info)
                return json.dumps(data, ensure_ascii=False)
        fmt = _Json()
    else:
        fmt = logging.Formatter("[%(asctime)s] %(levelname)-7s %(message)s", "%H:%M:%S")
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    root.addHandler(ch)
    root.setLevel(s.loglevel)


log = logging.getLogger("yap")


# =========================
# WS broker / signaler
# =========================

class Broker:
    def __init__(self) -> None:
        self.qs: Dict[str, asyncio.Queue] = {}
        self.latest: Dict[str, asyncio.Future] = {}

    def queue(self, name: str, maxsize: int = 1024) -> asyncio.Queue:
        if name not in self.qs:
            self.qs[name] = asyncio.Queue(maxsize=maxsize)
        return self.qs[name]

    def publish(self, msg: Dict[str, Any]) -> None:
        ev = msg.get("event", "")
        if ev.startswith("signal/"):
            self.queue("signal").put_nowait(msg)
        elif ev.startswith("chat/") or ev.startswith("send/"):
            self.queue("chat").put_nowait(msg)
        elif ev.startswith("system/") or ev.startswith("error/"):
            self.queue("system").put_nowait(msg)
        else:
            self.queue("misc").put_nowait(msg)


class Signaler:
    def __init__(self, url: str) -> None:
        self.url = url
        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self.broker = Broker()
        self._sendq: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue(maxsize=512)
        self._closed = asyncio.Event()
        self._tasks: List[asyncio.Task] = []

    async def connect(self) -> None:
        backoff = 1.0
        while not self._closed.is_set():
            try:
                self.ws = await websockets.connect(
                    self.url,
                    ping_interval=30,
                    ping_timeout=60,
                    max_size=10_000_000,
                    max_queue=1024,
                )
                log.info("WS connected: %s", self._safe_url(self.url))
                self._tasks = [
                    asyncio.create_task(self._read_loop(), name="ws-read"),
                    asyncio.create_task(self._send_loop(), name="ws-send"),
                ]
                return
            except Exception as e:
                delay = min(30.0, backoff + random.random() * backoff)
                log.error("WS connect failed: %s; retry in %.1fs", e, delay)
                await asyncio.sleep(delay)
                backoff = min(30.0, backoff * 1.5)

    async def close(self) -> None:
        self._closed.set()
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        if self.ws:
            try:
                await self.ws.close()
                if hasattr(self.ws, "wait_closed"):
                    await self.ws.wait_closed()
            except Exception:
                pass
            self.ws = None

    async def send(self, msg: Dict[str, Any]) -> None:
        await self._sendq.put(msg)

    async def _send_loop(self) -> None:
        try:
            while not self._closed.is_set():
                msg = await self._sendq.get()
                if not self.ws:
                    continue
                try:
                    await self.ws.send(json.dumps(msg))
                except Exception:
                    log.warning("WS send failed (dropped)")
        except asyncio.CancelledError:
            pass

    async def _read_loop(self) -> None:
        try:
            assert self.ws is not None
            async for raw in self.ws:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                self.broker.publish(msg)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.warning("WS read loop ended: %s", e)
        finally:
            self._closed.set()

    @staticmethod
    def _safe_url(url: str) -> str:
        try:
            if "?token=" in url:
                return url.split("?token=", 1)[0] + "?token=***"
        except Exception:
            pass
        return url


# =========================
# Audio track & playout
# =========================

class YapAudioTrack(MediaStreamTrack):
    """
    MediaStreamTrack(kind="audio") that dequeues 20ms frames (by default) of
    s16 PCM and feeds them to the RTCPeerConnection.

    Use `enqueue_pcm(pcm, sample_rate)` to push numpy int16 mono/stereo arrays.
    A resampler (PyAV) converts any incoming sample rate to self.sample_rate.
    """

    kind = "audio"

    def __init__(self, sample_rate: int = 48000, channels: int = 1, frame_ms: int = 20, queue_seconds: float = 8.0):
        super().__init__()
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.frame_len = int(self.sample_rate * frame_ms / 1000)  # samples per channel
        self._pts = 0
        self._time_base = Fraction(1, self.sample_rate)
        self._queue: "asyncio.Queue[AudioFrame]" = asyncio.Queue(
            maxsize=max(32, int((self.sample_rate / self.frame_len) * queue_seconds))
        )
        self._resampler = AudioResampler(
            format="s16",
            layout="mono" if self.channels == 1 else "stereo",
            rate=self.sample_rate,
        )
        self._silence_block = self._make_silence_frame(self.frame_len)

    async def recv(self) -> AudioFrame:
        """
        Await next frame; if queue starves, emit encoded silence.
        """
        if self.readyState != "live":
            raise asyncio.CancelledError
        try:
            frame = await asyncio.wait_for(self._queue.get(), timeout=0.200)
            return frame
        except asyncio.TimeoutError:
            return self._silence_frame()

    async def enqueue_pcm(self, pcm: np.ndarray, src_rate: int) -> None:
        """
        Enqueue a numpy int16 PCM buffer (shape [samples, channels?]) at src_rate.
        Audio is resampled to the track’s rate and split into RTP-sized frames.
        """
        if pcm.ndim == 1:
            pcm = pcm[:, None]  # mono
        if pcm.shape[1] != self.channels:
            if pcm.shape[1] == 2 and self.channels == 1:
                pcm = (pcm[:, 0:1].astype(np.int32) + pcm[:, 1:2].astype(np.int32)) // 2
                pcm = pcm.astype(np.int16)
            elif pcm.shape[1] == 1 and self.channels == 2:
                pcm = np.repeat(pcm, 2, axis=1)
            else:
                # fallback: keep first N channels
                pcm = pcm[:, : self.channels]

        # Build a single AV frame, resample to target SR/channels
        src = AudioFrame(format="s16", layout=("mono" if pcm.shape[1] == 1 else "stereo"), samples=int(pcm.shape[0]))
        src.sample_rate = int(src_rate)
        # planes[0] expects interleaved s16 bytes
        src.planes[0].update(pcm.tobytes())

        out_frames: List[AudioFrame] = self._resampler.resample(src) or []
        if not out_frames:
            return

        # Join all resampled data into one contiguous int16 buffer
        out_pcm = b"".join(f.planes[0].to_bytes() for f in out_frames)
        out = np.frombuffer(out_pcm, dtype=np.int16)
        if self.channels == 2:
            out = out.reshape(-1, 2)
        else:
            out = out.reshape(-1, 1)

        # Split into RTP frames
        n = out.shape[0]
        i = 0
        while i < n:
            j = min(n, i + self.frame_len)
            block = out[i:j]
            if block.shape[0] < self.frame_len:
                # pad with silence
                pad = np.zeros((self.frame_len - block.shape[0], self.channels), dtype=np.int16)
                block = np.concatenate([block, pad], axis=0)
            frame = self._audioframe_from_np(block)
            # Non-blocking put with drop-oldest policy if queue is full
            if self._queue.full():
                try:
                    _ = self._queue.get_nowait()
                except Exception:
                    pass
            await self._queue.put(frame)
            i = j

    def _audioframe_from_np(self, block: np.ndarray) -> AudioFrame:
        f = AudioFrame(format="s16", layout=("mono" if self.channels == 1 else "stereo"), samples=int(block.shape[0]))
        f.sample_rate = self.sample_rate
        f.time_base = self._time_base
        f.pts = self._pts
        self._pts += int(block.shape[0])
        f.planes[0].update(block.astype(np.int16).tobytes())
        return f

    def _make_silence_frame(self, samples: int) -> AudioFrame:
        blk = np.zeros((samples, self.channels), dtype=np.int16)
        return self._audioframe_from_np(blk)

    def _silence_frame(self) -> AudioFrame:
        # Recreate with correct pts
        return self._make_silence_frame(self.frame_len)


# =========================
# TTS synthesizer (F5-TTS)
# =========================

class F5Synth:
    """
    Thin wrapper over F5-TTS Space API (`api.py`), returning int16 numpy PCM at a given sample rate.
    """
    def __init__(self, s: Settings):
        if not _F5_AVAILABLE:
            raise RuntimeError(
                "F5-TTS API not available. Ensure `api.py` (F5TTS) is importable. "
                "Place it alongside this script or install the package used by your Space."
            )
        if not s.ref_audio or not Path(s.ref_audio).exists():
            raise RuntimeError("Set YAP_REF_AUDIO to a valid WAV path.")
        if not s.ref_text:
            raise RuntimeError("Set YAP_REF_TEXT to the transcript of your reference audio.")

        self.s = s
        self.tts = F5TTS(device="cuda" if self._cuda_ok() else "cpu")
        self.tts.load_ema_model(s.model_name)
        self.tts.load_vocoder_model(s.vocoder_name)

    def _cuda_ok(self) -> bool:
        try:
            import torch  # noqa: WPS433
            return torch.cuda.is_available()
        except Exception:
            return False

    def infer_pcm(self, text: str) -> Tuple[np.ndarray, int]:
        """
        Run F5-TTS and return (pcm_int16_mono, sample_rate).
        """
        # Use temporary wav output for simplicity/robustness
        with tempfile.TemporaryDirectory() as td:
            out_wav = str(Path(td) / "out.wav")
            self.tts.infer(
                ref_file=self.s.ref_audio,
                ref_text=self.s.ref_text,
                gen_text=text,
                cfg_strength=self.s.cfg_strength,
                nfe_step=self.s.nfe_step,
                sway_sampling_coef=1.0,
                speed=self.s.speed,
                target_rms=self.s.target_rms,
                remove_silence=self.s.remove_silence,
                cross_fade_duration=max(0.0, self.s.fade_ms / 1000.0),  # helpful on long chunks
                file_wave=out_wav,
            )
            sr, pcm = read_wav_int16(out_wav)
            # Force mono
            if pcm.ndim == 2 and pcm.shape[1] > 1:
                pcm = ((pcm[:, 0].astype(np.int32) + pcm[:, 1].astype(np.int32)) // 2).astype(np.int16)
            return (pcm.astype(np.int16).reshape(-1), sr)


def read_wav_int16(path: str) -> Tuple[int, np.ndarray]:
    """
    Portable WAV reader (16-bit PCM) without heavy deps. Returns (sample_rate, ndarray[np.int16, shape (n,) or (n, ch)]).
    """
    with wave.open(path, "rb") as w:
        n_channels = w.getnchannels()
        sampwidth = w.getsampwidth()
        framerate = w.getframerate()
        nframes = w.getnframes()
        data = w.readframes(nframes)
    if sampwidth != 2:
        # Convert 8/24/32 to int16 naïvely
        if sampwidth == 1:
            arr = np.frombuffer(data, dtype=np.uint8).astype(np.int16)
            arr = (arr - 128) << 8
        elif sampwidth == 3:
            b = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3)
            arr = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
            arr = (arr.view(np.int32) >> 16).astype(np.int16)
        else:
            arr = (np.frombuffer(data, dtype=np.int32) >> 16).astype(np.int16)
    else:
        arr = np.frombuffer(data, dtype=np.int16)
    if n_channels > 1:
        arr = arr.reshape(-1, n_channels)
    return framerate, arr


# =========================
# Text chunker & scheduler
# =========================

_SENT_SPLIT = r"(?<=[\.\!\?\:\;\u3002\uFF01\uFF1F])\s+"  # split on sentence-ish punctuation


def chunk_text(text: str, max_chars: int) -> List[str]:
    text = (text or "").strip()
    if not text:
        return []
    # First quick path if short
    if len(text) <= max_chars:
        return [text]
    # Split into sentences, then pack greedily
    import re
    parts = re.split(_SENT_SPLIT, text)
    chunks: List[str] = []
    buf: List[str] = []
    n = 0
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if n + len(p) + (1 if n else 0) <= max_chars:
            buf.append(p)
            n += len(p) + (1 if n else 0)
        else:
            if buf:
                chunks.append(" ".join(buf))
            buf = [p]
            n = len(p)
    if buf:
        chunks.append(" ".join(buf))
    # Safety split for any outsized residuals
    final: List[str] = []
    for c in chunks:
        if len(c) <= max_chars:
            final.append(c)
            continue
        # hard wrap by space
        words = c.split()
        cur: List[str] = []
        nn = 0
        for w in words:
            if nn + len(w) + (1 if nn else 0) <= max_chars:
                cur.append(w)
                nn += len(w) + (1 if nn else 0)
            else:
                final.append(" ".join(cur))
                cur = [w]; nn = len(w)
        if cur:
            final.append(" ".join(cur))
    return final


def apply_crossfade(a: np.ndarray, b: np.ndarray, fade_samples: int) -> np.ndarray:
    """
    Crossfade 1D int16 mono arrays (a then b). Returns concatenated array with fade applied.
    """
    if fade_samples <= 0 or len(a) == 0 or len(b) == 0:
        return np.concatenate([a, b])
    f = min(fade_samples, len(a), len(b))
    if f <= 0:
        return np.concatenate([a, b])
    a_head = a[:-f]
    a_tail = a[-f:].astype(np.float32)
    b_head = b[:f].astype(np.float32)
    b_tail = b[f:]
    ramp = np.linspace(1.0, 0.0, f, dtype=np.float32)
    mix = (a_tail * ramp + b_head * (1.0 - ramp))
    mix = np.clip(mix, -32768, 32767).astype(np.int16)
    return np.concatenate([a_head, mix, b_tail])


class YapSynthesizer:
    """
    Schedules chunked F5-TTS synthesis and feeds the YapAudioTrack.
    Supports streaming begin/end/stop and backpressure-aware queueing.
    """
    def __init__(self, s: Settings, track: YapAudioTrack):
        self.s = s
        self.track = track
        self.f5: Optional[F5Synth] = F5Synth(s) if (s.use_f5 and _F5_AVAILABLE) else None
        if s.use_f5 and not self.f5:
            raise RuntimeError("YAP_USE_F5=1 but F5 is unavailable.")

        self._tg: Optional[asyncio.TaskGroup] = None
        self._sem = asyncio.Semaphore(max(1, s.concurrency))
        self._stream_mode: bool = False
        self._stream_buf: List[str] = []
        self._stop_flag = asyncio.Event()
        self._work: set[asyncio.Task] = set()
        self._src_sr_cache: Optional[int] = None  # for fade sample calc

    # --- Public commands
    async def say(self, text: str) -> None:
        await self.stop(clear_queue=False)  # cancel any in-flight synthesis; keep already buffered frames
        chunks = chunk_text(text, self.s.chunk_chars)
        await self._enqueue_chunks(chunks)

    async def begin(self) -> None:
        self._stream_mode = True
        self._stream_buf.clear()
        self._stop_flag.clear()

    async def stream_text(self, fragment: str) -> None:
        if not self._stream_mode:
            # permissive: treat as immediate say
            await self.say(fragment)
            return
        self._stream_buf.append(fragment)
        # opportunistic synthesis of the current buffer (do not wait for end)
        text = " ".join(self._stream_buf)
        chunks = chunk_text(text, self.s.chunk_chars)
        # only synthesize newly formed tail beyond already scheduled size
        if chunks:
            # Keep last chunk for potential continuation unless it's already large
            to_make = chunks[:-1]
            if len(chunks[-1]) > max(32, self.s.chunk_chars // 2):
                to_make.append(chunks[-1])
                self._stream_buf.clear()
            await self._enqueue_chunks(to_make)

    async def end(self) -> None:
        if not self._stream_mode:
            return
        self._stream_mode = False
        text = " ".join(self._stream_buf).strip()
        self._stream_buf.clear()
        if text:
            await self._enqueue_chunks(chunk_text(text, self.s.chunk_chars))

    async def stop(self, clear_queue: bool = True) -> None:
        # cancel in-flight tasks
        self._stop_flag.set()
        for t in list(self._work):
            t.cancel()
        self._work.clear()
        # optionally drain audio queue
        if clear_queue:
            try:
                while True:
                    self.track._queue.get_nowait()
            except Exception:
                pass
        self._stop_flag.clear()

    # --- Internals
    async def _enqueue_chunks(self, chunks: List[str]) -> None:
        if not chunks:
            return
        # Run in background: each chunk -> synth -> submit frames to track
        for i, ch in enumerate(chunks):
            await self._sem.acquire()
            task = asyncio.create_task(self._synth_and_feed(ch, is_first=(i == 0)))
            task.add_done_callback(lambda _t: self._sem.release())
            self._work.add(task)
            task.add_done_callback(lambda t: self._work.discard(t))

    async def _synth_and_feed(self, text: str, is_first: bool) -> None:
        if self._stop_flag.is_set():
            return
        # Synthesize with F5
        assert self.f5, "No F5 synthesizer available."
        pcm, src_sr = await asyncio.get_running_loop().run_in_executor(None, self.f5.infer_pcm, text)
        self._src_sr_cache = src_sr
        # Crossfade with the prior tail if our audio queue has a tail frame set aside.
        # Since we enqueue RTP-sized frames, do a pre-fade at raw PCM level between chunks.
        fade_samps = int(max(0, self.s.fade_ms) * src_sr / 1000)
        if not is_first:
            # try to pull pending tail from a stash if we had one (not tracked here),
            # simpler approach: fade with a tiny initial silence to reduce clicks
            pad = np.zeros(min(fade_samps, 2 * src_sr // 100), dtype=np.int16)
            pcm = apply_crossfade(pad, pcm, min(len(pad), fade_samps))
        # Enqueue to track (resampler inside track handles SR)
        await self.track.enqueue_pcm(pcm, src_rate=src_sr)


# =========================
# Neko client / RTC wiring
# =========================

class YapApp:
    """
    High-level service: connect WS, establish WebRTC with OUTBOUND audio track,
    listen to chat commands, drive synthesizer.
    """

    def __init__(self, s: Settings):
        self.s = s
        self.signaler: Optional[Signaler] = None
        self.pc: Optional[RTCPeerConnection] = None
        self.audio_track = YapAudioTrack(s.sample_rate, s.channels, s.rtp_frame_ms, s.queue_seconds)
        self.synth = YapSynthesizer(s, self.audio_track)
        self.shutdown = asyncio.Event()
        self.session_id: Optional[str] = None

    # ---- Main
    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, lambda s=sig: asyncio.create_task(self._shutdown(f"signal:{s.name}")))
        ws_url = await self._resolve_ws()
        self.signaler = Signaler(ws_url)
        await self.signaler.connect()

        # Request media (we provide audio; still request remote audio disabled explicitly)
        await self.signaler.send({"event": "signal/request", "payload": {"video": {"disabled": True}, "audio": {}}})

        # Wait for an offer/provide
        sigq = self.signaler.broker.queue("signal")
        offer: Optional[Dict[str, Any]] = None
        while not offer:
            msg = await sigq.get()
            if msg.get("event") in {"signal/offer", "signal/provide"}:
                offer = msg

        await self._setup_rtc(offer)

        # Background consumers
        async with asyncio.TaskGroup() as tg:
            tg.create_task(self._consume_system(), name="system")
            tg.create_task(self._consume_signal(), name="signal")
            tg.create_task(self._consume_chat(), name="chat")
            await self.shutdown.wait()
            # TaskGroup will cancel children on exit

        await self._cleanup()

    async def _shutdown(self, reason: str) -> None:
        log.info("Shutdown requested: %s", reason)
        self.shutdown.set()

    async def _resolve_ws(self) -> str:
        if self.s.ws:
            return self.s.ws
        if not (self.s.neko_url and self.s.username and self.s.password):
            raise RuntimeError("Provide NEKO_WS or (NEKO_URL, NEKO_USER, NEKO_PASS).")
        import requests  # local-only use
        base = self.s.neko_url.rstrip("/")
        r = requests.post(f"{base}/api/login", json={"username": self.s.username, "password": self.s.password}, timeout=12)
        r.raise_for_status()
        tok = r.json().get("token")
        if not tok:
            raise RuntimeError("Login ok but no token (enable API tokens on server).")
        scheme = "wss" if base.startswith("https") else "ws"
        host = base.split("://", 1)[-1]
        return f"{scheme}://{host}/api/ws?token={tok}"

    # ---- RTC
    async def _setup_rtc(self, offer_msg: Dict[str, Any]) -> None:
        payload = offer_msg.get("payload", offer_msg)
        # ICE
        ice_servers: List[RTCIceServer] = []
        for srv in payload.get("iceservers", []) or payload.get("iceServers", []) or []:
            if not isinstance(srv, dict):
                continue
            urls = srv.get("urls") or srv.get("url")
            if not urls:
                continue
            ice_servers.append(RTCIceServer(urls=urls, username=srv.get("username"), credential=srv.get("credential")))
        cfg = RTCConfiguration(iceServers=ice_servers)

        pc = RTCPeerConnection(configuration=cfg)
        self.pc = pc

        @pc.on("icecandidate")
        async def on_local_ice(c: RTCIceCandidate) -> None:
            if not self.signaler:
                return
            await self.signaler.send({
                "event": "signal/candidate",
                "payload": {"candidate": c.candidate, "sdpMid": c.sdpMid, "sdpMLineIndex": c.sdpMLineIndex},
            })

        # Add our outbound audio track
        pc.addTrack(self.audio_track)

        remote_sdp = payload.get("sdp")
        remote_type = payload.get("type", "offer")
        await pc.setRemoteDescription(RTCSessionDescription(sdp=remote_sdp, type=remote_type))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        if self.signaler:
            await self.signaler.send({"event": "signal/answer", "payload": {"sdp": pc.localDescription.sdp, "type": pc.localDescription.type}})
        log.info("RTC established; outbound audio track active.")

    async def _consume_signal(self) -> None:
        assert self.signaler is not None
        q = self.signaler.broker.queue("signal")
        try:
            while not self.shutdown.is_set():
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                ev = msg.get("event", "")
                if ev == "signal/candidate":
                    if not self.pc:
                        continue
                    payload = msg.get("payload") or {}
                    cand = payload.get("candidate")
                    if not cand:
                        continue
                    if cand.startswith("candidate:"):
                        cand = cand.split(":", 1)[1]
                    ice = candidate_from_sdp(cand)
                    ice.sdpMid = payload.get("sdpMid")
                    sdpMLineIndex = payload.get("sdpMLineIndex")
                    if isinstance(sdpMLineIndex, str) and sdpMLineIndex.isdigit():
                        sdpMLineIndex = int(sdpMLineIndex)
                    ice.sdpMLineIndex = sdpMLineIndex
                    with contextlib.suppress(Exception):
                        await self.pc.addIceCandidate(ice)
                elif ev == "signal/close":
                    log.info("Remote closed; shutting down.")
                    await self._shutdown("remote-close")
                    return
        except asyncio.CancelledError:
            return

    async def _consume_system(self) -> None:
        assert self.signaler is not None
        q = self.signaler.broker.queue("system")
        try:
            while not self.shutdown.is_set():
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                ev = msg.get("event", "")
                if ev == "system/init":
                    payload = msg.get("payload", {})
                    self.session_id = payload.get("session_id")
                    log.info("Session id: %s", self.session_id)
        except asyncio.CancelledError:
            return

    # ---- Chat commands
    async def _consume_chat(self) -> None:
        assert self.signaler is not None
        q = self.signaler.broker.queue("chat")
        try:
            while not self.shutdown.is_set():
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                ev = msg.get("event", "")
                payload = msg.get("payload", {})
                # Normalize content → text
                text = None
                if ev == "chat/message":
                    content = payload.get("content")
                    if isinstance(content, dict):
                        text = content.get("text")
                    if not text:
                        text = payload.get("text") or payload.get("message")
                elif ev in {"send/broadcast", "send/unicast"}:
                    body = payload.get("body")
                    if isinstance(body, str):
                        text = body
                    elif isinstance(body, dict):
                        text = body.get("text") or body.get("message")
                if not isinstance(text, str):
                    continue
                text = text.strip()
                # Commands
                if text.startswith("/yap "):
                    say = text[5:].strip()
                    if say:
                        log.info("YAP say: %s", say)
                        await self.synth.say(say)
                        await self._chat_reply("🔊 speaking")
                elif text == "/yap:begin":
                    await self.synth.begin()
                    await self._chat_reply("🟢 yap streaming begun")
                elif text == "/yap:end":
                    await self.synth.end()
                    await self._chat_reply("🔵 yap streaming ended")
                elif text == "/yap:stop":
                    await self.synth.stop(clear_queue=True)
                    await self._chat_reply("⏹️ yap stopped")
                else:
                    # In stream mode, treat any non-command as fragment
                    if self.synth._stream_mode and text and not text.startswith("/"):
                        await self.synth.stream_text(text)
        except asyncio.CancelledError:
            return

    async def _chat_reply(self, text: str) -> None:
        if self.signaler and self.signaler.ws:
            with contextlib.suppress(Exception):
                await self.signaler.send({"event": "chat/message", "payload": {"text": text}})

    async def _cleanup(self) -> None:
        with contextlib.suppress(Exception):
            await self.synth.stop()
        if self.pc:
            with contextlib.suppress(Exception):
                await self.pc.close()
            self.pc = None
        if self.signaler:
            with contextlib.suppress(Exception):
                await self.signaler.close()
            self.signaler = None


# =========================
# CLI
# =========================

def parse_args(argv: Optional[List[str]] = None):
    import argparse

    p = argparse.ArgumentParser("yap", description="Neko WebRTC TTS broadcaster using F5-TTS")
    g_conn = p.add_argument_group("Connection")
    g_conn.add_argument("--ws", default=os.environ.get("NEKO_WS", ""), help="wss://host/api/ws?token=… (skip REST login)")
    g_conn.add_argument("--neko-url", default=os.environ.get("NEKO_URL", ""), help="https://host (for REST login)")
    g_conn.add_argument("--username", default=os.environ.get("NEKO_USER", ""), help="REST username")
    g_conn.add_argument("--password", default=os.environ.get("NEKO_PASS", ""), help="REST password")

    g_tts = p.add_argument_group("F5-TTS")
    g_tts.add_argument("--ref-audio", default=os.environ.get("YAP_REF_AUDIO", ""), help="Reference WAV path")
    g_tts.add_argument("--ref-text", default=os.environ.get("YAP_REF_TEXT", ""), help="Reference transcript text")
    g_tts.add_argument("--model", default=os.environ.get("YAP_MODEL", "F5-TTS"))
    g_tts.add_argument("--vocoder", default=os.environ.get("YAP_VOCODER", "vocos-mel-24khz"))
    g_tts.add_argument("--cfg", type=float, default=float(os.environ.get("YAP_CFG", "2.0")))
    g_tts.add_argument("--steps", type=int, default=int(os.environ.get("YAP_STEPS", "32")))
    g_tts.add_argument("--speed", type=float, default=float(os.environ.get("YAP_SPEED", "1.0")))
    g_tts.add_argument("--rms", type=float, default=float(os.environ.get("YAP_RMS", "-20.0")))
    g_tts.add_argument("--no-remove-silence", dest="remove_silence", action="store_false", help="Disable silence trimming")
    g_tts.set_defaults(remove_silence=env_bool("YAP_REMOVE_SILENCE", True))

    g_audio = p.add_argument_group("Audio")
    g_audio.add_argument("--sr", type=int, default=int(os.environ.get("YAP_SR", "48000")), help="Output sample rate")
    g_audio.add_argument("--channels", type=int, default=int(os.environ.get("YAP_CHANNELS", "1")), help="1 or 2")
    g_audio.add_argument("--frame-ms", type=int, default=int(os.environ.get("YAP_FRAME_MS", "20")), help="RTP frame length (ms)")
    g_audio.add_argument("--fade-ms", type=int, default=int(os.environ.get("YAP_FADE_MS", "80")), help="Crossfade between chunks (ms)")

    g_sched = p.add_argument_group("Scheduling")
    g_sched.add_argument("--chunk-chars", type=int, default=int(os.environ.get("YAP_CHUNK_CHARS", "220")))
    g_sched.add_argument("--concurrency", type=int, default=int(os.environ.get("YAP_CONCURRENCY", "2")))
    g_sched.add_argument("--queue-seconds", type=float, default=float(os.environ.get("YAP_QUEUE_SECONDS", "8.0")))

    g_misc = p.add_argument_group("Misc")
    g_misc.add_argument("--loglevel", default=os.environ.get("YAP_LOGLEVEL", "INFO"))
    g_misc.add_argument("--log-format", default=os.environ.get("YAP_LOG_FORMAT", "text"))
    g_misc.add_argument("--seed", type=int, default=int(os.environ["YAP_SEED"]) if os.environ.get("YAP_SEED") else None)

    args = p.parse_args(argv)
    return args


def build_settings(args) -> Settings:
    s = Settings.from_env()
    # CLI overrides
    s.ws = args.ws or s.ws
    s.neko_url = args.neko_url or s.neko_url
    s.username = args.username or s.username
    s.password = args.password or s.password

    s.ref_audio = args.ref_audio or s.ref_audio
    s.ref_text = args.ref_text or s.ref_text
    s.model_name = args.model or s.model_name
    s.vocoder_name = args.vocoder or s.vocoder_name
    s.cfg_strength = args.cfg if args.cfg is not None else s.cfg_strength
    s.nfe_step = args.steps if args.steps is not None else s.nfe_step
    s.speed = args.speed if args.speed is not None else s.speed
    s.target_rms = args.rms if args.rms is not None else s.target_rms
    s.remove_silence = args.remove_silence

    s.sample_rate = args.sr or s.sample_rate
    s.channels = args.channels or s.channels
    s.rtp_frame_ms = args.frame_ms or s.rtp_frame_ms
    s.fade_ms = args.fade_ms or s.fade_ms

    s.chunk_chars = args.chunk_chars or s.chunk_chars
    s.concurrency = args.concurrency or s.concurrency
    s.queue_seconds = args.queue_seconds or s.queue_seconds

    s.loglevel = (args.loglevel or s.loglevel).upper()
    s.log_format = (args.log_format or s.log_format).lower()
    s.seed = args.seed if args.seed is not None else s.seed

    # Validate
    if s.channels not in (1, 2):
        raise SystemExit("--channels must be 1 or 2")
    if not s.ws and not (s.neko_url and s.username and s.password):
        raise SystemExit("Provide --ws or all of --neko-url, --username, --password")
    if not s.ref_audio or not Path(s.ref_audio).exists():
        raise SystemExit("Provide --ref-audio (YAP_REF_AUDIO) path to a reference WAV")
    if not s.ref_text:
        raise SystemExit("Provide --ref-text (YAP_REF_TEXT) reference transcript")
    return s


async def amain(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    s = build_settings(args)
    setup_logging(s)
    log.info("Starting yap (SR=%d ch=%d frame=%dms model=%s vocoder=%s)",
             s.sample_rate, s.channels, s.rtp_frame_ms, s.model_name, s.vocoder_name)
    app = YapApp(s)
    try:
        await app.run()
        return 0
    except Exception as e:
        log.error("Fatal: %s", e, exc_info=True)
        return 2


def main() -> None:
    raise SystemExit(asyncio.run(amain()))


if __name__ == "__main__":
    main()
