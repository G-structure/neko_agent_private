#!/usr/bin/env python3
"""
agent_with_go_ws.py — Production-ready ShowUI-2B Neko v3 WebRTC GUI agent with Go WebSocket proxy.

This agent uses a Go WebSocket client process to handle WebSocket connections and automatic
heartbeats, solving the issue of heartbeat timing during model inference delays.

The Go process handles:
- WebSocket connection management
- Automatic heartbeat responses (every 5 seconds)
- Connection recovery and reconnection
- Message queueing

The Python agent focuses on:
- AI model inference
- WebRTC signaling
- Control protocol implementation
- Frame processing
"""

# Import the existing agent code and modify the Signaler class
import sys
import os

# Add the src directory to the path so we can import modules
sys.path.insert(0, os.path.join(os.path.dirname(__file__)))

# Import everything from the original agent except what we'll override
from agent import *
from ws_proxy import WSProxy, WSProxyBroker

# Override the Signaler class to use Go WebSocket proxy
class GoSignaler:
    """Signaler that uses Go WebSocket client for reliable heartbeat handling."""
    
    def __init__(self, url: str, **wsopts):
        self.url = url
        self.wsopts = wsopts  # Not used with Go client, but kept for compatibility
        self.proxy: Optional[WSProxy] = None
        self._tasks: Set[asyncio.Task] = set()
        self._sendq: asyncio.Queue = asyncio.Queue(maxsize=256)
        self.broker: Optional[WSProxyBroker] = None
        self._closed = asyncio.Event()

    async def connect_with_backoff(self):
        """Connect with Go WebSocket proxy."""
        logger.info("Starting Go WebSocket proxy for: %s", self.url)
        
        try:
            # Create and start the WebSocket proxy
            self.proxy = WSProxy(self.url)
            await self.proxy.start()
            
            # Create broker that routes messages from proxy
            self.broker = WSProxyBroker(self.proxy)
            
            # Start send loop to handle queued messages
            self._tasks.add(asyncio.create_task(self._send_loop(), name="go-ws-send"))
            
            self._closed.clear()
            logger.info("Go WebSocket proxy connected successfully")
            return self
            
        except Exception as e:
            logger.error("Go WebSocket proxy connection failed: %s", e)
            await self.close()
            raise

    async def close(self):
        """Close the Go WebSocket proxy."""
        self._closed.set()
        
        # Cancel tasks
        for t in list(self._tasks):
            if not t.done():
                t.cancel()
        self._tasks.clear()
        
        # Close proxy
        if self.proxy:
            await self.proxy.close()
            self.proxy = None
            
        self.broker = None

    async def _send_loop(self):
        """Send loop that forwards queued messages to Go client."""
        try:
            while not self._closed.is_set() and self.proxy:
                msg = await self._sendq.get()
                if self.proxy and not self.proxy.is_closed:
                    await self.proxy.send(msg)
                else:
                    logger.warning("Cannot send message: Go proxy is closed")
                    break
        except asyncio.CancelledError:
            logger.info("Go WebSocket send loop cancelled")
        except Exception as e:
            logger.error("Go WebSocket send loop error: %s", e)
        finally:
            self._closed.set()

    async def send(self, msg: Dict[str, Any]) -> None:
        """Queue a message to be sent via Go WebSocket client."""
        if self._closed.is_set():
            logger.warning("Cannot queue message: signaler is closed")
            return
            
        try:
            await self._sendq.put(msg)
        except Exception as e:
            logger.error("Failed to queue message: %s", e)

    @property
    def ws(self):
        """Compatibility property - returns proxy status."""
        return self.proxy if self.proxy and not self.proxy.is_closed else None


