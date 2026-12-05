"""Independent supply timings in milliseconds, measured from switch confirmation."""

from dataclasses import dataclass

from .protocol import Model


@dataclass(frozen=True)
class Supply:
    startup: int
    discharge: int
    reset: int
    persistence: int = 0


SUPPLIES = {
    "small": Supply(1500, 400, 400),
    "medium": Supply(1200, 1400, 1500),
    "large": Supply(1800, 5400, 7300),
    "xlarge": Supply(4000, 12000, 16000),  # Conservative, unvalidated 100 W extrapolation.
}
DEFAULT_SUPPLY = {Model.PDT005: "small", Model.PDT002: "medium", Model.PDT015: "large"}
