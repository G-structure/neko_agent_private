#!/usr/bin/env python3
import os, sys, asyncio, json, shlex, logging, contextlib, argparse
from typing import Dict, Any, Tuple, Optional
import requests  # REST login

# If this is in a separate file, import Signaler from your main module
try:
    Signaler  # type: ignore
except NameError:
    from agent import Signaler  # adjust if split

logger = logging.getLogger("neko_manual")

KEYCODES = { "Enter":13, "Backspace":8, "Tab":9, "Escape":27,
             "ArrowLeft":37, "ArrowUp":38, "ArrowRight":39, "ArrowDown":40 }
CTRL_COMBOS = { "copy":("Control","c"), "paste":("Control","v"),
                "cut":("Control","x"), "select_all":("Control","a") }

def parse_size(s: str) -> Tuple[int,int]:
    if "x" in s:
        w,h = s.lower().split("x",1)
        return int(w), int(h)
    raise ValueError("size must look like 1280x720")

def ws_from_rest_login(neko_url: str, username: str, password: str, *, timeout: float = 10.0) -> str:
    """POST to <neko_url>/api/login, extract token, return ws(s) URL."""
    base = neko_url.rstrip("/")
    login = f"{base}/api/login"
    r = requests.post(login, json={"username": username, "password": password}, timeout=timeout)
    r.raise_for_status()
    tok = r.json().get("token")
    if not tok:
        raise RuntimeError("REST login ok but no token in response")
    host = base.split("://",1)[-1]
    scheme = "wss" if base.startswith("https") else "ws"
    return f"{scheme}://{host}/api/ws?token={tok}"

class ManualCLI:
    def __init__(self, ws: str, width: int, height: int, normalized: bool):
        self.ws_url = ws
        self.width = width
        self.height = height
        self.normalized = normalized
        self.signaler: Optional[Signaler] = None
        self.running = True

    def _xy(self, x: float, y: float) -> Tuple[int,int]:
        if self.normalized:
            return max(0, min(int(x*self.width),  self.width-1)), \
                   max(0, min(int(y*self.height), self.height-1))
        return max(0, min(int(x), self.width-1)), max(0, min(int(y), self.height-1))

    async def start(self):
        self.signaler = Signaler(self.ws_url)
        await self.signaler.connect_with_backoff()
        with contextlib.suppress(Exception):
            await self.signaler.send({"event":"session/watch","payload":{"id":"main"}})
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
        if self.signaler:
            with contextlib.suppress(Exception):
                await self.signaler.close()

    async def handle(self, line: str):
        args = shlex.split(line)
        if not args:
            return
        cmd, *rest = args
        cmd = cmd.lower()

        if cmd in ("quit","exit"):
            self.running = False
            return
        if cmd in ("help","?"):
            self._print_help(); return
        if cmd == "size":
            if not rest:
                print(f"size {self.width}x{self.height}  normalized={self.normalized}")
            else:
                w,h = parse_size(rest[0]); self.width,self.height = w,h
                print(f"ok size -> {w}x{h}")
            return
        if cmd == "raw":
            if not rest:
                print("usage: raw '{\"event\":\"control/...\",\"payload\":{}}'"); return
            msg = json.loads(rest[0]); await self.signaler.send(msg); print("sent"); return

        # Pointer
        if cmd == "move":
            x,y = float(rest[0]), float(rest[1])
            px,py = self._xy(x,y)
            await self.signaler.send({"event":"control/move","payload":{"x":px,"y":py}}); return
        if cmd in ("click","rclick","lclick","dblclick","tap","hover","select"):
            button = "left"
            if cmd == "rclick": button = "right"
            if cmd == "click" and rest and rest[0] in ("left","right","middle"):
                button = rest.pop(0)
            if cmd in ("tap","hover","select") and len(rest) >= 2:
                x,y = float(rest[0]), float(rest[1])
                px,py = self._xy(x,y)
                await self.signaler.send({"event":"control/move","payload":{"x":px,"y":py}})
                if cmd == "hover": return
            if cmd == "dblclick":
                for _ in range(2): await self._click(button)
                return
            if cmd in ("click","rclick","lclick","tap","select"):
                await self._click(button); return

        # Text and keys
        if cmd == "input":
            if len(rest) < 3: print('usage: input <x> <y> "text"'); return
            x,y = float(rest[0]), float(rest[1]); text = " ".join(rest[2:])
            px,py = self._xy(x,y)
            await self.signaler.send({"event":"control/move","payload":{"x":px,"y":py}})
            await self._click("left")
            await self._type_text(text); return
        if cmd == "text":
            if not rest: print('usage: text "some text"'); return
            await self._type_text(" ".join(rest)); return
        if cmd == "enter":
            await self._key_once("Enter"); return
        if cmd == "key":
            if not rest: print("usage: key <KeyName>"); return
            await self._key_once(rest[0]); return
        if cmd in CTRL_COMBOS:
            mod, ch = CTRL_COMBOS[cmd]
            await self._key_down(mod); await self._key_once(ch); await self._key_up(mod); return

        # Scroll
        if cmd == "scroll":
            direction = rest[0] if rest else "down"
            amount = int(rest[1]) if len(rest) > 1 else 120
            await self.signaler.send({"event":"control/scroll","payload":{"direction":direction,"amount":amount}}); return

        # Gestures
        if cmd == "swipe":
            x1,y1,x2,y2 = map(float, rest[:4])
            p1 = self._xy(x1,y1); p2 = self._xy(x2,y2)
            await self.signaler.send({"event":"control/move","payload":{"x":p1[0],"y":p1[1]}})
            await self._mouse_down("left")
            await self.signaler.send({"event":"control/move","payload":{"x":p2[0],"y":p2[1]}})
            await self._mouse_up("left"); return
        if cmd == "select_text":
            x1,y1,x2,y2 = map(float, rest[:4])
            p1 = self._xy(x1,y1); p2 = self._xy(x2,y2)
            await self.signaler.send({"event":"control/move","payload":{"x":p1[0],"y":p1[1]}})
            await self._click_down("left")
            await self.signaler.send({"event":"control/move","payload":{"x":p2[0],"y":p2[1]}})
            await self._click_up("left"); return

        print(f"unknown command: {cmd}. Try 'help'.")

    def _print_help(self):
        print("""Commands:
  help                         show this help
  quit | exit                  close and exit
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
  copy | paste | cut | select_all  Ctrl combos

  scroll [down|up|left|right] [amount]
  swipe x1 y1 x2 y2            drag gesture
  select_text x1 y1 x2 y2      drag to select text
""")

    async def _click(self, button: str):
        await self._click_down(button); await self._click_up(button)

    async def _mouse_down(self, button: str):
        await self.signaler.send({"event":"control/mouse","payload":{"button":button,"state":"down"}})

    async def _mouse_up(self, button: str):
        await self.signaler.send({"event":"control/mouse","payload":{"button":button,"state":"up"}})

    async def _click_down(self, button: str):
        await self.signaler.send({"event":"control/click","payload":{"button":button,"state":"down"}})

    async def _click_up(self, button: str):
        await self.signaler.send({"event":"control/click","payload":{"button":button,"state":"up"}})

    async def _key_once(self, key: str):
        code = KEYCODES.get(key, ord(key.upper()[0]) if key and len(key)==1 else 0)
        await self._key_down(key, code); await self._key_up(key, code)

    async def _key_down(self, key: str, code: Optional[int]=None):
        if code is None: code = KEYCODES.get(key, 0)
        await self.signaler.send({"event":"control/key","payload":{"key":key,"code":code,"state":"down"}})

    async def _key_up(self, key: str, code: Optional[int]=None):
        if code is None: code = KEYCODES.get(key, 0)
        await self.signaler.send({"event":"control/key","payload":{"key":key,"code":code,"state":"up"}})

    async def _type_text(self, text: str):
        if len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1]
        for ch in text:
            key = ch if ch != " " else " "
            code = ord(ch.upper()) if ch and ch.isprintable() else 0
            await self._key_down(key, code); await self._key_up(key, code)