# Create a modified NekoAgent that uses GoSignaler
class GoNekoAgent(NekoAgent):
    """NekoAgent that uses Go WebSocket client for reliable heartbeat handling."""
    
    def __init__(self, *args, **kwargs):
        # Create the agent with the original signaler temporarily
        super().__init__(*args, **kwargs)
        
        # Replace the signaler with Go version
        ws_url = self.signaler.url
        wsopts = self.signaler.wsopts
        self.signaler = GoSignaler(ws_url, **wsopts)

    async def _consume_system_topic(self) -> None:
        """Override system topic consumer to remove heartbeat handling (Go client handles it)."""
        q = self.signaler.broker.topic_queue("system")
        try:
            while not self.shutdown.is_set():
                msg = await q.get()
                ev = msg.get("event","")
                payload = msg.get("payload", {})

                # Skip heartbeat handling - Go client handles this automatically
                if ev == "system/heartbeat":
                    logger.debug("Heartbeat handled by Go client (skipped in Python)")
                    continue

                # Initial session metadata
                if ev == "system/init" and isinstance(payload, dict):
                    self.session_id = payload.get("session_id") or self.session_id
                    if (size := payload.get("screen_size")) and isinstance(size, dict):
                        w = int(size.get("width", self.screen_size[0]))
                        h = int(size.get("height", self.screen_size[1]))
                        self.screen_size = (w,h)
                        logger.info("Initial screen size %dx%d", w, h)
                    continue

                # Screen size update
                if ev == "screen/updated" and isinstance(payload, dict):
                    if "width" in payload and "height" in payload:
                        self.screen_size = (int(payload["width"]), int(payload["height"]))
                        logger.info("Screen size changed to %dx%d", *self.screen_size)
                    continue

                # Host changes: re-request if lost
                if ev == "control/host" and isinstance(payload, dict):
                    host_id = payload.get("host_id")
                    has_host = payload.get("has_host")
                    if (not has_host) or (self.session_id and host_id != self.session_id):
                        logger.info("Host control lost/changed — re-requesting.")
                        asyncio.create_task(self.signaler.send({"event": "control/request"}))
                    continue

                # Keyboard map updates (two shapes supported)
                if ev == "keyboard/map":
                    mapping = None
                    if isinstance(payload, dict):
                        if "map" in payload and isinstance(payload["map"], dict):
                            mapping = payload["map"]
                        else:
                            mapping = payload
                    if isinstance(mapping, dict):
                        KEYSYM.update({str(k): int(v) for k,v in mapping.items() if isinstance(v, int)})
                        logger.info("Keyboard map updated (+%d entries).", len(mapping))
                    continue

                # Error routing
                if ev.startswith("error/"):
                    logger.error("[server] %s :: %s", ev, json.dumps(payload, ensure_ascii=False))
                    continue

        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error("System consumer error: %s", e, exc_info=True)

    async def _main_loop(self) -> None:
        """Override main loop to check Go proxy connection status."""
        history: List[Dict[str, Any]] = []
        step = 0
        try:
            while not self.shutdown.is_set() and step < self.max_steps:
                navigation_steps.inc()
                if not self.frame_source:
                    await asyncio.sleep(0.01); continue
                
                # Check if Go proxy connection is still alive
                if not self.signaler.proxy or self.signaler.proxy.is_closed:
                    logger.warning("Go WebSocket proxy is closed, stopping navigation loop")
                    break
                    
                img = await self.frame_source.get()
                if img is None:
                    await asyncio.sleep(0.01); continue
                # Resize for model while preserving action coords (we keep normalized)
                img = resize_and_validate_image(img)
                act = await self._navigate_once(img, history, step)
                if not act or act.get("action") == "ANSWER":
                    break
                history.append(act)
                step += 1
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            logger.info("🚫 Navigation loop cancelled - shutting down gracefully")
        except Exception as e:
            logger.error("❌ Navigation loop error: %s", e, exc_info=True)
        finally:
            if self.shutdown.is_set():
                logger.info("🏁 Agent shutdown requested: steps completed=%d", step)
            else:
                logger.info("Run complete: steps=%d", step)


