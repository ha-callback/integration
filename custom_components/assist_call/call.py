"""A single phone call: the audio WebSocket between Home Assistant and the app.

Wire protocol (one WebSocket per call). The app opens it as soon as the phone
rings, so Home Assistant can stop the ringing when someone else answers; if
that early connection fails, the app connects again when the user answers.

Server -> app (JSON text frames)
    {"type": "audio_start", "id": n, "rate": 16000, "width": 2, "channels": 1}
        followed by binary frames of little-endian PCM, then
    {"type": "audio_end", "id": n}
    {"type": "play_url", "id": n, "url": "/api/..."}   media the app fetches
    {"type": "tone", "id": n, "name": "preannounce"}    app-generated sound
    {"type": "listen"}            start streaming the microphone
    {"type": "stop_listening"}    stop streaming the microphone
    {"type": "transcript", "role": "assistant"|"user", "text": "..."}
    {"type": "hangup", "reason": "..."}
    {"type": "cancel", "reason": "answered_elsewhere"|...}   stop ringing

App -> server
    {"type": "ringing"}           connected while still ringing
    {"type": "decline", "reason": "declined"|"missed"}
    {"type": "ready"}             answered and the CallKit audio session is active
    {"type": "played", "id": n}   playback of item n finished
    {"type": "hangup"}
    binary frames: microphone audio, 16 kHz 16-bit mono PCM (only while
    listening)
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import contextlib
import json
import logging
import time
from typing import Any

from aiohttp import WSMsgType, web

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from .const import AUDIO_CHUNK_BYTES

_LOGGER = logging.getLogger(__name__)

# Seconds without microphone audio before the STT stream is closed.
AUDIO_IDLE_TIMEOUT = 8
# Extra seconds allowed for playback on top of the audio's own duration.
PLAYBACK_GRACE = 8
# Longest we wait for the app to play a URL or a tone.
MEDIA_PLAYBACK_TIMEOUT = 300
MAX_QUEUED_CHUNKS = 500  # ~ 50 s of audio


class CallError(HomeAssistantError):
    """The call could not be completed."""


class CallEndedError(CallError):
    """The call ended while waiting for something."""


class CallSession:
    """State of one call to one phone."""

    def __init__(
        self,
        hass: HomeAssistant,
        call_id: str,
        device_id: str,
        answer_timeout: float = 60,
    ) -> None:
        """Initialize."""
        self.hass = hass
        self.call_id = call_id
        self.device_id = device_id
        self._answer_deadline = time.monotonic() + answer_timeout
        self.end_reason: str | None = None
        self._ws: web.WebSocketResponse | None = None
        self._ready = asyncio.Event()
        self._ended = asyncio.Event()
        self._audio_queue: asyncio.Queue[bytes | None] = asyncio.Queue(
            MAX_QUEUED_CHUNKS
        )
        self._listening = False
        self._seq = 0
        self._playback: dict[int, asyncio.Future[None]] = {}
        self._send_lock = asyncio.Lock()
        self._hangup_unsub: CALLBACK_TYPE | None = None
        self._end_listeners: list[Callable[[CallSession], None]] = []

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def active(self) -> bool:
        """Return True while the call is connected."""
        return self._ready.is_set() and not self._ended.is_set()

    @property
    def ended(self) -> bool:
        """Return True once the call is over."""
        return self._ended.is_set()

    @callback
    def add_end_listener(self, listener: Callable[[CallSession], None]) -> None:
        """Call listener once when the call ends."""
        self._end_listeners.append(listener)

    @property
    def ringing(self) -> bool:
        """Return True while waiting for the user to answer."""
        return not self._ready.is_set() and not self._ended.is_set()

    async def async_wait_answered(self, timeout: float | None = None) -> None:
        """Wait until the app has answered and its audio is ready.

        Without a timeout, waits until the ring deadline set at creation.
        """
        if timeout is None:
            timeout = max(0.0, self._answer_deadline - time.monotonic())
        ready = asyncio.ensure_future(self._ready.wait())
        ended = asyncio.ensure_future(self._ended.wait())
        try:
            done, _ = await asyncio.wait(
                {ready, ended}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            ready.cancel()
            ended.cancel()
        if self._ended.is_set():
            raise CallError(f"Call was not answered ({self.end_reason})")
        if not done:
            self.async_end("no_answer")
            raise CallError("Call was not answered (timed out)")

    @callback
    def async_end(self, reason: str) -> None:
        """Mark the call as over and release everything waiting on it."""
        if self._ended.is_set():
            return
        _LOGGER.debug("Call %s ended: %s", self.call_id, reason)
        self.end_reason = reason
        self._ended.set()
        self.cancel_scheduled_hangup()
        self._listening = False
        with contextlib.suppress(asyncio.QueueFull):
            self._audio_queue.put_nowait(None)
        for fut in self._playback.values():
            if not fut.done():
                fut.set_exception(CallEndedError(f"Call ended ({reason})"))
        self._playback.clear()
        for listener in self._end_listeners:
            listener(self)
        self._end_listeners.clear()

    async def async_cancel(self, reason: str) -> None:
        """Stop a call that is still ringing (e.g. answered on another phone)."""
        if self._ended.is_set():
            return
        with contextlib.suppress(Exception):
            await self._send_json({"type": "cancel", "reason": reason})
        self.async_end(reason)
        if self._ws is not None and not self._ws.closed:
            with contextlib.suppress(Exception):
                await self._ws.close()

    async def async_hangup(self, reason: str = "done") -> None:
        """Hang up from the Home Assistant side."""
        if self._ended.is_set():
            return
        with contextlib.suppress(Exception):
            await self._send_json({"type": "hangup", "reason": reason})
        self.async_end(reason)
        if self._ws is not None and not self._ws.closed:
            with contextlib.suppress(Exception):
                await self._ws.close()

    @callback
    def schedule_hangup(self, delay: float) -> None:
        """Hang up after delay seconds unless something else uses the call."""
        self.cancel_scheduled_hangup()
        if self._ended.is_set():
            return

        @callback
        def _hangup(_now: Any) -> None:
            self._hangup_unsub = None
            self.hass.async_create_task(self.async_hangup("done"))

        self._hangup_unsub = async_call_later(self.hass, delay, _hangup)

    @callback
    def cancel_scheduled_hangup(self) -> None:
        """Cancel a pending scheduled hangup."""
        if self._hangup_unsub is not None:
            self._hangup_unsub()
            self._hangup_unsub = None

    # ------------------------------------------------------------------
    # WebSocket
    # ------------------------------------------------------------------

    async def async_handle_websocket(
        self, request: web.Request
    ) -> web.WebSocketResponse:
        """Serve the call's audio WebSocket."""
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=1024 * 1024)
        await ws.prepare(request)

        busy = self._ws is not None and not self._ws.closed
        if busy or self._ended.is_set():
            await ws.close(message=b"call not available")
            return ws

        self._ws = ws
        _LOGGER.debug("Call %s connected", self.call_id)
        try:
            async for msg in ws:
                if msg.type is WSMsgType.BINARY:
                    if self._listening:
                        try:
                            self._audio_queue.put_nowait(msg.data)
                        except asyncio.QueueFull:
                            _LOGGER.debug("Dropping audio, STT is not keeping up")
                elif msg.type is WSMsgType.TEXT:
                    if not self._handle_message(msg.data):
                        break
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            if self._ws is ws:
                self._ws = None
            if self._ready.is_set() or self.end_reason is not None:
                self.async_end(self.end_reason or "remote_hangup")
            # Otherwise the early (ringing) connection dropped: the app
            # reconnects if the user answers, and the ring deadline still applies.
        return ws

    def _handle_message(self, raw: str) -> bool:
        """Handle a JSON message. Return False to close the socket."""
        try:
            msg = json.loads(raw)
        except ValueError:
            _LOGGER.warning("Invalid message from app: %s", raw[:200])
            return True
        msg_type = msg.get("type")
        if msg_type == "ready":
            self._ready.set()
        elif msg_type == "ringing":
            _LOGGER.debug("Call %s is ringing", self.call_id)
        elif msg_type == "decline":
            reason = msg.get("reason")
            self.end_reason = reason if reason in ("declined", "missed") else "declined"
            return False
        elif msg_type == "played":
            fut = self._playback.pop(msg.get("id"), None)
            if fut is not None and not fut.done():
                fut.set_result(None)
        elif msg_type == "hangup":
            self.end_reason = "remote_hangup"
            return False
        else:
            _LOGGER.debug("Ignoring message from app: %s", msg)
        return True

    async def _send_json(self, msg: dict[str, Any]) -> None:
        if self._ws is None or self._ws.closed:
            raise CallEndedError("Call is not connected")
        async with self._send_lock:
            await self._ws.send_str(json.dumps(msg))

    @callback
    def send_json_background(self, msg: dict[str, Any]) -> None:
        """Send a message without waiting (from callbacks)."""

        async def _send() -> None:
            with contextlib.suppress(CallError, ConnectionError):
                await self._send_json(msg)

        self.hass.async_create_task(_send(), eager_start=True)

    # ------------------------------------------------------------------
    # Playback
    # ------------------------------------------------------------------

    def _new_playback(self) -> tuple[int, asyncio.Future[None]]:
        if self._ended.is_set():
            raise CallEndedError(f"Call ended ({self.end_reason})")
        self._seq += 1
        fut: asyncio.Future[None] = self.hass.loop.create_future()
        self._playback[self._seq] = fut
        return self._seq, fut

    async def _await_playback(
        self, play_id: int, fut: asyncio.Future[None], timeout: float
    ) -> None:
        try:
            async with asyncio.timeout(timeout):
                await fut
        except TimeoutError:
            _LOGGER.warning("Phone did not confirm playback in %.0fs", timeout)
        finally:
            self._playback.pop(play_id, None)

    async def async_play_pcm(
        self, pcm: bytes, rate: int, width: int, channels: int
    ) -> None:
        """Send raw PCM to the phone and wait until it has been played."""
        play_id, fut = self._new_playback()
        async with self._send_lock:
            if self._ws is None or self._ws.closed:
                raise CallEndedError("Call is not connected")
            await self._ws.send_str(
                json.dumps(
                    {
                        "type": "audio_start",
                        "id": play_id,
                        "rate": rate,
                        "width": width,
                        "channels": channels,
                    }
                )
            )
            for start in range(0, len(pcm), AUDIO_CHUNK_BYTES):
                await self._ws.send_bytes(pcm[start : start + AUDIO_CHUNK_BYTES])
            await self._ws.send_str(json.dumps({"type": "audio_end", "id": play_id}))
        duration = len(pcm) / (rate * width * channels)
        await self._await_playback(play_id, fut, duration + PLAYBACK_GRACE)

    async def async_play_url(self, url: str) -> None:
        """Ask the phone to fetch and play media, and wait until it is done."""
        play_id, fut = self._new_playback()
        await self._send_json({"type": "play_url", "id": play_id, "url": url})
        await self._await_playback(play_id, fut, MEDIA_PLAYBACK_TIMEOUT)

    async def async_play_tone(self, name: str) -> None:
        """Ask the phone to play one of its built-in tones."""
        play_id, fut = self._new_playback()
        await self._send_json({"type": "tone", "id": play_id, "name": name})
        await self._await_playback(play_id, fut, 10)

    @callback
    def send_transcript(self, role: str, text: str) -> None:
        """Show a line of the conversation in the app."""
        if text:
            self.send_json_background(
                {"type": "transcript", "role": role, "text": text}
            )

    # ------------------------------------------------------------------
    # Microphone
    # ------------------------------------------------------------------

    @callback
    def start_listening(self) -> None:
        """Ask the phone to stream its microphone."""
        if self._ended.is_set():
            raise CallEndedError(f"Call ended ({self.end_reason})")
        while not self._audio_queue.empty():
            self._audio_queue.get_nowait()
        self._listening = True
        self.send_json_background({"type": "listen"})

    @callback
    def stop_listening(self) -> None:
        """Ask the phone to stop streaming its microphone."""
        if not self._listening:
            return
        self._listening = False
        with contextlib.suppress(asyncio.QueueFull):
            self._audio_queue.put_nowait(None)
        if not self._ended.is_set():
            self.send_json_background({"type": "stop_listening"})

    async def audio_stream(self) -> AsyncIterator[bytes]:
        """Microphone audio for the Assist pipeline."""
        while True:
            try:
                async with asyncio.timeout(AUDIO_IDLE_TIMEOUT):
                    chunk = await self._audio_queue.get()
            except TimeoutError:
                _LOGGER.debug("No microphone audio, closing STT stream")
                return
            if chunk is None:
                return
            yield chunk
