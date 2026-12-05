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
        assert len(seq) == (abs(start - target) if known else 12 + min(target - 1, 13 - target))


def test_unknown_and_partial_execution():
    state = Estimate(None, None, 1, 9)
    with pytest.raises(NeedsSync):
        plan(Model.PDT015, state, True, Mode.FADING_MIXED)
    state.power, state.mode = True, Mode.STEADY_WHITE
    state.uncertain_command(Model.PDT015, Command.UP)
    assert state == Estimate(True, Mode.STEADY_WHITE, None, 9)
