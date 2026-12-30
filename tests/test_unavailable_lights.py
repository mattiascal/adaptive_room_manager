"""Lights that drop off the network must not be mistaken for lights that are off."""
from datetime import timedelta

import pytest
from homeassistant.core import Context
from homeassistant.helpers import area_registry as ar
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.adaptive_room_manager.const import (
    CONF_AREA_ID,
    CONF_DAY_LIGHTS,
    CONF_EVENING_LIGHTS,
    CONF_LUX,
    CONF_LUX_THRESHOLD,
    CONF_PERSISTENT,
    CONF_TRIGGER_PRESENCE,
    DOMAIN,
    LUX_UNREACHABLE_HOLD_SECONDS,
)

TABLE = "light.table"
WALL = "light.wall"
LUX = "sensor.lux"
MOTION = "binary_sensor.motion"
MMWAVE = "binary_sensor.mmwave"


async def _settle(hass, seconds):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


@pytest.fixture
async def room(hass):
    """An occupied, dark room whose two lights were switched on by ARM."""
    area = ar.async_get(hass).async_create("Room")
    for light in (TABLE, WALL):
        hass.states.async_set(light, "off")
    hass.states.async_set(LUX, "0")
    hass.states.async_set(MOTION, "off")
    hass.states.async_set(MMWAVE, "off")
    on_calls = async_mock_service(hass, "light", "turn_on")
    off_calls = async_mock_service(hass, "light", "turn_off")

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=6,
        data={
            CONF_AREA_ID: area.id,
            CONF_TRIGGER_PRESENCE: [MOTION],
            CONF_PERSISTENT: [MMWAVE],
            CONF_LUX: [LUX],
            CONF_LUX_THRESHOLD: 3,
            CONF_DAY_LIGHTS: [TABLE, WALL],
            CONF_EVENING_LIGHTS: [TABLE, WALL],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN][entry.entry_id]
    manager.mode = "force_evening"
    await _settle(hass, 5)

    hass.states.async_set(MMWAVE, "on")
    hass.states.async_set(MOTION, "on")
    await hass.async_block_till_done()
    assert {e for c in on_calls for e in c.data["entity_id"]} == {TABLE, WALL}
    # A child context marks the change as ARM's, not as a manual switch-on.
    for light in (TABLE, WALL):
        hass.states.async_set(light, "on", context=Context(parent_id="arm"))
    await hass.async_block_till_done()
    hass.states.async_set(LUX, "9")
    await hass.async_block_till_done()
    assert manager.last_natural_lux == 0
    assert not off_calls

    manager.off_calls = off_calls
    yield manager
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _set_lights(hass, state):
    for light in (TABLE, WALL):
        hass.states.async_set(light, state)


async def test_lit_lights_unavailable_keep_natural_lux(hass, room):
    """Z-Wave restart: lights stay lit but are unavailable for a few minutes."""
    _set_lights(hass, "unavailable")
    await hass.async_block_till_done()
    hass.states.async_set(LUX, "10")
    await hass.async_block_till_done()
    assert room.last_natural_lux == 0
    assert room.light_needed

    for light in (TABLE, WALL):  # they come back one at a time
        hass.states.async_set(light, "on")
        await hass.async_block_till_done()
    assert room.light_needed
    assert not room.off_calls


async def test_one_lit_light_unavailable_other_off(hass, room):
    """A single unreachable lit light is enough to distrust the reading."""
    hass.states.async_set(TABLE, "unavailable")
    hass.states.async_set(WALL, "off")
    room._lux_settle_until = 0
    hass.states.async_set(LUX, "8")
    await hass.async_block_till_done()
    assert room.last_natural_lux == 0
    assert not room.off_calls


async def test_unavailable_light_last_seen_off_does_not_block_lux(hass, room):
    """A light that was off when it disappeared cannot inflate the reading."""
    _set_lights(hass, "off")
    await hass.async_block_till_done()
    room._lux_settle_until = 0
    _set_lights(hass, "unavailable")
    hass.states.async_set(LUX, "50")
    await hass.async_block_till_done()
    assert room.last_natural_lux == 50


async def test_light_gone_for_long_no_longer_blocks_lux(hass, room):
    """A lit bulb cut off at the wall must not freeze the lux value forever."""
    _set_lights(hass, "unavailable")
    await hass.async_block_till_done()
    assert room.last_natural_lux == 0
    for light in room._unreachable_since:
        room._unreachable_since[light] -= LUX_UNREACHABLE_HOLD_SECONDS + 1
    hass.states.async_set(LUX, "50")
    await hass.async_block_till_done()
    assert room.last_natural_lux == 50


async def test_vacancy_while_unavailable_switches_off_on_return(hass, room):
    """No commands to unreachable lights; they are switched off once back."""
    _set_lights(hass, "unavailable")
    hass.states.async_set(MOTION, "off")
    hass.states.async_set(MMWAVE, "off")
    await hass.async_block_till_done()
    await _settle(hass, room.absence_delay + 5)
    assert not room.occupied
    hass.states.async_set(LUX, "10")
    await hass.async_block_till_done()
    assert not room.off_calls

    _set_lights(hass, "on")
    await hass.async_block_till_done()
    assert {e for c in room.off_calls for e in c.data["entity_id"]} == {TABLE, WALL}
