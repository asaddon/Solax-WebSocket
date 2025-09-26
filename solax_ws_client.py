"""WebSocket client for SolaX Cloud (async, reconnecting)."""
from __future__ import annotations
import asyncio
import json
import hashlib
import logging
import ssl
from typing import Callable, Dict, Any, Optional
import aiohttp
import websockets
from datetime import datetime, timedelta
import socket
import uuid

_LOGGER = logging.getLogger(__name__)

LOGIN_URL = "https://euapi.solaxcloud.com/unionUser/web/v2/public/login"
WS_MAX_SIZE = 2**20  # 1MB max message size
RECONNECT_MAX_DELAY = 300  # Max reconnect delay in seconds

def _create_ssl_context() -> ssl.SSLContext:
    """Create and configure SSL context."""
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    ctx.options |= ssl.OP_NO_SSLv2 | ssl.OP_NO_SSLv3 | ssl.OP_NO_TLSv1 | ssl.OP_NO_TLSv1_1
    # Removed restrictive ciphers to use system defaults for broader compatibility
    # ctx.set_ciphers("ECDHE-RSA-AES256-GCM-SHA384:ECDHE-RSA-AES128-GCM-SHA256")
    try:
        ctx.load_default_certs()
    except Exception as e:
        _LOGGER.warning("Failed to load default certs: %s", e)
    return ctx

SSL_CONTEXT = _create_ssl_context()

class SolaxWebSocketClient:
    """WebSocket client for SolaX Cloud with automatic reconnection."""

    def __init__(
        self,
        username: str,
        password: str,
        inverter_sn: str,
        wifi_sn: str,
        data_callback: Callable[[Dict[str, Any]], None],
        session: Optional[aiohttp.ClientSession] = None,
    ) -> None:
        """Initialize the WebSocket client."""
        self.username = username
        self.password = password
        self.inverter_sn = inverter_sn or ""
        self.wifi_sn = wifi_sn or ""
        self._data_callback = data_callback
        self._session = session or aiohttp.ClientSession()
        self._session_owned = session is None
        self._token: Optional[str] = None
        self._user_id: Optional[str] = None
        self._token_expiry: Optional[datetime] = None
        self._stop = False
        self._ws: Optional[websockets.WebSocketClientProtocol] = None

    async def _login(self) -> None:
        """Authenticate with SolaX Cloud."""
        payload = {
            "loginName": self.username,
            "password": hashlib.md5(self.password.encode()).hexdigest(),
            "service": "",
        }
        headers = {"Content-Type": "application/json"}
        for attempt in range(3):
            try:
                async with self._session.post(
                    LOGIN_URL, json=payload, headers=headers, timeout=10
                ) as resp:
                    data = await resp.json()
                    if data.get("code") != 0:
                        raise Exception(f"Login failed: {data.get('msg', 'Unknown error')}")
                    result = data["result"]
                    self._token = result["token"]
                    self._user_id = result["userId"]
                    self._token_expiry = datetime.utcnow() + timedelta(minutes=50)
                    _LOGGER.info("Logged in successfully, user_id=%s", self._user_id)
                    return
            except Exception as e:
                _LOGGER.warning("Login attempt %d failed: %s", attempt + 1, e)
                if attempt < 2:
                    await asyncio.sleep(2)
                else:
                    raise Exception("Login failed after 3 attempts") from e

    async def _ensure_token(self) -> None:
        """Ensure a valid token is available."""
        if not self._token or datetime.utcnow() >= self._token_expiry:
            await self._login()

    def _build_ws_url(self) -> str:
        """Build the WebSocket URL."""
        rid = str(uuid.uuid4())
        return f"wss://euapi.solaxcloud.com/websocket/{self._user_id}/{self._token}/{rid}"

    async def run_forever(self) -> None:
        """Run the WebSocket client with reconnection logic."""
        attempt = 0
        while not self._stop:
            attempt += 1
            try:
                await self._ensure_token()
                ws_url = self._build_ws_url()
                _LOGGER.debug("Connection attempt %d to %s", attempt, ws_url)
                async with websockets.connect(
                    ws_url, ping_interval=None, ssl=SSL_CONTEXT, max_size=WS_MAX_SIZE
                ) as ws:
                    self._ws = ws
                    _LOGGER.info("Connected to WebSocket on attempt %d", attempt)
                    attempt = 0
                    list_cmd = {
                        "type": 2,
                        "version": 6,
                        "data": {"inverterSn": self.inverter_sn, "wifiSn": self.wifi_sn},
                        "command": "LIST",
                    }
                    await ws.send(json.dumps(list_cmd))
                    keepalive = asyncio.create_task(self._keepalive(ws))
                    try:
                        async for message in ws:
                            if self._stop:
                                _LOGGER.debug("Stopping WebSocket due to stop flag")
                                break
                            try:
                                payload = json.loads(message)
                                if payload.get("type") == "COMMAND":
                                    await ws.send(json.dumps({"command": "PONG"}))
                                    continue
                                result = payload.get("result")
                                if result:
                                    parsed: Dict[str, Any] = {}
                                    for arrkey in ("inverter", "battery"):
                                        for item in result.get(arrkey, []):
                                            code = item.get("code")
                                            value = item.get("value")
                                            if code is not None and value is not None:
                                                parsed[code] = value
                                    if parsed and self._data_callback:
                                        self._data_callback(parsed)
                            except json.JSONDecodeError as e:
                                _LOGGER.error("Invalid JSON received: %s", e)
                            except Exception as e:
                                _LOGGER.exception("Message processing error: %s", e)
                            await asyncio.sleep(0)
                    finally:
                        keepalive.cancel()
                        self._ws = None
            except asyncio.CancelledError:
                _LOGGER.info("WebSocket client cancelled")
                self._stop = True
                break
            except socket.gaierror as exc:
                _LOGGER.error("DNS resolution failed on attempt %d: %s", attempt, exc)
                sleep_time = min(5 * (2 ** (attempt - 1)), RECONNECT_MAX_DELAY)
                await asyncio.sleep(sleep_time)
            except websockets.exceptions.ConnectionClosedError as exc:
                _LOGGER.warning("WebSocket connection closed: %s", exc)
                sleep_time = min(5 * (2 ** (attempt - 1)), RECONNECT_MAX_DELAY)
                await asyncio.sleep(sleep_time)
            except Exception as exc:
                _LOGGER.error("WebSocket error on attempt %d: %s", attempt, exc)
                sleep_time = min(5 * (2 ** (attempt - 1)), RECONNECT_MAX_DELAY)
                await asyncio.sleep(sleep_time)

        if self._session_owned:
            await self._session.close()
        self._ws = None

    async def _keepalive(self, ws: websockets.WebSocketClientProtocol) -> None:
        """Send periodic PING messages to keep the connection alive."""
        try:
            while not self._stop:
                await asyncio.sleep(15)
                await ws.send(json.dumps({"command": "PING"}))
        except Exception as e:
            _LOGGER.debug("Keepalive task error: %s", e)
        except asyncio.CancelledError:
            _LOGGER.debug("Keepalive task cancelled")

    async def close(self) -> None:
        """Close the WebSocket client and cleanup resources."""
        self._stop = True
        if self._ws:
            try:
                await self._ws.close()
            except Exception as e:
                _LOGGER.debug("Error closing WebSocket: %s", e)
            self._ws = None
        if self._session_owned:
            try:
                await self._session.close()
            except Exception:
                _LOGGER.debug("Error closing HTTP session")