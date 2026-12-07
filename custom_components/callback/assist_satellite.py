"""Each paired phone is an Assist satellite that is reached by calling it.

This lets automations use the built-in actions:
  - assist_satellite.announce            call, speak, hang up
  - assist_satellite.ask_question        call, speak, return the answer
  - assist_satellite.start_conversation  call, speak, then talk to the
                                         conversation agent (LLM agents only)
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import io
import logging
from typing import Any
import uuid
import wave

from homeassistant.components import tts
from homeassistant.components.assist_pipeline import (
    PipelineEvent,
    PipelineEventType,
    async_get_pipeline,
)
from homeassistant.components.assist_satellite import (
    AssistSatelliteAnnouncement,
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityDescription,
    AssistSatelliteEntityFeature,
)
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .apns import APNsError
from .call import CallEndedError, CallError, CallSession
from .const import (
    AUDIO_CHANNELS,
    AUDIO_RATE,
    AUDIO_WIDTH,
    CONF_CALLER_NAME,
    CONF_LINGER,
    CONF_RING_TIMEOUT,
    CONNECT_GRACE,
    DEFAULT_CALLER_NAME,
    DEFAULT_LINGER,
    DEFAULT_RING_TIMEOUT,
    DOMAIN,
    SIGNAL_DEVICE_ADDED,
)
from .data import CallbackConfigEntry, PhoneDevice
from .entity import CallbackEntity
from .push import async_ring

_LOGGER = logging.getLogger(__name__)

# Most turns we allow in one call, as a safety net.
MAX_TURNS = 10
MAX_OPEN_TURNS = 50
# Seconds the phone gets to connect after starting a call itself.
APP_CALL_CONNECT_TIMEOUT = 30
# An open call ends after this many turns in a row without speech.
MAX_SILENT_TURNS = 2


@dataclass
class PreparedAudio:
    """An announcement, synthesized and decoded before the phone rings."""

    message: str
    preannounce: bool
    pcm: bytes | None = None
    rate: int = 0
    width: int = 2
    channels: int = 1
    url: str | None = None  # media that isn't TTS; the phone fetches it


async def async_decode_tts(stream: tts.ResultStream) -> tuple[bytes, int, int, int]:
    """Run TTS and return (pcm, rate, width, channels). Raises HomeAssistantError."""
    data = b"".join([chunk async for chunk in stream.async_stream_result()])
    if not data:
        raise HomeAssistantError("the TTS engine returned no audio")
    if stream.extension != "wav":
        raise HomeAssistantError(f"TTS returned {stream.extension} audio, expected wav")
    try:
        with io.BytesIO(data) as wav_io, wave.open(wav_io, "rb") as wav_file:
            rate = wav_file.getframerate()
            width = wav_file.getsampwidth()
            channels = wav_file.getnchannels()
            pcm = wav_file.readframes(wav_file.getnframes())
    except (wave.Error, EOFError) as err:
        raise HomeAssistantError(f"TTS returned invalid WAV audio: {err}") from err
    if width != 2:
        raise HomeAssistantError(f"TTS audio must be 16-bit, got {width * 8}-bit")
    if not pcm:
        raise HomeAssistantError("the TTS engine returned no audio")
    return pcm, rate, width, channels


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CallbackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a satellite per paired phone."""

    @callback
    def _add(device: PhoneDevice) -> None:
        async_add_entities([CallbackSatellite(entry, device)])

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, _add))
    async_add_entities(
        CallbackSatellite(entry, device) for device in entry.runtime_data.devices
    )


