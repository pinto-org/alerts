"""Read one confirmed Pinto Sunrise and its end-of-block state on Base."""
import json
import logging
import os
import time
from collections import defaultdict
from urllib.request import Request, urlopen

from eth_abi import decode as decode_abi, encode as encode_abi
from eth_utils import keccak

from constants.addresses import BEANSTALK_ADDR, BEANSTALK_PRICE_ADDR, BEAN_ADDR

MULTICALL = "0xcA11bde05977b3631167028862bE2a173976CA11"
PUBLIC_RPC = "https://base-rpc.publicnode.com"
SUNRISE = "0x" + keccak(text="Sunrise(uint256)").hex()
TRANSFER = "0x" + keccak(text="Transfer(address,address,uint256)").hex()
ZERO = "0x" + "00" * 32
WELL_ORACLE = "0x" + keccak(text="WellOracle(uint32,address,int256,bytes)").hex()
POOL = "(address,address[2],uint256[2],uint256,uint256,uint256,uint256,int256,uint256,uint256)"
PRICES = "(uint256,uint256,int256," + POOL + "[])"
FLOW = ("(bool,uint8,(uint256,uint64,uint40,bool,bool),"
        "(bool,uint32,uint32,uint40,uint256,(address,bytes32,int256,uint256,uint256,uint256,uint256)[]),"
        "(uint8,uint256,uint256,uint256,uint256),uint256,uint256,uint256,bool,bool,uint40,uint256,uint256,bool)")


def post(url, payload):
    request = Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def providers():
    url = os.getenv("RPC_URL", "").strip()
    if url and "://" not in url:
        url = ("http://" if "localhost" in url else "https://") + url
    return list(dict.fromkeys(filter(None, (url, PUBLIC_RPC, "https://mainnet.base.org"))))


