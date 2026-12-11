"""A single phone call: the audio WebSocket between Home Assistant and the app.

The message protocol is specified in spec/asyncapi.yaml (and the HTTP side in
spec/openapi.yaml); tests/test_spec_contract.py keeps this file and the spec
in step.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterable, AsyncIterator, Callable
import contextlib
from contextvars import ContextVar
import json
import logging
import time
from typing import Any

from aiohttp import WSMsgType, web

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from .audio import PcmFormat, SpeechDetector
from .const import AUDIO_CHUNK_BYTES, BARGE_IN_LEVELS, DEFAULT_BARGE_IN_SENSITIVITY

_LOGGER = logging.getLogger(__name__)

# Seconds without microphone audio before the STT stream is closed.
AUDIO_IDLE_TIMEOUT = 8
# Extra seconds allowed for playback on top of the audio's own duration.
PLAYBACK_GRACE = 8
# Longest we wait for the app to play a URL or a tone.
MEDIA_PLAYBACK_TIMEOUT = 300
MAX_QUEUED_CHUNKS = 500  # ~ 50 s of audio
PHONE_LOG_LINES = 60
# Microphone audio kept while not listening, to start a turn after barge-in
# with the words that triggered it (16 kHz 16-bit mono: 32000 bytes/s).
PREROLL_BYTES = 32000 * 6 // 10
# Ignore barge-in right after playback starts (echo settling, our own tone).


# The action that is placing a call, e.g. "callback.ask_question", set by
# whoever starts it so the phone can show why it was called.
CALL_TRIGGER: ContextVar[str | None] = ContextVar("callback_call_trigger", default=None)
# The subject an action asked for (shown on the phone with the home's name).
CALL_SUBJECT: ContextVar[str | None] = ContextVar("callback_call_subject", default=None)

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
        barge_in: bool = False,
        barge_in_sensitivity: int = DEFAULT_BARGE_IN_SENSITIVITY,
    ) -> None:
        """Initialize.

        barge_in: let the caller interrupt Home Assistant while it speaks
        (needs an app that streams its microphone on "stream_mic").
        barge_in_sensitivity: 1 (hardest to interrupt) to 5 (easiest).
        """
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
        # What happened on this call, for the Last call sensor and diagnostics.
        self.stats: dict[str, Any] = {
            "phone_connected": False,
            "phone_ready": False,
            "clips_sent": 0,
            "audio_bytes_sent": 0,
            "items_played": 0,
            "playback_timeouts": 0,
            "mic_bytes_received": 0,
        }
        # Recent lines the app logged about the call (newest last).
        self.phone_log: deque[str] = deque(maxlen=PHONE_LOG_LINES)
        self.stats["barge_ins"] = 0
        # Why the call was placed and which assistant answers, for the app.
        self.info: dict[str, Any] = {}

        # Barge-in: while something plays and a reply is expected, microphone
        # audio goes through a speech detector instead of being dropped.
        self.barge_in = barge_in
        self.expect_reply = False  # set while a conversation can follow
        level = min(max(int(barge_in_sensitivity), 1), 5)
        threshold, min_speech_ms, self._holdoff = BARGE_IN_LEVELS[level]
        self._detector: SpeechDetector | None = (
            SpeechDetector(threshold, min_speech_ms) if barge_in else None
        )
        self._playing: dict[int, float] = {}  # play id -> start time
        self._preroll: deque[bytes] = deque()
        self._preroll_bytes = 0
        self._barged_in = False
        self._interrupted_up_to = 0  # playbacks up to this id were cut off
        self.listen_count = 0
        self.greeted = False  # the greeting is said once per call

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
        self.stats["phone_connected"] = True
        _LOGGER.debug("Call %s connected", self.call_id)
        try:
            async for msg in ws:
                if msg.type is WSMsgType.BINARY:
                    self._on_mic_audio(msg.data)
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
            self.stats["phone_ready"] = True
            if self.info:
                self.send_json_background({"type": "call_info", **self.info})
            if self.barge_in:
                # Keep the microphone streaming so we can hear interruptions.
                self.send_json_background({"type": "stream_mic", "enabled": True})
            self._ready.set()
        elif msg_type == "log":
            line = str(msg.get("message", ""))[:300]
            self.phone_log.append(line)
            _LOGGER.debug("Call %s, phone: %s", self.call_id, line)
        elif msg_type == "ringing":
            _LOGGER.debug("Call %s is ringing", self.call_id)
        elif msg_type == "decline":
            reason = msg.get("reason")
            self.end_reason = reason if reason in ("declined", "missed") else "declined"
            return False
        elif msg_type == "played":
            fut = self._playback.pop(msg.get("id"), None)
            if fut is not None and not fut.done():
                self.stats["items_played"] += 1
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
        self._playing[self._seq] = time.monotonic()
        return self._seq, fut

    async def _await_playback(
        self, play_id: int, fut: asyncio.Future[None], timeout: float
    ) -> None:
        try:
            async with asyncio.timeout(timeout):
                await fut
        except TimeoutError:
            self.stats["playback_timeouts"] += 1
            _LOGGER.warning("Phone did not confirm playback in %.0fs", timeout)
        finally:
            self._playback.pop(play_id, None)
            self._playing.pop(play_id, None)

    async def async_play_stream(
        self, fmt: PcmFormat, pcm: AsyncIterable[bytes]
    ) -> bool:
        """Send PCM to the phone as it arrives; wait until it has been played.

        The phone starts playing the first piece straight away. Returns False
        if the caller interrupted (barge-in) before it finished.
        """
        play_id, fut = self._new_playback()
        sent = 0
        first_sent: float | None = None
        try:
            await self._send_json(
                {
                    "type": "audio_start",
                    "id": play_id,
                    "rate": fmt.rate,
                    "width": fmt.width,
                    "channels": fmt.channels,
                }
            )
            async for piece in pcm:
                for start in range(0, len(piece), AUDIO_CHUNK_BYTES):
                    if fut.done():  # interrupted
                        return False
                    await self._send_bytes(piece[start : start + AUDIO_CHUNK_BYTES])
                    if first_sent is None:
                        first_sent = time.monotonic()
                sent += len(piece)
            if fut.done():
                return False
            await self._send_json({"type": "audio_end", "id": play_id})
        except BaseException:
            self._playback.pop(play_id, None)
            self._playing.pop(play_id, None)
            raise
        finally:
            # Stop reading the TTS stream if we returned early.
            if (aclose := getattr(pcm, "aclose", None)) is not None:
                with contextlib.suppress(Exception):
                    await aclose()
        self.stats["clips_sent"] += 1
        self.stats["audio_bytes_sent"] += sent
        # Playback started with the first piece; allow for what's left of it.
        elapsed = time.monotonic() - (first_sent or time.monotonic())
        remaining = max(0.0, fmt.seconds(sent) - elapsed)
        await self._await_playback(play_id, fut, remaining + PLAYBACK_GRACE)
        return not self._interrupted(play_id)

    async def async_play_pcm(
        self, pcm: bytes, rate: int, width: int, channels: int
    ) -> bool:
        """Send raw PCM to the phone and wait until it has been played."""

        async def pieces() -> AsyncIterator[bytes]:
            yield pcm

        return await self.async_play_stream(PcmFormat(rate, width, channels), pieces())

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

    async def _send_bytes(self, data: bytes) -> None:
        if self._ws is None or self._ws.closed:
            raise CallEndedError("Call is not connected")
        async with self._send_lock:
            await self._ws.send_bytes(data)

    def _interrupted(self, play_id: int) -> bool:
        return play_id <= self._interrupted_up_to

    # ------------------------------------------------------------------
    # Barge-in
    # ------------------------------------------------------------------

    @property
    def barged_in(self) -> bool:
        """True from an interruption until the next turn starts listening."""
        return self._barged_in

    def _on_mic_audio(self, data: bytes) -> None:
        self.stats["mic_bytes_received"] += len(data)
        if self._listening:
            try:
                self._audio_queue.put_nowait(data)
            except asyncio.QueueFull:
                _LOGGER.debug("Dropping audio, STT is not keeping up")
            return
        if self._detector is None:
            return
        # Not listening: keep the latest audio and watch for the caller talking.
        self._preroll.append(data)
        self._preroll_bytes += len(data)
        while self._preroll_bytes > PREROLL_BYTES and len(self._preroll) > 1:
            self._preroll_bytes -= len(self._preroll.popleft())
        now = time.monotonic()
        playing = [t for t in self._playing.values() if now - t >= self._holdoff]
        if not (self.expect_reply and playing):
            self._detector.reset()
            return
        if self._detector.process(data):
            self._async_barge_in()

    @callback
    def _async_barge_in(self) -> None:
        """The caller started talking over Home Assistant: let them."""
        _LOGGER.debug("Call %s: caller interrupted playback", self.call_id)
        self.stats["barge_ins"] += 1
        self.send_json_background({"type": "stop_playback"})
        self._interrupted_up_to = self._seq
        for fut in list(self._playback.values()):
            if not fut.done():
                fut.set_result(None)
        # The words that triggered it start the caller's turn.
        while not self._audio_queue.empty():
            self._audio_queue.get_nowait()
        for chunk in self._preroll:
            with contextlib.suppress(asyncio.QueueFull):
                self._audio_queue.put_nowait(chunk)
        self._preroll.clear()
        self._preroll_bytes = 0
        if self._detector is not None:
            self._detector.reset()
        self._barged_in = True
        self._listening = True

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
    def start_listening(self, tone: bool = True) -> None:
        """Start the caller's turn (the phone plays its tone if asked to)."""
        if self._ended.is_set():
            raise CallEndedError(f"Call ended ({self.end_reason})")
        self.listen_count += 1
        if self._barged_in:
            # They're already talking: keep what we have, no tone.
            self._barged_in = False
            self._listening = True
            self.send_json_background({"type": "listen", "tone": False})
            return
        while not self._audio_queue.empty():
            self._audio_queue.get_nowait()
        self._listening = True
        self.send_json_background({"type": "listen", "tone": tone})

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
