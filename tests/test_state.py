from itertools import product

import pytest

from custom_components.harf_polygroup.protocol import Command, Mode, Model
from custom_components.harf_polygroup.state import Estimate, NeedsSync, brightness_plan, plan


@pytest.mark.parametrize("model,power,mode", list(product(Model, (False, True), Mode)))
def test_convergence_and_all_known_plans(model, power, mode):
    for target, effect in product((False, True), Mode):
        state = Estimate(power, mode)
        for cmd in plan(model, state, target, effect):
            state.apply(model, cmd)
        assert state.power is target and (not target or state.mode == effect)
    state = Estimate(power, mode, 3, 6)
    state.reset_ac(model)
    if model == Model.PDT015:
        state.apply(model, Command.WHITE)
        assert state.mode == Mode.STEADY_WHITE
    else:
        for _ in range(4):
            state.apply(model, Command.NEXT)
            state.reset_ac(model)
        assert state.mode == Mode.FADING_MIXED
    assert state.power and (state.white, state.color) == (3, 6)


@pytest.mark.parametrize("start,target", list(product(range(1, 14), repeat=2)))
def test_brightness(start, target):
    for known in (start, None):
        seq = brightness_plan(known, target)
        state = Estimate(True, Mode.STEADY_WHITE, start, 9)
        for cmd in seq:
            state.apply(Model.PDT015, cmd)
        assert (state.white, state.color) == (target, 9)
        if known is None:
            endpoint = 1 if target <= 7 else 13
            assert seq[:12] == [Command.DOWN if endpoint == 1 else Command.UP] * 12
            assert len(seq) == 12 + abs(endpoint - target)
        else:
            assert seq == [Command.DOWN if target < start else Command.UP] * abs(start - target)


def test_unknown_and_partial_execution():
    state = Estimate(None, None, 1, 9)
    with pytest.raises(NeedsSync):
        plan(Model.PDT015, state, True, Mode.FADING_MIXED)
    state.power, state.mode = True, Mode.STEADY_WHITE
    state.uncertain_command(Model.PDT015, Command.UP)
    assert state == Estimate(True, Mode.STEADY_WHITE, None, 9)


@pytest.mark.parametrize(
    "mode,white,color,cmd,expected",
    [
        (Mode.STEADY_COLOR, 3, 13, Command.UP, (3, 13)),
        (Mode.STEADY_WHITE, 1, 10, Command.DOWN, (1, 10)),
        (Mode.STEADY_WHITE, None, 10, Command.UP, (None, 10)),
        (Mode.STEADY_COLOR, 3, 10, Command.DOWN, (3, 9)),
        (Mode.FADING_COLOR, 3, 10, Command.DOWN, (3, 10)),
        (None, 3, 10, Command.DOWN, (None, None)),
        (None, 1, 10, Command.DOWN, (1, None)),
    ],
)
def test_oem_brightness_estimates(mode, white, color, cmd, expected):
    state = Estimate(True, mode, white, color)
    state.apply(Model.PDT015, cmd)
    assert (state.white, state.color) == expected
