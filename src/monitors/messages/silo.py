"""Silo totals at a single Sunrise, in contract units until display."""
from typing import NamedTuple, Optional

from monitors.messages.group_convert import WELLS


class SiloTotals(NamedTuple):
    active_pdv: int
    pdv: int
    mown: int


def silo_totals(now) -> Optional[SiloTotals]:
    # getTotalSiloDepositedBdv covers only the current whitelist. Old deposits
    # still have base Stalk, but do not contribute to this Season's growth.
    tokens = now.get("tokens")
    balances = now.get("balances")
    if not tokens or balances is None or len(tokens) != len(balances) or "stalk" not in now:
        return None
    active = {token.lower() for token in tokens}
    inactive = WELLS.keys() - active
    if len(active) != len(tokens) or any("pdv:" + well not in now for well in inactive):
        return None
    active_pdv = sum(balances)
    total = active_pdv + sum(now["pdv:" + well] for well in inactive)
    # PDV has 6 decimals, Stalk has 16.
    return SiloTotals(active_pdv, total, now["stalk"] - total * 10**10)
