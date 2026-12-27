"""Sunrise observations shared by the Discord and Telegram reports."""

from monitors.messages.group_convert import fmt


def capped_delta(deltas, supply):
    """Mirror LibWellMinting.captureWithValidity and LibAutoConvert.stepOracle."""
    # Pinto C.sol / LibMinting.checkForMaxDeltaB. The absolute and relative
    # thresholds are alternatives; the larger bound applies in each step.
    well = max(200_000 * 10**6, supply * 2 // 100)
    total = max(800_000 * 10**6, supply * 4 // 100)
    observed = sum(max(-well, min(delta, well)) for delta in deltas)
    return max(-total, min(observed, total))


def oracle_line(season, logs, now, indexed=None):
    observations = [row for row in logs.get("WellOracle", ()) if row[0] == season]
    expected = now.get("oracle_wells")
    observed = [row[1].lower() for row in observations]
    if (len(set(observed)) != len(observed) or
            expected is not None and set(observed) != {well.lower() for well in expected}):
        observations = []
    if not observations:
        if indexed is None:
            return "Sunrise TWAΔP unavailable"
        return f"Well TWAΔP {indexed:+,.0f} (indexed sum before caps)"
    deltas = [row[2] for row in observations]
    raw = fmt(sum(deltas), 6, 0, True)
    supply = now.get("capture_supply")
    if supply is None or not expected:
        return f"Well TWAΔP {raw} (before caps)"
    effective = capped_delta(deltas, supply)
    return f"Sunrise TWAΔP {fmt(effective, 6, 0, True)} (raw Well sum {raw})"


def temperature_line(logs, now):
    if "temperature" not in now:
        return "Max Temperature unavailable"
    line = f"Max Temperature {fmt(now['temperature'])}%"
    changes = [row[2] for row in logs.get("TemperatureChange", ()) if row[3] == 0]
    if len(changes) == 1 and changes[0]:
        line += f" ({fmt(changes[0], 6, 2, True)} pp)"
    return line
