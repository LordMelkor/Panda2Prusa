"""Phase and completion estimates shared by inspection and conversion."""

from dataclasses import dataclass
from time import monotonic
from typing import Callable


@dataclass(frozen=True)
class Progress:
    phase: str
    fraction: float
    detail: str


ProgressCallback = Callable[[Progress], None]


class Reporter:
    def __init__(self, callback):
        self.callback = callback
        self.phase = None
        self.last = 0.0

    def __call__(self, phase, fraction, detail):
        if self.callback is None:
            return
        now = monotonic()
        if phase != self.phase or fraction >= 1 or now - self.last >= 0.08:
            self.phase, self.last = phase, now
            self.callback(Progress(phase, fraction, detail))

    def span(self, start, end):
        def report(phase, fraction, detail):
            self(phase, start + (end - start) * fraction, detail)
        return report
