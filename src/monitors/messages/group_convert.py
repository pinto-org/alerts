"""Telegram's Group Convert section. Amounts remain integers until display."""
from decimal import Decimal

from constants.addresses import (BEAN_ADDR, PINTO_CBETH_ADDR, PINTO_CBBTC_ADDR, PINTO_USDC_ADDR,
                                 PINTO_WSTETH_ADDR, PINTO_WSOL_ADDR, PINTO_WETH_ADDR)

WELLS = {address.lower(): name for address, name in (
    (PINTO_CBETH_ADDR, "cbETH"), (PINTO_CBBTC_ADDR, "cbBTC"), (PINTO_USDC_ADDR, "USDC"),
    (PINTO_WSTETH_ADDR, "wstETH"), (PINTO_WSOL_ADDR, "WSOL"), (PINTO_WETH_ADDR, "WETH"),
)}

OUTCOME = ("Skipped", "Precheck failed", "Execution failed", "Executed")
REASON = ("", "Inactive", "Policy missing", "Governance pause", "Schedule reset pause",
          "Outflow pause", "Qualifying", "Invalid Well basket", "Observation already used",
          "Awaiting schedule", "Well unconfigured", "Index incomplete", "Oracle unavailable",
          "Execution window unavailable", "No Well below peg", "No positions selected")
OBSERVATION = ("Qualified", "Missing data", "Invalid interval", "Flow within allowance",
               "Excessive outflow", "Newly qualified", "At or above peg", "Cycle completed")


def token(address):
    if address.lower() == BEAN_ADDR.lower():
        return "PINTO"
    return WELLS.get(address.lower(), address[:6] + "…" + address[-4:])


def fmt(raw, decimals=6, places=2, signed=False):
    value = Decimal(raw).scaleb(-decimals)
    if value and not round(value, places):
        return ("−" if value < 0 else "") + "<" + str(Decimal(1).scaleb(-places))
    return format(value, ("+" if signed and value else "") + ",." + str(places) + "f")


def dollars(raw):
    return ("−" if raw < 0 else "+" if raw else "") + "$" + fmt(abs(raw))


def label(options, index):
    return options[index] if 0 <= index < len(options) else "Unknown (%d)" % index


def execution(lines, logs, batch):
    cycle, season, count, pdv, _, _, details = batch
    _, _, market, target, _, limited = details
    all_wells = [x for x in logs.get("AutoConvertWell", []) if x[:2] == (cycle, season)]
    wells = [x for x in all_wells if x[3] > 0]
    positions = [x for x in logs.get("AutoConvertPosition", []) if x[0] == cycle and x[4]]
    if len(all_wells) != count or not wells or sum(x[5] for x in wells) != pdv:
        lines.append(f"{fmt(pdv)} PDV converted · Well details unavailable")
        return
    amount = sum(x[4] for x in wells)
    usd = sum(x[6][2] for x in wells)
    lines.append(f"{fmt(pdv)} PDV (${fmt(usd)}) → {fmt(amount)} PINTO")
    if positions and sum(x[5] for x in positions) == amount:
        farmers = len({x[1] for x in positions})
        lines.append(f"Farmers {farmers} · Positions {len(positions)} · Wells {len(wells)} of {count}")
    if target:
        line = f"Plan target ${fmt(target, 18, 6)}"
        if market and market != target:
            line += f" · Market target ${fmt(market, 18, 6)}"
        lines.append(line)
    if limited:
        lines.append("Conversion limited by available positions")
    for _, _, well, lp, pinto, bdv, plan in wells:
        before, after, _, _, flags = plan
        lines.append(f"• {token(well)} · {fmt(lp, 18, 6)} LP ({fmt(bdv)} PDV) → {fmt(pinto)} PINTO")
        if before and after:
            impact = (Decimal(after) / before - 1) * 100
            lines.append(f"  ${fmt(before, 18, 6)} → ${fmt(after, 18, 6)} ({impact:+.3f}%)"
                         + (" · Source exhausted" if flags & 2 else ""))


