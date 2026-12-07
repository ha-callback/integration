"""Actions that call one, several or all paired phones.

Target phones like any action (entities, devices, areas, labels). With no
target, every paired phone is called.

mode: first     ring all selected phones; the first to answer gets the call
                and the others stop ringing ("answered elsewhere")
mode: everyone  call every selected phone independently and in parallel
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.components import conversation
from homeassistant.components.assist_pipeline import async_get_pipeline
from homeassistant.components.assist_satellite import AssistSatelliteAnswer
from homeassistant.components.homeassistant.exposed_entities import (
    async_should_expose,
)
from homeassistant.const import (
    ATTR_AREA_ID,
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_FLOOR_ID,
    ATTR_LABEL_ID,
    ENTITY_MATCH_ALL,
)
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.target import (
    TargetSelection,
    async_extract_referenced_entity_ids,
)

from .call import CallSession
from .const import DOMAIN

if TYPE_CHECKING:
    from .assist_satellite import CallbackSatellite

_LOGGER = logging.getLogger(__name__)

MODE_FIRST = "first"
MODE_EVERYONE = "everyone"
TARGET_KEYS = (ATTR_ENTITY_ID, ATTR_DEVICE_ID, ATTR_AREA_ID, ATTR_FLOOR_ID, ATTR_LABEL_ID)

_BASE = {
    **cv.ENTITY_SERVICE_FIELDS,
    vol.Optional("mode", default=MODE_FIRST): vol.In([MODE_FIRST, MODE_EVERYONE]),
    vol.Optional("preannounce", default=True): cv.boolean,
}

ANNOUNCE_SCHEMA = vol.Schema({**_BASE, vol.Required("message"): cv.string})

ASK_QUESTION_SCHEMA = vol.Schema(
    {
        **_BASE,
        vol.Required("question"): cv.string,
        vol.Optional("answers"): vol.All(
            cv.ensure_list,
            [
                vol.Schema(
                    {
                        vol.Required("id"): cv.string,
                        vol.Required("sentences"): vol.All(
                            cv.ensure_list, [cv.string]
                        ),
                    }
                )
            ],
        ),
    }
)

START_CONVERSATION_SCHEMA = vol.Schema(
    {
        **_BASE,
        vol.Required("start_message"): cv.string,
        vol.Optional("entities"): cv.entity_ids,
        vol.Optional("extra_system_prompt"): cv.string,
    }
)

# Attributes worth telling the agent about, when an entity has them.
CONTEXT_ATTRIBUTES = (
    "hvac_mode",
    "hvac_action",
    "current_temperature",
    "temperature",
    "target_temp_low",
    "target_temp_high",
    "brightness",
    "current_position",
    "unit_of_measurement",
)

CALL_INSTRUCTIONS = (
    "The user is answering by voice on a phone call. Act on their answer with "
    "your tools (for example, turn a device off), then confirm in one short "
    "sentence. If the answer is unclear, ask once more. Keep every reply short "
    "and natural for a phone call."
)


def build_call_prompt(
    hass: HomeAssistant,
    start_message: str,
    entity_ids: list[str],
    extra: str | None,
) -> str:
    """Instructions for the conversation agent on this call."""
    parts = [
        f'You phoned the user through Home Assistant and said: "{start_message}"',
        CALL_INSTRUCTIONS,
    ]
    lines = []
    for entity_id in entity_ids:
        if (state := hass.states.get(entity_id)) is None:
            lines.append(f"- {entity_id}: not found")
            continue
        details = ", ".join(
            f"{key} {state.attributes[key]}"
            for key in CONTEXT_ATTRIBUTES
            if key in state.attributes
        )
        lines.append(
            f"- {state.name} ({entity_id}): {state.state}"
            + (f"; {details}" if details else "")
        )
    if lines:
        parts.append(
            "Entities this call is about, with their current state:\n" + "\n".join(lines)
        )
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register the actions."""

    async def announce(call: ServiceCall) -> ServiceResponse:
        kwargs = {"message": call.data["message"], "preannounce": call.data["preannounce"]}
        return await _async_run(
            hass, call, lambda sat: sat.async_internal_announce(**kwargs)
        )

    async def start_conversation(call: ServiceCall) -> ServiceResponse:
        sats = _async_targets(hass, call)
        for sat in sats:
            pipeline = async_get_pipeline(hass, sat._resolve_pipeline())  # noqa: SLF001
            if pipeline.conversation_engine == conversation.HOME_ASSISTANT_AGENT:
                raise ServiceValidationError(
                    f"{sat.entity_id} uses the built-in Assist agent, which cannot "
                    "start conversations. Pick an AI agent in its Assistant select, "
                    "or use ask_question"
                )
        entity_ids = call.data.get("entities", [])
        if unexposed := [
            e for e in entity_ids if not async_should_expose(hass, "conversation", e)
        ]:
            _LOGGER.warning(
                "%s not exposed to Assist, so the conversation agent can't control "
                "them. Expose them under Settings > Voice assistants > Expose",
                ", ".join(unexposed),
            )
        kwargs = {
            "start_message": call.data["start_message"],
            "extra_system_prompt": build_call_prompt(
                hass,
                call.data["start_message"],
                entity_ids,
                call.data.get("extra_system_prompt"),
            ),
            "preannounce": call.data["preannounce"],
        }
        return await _async_run(
            hass,
            call,
            lambda sat: sat.async_internal_start_conversation(**kwargs),
            sats,
        )

    async def ask_question(call: ServiceCall) -> ServiceResponse:
        kwargs: dict[str, Any] = {
            "question": call.data["question"],
            "preannounce": call.data["preannounce"],
            "answers": call.data.get("answers"),
        }
        return await _async_run(
            hass, call, lambda sat: sat.async_internal_ask_question(**kwargs)
        )

    hass.services.async_register(
        DOMAIN, "announce", announce, ANNOUNCE_SCHEMA, SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN,
        "start_conversation",
        start_conversation,
        START_CONVERSATION_SCHEMA,
        SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "ask_question", ask_question, ASK_QUESTION_SCHEMA, SupportsResponse.ONLY
    )


