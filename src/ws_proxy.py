"""
WebSocket Proxy for Neko Agent

This module provides a proxy between the Python agent and the Go WebSocket client.
The Go client handles heartbeats automatically and provides reliable WebSocket connectivity.
"""

import asyncio
import json
import logging
import subprocess
import sys
from typing import Any, Dict, Optional
import contextlib

logger = logging.getLogger("ws_proxy")


class WSProxy:
    """Proxy that communicates with Go WebSocket client via stdin/stdout."""
    
    def __init__(self, ws_url: str):
        self.ws_url = ws_url
        self.process: Optional[subprocess.Popen] = None
        self.reader: Optional[asyncio.StreamReader] = None
        self.writer: Optional[asyncio.StreamWriter] = None
        self.message_handlers = {}
        self._closed = asyncio.Event()
        self._tasks = set()

    async def start(self):
        """Start the Go WebSocket client process."""
        logger.info("Starting Go WebSocket client process")
        
        try:
            # Start the Go WebSocket client
            self.process = await asyncio.create_subprocess_exec(
                "./ws_client", self.ws_url,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={"DEBUG": "1" if logger.getEffectiveLevel() <= logging.DEBUG else "0"}
            )
            
            # Create streams for communication
            self.writer = self.process.stdin
            self.reader = self.process.stdout
            
            # Start message reader
            task = asyncio.create_task(self._read_messages(), name="ws-proxy-reader")
            self._tasks.add(task)
            
            # Monitor process health
            task = asyncio.create_task(self._monitor_process(), name="ws-proxy-monitor")
            self._tasks.add(task)
            
            logger.info("Go WebSocket client started successfully")
            
        except Exception as e:
            logger.error("Failed to start Go WebSocket client: %s", e)
            await self.close()
            raise

    async def send(self, message: Dict[str, Any]):
        """Send a message through the WebSocket."""
        if not self.writer or self._closed.is_set():
            logger.warning("Cannot send message: WebSocket proxy is closed")
            return
            
        try:
            data = json.dumps(message).encode('utf-8') + b'\n'
            self.writer.write(data)
            await self.writer.drain()
            logger.debug("Sent message: %s", message.get("event", "unknown"))
        except Exception as e:
            logger.error("Failed to send message: %s", e)
            await self.close()

    async def _read_messages(self):
        """Read messages from the Go WebSocket client."""
        try:
            while not self._closed.is_set() and self.reader:
                line = await self.reader.readline()
                if not line:
                    logger.info("Go WebSocket client closed stdout")
                    break
                
                try:
                    message = json.loads(line.decode('utf-8').strip())
                    await self._handle_message(message)
                except json.JSONDecodeError as e:
                    logger.warning("Failed to decode message from Go client: %s", e)
                except Exception as e:
                    logger.error("Error handling message: %s", e)
                    
        except asyncio.CancelledError:
            logger.debug("Message reader cancelled")
        except Exception as e:
            logger.error("Message reader error: %s", e)
        finally:
            self._closed.set()

    async def _monitor_process(self):
        """Monitor the Go process health."""
        if not self.process:
            return
            
        try:
            return_code = await self.process.wait()
            logger.error("Go WebSocket client process exited with code %d", return_code)
            
            # Read stderr for error information
            if self.process.stderr:
                stderr_data = await self.process.stderr.read()
                if stderr_data:
                    logger.error("Go client stderr: %s", stderr_data.decode('utf-8'))
                    
        except asyncio.CancelledError:
            logger.debug("Process monitor cancelled")
        except Exception as e:
            logger.error("Process monitor error: %s", e)
        finally:
            self._closed.set()

    async def _handle_message(self, message: Dict[str, Any]):
        """Handle incoming message from WebSocket."""
        event = message.get("event", "")
        
        # Call registered handlers
        for pattern, handler in self.message_handlers.items():
            if event.startswith(pattern):
                try:
                    await handler(message)
                except Exception as e:
                    logger.error("Message handler error for %s: %s", event, e)

    def add_message_handler(self, event_prefix: str, handler):
        """Add a message handler for events starting with the given prefix."""
        self.message_handlers[event_prefix] = handler

    def remove_message_handler(self, event_prefix: str):
        """Remove a message handler."""
        self.message_handlers.pop(event_prefix, None)

    @property
    def is_closed(self) -> bool:
        """Check if the proxy is closed."""
        return self._closed.is_set()

    async def wait_closed(self):
        """Wait until the proxy is closed."""
        await self._closed.wait()

    async def close(self):
        """Close the WebSocket proxy."""
        if self._closed.is_set():
            return
            
        logger.info("Closing WebSocket proxy")
        self._closed.set()
        
        # Cancel all tasks
        for task in self._tasks:
            if not task.done():
                task.cancel()
        
        # Wait for tasks to complete
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        
        # Close streams
        if self.writer:
            with contextlib.suppress(Exception):
                self.writer.close()
                await self.writer.wait_closed()
        
        # Terminate process
        if self.process and self.process.returncode is None:
            logger.info("Terminating Go WebSocket client process")
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                logger.warning("Go process didn't terminate gracefully, killing")
                self.process.kill()
                await self.process.wait()
        
        logger.info("WebSocket proxy closed")


