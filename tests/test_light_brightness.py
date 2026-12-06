"""Native dimming capabilities, target selection and migration on real HA entries."""

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.components.light import DATA_PROFILES, Profile
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from pytest_homeassistant.common import MockConfigEntry

from custom_components.harf_polygroup.native import DOMAIN, Clock
from custom_components.harf_polygroup.protocol import Command, Mode, Model, encode
from custom_components.harf_polygroup.state import Estimate


def add_entry(hass, tx, model):
    registry = er.async_get(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Christmas tree",
        data={"model": model, "transmitter": registry.async_get(tx.entity_id).id},
    )
    entry.add_to_hass(hass)
    return entry, registry


@pytest.mark.parametrize("fails", [False, True])
async def test_accepted_brightness_returns_before_rf_and_keeps_diagnostics_independent(
    hass, radios, fails, caplog
):
    tx, _ = radios
    entry, registry = add_entry(hass, tx, Model.PDT015)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    tree = entry.runtime_data
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 3, 9)
    tree.desired = True
    tree.notify()
    light = registry.async_get_entity_id("light", DOMAIN, f"{entry.entry_id}_light")
    diagnostic = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_rf_white")
    entered, release = asyncio.Event(), asyncio.Event()
    inferred = []

    async def send(_):
        inferred.append(hass.states.get(diagnostic).state)
        entered.set()
        await release.wait()
        if fails:
            raise HomeAssistantError("Radio failed after submission")

    with patch.object(tx, "async_send_command", send), patch.object(Clock, "until", autospec=True):
        async with asyncio.timeout(2):
            await hass.services.async_call(
                "light", "turn_on", {"entity_id": light, "brightness": 192}, blocking=True
            )
            await entered.wait()
            try:
                assert hass.states.get(light).attributes["brightness"] == 191
                assert hass.states.get(light).attributes["supported_color_modes"] == ["brightness"]
                assert hass.states.get(diagnostic).state == "3"
                assert tree.snapshot()["inferred"]["white"] == 3
                assert "pending_brightness" not in tree.snapshot()
            finally:
                release.set()
            await hass.async_block_till_done(wait_background_tasks=True)
    if fails:
        assert inferred == ["3"]
        assert hass.states.is_state(diagnostic, "unknown")
        assert hass.states.get(light).attributes["brightness"] is None
        assert hass.states.get(light).attributes["supported_color_modes"] == ["brightness"]
        assert tree.status == "interrupted" and "Brightness adjustment failed" in caplog.text
    else:
        assert inferred == [str(level) for level in range(3, 10)]
        assert hass.states.is_state(diagnostic, "10")
    assert tree.pending_brightness is None and tree.rf.color == 9


@pytest.mark.parametrize(
    "boundary,lifecycle", [("cooldown", "unload"), ("submission", "reconfigure")]
)
async def test_entry_lifecycle_joins_background_brightness(hass, radios, boundary, lifecycle):
    tx, rx = radios
    entry, registry = add_entry(hass, tx, Model.PDT015)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    tree = entry.runtime_data
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 3, 9)
    tree.desired = True
    tree.notify()
    light = registry.async_get_entity_id("light", DOMAIN, f"{entry.entry_id}_light")
    reached, release, closing = asyncio.Event(), asyncio.Event(), asyncio.Event()
    begin_close = tree.begin_close
    wait_cancelled = asyncio.Event()

    async def until(_, deadline):
        if boundary == "cooldown" and deadline == tree.group.ready:
            reached.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                wait_cancelled.set()
                raise

    async def submit(command):
        tx.commands.append(command)
        if boundary == "submission":
            reached.set()
            await release.wait()

    def stop():
        begin_close()
        closing.set()

    async def reconfigure():
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
        )
        fid = result["flow_id"]
        result = await hass.config_entries.flow.async_configure(
            fid, {"transmitter": tx.entity_id, "receiver": rx.entity_id}
        )
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()
        return entry.runtime_data is not tree

    tree.group.ready = tree.clock.now() + 1
    with (
        patch.object(Clock, "until", until),
        patch.object(tx, "async_send_command", submit),
        patch.object(tree, "begin_close", stop),
    ):
        async with asyncio.timeout(2):
            await hass.services.async_call(
                "light", "turn_on", {"entity_id": light, "brightness": 255}, blocking=True
            )
            worker = tree._brightness_task
            try:
                await reached.wait()
                finished = asyncio.create_task(
                    reconfigure()
                    if lifecycle == "reconfigure"
                    else hass.config_entries.async_unload(entry.entry_id)
                )
                await closing.wait()
                assert tree.pending_brightness is None
                if boundary == "cooldown":
                    await wait_cancelled.wait()
                else:
                    assert not finished.done()
            finally:
                release.set()
            assert await finished
    assert worker.done() and tree._brightness_task is None
    count = 0 if boundary == "cooldown" else 1
    assert tree.rf.white == 3 + count
    await hass.async_block_till_done()
    assert len(tx.commands) == count
    if lifecycle == "reconfigure":
        assert entry.runtime_data is not tree and entry.runtime_data.pending_brightness is None