def _async_targets(hass: HomeAssistant, call: ServiceCall) -> list[CallbackSatellite]:
    """Phones selected by the call's target; all phones if there is none."""
    from .http import get_loaded_entry  # noqa: PLC0415

    if (entry := get_loaded_entry(hass)) is None:
        raise ServiceValidationError("Callback is not set up")
    satellites = list(entry.runtime_data.satellites.values())
    if not satellites:
        raise ServiceValidationError("No phones are paired with Callback")

    if not any(call.data.get(key) for key in TARGET_KEYS) or call.data.get(
        ATTR_ENTITY_ID
    ) in (ENTITY_MATCH_ALL, [ENTITY_MATCH_ALL]):
        return satellites

    selected = async_extract_referenced_entity_ids(hass, TargetSelection(call.data))
    wanted = selected.referenced | selected.indirectly_referenced
    chosen = [sat for sat in satellites if sat.entity_id in wanted]
    if not chosen:
        raise ServiceValidationError(
            "None of the selected targets is a phone paired with Callback"
        )
    return chosen


async def _async_run(
    hass: HomeAssistant,
    call: ServiceCall,
    action: Any,
    sats: list[CallbackSatellite] | None = None,
) -> ServiceResponse:
    if sats is None:
        sats = _async_targets(hass, call)
    is_question = call.service == "ask_question"

    if call.data["mode"] == MODE_EVERYONE:
        results = await asyncio.gather(
            *(action(sat) for sat in sats), return_exceptions=True
        )
        responses: dict[str, Any] = {}
        for sat, result in zip(sats, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, HomeAssistantError):
                    _LOGGER.error("Calling %s failed", sat.entity_id, exc_info=result)
                responses[sat.entity_id] = {"answered": False, "error": str(result)}
            else:
                responses[sat.entity_id] = {"answered": True}
                if is_question:
                    responses[sat.entity_id].update(_answer(result))
        return {
            "responses": responses,
            "answered": [eid for eid, r in responses.items() if r["answered"]],
        }

    winner = await async_ring_first(sats)
    response: dict[str, Any] = {"answered_by": winner.entity_id if winner else None}
    if is_question:
        response.update(_answer(None))
    if winner is None:
        return response
    try:
        result = await action(winner)
    except HomeAssistantError as err:
        response["error"] = str(err)
        return response
    if is_question:
        response.update(_answer(result))
    return response


def _answer(result: AssistSatelliteAnswer | None) -> dict[str, Any]:
    if result is None:
        return {"id": None, "sentence": None, "slots": {}}
    return {"id": result.id, "sentence": result.sentence, "slots": result.slots}


async def async_ring_first(
    sats: list[CallbackSatellite],
) -> CallbackSatellite | None:
    """Ring all phones; return the first to answer and stop the rest ringing."""
    started = await asyncio.gather(
        *(sat.async_start_ring() for sat in sats), return_exceptions=True
    )
    calls: dict[CallSession, CallbackSatellite] = {}
    for sat, result in zip(sats, started, strict=True):
        if isinstance(result, CallSession):
            calls[result] = sat
        else:
            _LOGGER.warning("Could not ring %s: %s", sat.entity_id, result)
    if not calls:
        return None

    waiters = {
        asyncio.ensure_future(call.async_wait_answered()): call for call in calls
    }
    pending = set(waiters)
    winner: CallSession | None = None
    try:
        while pending and winner is None:
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                if task.exception() is None and winner is None:
                    winner = waiters[task]
    finally:
        for task in pending:
            task.cancel()
        for call in calls:
            if call is not winner and not call.ended:
                await call.async_cancel(
                    "answered_elsewhere" if winner is not None else "no_answer"
                )
    return calls[winner] if winner is not None else None
