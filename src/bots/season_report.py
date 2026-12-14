"""Build a Telegram report from one Sunrise. Running this module never posts."""
import logging
from decimal import Decimal
from html import escape

from constants.addresses import BEANSTALK_ADDR, BEAN_ADDR
from data_access.season_chain import current, post, providers, receipt, snapshot
from monitors.messages.group_convert import WELLS, fmt, group_convert, token


def graph(path, query):
    return post("https://graph.pinto.money/" + path, {"query": "{" + query + "}"})["data"]


def extras(number, stamp):
    """Only the previous Season's indexed activity needs to wait for graph data."""
    result = {}
    try:
        rows = graph("pintostalk", 'fieldHourlySnapshots(first:2,orderBy:season,orderDirection:desc,'
                     'where:{field:"%s"}){season deltaSownBeans deltaPodIndex}' %
                     BEANSTALK_ADDR.lower())["fieldHourlySnapshots"]
        if [int(x["season"]) for x in rows] == [number, number-1]:
            result["sown"] = int(rows[1]["deltaSownBeans"])
            result["pods"] = int(rows[1]["deltaPodIndex"])
    except Exception:
        logging.warning("Field history unavailable")
    try:
        rows = graph("pinto", "beanHourlySnapshots(first:2,orderBy:season__season,orderDirection:desc)"
                     "{crosses deltaCrosses season{season}}")["beanHourlySnapshots"]
        if [int(x["season"]["season"]) for x in rows] == [number, number-1]:
            result["crosses"] = (int(rows[1]["crosses"]), int(rows[1]["deltaCrosses"]))
    except Exception:
        logging.warning("Cross history unavailable")
    try:
        rows = graph("exchange", "wellHourlySnapshots(where:{well_:{isBeanstalk:true} hour:%d})"
                     "{well{id} deltaTradeVolumeUSD}" % (stamp // 3600 - 1))["wellHourlySnapshots"]
        values = {r["well"]["id"].lower(): Decimal(r["deltaTradeVolumeUSD"]) for r in rows}
        if set(WELLS) <= values.keys():
            result["volume"] = sum(values.values())
    except Exception:
        logging.warning("Volume unavailable")
    return result


def change(value, previous, decimals, places):
    if previous is None or value == previous:
        return ""
    return " (" + fmt(value - previous, decimals, places, signed=True) + ")"


def gauge(data, key, i=0):
    raw = data.get(key, b"")[i*32:i*32+32]
    return int.from_bytes(raw, "big") if len(raw) == 32 else None


def gauges(now, prev):
    lines = ["🌱 Gauges"]
    if "crop" in now:
        lines.append("Crop Ratio " + fmt(now["crop"], 18) + "%" + change(now["crop"], prev.get("crop"), 18, 2))
    balances = dict(zip(now.get("tokens", ()), now.get("balances", ())))
    lp_total = sum(v for k, v in balances.items() if k != BEAN_ADDR.lower())
    for i, (asset, rate) in enumerate(zip(now.get("tokens", ()), now.get("seeds", ()))):
        old = prev["seeds"][i] if i < len(prev.get("seeds", ())) else None
        line = f"• {token(asset)} · {fmt(rate, 6, 3)} Seeds" + change(rate, old, 6, 3)
        if asset in now:
            line += f" · {fmt(now[asset], 18, 0)} GP" + change(now[asset], prev.get(asset), 18, 0)
            if lp_total and asset in balances:
                line += f" · {balances[asset]*100/lp_total:.2f}% of LP PDV"
        lines.append(line)
    for name, key, i, decimals, places, unit in [
        ("Cultivation Factor", "cultivation", 0, 6, 2, "%"),
        ("Cultivation Temperature", "cultivation_data", 4, 6, 2, "%"),
        ("Convert Down Penalty", "penalty", 0, 16, 3, "%"),
        ("Blight Factor", "penalty", 1, 0, 0, ""),
        ("Convert Up Bonus", "bonus", 0, 10, 5, " Stalk/PDV"),
        ("Convert Up Capacity", "bonus", 1, 6, 2, " PDV"),
    ]:
        value = gauge(now, key, i)
        if value is not None:
            lines.append(name + " " + fmt(value, decimals, places) + unit
                         + change(value, gauge(prev, key, i), decimals, places))
    return "\n".join(lines) if len(lines) > 1 else ""


def market(season, logs, now, history, raining):
    lines = [f"🌅 Season {season} has started!"]
    if now.get("price"):
        price = now["price"][0]
        lines.append(f"💵 PINTO ${fmt(price, 6, 6)}")
    oracles = [x for x in logs.get("WellOracle", ()) if x[0] == season]
    if oracles:
        lines.append(f"⚖️ Well TWAΔP {fmt(sum(x[2] for x in oracles), 6, 0, True)}")
    if "supply" in now:
        line = f"Supply {fmt(now['supply'], 6, 0)} PINTO"
        if now.get("price"):
            line += f" (${fmt(now['supply'] * price, 12, 0)})"
        lines.append(line)
    if "crosses" in history:
        total, delta = history["crosses"]
        lines.append(f"Target crosses {total:,} ({delta:+,})")
    floods = logs.get("SeasonOfPlentyWell", [])
    field = sum(x[0] for x in logs.get("SeasonOfPlentyField", []))
    sold = sum(x[4] for x in floods)
    if floods or field:
        lines.append(f"🌊 Flood · {fmt(field)} PINTO to Field · {fmt(sold)} PINTO sold")
    elif raining:
        lines.append("☔ Raining")
    if logs.get("Incentivization"):
        reward = logs["Incentivization"][0][1]
        shipped = sum(x[1] for x in logs.get("Shipped", []))
        lines.append(f"{fmt(reward+shipped+field+sold)} PINTO minted · {fmt(reward)} gm reward")
        if shipped:
            lines.append(f"{fmt(shipped)} PINTO shipped")
    return "\n".join(lines)


def liquidity(now, history):
    info = now.get("pools") or now.get("price")
    if not info:
        return ""
    whitelist = {x[0] for x in now.get("price", [0, 0, 0, []])[3]}
    lines = [f"🌊 Liquidity · ${fmt(info[1], 6, 0)}"]
    for pool in sorted(info[3], key=lambda x: -x[4]):
        line = f"• {token(pool[0])} · ${fmt(pool[4], 6, 0)} · ${fmt(pool[3], 6, 6)}"
        if pool[0] in whitelist:
            line += f" · ΔP {fmt(pool[7], 6, 0, True)}"
        elif whitelist:
            line += " · Dewhitelisted"
        lines.append(line)
    if "volume" in history:
        lines.append(f"Hourly volume ${history['volume']:,.2f}")
    return "\n".join(lines)


def farm(logs, now, prev, history):
    lines = ["🚜 Field & Silo"]
    if logs.get("Soil"):
        lines.append(f"Soil issued {fmt(logs['Soil'][0][1])}")
    if "temperature" in now:
        delta = next((v[2] for v in logs.get("TemperatureChange", []) if v[3] == 0), 0)
        lines.append(f"Max Temperature {fmt(now['temperature'])}%"
                     + (f" ({fmt(delta, 6, 2, True)} pp)" if delta else ""))
    if "sown" in history:
        lines.append(f"{fmt(history['sown'])} PINTO Sown · {fmt(history['pods'])} Pods minted")
    if "pods" in now:
        lines.append(f"Pod Line {fmt(now['pods'], 6, 0)}")
    if logs.get("SeasonMetrics"):
        _, _, ratio, rate, *_ = logs["SeasonMetrics"][0]
        lines.append(f"Pod Rate {fmt(rate, 16)}% · L2SR {fmt(ratio, 16, 3)}%")
    if "stalk" in now:
        lines.append("Stalk " + fmt(now["stalk"], 16, 0) + change(now["stalk"], prev.get("stalk"), 16, 0))
    if now.get("germinating"):
        lines.append(f"Germinating Stalk {fmt(now['germinating'], 16, 0)}")
    if now.get("balances"):
        pdv = sum(now["balances"])
        old = sum(prev["balances"]) if prev.get("tokens") == now.get("tokens") and "balances" in prev else None
        lines.append("Whitelisted PDV " + fmt(pdv, 6, 0) + change(pdv, old, 6, 0))
        inactive = set(WELLS) - set(now.get("tokens", ()))
        if "stalk" in now and all("pdv:" + w in now for w in inactive):
            total = pdv + sum(now["pdv:" + w] for w in inactive)
            lines.append(f"Silo PDV {fmt(total, 6, 0)} · Mown Stalk {fmt(now['stalk'] - total*10**10, 16, 0)}")
        if now.get("growth"):
            lines.append(f"Grown Stalk this Season +{fmt(now['growth']*pdv, 22, 0)}")
    return "\n".join(lines) if len(lines) > 1 else ""


def render(number, tx, logs, now, prev, history, raining):
    sections = []
    for generate, args in [(market, (number, logs, now, history, raining)),
                           (group_convert, (number, logs, now)), (liquidity, (now, history)),
                           (farm, (logs, now, prev, history)), (gauges, (now, prev))]:
        try:
            part = generate(*args)
            if part:
                title, _, body = part.partition("\n")
                sections.append(f"<b>{escape(title)}</b>\n{escape(body)}".rstrip())
        except Exception as error:
            logging.warning("%s unavailable (%s)", generate.__name__, type(error).__name__)
            if generate is market:
                sections.append(f"🌅 Season {number}")
            if generate is group_convert:
                sections.append("Group Convert details unavailable")
    links = (f'<a href="https://basescan.org/tx/{tx}">Sunrise on BaseScan</a> · '
             '<a href="https://pinto.money/explorer/auto-convert">Auto Convert Explorer</a>')
    # Keep sections whole. Never send broken HTML or jam the following Season.
    parts = []
    for section in sections + [links]:
        if len(section.encode("utf-16-le")) > 7400:
            section = section.split("\n")[0] + "\nDetails in Explorer"
        if parts and len((parts[-1] + "\n\n" + section).encode("utf-16-le")) <= 7800:
            parts[-1] += "\n\n" + section
        else:
            parts.append(section)
    return parts


def report(last_sent=0):
    # Try the configured Base provider first, then public RPCs. A receipt
    # alone is enough to report the decision if historical calls are offline.
    best = None
    for endpoint in providers():
        try:
            number, block, stamp, raining = current(endpoint)
            if number <= last_sent and best is not None:
                continue
            if number <= last_sent:
                return None
            tx, logs = receipt(endpoint, number, block)
            best = (number, stamp, raining, tx, logs, {}, {})
            now, prev = snapshot(endpoint, block, list(WELLS))
            if not now.get("state") and not now.get("price"):
                continue
            best = (number, stamp, raining, tx, logs, now, prev)
            break
        except Exception as error:
            logging.warning("Base read unavailable (%s)", type(error).__name__)
    if best is None:
        raise RuntimeError("No confirmed Sunrise available")
    number, stamp, raining, tx, logs, now, prev = best
    return number, render(number, tx, logs, now, prev, extras(number, stamp), raining)


if __name__ == "__main__":
    for message in report()[1]:
        print(message)
