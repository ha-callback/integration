"""Audio helpers: stream PCM out of TTS as it's made, and detect barge-in."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
import struct

from homeassistant.components import tts
from homeassistant.components.assist_pipeline.audio_enhancer import (
    MicroVadSpeexEnhancer,
)
from homeassistant.components.assist_pipeline.const import BYTES_PER_CHUNK
from homeassistant.exceptions import HomeAssistantError

# Read at most this much before the WAV header must have been found.
MAX_HEADER_BYTES = 64 * 1024


@dataclass(frozen=True)
class PcmFormat:
    """Format of raw little-endian PCM."""

    rate: int
    width: int
    channels: int

    @property
    def frame_bytes(self) -> int:
        """Bytes per sample frame."""
        return self.width * self.channels

    def seconds(self, byte_count: int) -> float:
        """Duration of byte_count bytes."""
        return byte_count / (self.rate * self.frame_bytes)


def _parse_wav_header(data: bytes) -> tuple[PcmFormat, int] | None:
    """Return (format, offset of the PCM data), or None if more bytes are needed.

    Works for streamed WAV, whose data size is 0 or 0xFFFFFFFF.
    """
    if len(data) < 12:
        return None
    if data[0:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise HomeAssistantError("TTS audio isn't WAV")
    offset = 12
    fmt: PcmFormat | None = None
    while True:
        if len(data) < offset + 8:
            return None
        chunk_id = data[offset : offset + 4]
        (size,) = struct.unpack("<I", data[offset + 4 : offset + 8])
        body = offset + 8
        if chunk_id == b"data":
            if fmt is None:
                raise HomeAssistantError("WAV data before format")
            return fmt, body
        if len(data) < body + size:
            return None
        if chunk_id == b"fmt ":
            audio_format, channels, rate, _, _, bits = struct.unpack(
                "<HHIIHH", data[body : body + 16]
            )
            if audio_format not in (1, 0xFFFE):
                raise HomeAssistantError(f"WAV format {audio_format} isn't PCM")
            if bits != 16:
                raise HomeAssistantError(f"TTS audio must be 16-bit, got {bits}-bit")
            fmt = PcmFormat(rate=rate, width=bits // 8, channels=channels)
        offset = body + size + (size & 1)  # chunks are word aligned


async def async_open_tts_stream(
    stream: tts.ResultStream,
) -> tuple[PcmFormat, AsyncIterator[bytes]]:
    """Start reading TTS audio; return its format and the PCM as it arrives.

    PCM pieces are whole sample frames, so each can be played on its own.
    Raises HomeAssistantError if the audio isn't 16-bit PCM WAV or is empty.
    """
    if stream.extension != "wav":
        raise HomeAssistantError(f"TTS returned {stream.extension} audio, expected wav")
    chunks = stream.async_stream_result()
    buffer = b""
    parsed: tuple[PcmFormat, int] | None = None
    async for chunk in chunks:
        buffer += chunk
        if (parsed := _parse_wav_header(buffer)) is not None:
            break
        if len(buffer) > MAX_HEADER_BYTES:
            raise HomeAssistantError("No WAV header in TTS audio")
    if parsed is None:
        raise HomeAssistantError("the TTS engine returned no audio")
    fmt, offset = parsed

    async def pcm() -> AsyncIterator[bytes]:
        pending = buffer[offset:]
        async for chunk in chunks:
            pending += chunk
            usable = len(pending) - len(pending) % fmt.frame_bytes
            if usable:
                yield pending[:usable]
                pending = pending[usable:]
        usable = len(pending) - len(pending) % fmt.frame_bytes
        if usable:
            yield pending[:usable]

    return fmt, pcm()


async def async_read_tts(stream: tts.ResultStream) -> tuple[PcmFormat, bytes]:
    """Run TTS to the end; return its format and all PCM."""
    fmt, pcm = await async_open_tts_stream(stream)
    data = b"".join([piece async for piece in pcm])
    if not data:
        raise HomeAssistantError("the TTS engine returned no audio")
    return fmt, data


class SpeechDetector:
    """Detects someone starting to talk (barge-in), using Home Assistant's VAD.

    Audio is 16 kHz 16-bit mono PCM in any piece size. Reports speech once
    min_speech_ms of the most recent audio is mostly speech, which ignores
    clicks and short echo leaking past the phone's echo cancellation.
    """

    def __init__(self, threshold: float = 0.6, min_speech_ms: int = 300) -> None:
        """Initialize."""
        self._threshold = threshold
        self._frames_needed = max(1, min_speech_ms // 10)
        self._enhancer = MicroVadSpeexEnhancer(0, 0, True)
        self._pending = b""
        self._speech_frames = 0

    def reset(self) -> None:
        """Forget what was heard."""
        self._pending = b""
        self._speech_frames = 0

    def is_speech(self, frame: bytes) -> bool:
        """Is this 10 ms frame speech?"""
        probability = self._enhancer.enhance_chunk(frame, 0).speech_probability
        return probability is not None and probability >= self._threshold

    def process(self, audio: bytes) -> bool:
        """Feed audio; True once enough speech has been heard."""
        self._pending += audio
        detected = False
        while len(self._pending) >= BYTES_PER_CHUNK:
            frame = self._pending[:BYTES_PER_CHUNK]
            self._pending = self._pending[BYTES_PER_CHUNK:]
            if self.is_speech(frame):
                self._speech_frames += 1
            else:
                # Tolerate short gaps between syllables, but decay.
                self._speech_frames = max(0, self._speech_frames - 2)
            if self._speech_frames >= self._frames_needed:
                detected = True
        return detected
