#!/usr/bin/env python3
"""
neko_manual_cli.py — Manual control REPL for a Neko v3 server.

Features
- REST login → auto WS URL, or pass --ws directly.
- Full WebRTC signaling (offer/answer + ICE) via aiortc (no media decoding).
- Requests host control (auto; toggle with --no-auto-host).
- REPL for move/click/rclick/dblclick/text/input/enter/scroll/swipe/select_text/key/raw/copy/paste/cut/select_all.
- Live server event logger (host changes, errors, heartbeats, etc.).
- Optional normalized coordinates (--norm) scaled by --size.
"""

import os
import sys
import json
import shlex
import asyncio
import logging
import contextlib
import argparse
from typing import Dict, Any, Tuple, Optional

import requests
import websockets
from aiortc import (
    RTCConfiguration,
    RTCIceServer,
    RTCPeerConnection,
    RTCSessionDescription,
    RTCIceCandidate,
)
from aiortc.sdp import candidate_from_sdp

logger = logging.getLogger("neko_manual")

# ---------------------------------------------------------------------------
# Minimal Broker + Signaler (WS plumbing)
# ---------------------------------------------------------------------------

class LatestOnly:
    """Simple latch that always returns the most recent value once set."""
    def __init__(self):
        self._val = None
        self._event = asyncio.Event()

    def set(self, v):
        self._val = v
        self._event.set()

    async def get(self):
        await self._event.wait()
        self._event.clear()
        return self._val


class Broker:
    """Fan-out minimal event bus keyed by high-level topics."""
    def __init__(self):
        self.queues: dict[str, asyncio.Queue] = {}
        self.latest: dict[str, LatestOnly] = {}

    def topic_queue(self, topic: str, maxsize: int = 256) -> asyncio.Queue:
        q = self.queues.get(topic)
        if not q:
            q = self.queues[topic] = asyncio.Queue(maxsize=maxsize)
        return q

    def topic_latest(self, topic: str) -> LatestOnly:
        ch = self.latest.get(topic)
        if not ch:
            ch = self.latest[topic] = LatestOnly()
        return ch

    def publish(self, msg: Dict[str, Any]) -> None:
        ev = msg.get("event", "")
        if ev.startswith("signal/"):
            if ev == "signal/video":
                self.topic_latest("video").set(msg)
            elif ev == "signal/candidate":
                self.topic_queue("ice", 512).put_nowait(msg)
            else:
                self.topic_queue("control", 256).put_nowait(msg)  # offer/provide/answer/close
        elif ev.startswith(("system/", "session/", "control/", "error/")):
            self.topic_queue("misc", 256).put_nowait(msg)
        elif ev.startswith("chat/"):
            self.topic_queue("chat", 256).put_nowait(msg)
        else:
            self.topic_queue("misc", 256).put_nowait(msg)


class Signaler:
    """WebSocket client with background read/write tasks and error logging."""
    def __init__(self, url: str, **wsopts):
        self.url = url
        self.wsopts = dict(ping_interval=20, ping_timeout=20, max_queue=64, **wsopts)
        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self._reader: Optional[asyncio.Task] = None
        self._sender: Optional[asyncio.Task] = None
        self._sendq: asyncio.Queue = asyncio.Queue(maxsize=256)
        self.broker = Broker()
        self._closed = asyncio.Event()

    async def connect_with_backoff(self):
        """Connect with exponential backoff and start background loops."""
        backoff = 1
        while True:
            try:
                self.ws = await websockets.connect(self.url, **self.wsopts)
                logger.info("WebSocket connected to %s", self.url)
                self._reader = asyncio.create_task(self._read_loop())
                self._sender = asyncio.create_task(self._send_loop())
                self._closed.clear()
                return self
            except Exception as e:
                logger.error("WS connect error: %s — retrying in %ss", e, backoff, exc_info=True)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def close(self):
        """Stop loops and close the connection."""
        for t in (self._reader, self._sender):
            if t:
                t.cancel()
        with contextlib.suppress(Exception):
            if self.ws:
                await self.ws.close()
        self._closed.set()

    async def _read_loop(self):
        try:
            while True:
                raw = await self.ws.recv()
                try:
                    msg = json.loads(raw)
                except Exception:
                    logger.debug("[recv] non-json: %r", raw)
                    continue
                self.broker.publish(msg)
        except websockets.ConnectionClosed as e:
            logger.error("WS closed in read loop: %s", e, exc_info=True)
        except Exception as e:
            logger.error("WS read loop error: %s", e, exc_info=True)
        finally:
            self._closed.set()

    async def _send_loop(self):
        try:
            while True:
                msg = await self._sendq.get()
                try:
                    await self.ws.send(json.dumps(msg))
                except Exception as e:
                    logger.error("WS send error for %s: %s", msg.get("event"), e, exc_info=True)
                    break
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error("WS send loop error: %s", e, exc_info=True)
        finally:
            self._closed.set()

    async def send(self, msg: Dict[str, Any]) -> None:
        """Queue a JSON message to be sent, with backpressure."""
        try:
            await self._sendq.put(msg)
        except Exception as e:
            logger.error("Failed to enqueue message %s: %s", msg.get("event"), e, exc_info=True)
            raise