def group_convert(season, logs, now):
    state = now.get("state")
    decisions = logs.get("AutoConvertDecision", [])
    decision = decisions[-1] if decisions else None
    batches = logs.get("AutoConvertBatch", [])
    batch = batches[-1] if batches else None
    cycle = (decision or batch or [state[3] if state else None])[0]
    if decision:
        _, _, _, outcome, reason, well, *_ = decision
        status = label(OUTCOME, outcome)
        if reason:
            status += " · " + label(REASON, reason)
        if int(well, 16):
            status += " (" + token(well) + ")"
    elif batch:
        status = "Executed"
    elif state and not state[0]:
        status = "Not configured"
    else:
        status = "Decision unavailable"
    lines = ["🔄 Group Convert" + (f" · Cycle {cycle}" if cycle is not None else ""), status]
    if batch and batch[0] == cycle:
        execution(lines, logs, batch)
    elif decision and decision[3] == 3:
        lines.append("Batch details unavailable")

    window = now.get("window")
    flow = now.get("flow")
    closed = next((x[4] for x in logs.get("AutoConvertFlowState", []) if x[3] == 0), None)
    opened = next((x[4] for x in logs.get("AutoConvertFlowState", []) if x[3] == 1), None)
    if flow or opened or closed:
        last = opened or closed
        required, score, qualified = (flow[7], flow[2][0], flow[2][4]) if flow else last[:3]
        result = "Qualified" if qualified else ""
        if closed and closed[7]:
            result = label(OBSERVATION, closed[8])
            if closed[8] == 1 and window and not window[0]:
                result = "Building flow history"
        line = f"Chill Factor {score} / {required}" if required else f"Chill Factor {score} · Requirement unavailable"
        if result:
            line += " · " + result
        lines.append(line)
        if (flow and flow[8]) or (last and last[4]):
            lines.append("Outflow pause active")
    if window:
        ready, samples, start, end, net, avg = window
        if ready:
            lines.append(f"24h net flow {dollars(net)} · {dollars(avg)}/hr")
        else:
            lines.append(f"Flow window {max(end-start, 0)/3600:.1f} / 24h · {samples} samples")
    samples = [x for x in logs.get("AutoConvertFlowSample", ()) if x[0] == season]
    if (samples and state and window and window[1] and flow and window[3] == flow[2][2]
            and set(x[1] for x in samples) == set(state[8])):
        lines.append(f"Last Season net flow {dollars(sum(x[-1] for x in samples))}")
    allowance = (flow[12] or flow[4][4]) if flow else (opened[13] if opened and opened[11] else 0)
    if allowance:
        line = f"Outflow allowance ${fmt(allowance)}/hr"
        if now.get("multiplier"):
            threshold = allowance * now["multiplier"] // 10000
            line += f" · Pause above ${fmt(threshold)}/hr"
        lines.append(line)
    if flow and flow[3][0] and flow[3][1] == season:
        lines.append(f"Opening price ${fmt(flow[3][4], 6, 6)} · "
                     + label(("Unselected", "Liquidity weighted", "Highest price"), flow[1]))
    if logs.get("AutoConvertScheduleReset"):
        lines.append("Schedule reset this Season")
    elif logs.get("AutoConvertScheduleStarted"):
        lines.append("Schedule started this Season")
    if logs.get("AutoConvertScheduleDeferred"):
        lines.append("Schedule update deferred")
    if now.get("reset", (False,))[0]:
        lines.append(f"Reset pause ends at Season {now['reset'][1]}")
    schedule = now.get("schedule")
    if schedule and schedule[0] and schedule[3]:
        start, ref, duration, factor = schedule
        lines.append(f"Schedule from Season {start} · ${fmt(ref, 6, 6)} reference"
                     f" · {duration} Seasons · {(Decimal(factor)/10**18-1)*100:+.4f}%/Season")
    elif schedule and state and state[1]:
        lines.append("Price schedule pending")
    policy = now.get("reset_policy")
    if policy and policy[0]:
        line = f"Reset buffer {fmt(policy[3] if policy[2] else policy[1], 2)}%"
        if now.get("pause_duration"):
            line += f" · {now['pause_duration'][0]} Sunrises per reset pause"
        lines.append(line)
    if state and state[0]:
        if state[2] and (not decision or decision[4] != 3):
            lines.append("Governance pause active")
        if state[5]:
            lines.append(f"Since Season {state[5]} · {fmt(state[7])} PDV converted this cycle")
        for well in state[8]:
            queue = now.get("queue:" + well)
            line = "• " + token(well)
            if queue:
                direction = "newest first" if queue[0] else "oldest first"
                line += f" · {queue[4]:,} indexed deposits · {direction}"
                if not queue[5]:
                    line += " · Index incomplete"
            lines.append(line)
    if logs.get("AutoConvertEnded"):
        lines.append("Cycle ended")
    if now.get("minimum"):
        line = f"Minimum position ${fmt(now['minimum'][0])}"
        if now.get("limits"):
            line += f" · Up to {now['limits'][1]} positions per Sunrise"
        lines.append(line)
    if now.get("redemption") and now["redemption"][0]:
        lines.append(f"Silo redemption threshold {fmt(now['redemption'][0], 10, 6)} Grown Stalk/PDV")
    return "\n".join(lines)