# Modified main function to use GoNekoAgent
async def main() -> None:
    import argparse

    p = argparse.ArgumentParser("neko_agent_go_ws", description="Production-ready Neko v3 WebRTC agent (ShowUI-2B) with Go WebSocket proxy")
    p.add_argument("--ws",         default=os.environ.get("NEKO_WS", None), help="wss://…/api/ws?token=…  (direct; else REST)")
    p.add_argument("--task",       default=os.environ.get("NEKO_TASK", "Search the weather"), help="Navigation task")
    p.add_argument("--mode",       default=os.environ.get("NEKO_MODE", "web"), choices=list(ACTION_SPACES.keys()), help="Mode: web or phone")
    p.add_argument("--max-steps",  type=int, default=MAX_STEPS, help="Max navigation steps")
    p.add_argument("--metrics-port", type=int, default=DEFAULT_METRIC_PORT, help="Prometheus metrics port")
    p.add_argument("--loglevel",   default=os.environ.get("NEKO_LOGLEVEL","INFO"), help="Logging level")
    p.add_argument("--no-audio",   dest="audio", action="store_false", help="Disable audio stream")
    p.add_argument("--neko-url",   default=os.environ.get("NEKO_URL",None), help="Base https://host for REST login")
    p.add_argument("--username",   default=os.environ.get("NEKO_USER",None), help="REST username")
    p.add_argument("--password",   default=os.environ.get("NEKO_PASS",None), help="REST password")
    p.set_defaults(audio=AUDIO_DEFAULT)
    args = p.parse_args()

    logging.getLogger().setLevel(args.loglevel.upper())

    # Check if Go WebSocket client exists
    go_client_path = os.path.join(os.path.dirname(__file__), "..", "ws_client")
    if not os.path.exists(go_client_path):
        logger.error("Go WebSocket client not found at %s. Please build it first with: go build -o ws_client ws_client.go", go_client_path)
        sys.exit(1)

    logger.info("Loading model/processor ...")
    # Determine device/dtype
    device = "cpu"
    dtype = torch.float32
    if torch.cuda.is_available():
        device = "cuda"
        dtype = torch.bfloat16
    elif torch.backends.mps.is_available():
        os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"
        try:
            _ = torch.zeros(1, dtype=torch.bfloat16, device="mps")
            dtype = torch.bfloat16
        except RuntimeError:
            dtype = torch.float32
        device = "mps"
        os.makedirs(OFFLOAD_FOLDER, exist_ok=True)

    model_kwargs: Dict[str, Any] = {"torch_dtype": dtype, "device_map": "auto"}
    if device == "mps":
        model_kwargs.update({"offload_folder": OFFLOAD_FOLDER, "offload_state_dict": True})

    model = Qwen2VLForConditionalGeneration.from_pretrained(REPO_ID, **model_kwargs).eval()
    processor = AutoProcessor.from_pretrained(
        REPO_ID,
        size={"shortest_edge": SIZE_SHORTEST_EDGE, "longest_edge": SIZE_LONGEST_EDGE},
        trust_remote_code=True
    )

    ws_url = args.ws
    if not ws_url or ws_url == DEFAULT_WS:
        if not (args.neko_url and args.username and args.password):
            p.error("Provide --ws OR all of --neko-url, --username, --password")
        if any(a.startswith("--password") or a.startswith("--username") for a in sys.argv):
            print("[WARN] Consider env vars for secrets.", file=sys.stderr)
        try:
            base = args.neko_url.rstrip("/")
            r = requests.post(f"{base}/api/login", json={"username":args.username,"password":args.password}, timeout=10)
            r.raise_for_status()
            tok = r.json().get("token")
            if not tok:
                raise RuntimeError("REST login ok, but no token in response")
            host = base.split("://",1)[-1].rstrip("/")
            scheme = "wss" if base.startswith("https") else "ws"
            ws_url = f"{scheme}://{host}/api/ws?token={tok}"
            print(f"[INFO] REST login OK, WS={ws_url}", file=sys.stderr)
        except Exception as e:
            print(f"REST login failed: {e}", file=sys.stderr); sys.exit(1)
    elif any((args.neko_url, args.username, args.password)):
        print("[WARN] --ws provided; ignoring REST args", file=sys.stderr)

    # Use GoNekoAgent instead of NekoAgent
    agent = GoNekoAgent(
        model=model,
        processor=processor,
        ws_url=ws_url,
        nav_task=args.task,
        nav_mode=args.mode,
        max_steps=args.max_steps,
        metrics_port=args.metrics_port,
        audio=args.audio,
    )
    
    logger.info("🚀 Starting Neko agent with Go WebSocket proxy")
    logger.info("💓 Automatic heartbeats will be handled by Go client")
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())