@pytest.mark.parametrize("model", list(Model))
async def test_dashboard_capabilities_and_combined_service_calls(hass, radios, model):
    tx, _ = radios
    entry, registry = add_entry(hass, tx, model)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    tree = entry.runtime_data
    light = registry.async_get_entity_id("light", DOMAIN, f"{entry.entry_id}_light")
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 5, 9)
    tree.desired = True
    tree.notify()

    def check_control(expected, brightness=None):
        attrs = hass.states.get(light).attributes
        assert attrs["color_mode"] == expected
        assert attrs["supported_color_modes"] == [expected]
        assert attrs.get("brightness") == brightness

    async def turn_on(**kwargs):
        await hass.services.async_call(
            "light", "turn_on", {"entity_id": light, **kwargs}, blocking=True
        )
        if tree._brightness_task:
            await tree._brightness_task

    with patch.object(Clock, "until", autospec=True):
        if model == Model.PDT005:
            check_control("onoff")
            await turn_on(brightness=255)
            assert not tx.commands
            return
        check_control("brightness", 86)
        tree.remote(Command.UP)
        check_control("brightness", 107)
        assert tree.rf.color == 9 and not tx.commands
        tree.rf.white = None
        tree.notify()
        check_control("brightness")
        assert hass.states.is_state(light, "on")
        await turn_on()
        assert not tx.commands
        await turn_on(brightness=1)
        check_control("brightness", 3)
        assert tree.rf.white == 1 and tree.rf.color == 9
        await turn_on(brightness=2)
        check_control("brightness", 3)
        assert tree.rf.white == 1
        for level in range(1, 14):
            raw = max(3, 1 + round((level - 1) * 254 / 12))
            assert round(raw * 100 / 255) >= 1
            await turn_on(brightness=raw)
            check_control("brightness", raw)
            assert tree.rf.white == level
        await turn_on(effect="Fading white", brightness=200)
        check_control("onoff")
        count = len(tx.commands)
        with pytest.raises(HomeAssistantError) as error:
            await turn_on(brightness=255)
        assert error.value.translation_key == "brightness_fading"
        assert len(tx.commands) == count
        await turn_on(effect="Steady color")
        check_control("brightness", 170)
        assert tree.rf.color == 9
        await turn_on(effect="Fading color")
        await turn_on(effect="Steady color", brightness_pct=50)
        check_control("brightness", 128)
        assert (tree.rf.white, tree.rf.color) == (13, 7)
        await turn_on(brightness=1)
        assert tree.rf.color == 1
        count = len(tx.commands)
        await turn_on(brightness=1)
        await turn_on(brightness=255)
        await turn_on(brightness=255)
        assert [c.get_raw_timings() for c in tx.commands[count:]] == [
            list(encode(model, command).pulses) for command in [Command.UP] * 12
        ]
        await turn_on(brightness=0)
        assert hass.states.is_state(light, "off")
        assert hass.states.get(light).attributes["supported_color_modes"] == ["onoff"]


async def test_enforcement_entities_and_settings_removed_passively(hass, radios):
    tx, _ = radios
    entry, registry = add_entry(hass, tx, Model.PDT015)
    retired = []
    for domain, suffix in (
        ("switch", "enforce_white"),
        ("switch", "enforce_color"),
        ("switch", "enforce_brightness"),
        ("number", "white_brightness"),
        ("number", "color_brightness"),
    ):
        retired.append(
            registry.async_get_or_create(
                domain, DOMAIN, f"{entry.entry_id}_{suffix}", config_entry=entry
            ).entity_id
        )
    kept = {}
    for domain, suffix in (("light", "light"), ("sensor", "rf_white"), ("sensor", "rf_color")):
        old = registry.async_get_or_create(
            domain,
            DOMAIN,
            f"{entry.entry_id}_{suffix}",
            config_entry=entry,
            suggested_object_id=f"old_{suffix}",
        )
        kept[old.entity_id] = old.id
    storage = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
    await storage.async_save(
        {
            "power": True,
            "mode": Mode.STEADY_COLOR,
            "enforce_brightness": True,
            "brightness": {
                Mode.STEADY_WHITE: {"enabled": True, "level": 2},
                Mode.STEADY_COLOR: {"enabled": False, "level": 9},
            },
            "inferred": {"power": True, "mode": Mode.STEADY_COLOR, "white": 3, "color": None},
        }
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert all(registry.async_get(eid) is None for eid in retired)
    assert {eid: registry.async_get(eid).id for eid in kept} == kept
    saved = await storage.async_load()
    assert set(saved) == {"power", "mode", "inferred", "safe_off"}
    assert saved["power"] and saved["mode"] == Mode.STEADY_COLOR
    assert saved["inferred"]["white"] is None and saved["inferred"]["color"] is None
    assert not tx.commands


@pytest.mark.parametrize("default_brightness", [0, 255])
async def test_default_profile_does_not_request_brightness(hass, radios, default_brightness):
    tx, _ = radios
    entry, registry = add_entry(hass, tx, Model.PDT015)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    tree = entry.runtime_data
    tree.rf = Estimate(False, Mode.STEADY_WHITE, 5, None)
    light = registry.async_get_entity_id("light", DOMAIN, f"{entry.entry_id}_light")
    hass.data[DATA_PROFILES].data[f"{light}.default"] = Profile(
        f"{light}.default", None, None, default_brightness
    )
    with patch.object(Clock, "until", autospec=True):
        await hass.services.async_call("light", "turn_on", {"entity_id": light}, blocking=True)
        assert tree.rf.white == 5 and len(tx.commands) == 1
        await hass.services.async_call(
            "light", "turn_on", {"entity_id": light, "effect": "Steady color"}, blocking=True
        )
        assert tree.rf.color is None and len(tx.commands) == 2
        await hass.services.async_call(
            "light", "turn_on", {"entity_id": light, "brightness_step": 255}, blocking=True
        )
        await tree._brightness_task
        assert tree.rf.color == 13 and len(tx.commands) == 14
        await hass.services.async_call(
            "light", "turn_on", {"entity_id": light, "brightness": 0}, blocking=True
        )
        assert not tree.desired and len(tx.commands) == 15