# ---------------------------------------------------------------------------
# Utils
# ---------------------------------------------------------------------------

# Pointer button codes (X11 style): 1=left, 2=middle, 3=right
BUTTON_CODES = {
    "left": 1,
    "middle": 2,
    "right": 3,
}

# Minimal keysym map for common control keys (X11 keysyms)
KEYSYM = {
    "Enter": 65293,      # XK_Return
    "Backspace": 65288,  # XK_BackSpace
    "Tab": 65289,        # XK_Tab
    "Escape": 65307,     # XK_Escape
    "Space": 32,
    "ArrowLeft": 65361,  # XK_Left
    "ArrowUp": 65362,    # XK_Up
    "ArrowRight": 65363, # XK_Right
    "ArrowDown": 65364,  # XK_Down
    "Control": 65507,    # XK_Control_L
    "Shift": 65505,      # XK_Shift_L
    "Alt": 65513,        # XK_Alt_L
    "Meta": 65515,       # XK_Super_L
    "Home": 65360,
    "End": 65367,
    "PageUp": 65365,
    "PageDown": 65366,
    "Insert": 65379,
    "Delete": 65535,
}
for i in range(1, 13):
    KEYSYM[f"F{i}"] = 65469 + i  # F1 starts at 65470

def parse_size(s: str) -> Tuple[int, int]:
    """Parses a size string like 1280x720 into (w,h)."""
    if "x" in s.lower():
        w, h = s.lower().split("x", 1)
        return int(w), int(h)
    raise ValueError("size must look like 1280x720")

def ws_from_rest_login(neko_url: str, username: str, password: str, *, timeout: float = 10.0) -> str:
    """Performs REST login to obtain a WS token and returns the wss:// URL."""
    base = neko_url.rstrip("/")
    login = f"{base}/api/login"
    r = requests.post(login, json={"username": username, "password": password}, timeout=timeout)
    r.raise_for_status()
    tok = r.json().get("token")
    if not tok:
        raise RuntimeError("REST login ok but no token in response")
    host = base.split("://", 1)[-1].rstrip("/")
    scheme = "wss" if base.startswith("https") else "ws"
    return f"{scheme}://{host}/api/ws?token={tok}"

def text_keysym(ch: str) -> int:
    """Maps a single-character string to a keysym code."""
    if ch == " ":
        return 32
    if len(ch) == 1 and ch.isprintable():
        return ord(ch)
    return 0

# ---------------------------------------------------------------------------
# Manual CLI (with WebRTC signaling)
# ---------------------------------------------------------------------------