class CallbackSatellite(CallbackEntity, AssistSatelliteEntity):
    """A phone reachable through a CallKit call."""

    entity_description = AssistSatelliteEntityDescription(key="assist_satellite")
    _attr_name = None
    _attr_supported_features = (
        AssistSatelliteEntityFeature.ANNOUNCE
        | AssistSatelliteEntityFeature.START_CONVERSATION
    )

    def __init__(self, entry: CallbackConfigEntry, device: PhoneDevice) -> None:
        """Initialize."""
        super().__init__(device)
        self._entry = entry
        self._attr_unique_id = f"{device.device_id}-assist_satellite"
        self._call: CallSession | None = None
        self._conversation_task: asyncio.Task | None = None
        self._tts_tasks: set[asyncio.Task] = set()
        self._continue_conversation = False
        self._pipeline_error = False
        self._heard_speech = False
        # While > 0 the call isn't hung up between steps (see hold_call).
        self._call_holds = 0

    async def async_added_to_hass(self) -> None:
        """Register with runtime data."""
        await super().async_added_to_hass()
        self._entry.runtime_data.satellites[self._device.device_id] = self

    async def async_will_remove_from_hass(self) -> None:
        """Hang up on removal."""
        self._entry.runtime_data.satellites.pop(self._device.device_id, None)
        await self._async_cancel_conversation()
        if self._call is not None:
            await self._call.async_hangup("unavailable")
        await super().async_will_remove_from_hass()

    # ------------------------------------------------------------------
    # Satellite configuration
    # ------------------------------------------------------------------

    @property
    def pipeline_entity_id(self) -> str | None:
        """Entity id of the pipeline select."""
        return er.async_get(self.hass).async_get_entity_id(
            "select", DOMAIN, f"{self._device.device_id}-pipeline"
        )

    @property
    def vad_sensitivity_entity_id(self) -> str | None:
        """Entity id of the VAD sensitivity select."""
        return er.async_get(self.hass).async_get_entity_id(
            "select", DOMAIN, f"{self._device.device_id}-vad_sensitivity"
        )

    @property
    def tts_options(self) -> dict[str, Any] | None:
        """Ask TTS for audio the phone can play without decoding."""
        return {
            tts.ATTR_PREFERRED_FORMAT: "wav",
            tts.ATTR_PREFERRED_SAMPLE_RATE: AUDIO_RATE,
            tts.ATTR_PREFERRED_SAMPLE_CHANNELS: AUDIO_CHANNELS,
            tts.ATTR_PREFERRED_SAMPLE_BYTES: AUDIO_WIDTH,
        }

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose whether a call is in progress."""
        return {"in_call": self._call is not None and self._call.active}

    @callback
    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        """Phones have no wake words."""
        return AssistSatelliteConfiguration(
            available_wake_words=[], active_wake_words=[], max_active_wake_words=0
        )

    async def async_set_configuration(
        self, config: AssistSatelliteConfiguration
    ) -> None:
        """Nothing to configure."""

    # ------------------------------------------------------------------
    # Calls
    # ------------------------------------------------------------------

    def _option(self, key: str, default: Any) -> Any:
        return self._entry.options.get(key, default)

    async def async_start_ring(self) -> CallSession:
        """Return the current call (connected or ringing), or start ringing.

        Does not wait for an answer, so several phones can ring at once.
        """
        if self._call is not None and not self._call.ended:
            self._call.cancel_scheduled_hangup()
            return self._call

        data = self._entry.runtime_data
        device = data.devices.get(self._device.device_id) or self._device

        ring_timeout = int(self._option(CONF_RING_TIMEOUT, DEFAULT_RING_TIMEOUT))
        call = CallSession(
            self.hass,
            uuid.uuid4().hex,
            device.device_id,
            answer_timeout=ring_timeout + CONNECT_GRACE,
        )
        call.add_end_listener(self._on_call_ended)
        data.calls[call.call_id] = call
        self._call = call

        payload = {
            "call_id": call.call_id,
            "caller": self._option(CONF_CALLER_NAME, DEFAULT_CALLER_NAME),
            "ring_timeout": ring_timeout,
        }
        try:
            await async_ring(self.hass, data, device, payload)
        except APNsError as err:
            call.async_end("push_failed")
            if err.token_is_dead:
                data.devices.async_clear_token(device.device_id)
            raise HomeAssistantError(f"Could not ring {device.name}: {err}") from err
        except HomeAssistantError:
            call.async_end("push_failed")
            raise

        self.async_write_ha_state()
        return call

    async def _async_get_call(self) -> CallSession:
        """Return the connected call, ringing the phone if needed."""
        call = await self.async_start_ring()
        if not call.active:
            await call.async_wait_answered()
            self.async_write_ha_state()
        return call

    @callback
    def _on_call_ended(self, call: CallSession) -> None:
        self._entry.runtime_data.calls.pop(call.call_id, None)
        self._entry.runtime_data.devices.async_record_call(
            call.device_id,
            call.end_reason or "ended",
            {**call.stats, "phone_log": list(call.phone_log)},
        )
        if self._call is not call:
            return
        self._call = None
        if self._conversation_task is not None:
            self._conversation_task.cancel()
        # An ask_question waiting for speech gets "no answer" instead of hanging.
        if self._ask_question_future is not None and not self._ask_question_future.done():
            self._ask_question_future.set_result(None)
        if self.hass is not None and self.platform is not None:
            self.async_write_ha_state()

    async def _async_cancel_conversation(self) -> None:
        task, self._conversation_task = self._conversation_task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    @callback
    def _linger(self, call: CallSession) -> None:
        """Keep the line open briefly so a follow-up action can reuse it."""
        if self._call_holds:
            return  # a multi-step exchange is still using the call
        call.schedule_hangup(float(self._option(CONF_LINGER, DEFAULT_LINGER)))

    @property
    def in_call(self) -> bool:
        """True while a call is connected."""
        return self._call is not None and self._call.active

    @callback
    def hold_call(self) -> None:
        """Keep the call open between steps (ask, confirm, act)."""
        self._call_holds += 1
        if self._call is not None:
            self._call.cancel_scheduled_hangup()

    @callback
    def release_call(self) -> None:
        """Done with the steps: hang up after the usual linger time."""
        self._call_holds = max(0, self._call_holds - 1)
        if not self._call_holds and self._call is not None and self._call.active:
            self._linger(self._call)

    async def async_announce(self, announcement: AssistSatelliteAnnouncement) -> None:
        """Call the phone and play the announcement."""
        await self._async_cancel_conversation()
        # Synthesize first: a TTS failure must not become a silent call.
        prepared = await self._async_prepare(announcement)
        call = await self._async_get_call()
        try:
            await self._async_play_prepared(call, prepared)
        finally:
            self._linger(call)

    async def async_start_conversation(
        self, start_announcement: AssistSatelliteAnnouncement
    ) -> None:
        """Call the phone, play the announcement, then listen.

        For ask_question this returns after the announcement; the base class
        then waits for the speech-to-text result of the next pipeline run.
        """
        await self._async_cancel_conversation()
        # Synthesize first: a TTS failure must not become a silent call.
        prepared = await self._async_prepare(start_announcement)
        call = await self._async_get_call()
        try:
            await self._async_play_prepared(call, prepared)
        except Exception:
            self._linger(call)
            raise
        single_turn = self._ask_question_future is not None
        self._conversation_task = self._entry.async_create_background_task(
            self.hass,
            self._async_conversation(call, single_turn),
            f"{self.entity_id} conversation",
        )

    async def _async_prepare(
        self, announcement: AssistSatelliteAnnouncement
    ) -> PreparedAudio:
        """Synthesize and decode the announcement (before ringing)."""
        prepared = PreparedAudio(
            message=announcement.message,
            preannounce=bool(announcement.preannounce_media_id),
        )
        if announcement.tts_token and (
            stream := tts.async_get_stream(self.hass, announcement.tts_token)
        ):
            try:
                (
                    prepared.pcm,
                    prepared.rate,
                    prepared.width,
                    prepared.channels,
                ) = await async_decode_tts(stream)
            except HomeAssistantError as err:
                raise HomeAssistantError(self._tts_failure_message(err)) from err
        elif announcement.media_id:
            prepared.url = announcement.media_id
        return prepared

    def _tts_failure_message(self, err: Exception) -> str:
        try:
            pipeline = async_get_pipeline(self.hass, self._resolve_pipeline())
            source = f"{pipeline.tts_engine} (assistant \u201c{pipeline.name}\u201d)"
        except Exception:  # noqa: BLE001 - only used to enrich the message
            source = "the text-to-speech engine"
        return (
            f"Couldn't create the speech for {self._device.name} with {source}: "
            f"{err}. The phone was not called. Check that engine under Settings > "
            "Voice assistants, or pick another assistant in the phone's "
            "\u201cAssistant\u201d setting on its device page."
        )

    async def _async_play_prepared(
        self, call: CallSession, prepared: PreparedAudio
    ) -> None:
        if prepared.preannounce:
            await call.async_play_tone("preannounce")
        call.send_transcript("assistant", prepared.message)
        if prepared.pcm is not None:
            await call.async_play_pcm(
                prepared.pcm, prepared.rate, prepared.width, prepared.channels
            )
        elif prepared.url:
            await call.async_play_url(prepared.url)

    async def _async_play_tts(
        self, call: CallSession, stream: tts.ResultStream
    ) -> None:
        pcm, rate, width, channels = await async_decode_tts(stream)
        await call.async_play_pcm(pcm, rate, width, channels)

    async def async_start_app_call(self) -> CallSession:
        """The phone called Home Assistant: an open conversation with the assistant.

        No push is needed (the app is open); the call starts when the app
        connects and sends ready. It runs until the user hangs up or stays
        silent, whatever the agent's continue_conversation says.
        """
        if self._call is not None and not self._call.ended:
            raise HomeAssistantError(f"{self._device.name} is already on a call")
        await self._async_cancel_conversation()
        data = self._entry.runtime_data
        call = CallSession(
            self.hass,
            uuid.uuid4().hex,
            self._device.device_id,
            answer_timeout=APP_CALL_CONNECT_TIMEOUT,
        )
        call.add_end_listener(self._on_call_ended)
        data.calls[call.call_id] = call
        self._call = call
        self._conversation_task = self._entry.async_create_background_task(
            self.hass, self._async_app_call(call), f"{self.entity_id} app call"
        )
        return call

    async def _async_app_call(self, call: CallSession) -> None:
        try:
            await call.async_wait_answered()
        except CallError:
            return
        self.async_write_ha_state()
        self._conversation_id = None  # a fresh conversation for each call
        await self._async_conversation(call, single_turn=False, open_ended=True)

    async def _async_conversation(
        self, call: CallSession, single_turn: bool, open_ended: bool = False
    ) -> None:
        """Listen, run the pipeline, speak the reply; repeat while asked to.

        open_ended (calls the user started): keep going until they hang up or
        say nothing MAX_SILENT_TURNS times in a row.
        """
        silent_turns = 0
        device = self._entry.runtime_data.devices.get(call.device_id)
        try:
            for _ in range(MAX_OPEN_TURNS if open_ended else MAX_TURNS):
                self._continue_conversation = False
                self._pipeline_error = False
                self._heard_speech = False
                # Run the assistant as the user the phone signed in as.
                context = Context(user_id=device.user_id) if device else None
                call.start_listening()
                try:
                    await self.async_accept_pipeline_from_satellite(
                        call.audio_stream(), context=context
                    )
                finally:
                    call.stop_listening()
                if self._tts_tasks:
                    await asyncio.gather(*self._tts_tasks, return_exceptions=True)
                if single_turn:
                    break
                if open_ended:
                    silent_turns = 0 if self._heard_speech else silent_turns + 1
                    if silent_turns >= MAX_SILENT_TURNS:
                        break
                    continue
                if self._pipeline_error or not self._continue_conversation:
                    break
        except CallEndedError:
            pass
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            # The pipeline was cancelled by a new action; nothing else to do.
        finally:
            if self._conversation_task is asyncio.current_task():
                self._conversation_task = None
            if call.active:
                if open_ended:
                    await call.async_hangup("done")
                else:
                    self._linger(call)

    # ------------------------------------------------------------------
    # Pipeline events
    # ------------------------------------------------------------------

    def on_pipeline_event(self, event: PipelineEvent) -> None:
        """Relay pipeline progress to the phone."""
        call = self._call
        data = event.data or {}
        if event.type is PipelineEventType.STT_END:
            text = (data.get("stt_output") or {}).get("text", "")
            self._heard_speech = bool(text and text.strip())
            if call is not None:
                call.stop_listening()
                call.send_transcript("user", text)
        elif event.type is PipelineEventType.INTENT_END:
            output = data.get("intent_output") or {}
            self._continue_conversation = bool(output.get("continue_conversation"))
            speech = (
                ((output.get("response") or {}).get("speech") or {}).get("plain") or {}
            ).get("speech", "")
            if call is not None:
                call.send_transcript("assistant", speech)
        elif event.type is PipelineEventType.TTS_END:
            tts_output = data.get("tts_output") or {}
            if (
                call is not None
                and (token := tts_output.get("token"))
                and (stream := tts.async_get_stream(self.hass, token))
            ):
                task = self.hass.async_create_task(
                    self._async_send_reply(call, stream), eager_start=False
                )
                self._tts_tasks.add(task)
                task.add_done_callback(self._tts_tasks.discard)
            else:
                self.tts_response_finished()
        elif event.type is PipelineEventType.ERROR:
            self._pipeline_error = True
            _LOGGER.debug("Pipeline error on %s: %s", self.entity_id, data)

    async def _async_send_reply(
        self, call: CallSession, stream: tts.ResultStream
    ) -> None:
        try:
            await self._async_play_tts(call, stream)
        except CallEndedError:
            pass
        except HomeAssistantError as err:
            _LOGGER.warning("Could not play reply on %s: %s", self.entity_id, err)
        finally:
            self.tts_response_finished()
