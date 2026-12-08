"""What every strategy looks like to the engine.

A strategy receives closed bars one at a time (it keeps its own history, so it can
only ever see the past) and answers with Signals. It never sizes, never checks
risk and never sends orders: the engine does that for every strategy the same way.
"""

from __future__ import annotations

from typing import Protocol

from crypto_intel.core.events import Bar, Signal, SleeveId


class Strategy(Protocol):
    strategy_id: str
    version: str
    sleeve: SleeveId

    def on_bar(self, bar: Bar) -> list[Signal]:
        """React to one closed bar; return zero or more signals."""
        ...