def rpc(endpoint, method, params):
    response = post(endpoint, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if response.get("result") is None:
        raise ValueError("RPC failed: " + method)
    return response["result"]


def calldata(name, types=(), args=()):
    signature = name + "(" + ",".join(types) + ")"
    return keccak(text=signature)[:4] + (encode_abi(types, args) if args else b"")


def read(endpoint, target, data, block):
    result = rpc(endpoint, "eth_call", [{"to": target, "data": "0x" + data.hex()}, block])
    return bytes.fromhex(result[2:])


def current(endpoint):
    # The first ten fields of getSeasonStruct are static. Read timestamp and block atomically.
    raw = read(endpoint, BEANSTALK_ADDR, calldata("getSeasonStruct"), "latest")
    fields = decode_abi(["uint256"] * 10, raw)
    number, block, stamp = fields[0], fields[5], fields[9]
    now = time.time()
    age = now - stamp
    if not number or not block or age < 10 or age >= 3600 or stamp // 3600 != now // 3600:
        raise ValueError("No fresh confirmed Sunrise")
    return number, block, stamp, bool(fields[4])


def receipt(endpoint, number, block):
    topic = "0x%064x" % number
    rows = rpc(endpoint, "eth_getLogs", [{
        "address": BEANSTALK_ADDR, "fromBlock": hex(block), "toBlock": hex(block),
        "topics": [SUNRISE, topic],
    }])
    if len(rows) != 1 or rows[0].get("removed"):
        raise ValueError("Missing or ambiguous Sunrise")
    tx = rows[0]["transactionHash"]
    result = rpc(endpoint, "eth_getTransactionReceipt", [tx])
    if (result["status"] != "0x1" or result["transactionHash"] != tx
            or result["blockHash"] != rows[0]["blockHash"] or int(result["blockNumber"], 16) != block):
        raise ValueError("Inconsistent Sunrise")
    return tx, sunrise_logs(result, number)


def sunrise_logs(receipt, season):
    """Accept both JSON RPC and web3.py receipts from the confirmed Sunrise."""
    def as_hex(value):
        return value if isinstance(value, str) else "0x" + bytes(value).hex()

    logs = [{"topics": [as_hex(t) for t in item["topics"]], "data": as_hex(item["data"]),
             "logIndex": item.get("logIndex")}
            for item in receipt["logs"] if item["address"].lower() == BEANSTALK_ADDR.lower()]
    if [row["topics"] for row in logs if row["topics"][:1] == [SUNRISE]] != [[SUNRISE, "0x%064x" % season]]:
        raise ValueError("Wrong Season")
    decoded = decode_logs(logs, season)
    indices = [row["logIndex"] for row in logs if row["topics"][:1] == [WELL_ORACLE]]
    if indices and None not in indices and len(indices) == len(decoded.get("WellOracle", ())):
        decoded["capture_index"] = min(int(i, 16) if isinstance(i, str) else i for i in indices)
        decoded["block_hash"] = as_hex(receipt["blockHash"])
    return decoded


def capture_supply(endpoint, logs, end_supply):
    """Undo changes *after* the oracle observation, including other transactions in the same block."""
    if end_supply is None or "capture_index" not in logs:
        return None
    try:
        transfers = rpc(endpoint, "eth_getLogs", [{
            "address": BEAN_ADDR, "blockHash": logs["block_hash"], "topics": [TRANSFER],
        }])
        supply = end_supply
        minted = 0
        seen = set()
        for row in transfers:
            if (row.get("removed") or row["blockHash"] != logs["block_hash"]
                    or row["address"].lower() != BEAN_ADDR.lower() or row["topics"][0] != TRANSFER):
                raise ValueError("Inconsistent transfer log")
            index = int(row["logIndex"], 16)
            if index in seen:
                raise ValueError("Duplicate transfer log")
            seen.add(index)
            if index <= logs["capture_index"]:
                continue
            _, sender, recipient = row["topics"]
            if sender == ZERO:
                minted += int(row["data"], 16)
            elif recipient == ZERO:
                supply += int(row["data"], 16)
        # An incomplete provider response must not turn the post-mint supply into the cap basis.
        expected = sum(row[i] for name, i in (
            ("Incentivization", 1), ("Shipped", 1), ("SeasonOfPlentyWell", 4), ("SeasonOfPlentyField", 0)
        ) for row in logs.get(name, ()))
        if not expected <= minted <= supply:
            raise ValueError("Inconsistent Sunrise mints")
        return supply - minted
    except Exception as error:
        logging.warning("Oracle supply unavailable (%s)", type(error).__name__)
        return None


# All indexed arguments of these events precede their data. Keep the full wire
# types, including deprecated tuple fields. No account addresses go into posts.
EVENTS = {}


def event(name, indexed, *types):
    topic = "0x" + keccak(text=name + "(" + ",".join(types) + ")").hex()
    EVENTS[topic] = (name, indexed, types)


event("AutoConvertDecision", 2, "uint32", "uint32", "uint32", "uint8", "uint8", "address",
      "uint256", "uint256", "bytes4", "uint256")
event("AutoConvertBatch", 2, "uint32", "uint32", "uint256", "uint256", "address", "uint256",
      "(uint32,uint8,uint256,uint256,uint256,bool)")
event("AutoConvertWell", 3, "uint32", "uint32", "address", "uint256", "uint256", "uint256",
      "(uint256,uint256,uint256,uint256,uint8)")
event("AutoConvertPosition", 3, "uint32", "address", "address", "int96", "uint256", "uint256", "uint256")
event("AutoConvertFlowSample", 2, "uint32", "address", "uint40", "int256", "uint256", "uint256", "int256")
event("AutoConvertFlowState", 2, "uint32", "uint32", "uint32", "uint8",
      "(uint256,uint256,bool,bool,bool,uint256,uint256,bool,uint8,uint256,uint256,bool,uint256,uint256)")
event("AutoConvertScheduleReset", 2, "uint32", "uint32", "uint256", "uint256", "uint256", "uint256", "uint16")
event("AutoConvertScheduleStarted", 2, "uint32", "uint32", "uint256", "uint256", "uint256")
event("AutoConvertScheduleDeferred", 2, "uint32", "uint32", "uint8")
event("AutoConvertEnded", 1, "uint32", "uint256")
event("WellOracle", 1, "uint32", "address", "int256", "bytes")
event("Soil", 1, "uint32", "uint256")
event("Incentivization", 1, "address", "uint256")
event("Shipped", 1, "uint32", "uint256")
event("SeasonOfPlentyWell", 1, "uint256", "address", "address", "uint256", "uint256")
event("SeasonOfPlentyField", 0, "uint256")
event("SeasonMetrics", 1, "uint256", "uint256", "uint256", "uint256", "uint256", "uint256")
event("TemperatureChange", 1, "uint256", "uint256", "int32", "uint256")


def decode_logs(logs, season):
    result = defaultdict(list)
    for item in logs:
        topics = item["topics"]
        if not topics or topics[0] not in EVENTS:
            continue
        name, indexed, types = EVENTS[topics[0]]
        try:
            if len(topics) != indexed + 1:
                raise ValueError("Unexpected topic count")
            # Offsets in dynamic fields (WellOracle.bytes) start at the event
            # data, excluding the indexed topics.
            indexed_data = bytes.fromhex("".join(t[2:] for t in topics[1:]))
            values = decode_abi(types[:indexed], indexed_data) if indexed else ()
            values += decode_abi(types[indexed:], bytes.fromhex(item["data"][2:]))
            if name in ("WellOracle", "TemperatureChange", "Shipped", "SeasonOfPlentyWell") and values[0] != season:
                continue
            if name.startswith("AutoConvert") and name not in ("AutoConvertPosition", "AutoConvertEnded", "AutoConvertFlowSample"):
                if values[1] != season:
                    continue
            result[name].append(values)
        except Exception:
            logging.warning("Cannot decode %s", name)
    return result


def batch(endpoint, block, specs):
    """aggregate3 keeps a failed view independent of all the other statistics."""
    calls = [(target, True, data) for target, data, _ in specs.values()]
    raw = read(endpoint, MULTICALL, calldata("aggregate3", ["(address,bool,bytes)[]"], [calls]), hex(block))
    replies, = decode_abi(["(bool,bytes)[]"], raw)
    if len(replies) != len(calls):
        raise ValueError("Incomplete Multicall")
    results = {}
    for key, (ok, data) in zip(specs, replies):
        if ok and data:
            try:
                results[key] = decode_abi([specs[key][2]], data)[0]
            except Exception:
                logging.warning("Cannot decode %s", key)
    return results


def view(name, output="uint256", types=(), args=(), target=BEANSTALK_ADDR):
    return target, calldata(name, types, args), output


def sunrise_views(known_wells=None):
    specs = {
        "tokens": view("getWhitelistedTokens", "address[]"),
        "balances": view("getTotalSiloDepositedBdv", "uint256[]"),
        "stalk": view("totalStalk"),
    }
    if known_wells is not None:
        specs["temperature"] = view("maxTemperature")
        specs["supply"] = view("totalSupply", target=BEAN_ADDR)
        specs["oracle_wells"] = view("getWhitelistedWellLpTokens", "address[]")
        specs["germinating"] = view("getTotalGerminatingStalk")
        specs["growth"] = view("getAverageGrownStalkPerBdvPerSeason")
        for well in known_wells:
            specs["pdv:" + well] = view("getTotalDepositedBdv", "uint256", ["address"], [well])
    return specs


def gauge_views(known_wells=None):
    return {
        **sunrise_views(known_wells),
        "crop": view("getBeanToMaxLpGpPerBdvRatioScaled"),
        "cultivation": view("getGaugeValue", "bytes", ["uint8"], [0]),
        "cultivation_data": view("getGaugeData", "bytes", ["uint8"], [0]),
        "penalty": view("getGaugeValue", "bytes", ["uint8"], [1]),
        "bonus": view("getGaugeValue", "bytes", ["uint8"], [2]),
    }


def snapshot(endpoint, block, known_wells):
    base = gauge_views(known_wells)
    base.update({
        "price": view("price", PRICES, target=BEANSTALK_PRICE_ADDR),
        "pools": view("priceForWells", PRICES, ["address[]"], [known_wells], BEANSTALK_PRICE_ADDR),
        "pods": view("totalUnharvestable", "uint256", ["uint256"], [0]),
        "state": view("getAutoConvertState", "(bool,bool,bool,uint32,uint32,uint32,uint32,uint256,address[])"),
        "flow": view("getAutoConvertFlowState", FLOW),
        "window": view("getAutoConvertFlowWindow", "(bool,uint8,uint40,uint40,int256,int256)"),
        "schedule": view("getAutoConvertSchedule", "(uint32,uint256,uint256,uint256)"),
        "reset": view("getAutoConvertResetPause", "(bool,uint40)"),
        "reset_policy": view("getAutoConvertResetPolicy", "(bool,uint16,bool,uint16)"),
        "pause_duration": view("getAutoConvertResetPauseDuration", "(uint32,bool)"),
        "multiplier": view("getAutoConvertOutflowMultiplierBps"),
        "minimum": view("getAutoConvertMinPositionValue", "(uint256,bool)"),
        "redemption": view("getSiloRedemptionPolicy", "(uint96,uint32)"),
    })
    now = batch(endpoint, block, base)
    tokens = now.get("tokens", ())
    prev = {}
    if tokens:
        seeds = {"seeds": view("stalkEarnedPerSeason", "uint256[]", ["address[]"], [tokens])}
        for token in tokens:
            if token != BEAN_ADDR.lower():
                seeds[token] = view("getGaugePoints", "uint256", ["address"], [token])
        queues = {}
        for well in now.get("state", [()])[-1]:
            queues["queue:" + well] = view("getAutoConvertPriority", "(bool,uint40,uint40,uint256,uint256,bool)",
                                          ["address"], [well])
        try:
            now.update(batch(endpoint, block, {**seeds, **queues}))
            previous = int.from_bytes(read(endpoint, BEANSTALK_ADDR, calldata("sunriseBlock"), hex(block-1)), "big")
            if 0 < previous < block:
                prev = batch(endpoint, previous, {**gauge_views(), **seeds})
        except Exception as error:
            logging.warning("Gauge history unavailable (%s)", type(error).__name__)
    return now, prev