async def main_manual():
    ap = argparse.ArgumentParser("neko-manual")
    ap.add_argument("--ws", default=os.environ.get("NEKO_WS"),
                    help="wss://host/api/ws?token=...")
    ap.add_argument("--neko-url", default=os.environ.get("NEKO_URL"),
                    help="https://host[:port], used for REST login when --ws not provided")
    ap.add_argument("--username", default=os.environ.get("NEKO_USER"))
    ap.add_argument("--password", default=os.environ.get("NEKO_PASS"))
    ap.add_argument("--norm", action="store_true",
                    help="treat coords as 0..1, scaled by --size")
    ap.add_argument("--size", default=os.environ.get("NEKO_SIZE","1280x720"),
                    help="virtual size when --norm is set, e.g. 1920x1080")
    ap.add_argument("--loglevel", default=os.environ.get("NEKO_LOGLEVEL","INFO"))
    args = ap.parse_args()

    logging.basicConfig(level=args.loglevel.upper(),
                        format='{"ts":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}')

    ws_url = args.ws
    if not ws_url:
        if not (args.neko_url and args.username and args.password):
            ap.error("provide --ws or all of --neko-url, --username, --password")
        # Nudge away from passing secrets on the command line
        if any(a.startswith("--password") or a.startswith("--username") for a in sys.argv):
            print("[WARN] prefer env vars NEKO_USER and NEKO_PASS for secrets", file=sys.stderr)
        try:
            ws_url = ws_from_rest_login(args.neko_url, args.username, args.password)
            print(f"[INFO] REST login ok, using WS {ws_url}", file=sys.stderr)
        except Exception as e:
            print(f"REST login failed: {e}", file=sys.stderr); sys.exit(1)

    w,h = parse_size(args.size)
    cli = ManualCLI(ws_url, w, h, args.norm)
    await cli.start()

if __name__ == "__main__":
    try:
        asyncio.run(main_manual())
    except KeyboardInterrupt:
        pass