class WSProxyBroker:
    """Message broker that works with WSProxy instead of direct WebSocket connection."""
    
    def __init__(self, proxy: WSProxy):
        self.proxy = proxy
        self.queues = {}
        self.latest = {}
        self.waiters = {}
        
        # Set up message routing
        proxy.add_message_handler("signal/", self._handle_signal)
        proxy.add_message_handler("system/", self._handle_system)
        proxy.add_message_handler("control/", self._handle_control)
        proxy.add_message_handler("screen/", self._handle_system)
        proxy.add_message_handler("keyboard/", self._handle_system)
        proxy.add_message_handler("session/", self._handle_system)
        proxy.add_message_handler("error/", self._handle_system)
        proxy.add_message_handler("chat/", self._handle_chat)

    async def _handle_signal(self, msg):
        """Handle signal messages."""
        event = msg.get("event", "")
        if event == "signal/video":
            await self._set_latest("video", msg)
        elif event == "signal/candidate":
            await self._put_queue("ice", msg)
        elif event in {"signal/offer", "signal/provide", "signal/answer", "signal/close"}:
            await self._put_queue("control", msg)
        else:
            await self._put_queue("signal", msg)

    async def _handle_system(self, msg):
        """Handle system messages."""
        await self._put_queue("system", msg)

    async def _handle_control(self, msg):
        """Handle control messages."""
        await self._put_queue("control", msg)

    async def _handle_chat(self, msg):
        """Handle chat messages."""
        await self._put_queue("chat", msg)

    async def _put_queue(self, topic: str, msg: Dict[str, Any]):
        """Put message in topic queue."""
        if topic not in self.queues:
            self.queues[topic] = asyncio.Queue(maxsize=512)
        
        try:
            self.queues[topic].put_nowait(msg)
        except asyncio.QueueFull:
            logger.warning("Queue %s is full, dropping message", topic)

    async def _set_latest(self, topic: str, msg: Dict[str, Any]):
        """Set latest message for topic."""
        if topic not in self.latest:
            self.latest[topic] = LatestOnly()
        self.latest[topic].set(msg)

    def topic_queue(self, topic: str, maxsize: int = 512) -> asyncio.Queue:
        """Get or create a topic queue."""
        if topic not in self.queues:
            self.queues[topic] = asyncio.Queue(maxsize=maxsize)
        return self.queues[topic]

    def topic_latest(self, topic: str):
        """Get or create a topic latest holder."""
        if topic not in self.latest:
            self.latest[topic] = LatestOnly()
        return self.latest[topic]


class LatestOnly:
    """Helper class to store only the latest value."""
    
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