class ManualCLI:
    """Interactive CLI that speaks the server's control protocol correctly."""
    def __init__(self, ws: str, width: int, height: int, normalized: bool,
                 auto_host: bool = True, request_media: bool = True):
        self.ws_url = ws
        self.width = width
        self.height = height
        self.normalized = normalized
        self.auto_host = auto_host
        self.request_media = request_media
        self.signaler: Optional[Signaler] = None
        self.running = True
        self._log_task: Optional[asyncio.Task] = None

        # WebRTC
        self.pc: Optional[RTCPeerConnection] = None

        # Track current pointer location for button events
        self._curx = 0
        self._cury = 0

        # Keyboard mapping provided by server
        self.keysym_map: Dict[str, int] = {}

        # Session ID (from system/init)
        self.session_id: Optional[str] = None

    # ---------------------------------------------------------------------

    def _xy(self, x: float, y: float) -> Tuple[int, int]:
        """Scales normalized coords and clamps to configured size."""
        if self.normalized:
            px = max(0, min(int(x * self.width), self.width - 1))
            py = max(0, min(int(y * self.height), self.height - 1))
        else:
            px = max(0, min(int(x), self.width - 1))
            py = max(0, min(int(y), self.height - 1))
        self._curx, self._cury = px, py
        return px, py

    def _keysym(self, name: str) -> int:
        if name in self.keysym_map:
            return int(self.keysym_map[name])
        return KEYSYM.get(name, text_keysym(name[:1]) if name else 0)

    # ---------------------------------------------------------------------

    async def start(self):
        """Connect, perform optional media signaling, and enter REPL."""
        self.signaler = Signaler(self.ws_url)
        await self.signaler.connect_with_backoff()

        if self.request_media:
            with contextlib.suppress(Exception):
                await self.signaler.send({"event": "signal/request", "payload": {"video": {}, "audio": {}}})

        if self.auto_host:
            with contextlib.suppress(Exception):
                await self.signaler.send({"event": "control/request"})

        # Start background logger and signaling consumers
        self._log_task = asyncio.create_task(self._event_logger())
        self._signal_task = asyncio.create_task(self._consume_signaling())

        print("Connected. Type 'help' for commands. Ctrl+C to exit.")
        while self.running:
            try:
                line = input("neko> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            try:
                await self.handle(line)
            except Exception as e:
                print(f"error: {e}")
        await self.stop()

    async def stop(self):
        """Release host, stop tasks, and close resources."""
        if self.signaler:
            with contextlib.suppress(Exception):
                await self.signaler.send({"event": "control/release"})
        for t in ("_log_task", "_signal_task"):
            task = getattr(self, t, None)
            if task:
                task.cancel()
        if self.pc:
            with contextlib.suppress(Exception):
                await self.pc.close()
            self.pc = None
        if self.signaler:
            with contextlib.suppress(Exception):
                await self.signaler.close()

    # ---------------------------------------------------------------------
    # REPL
    # ---------------------------------------------------------------------

    async def handle(self, line: str):
        """Parses and executes a single REPL command line."""
        args = shlex.split(line)
        if not args:
            return
        cmd, *rest = args
        cmd = cmd.lower()

        if cmd in ("quit", "exit"):
            self.running = False
            return

        # Host control
        if cmd == "host":
            await self.signaler.send({"event": "control/request"})
            print("requested host"); return
        if cmd == "unhost":
            await self.signaler.send({"event": "control/release"})
            print("requested release of host"); return
        if cmd == "who":
            print("See recent [srv] control/host lines for host info."); return

        # Info / config
        if cmd in ("help", "?"):
            self._print_help(); return
        if cmd == "size":
            if not rest:
                print(f"size {self.width}x{self.height}  normalized={self.normalized}")
            else:
                w, h = parse_size(rest[0]); self.width, self.height = w, h
                print(f"ok size -> {w}x{h}")
            return
        if cmd == "raw":
            if not rest:
                print('usage: raw \'{"event":"control/...","payload":{}}\''); return
            msg = json.loads(rest[0]); await self.signaler.send(msg); print("sent"); return

        # Pointer movement
        if cmd == "move":
            x, y = float(rest[0]), float(rest[1])
            px, py = self._xy(x, y)
            await self.signaler.send({"event": "control/move", "payload": {"x": px, "y": py}})
            return

        # Clicks
        if cmd in ("click", "rclick", "lclick", "dblclick", "tap", "hover", "select"):
            button = "left"
            if cmd == "rclick":
                button = "right"
            if cmd == "click" and rest and rest[0] in ("left", "right", "middle"):
                button = rest.pop(0)
            if cmd in ("tap", "hover", "select") and len(rest) >= 2:
                x, y = float(rest[0]), float(rest[1])
                px, py = self._xy(x, y)
                await self.signaler.send({"event": "control/move", "payload": {"x": px, "y": py}})
                if cmd == "hover":
                    return
            if cmd == "dblclick":
                for _ in range(2):
                    await self._button_press(button)
                return
            if cmd in ("click", "rclick", "lclick", "tap", "select"):
                await self._button_press(button)
                return

        # Text and keys
        if cmd == "input":
            if len(rest) < 3:
                print('usage: input <x> <y> "text"'); return
            x, y = float(rest[0]), float(rest[1]); text = " ".join(rest[2:])
            px, py = self._xy(x, y)
            await self.signaler.send({"event": "control/move", "payload": {"x": px, "y": py}})
            await self._button_press("left")
            await self._type_text(text); return
        if cmd == "text":
            if not rest:
                print('usage: text "some text"'); return
            await self._type_text(" ".join(rest)); return
        if cmd == "enter":
            await self._key_once("Enter"); return
        if cmd == "key":
            if not rest:
                print("usage: key <KeyName>"); return
            await self._key_once(rest[0]); return

        if cmd in ("copy", "paste", "cut", "select_all"):
            await self.signaler.send({"event": f"control/{cmd}"})
            return

        # Scroll with deltas
        if cmd == "scroll":
            direction = rest[0] if rest else "down"
            amount = int(rest[1]) if len(rest) > 1 else 120
            dx = dy = 0
            if direction == "up":
                dy = -amount
            elif direction == "down":
                dy = amount
            elif direction == "left":
                dx = -amount
            elif direction == "right":
                dx = amount
            else:
                dy = amount
            await self.signaler.send({
                "event": "control/scroll",
                "payload": {"delta_x": dx, "delta_y": dy, "control_key": False},
            })
            return

        # Gestures
        if cmd == "swipe":
            x1, y1, x2, y2 = map(float, rest[:4])
            p1 = self._xy(x1, y1); p2 = self._xy(x2, y2)
            await self.signaler.send({"event": "control/move", "payload": {"x": p1[0], "y": p1[1]}})
            await self._button_down("left")
            await self.signaler.send({"event": "control/move", "payload": {"x": p2[0], "y": p2[1]}})
            await self._button_up("left"); return
        if cmd == "select_text":
            x1, y1, x2, y2 = map(float, rest[:4])
            p1 = self._xy(x1, y1); p2 = self._xy(x2, y2)
            await self.signaler.send({"event": "control/move", "payload": {"x": p1[0], "y": p1[1]}})
            await self._button_down("left")
            await self.signaler.send({"event": "control/move", "payload": {"x": p2[0], "y": p2[1]}})
            await self._button_up("left"); return

        print(f"unknown command: {cmd}. Try 'help'.")

    def _print_help(self):
        print("""Commands:
  help                         show this help
  quit | exit                  close and exit

  host                         request host (mouse/keyboard) control
  unhost                       release host control
  who                          show info (see live [srv] logs)

  size [WxH]                   show or set virtual size for --norm
  raw '<json>'                 send a raw JSON WS message

  move X Y                     move pointer (pixels or normalized with --norm)
  click [left|right|middle]    click at current pointer
  rclick | lclick | dblclick   right, left, or double click
  hover X Y                    move without clicking
  tap X Y                      alias of click at X Y
  select X Y                   move to X Y then click

  input X Y "text"             click at X Y, then type text
  text "text"                  type text at current focus
  enter                        press Enter
  key KEYNAME                  press a key (ArrowDown, Escape)
  copy | paste | cut | select_all  clipboard commands

  scroll [down|up|left|right] [amount]
  swipe x1 y1 x2 y2            drag gesture
  select_text x1 y1 x2 y2      drag to select text
""")

    # ---------------------------------------------------------------------
    # Correct control protocol helpers
    # ---------------------------------------------------------------------

    async def _button_press(self, button: str):
        """Sends control/buttonpress with current pointer and button code."""
        code = BUTTON_CODES.get(button, 1)
        await self.signaler.send({"event": "control/buttonpress",
                                  "payload": {"x": self._curx, "y": self._cury, "code": code}})

    async def _button_down(self, button: str):
        code = BUTTON_CODES.get(button, 1)
        await self.signaler.send({"event": "control/buttondown",
                                  "payload": {"x": self._curx, "y": self._cury, "code": code}})

    async def _button_up(self, button: str):
        code = BUTTON_CODES.get(button, 1)
        await self.signaler.send({"event": "control/buttonup",
                                  "payload": {"x": self._curx, "y": self._cury, "code": code}})

    async def _key_once(self, key: str):
        ks = self._keysym(key)
        await self.signaler.send({"event": "control/keypress", "payload": {"keysym": ks}})

    async def _key_down(self, key: str):
        ks = self._keysym(key)
        await self.signaler.send({"event": "control/keydown", "payload": {"keysym": ks}})

    async def _key_up(self, key: str):
        ks = self._keysym(key)
        await self.signaler.send({"event": "control/keyup", "payload": {"keysym": ks}})

    async def _type_text(self, text: str):
        """Types a string by sending control/keypress for each character."""
        if len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1]
        for ch in text:
            ks = text_keysym(ch)
            await self.signaler.send({"event": "control/keypress", "payload": {"keysym": ks}})

    # ---------------------------------------------------------------------
    # Background event logger
    # ---------------------------------------------------------------------

    async def _event_logger(self):
        qb = self.signaler.broker
        queues = {
            "chat": qb.topic_queue("chat", maxsize=256),
            "misc": qb.topic_queue("misc", maxsize=256),
        }
        tasks = {asyncio.create_task(q.get()): name for name, q in queues.items()}
        while True:
            done, _ = await asyncio.wait(tasks.keys(), return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                name = tasks.pop(t)
                msg = t.result()
                tasks[asyncio.create_task(queues[name].get())] = name

                ev = msg.get("event", "")
                payload = msg.get("payload", {})

                if ev == "system/heartbeat":
                    await self.signaler.send({"event": "client/heartbeat"})
                    continue

                if ev == "system/init":
                    self.session_id = payload.get("session_id")
                    size = payload.get("screen_size", {})
                    w = size.get("width"); h = size.get("height")
                    if isinstance(w, int) and isinstance(h, int):
                        self.width, self.height = w, h

                if ev == "screen/updated":
                    w = payload.get("width"); h = payload.get("height")
                    if isinstance(w, int) and isinstance(h, int):
                        self.width, self.height = w, h

                if ev == "keyboard/map":
                    mapping = payload.get("map", payload)
                    if isinstance(mapping, dict):
                        self.keysym_map.update({k: int(v) for k, v in mapping.items()})

                if ev == "control/host" and self.auto_host:
                    has_host = payload.get("has_host")
                    host_id = payload.get("host_id")
                    if not has_host or host_id != self.session_id:
                        with contextlib.suppress(Exception):
                            await self.signaler.send({"event": "control/request"})

                if ev.startswith(("system/", "session/", "control/", "signal/", "error/")):
                    print(f"[srv] {ev} :: {json.dumps(payload, ensure_ascii=False)}")

    # ---------------------------------------------------------------------
    # Signaling (SDP/ICE)
    # ---------------------------------------------------------------------

    async def _consume_signaling(self):
        """
        Perform minimal WebRTC handshake:
        - Wait for signal/offer or signal/provide payload.
        - Build RTCPeerConnection with server-provided ICE servers.
        - setRemoteDescription(offer), createAnswer(), setLocalDescription(), send signal/answer.
        - Consume remote signal/candidate; send local candidates back.
        No media tracks are rendered here.
        """
        q = self.signaler.broker.topic_queue("control", maxsize=256)

        offer_msg = None
        while not offer_msg:
            msg = await q.get()
            ev = msg.get("event", "")
            if ev in ("signal/offer", "signal/provide"):
                offer_msg = msg

        payload = offer_msg.get("payload", offer_msg)
        ice_payload = (
            payload.get("ice")
            or payload.get("iceservers")
            or payload.get("iceServers")
            or payload.get("ice_servers")
            or []
        )

        # Map server ICE into aiortc objects
        ice_servers = [
            RTCIceServer(
                urls=srv.get("urls") or srv.get("url"),
                username=srv.get("username"),
                credential=srv.get("credential"),
            )
            for srv in ice_payload
        ]

        config = RTCConfiguration(iceServers=ice_servers)
        pc = RTCPeerConnection(config)
        self.pc = pc

        @pc.on("iceconnectionstatechange")
        def _on_ics():
            logger.info("iceConnectionState -> %s", pc.iceConnectionState)

        @pc.on("connectionstatechange")
        def _on_cs():
            logger.info("connectionState -> %s", pc.connectionState)

        @pc.on("icecandidate")
        async def _on_ic(cand: Optional[RTCIceCandidate]):
            if not cand:
                return
            await self.signaler.send({
                "event": "signal/candidate",
                "payload": {
                    "candidate": cand.candidate,
                    "sdpMid": cand.sdpMid,
                    "sdpMLineIndex": cand.sdpMLineIndex,
                },
            })

        # Set remote offer, create & send answer
        await pc.setRemoteDescription(
            RTCSessionDescription(sdp=payload["sdp"], type=payload.get("type", "offer"))
        )
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        await self.signaler.send({
            "event": "signal/answer",
            "payload": {"sdp": pc.localDescription.sdp, "type": pc.localDescription.type},
        })

        # Consume incoming remote ICE candidates
        ice_q = self.signaler.broker.topic_queue("ice", maxsize=512)
        try:
            while True:
                msg = await ice_q.get()
                if msg.get("event") != "signal/candidate":
                    continue
                pay = msg.get("payload") or {}
                cand_str = pay.get("candidate")
                if not cand_str:
                    continue
                if cand_str.startswith("candidate:"):
                    cand_str = cand_str.split(":", 1)[1]
                ice = candidate_from_sdp(cand_str)
                ice.sdpMid = pay.get("sdpMid")
                ice.sdpMLineIndex = pay.get("sdpMLineIndex")
                with contextlib.suppress(Exception):
                    await pc.addIceCandidate(ice)
        except asyncio.CancelledError:
            pass

# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

async def main():
    ap = argparse.ArgumentParser("neko-manual")
    ap.add_argument("--ws", default=os.environ.get("NEKO_WS"),
                    help="wss://host/api/ws?token=...")
    ap.add_argument("--neko-url", default=os.environ.get("NEKO_URL"),
                    help="https://host[:port], used for REST login when --ws not provided")
    ap.add_argument("--username", default=os.environ.get("NEKO_USER"))
    ap.add_argument("--password", default=os.environ.get("NEKO_PASS"))
    ap.add_argument("--norm", action="store_true",
                    help="treat coords as 0..1, scaled by --size")
    ap.add_argument("--size", default=os.environ.get("NEKO_SIZE", "1280x720"),
                    help="virtual size when --norm is set, e.g. 1920x1080")
    ap.add_argument("--no-auto-host", action="store_true",
                    help="do not auto-request host control on connect")
    ap.add_argument("--no-media", action="store_true",
                    help="do not send signal/request (some servers then ignore control)")
    ap.add_argument("--loglevel", default=os.environ.get("NEKO_LOGLEVEL", "INFO"))
    args = ap.parse_args()

    logging.basicConfig(level=args.loglevel.upper(),
                        format='{"ts":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}')

    ws_url = args.ws
    if not ws_url:
        if not (args.neko_url and args.username and args.password):
            ap.error("provide --ws OR all of --neko-url, --username, --password")
        if any(a.startswith("--password") or a.startswith("--username") for a in sys.argv):
            print("[WARN] prefer env vars NEKO_USER and NEKO_PASS for secrets", file=sys.stderr)
        try:
            ws_url = ws_from_rest_login(args.neko_url, args.username, args.password)
            print(f"[INFO] REST login ok, using WS {ws_url}", file=sys.stderr)
        except Exception as e:
            print(f"REST login failed: {e}", file=sys.stderr); sys.exit(1)

    w, h = parse_size(args.size)
    cli = ManualCLI(
        ws=ws_url,
        width=w,
        height=h,
        normalized=args.norm,
        auto_host=not args.no_auto_host,
        request_media=not args.no_media,
    )
    await cli.start()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
