"""Read-only season preview. No Telegram credentials required."""
import json
import os
import time
from urllib.request import Request, urlopen

from eth_abi import decode_abi, encode_abi
from eth_utils import keccak

from constants.addresses import BEANSTALK_ADDR, BEANSTALK_PRICE_ADDR, BEAN_ADDR

PUBLIC_RPC = "https://base-rpc.publicnode.com"
SUNRISE = "0x" + keccak(text="Sunrise(uint256)").hex()


def post(url, payload):
    request = Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def rpc(endpoint, method, params):
    response = post(endpoint, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if response.get("result") is None:
        raise ValueError("RPC failed: " + method)
    return response["result"]


def call(endpoint, signature, block="latest", contract=BEANSTALK_ADDR):
    data = "0x" + keccak(text=signature)[:4].hex()
    return rpc(endpoint, "eth_call", [{"to": contract, "data": data}, block])


def words(data):
    return [int(data[i:i+64], 16) for i in range(2, len(data), 64)]


if __name__ == "__main__":
    for path,query in [
        ("pintostalk", "seasons(first:2,orderBy:season,orderDirection:desc){season sunriseBlock price deltaB} fieldHourlySnapshots(first:2,orderBy:season,orderDirection:desc){season temperature podRate cultivationFactor}"),
        ("pinto","beanHourlySnapshots(first:2,orderBy:season__season,orderDirection:desc){l2sr crosses season{season}}"),
        ("exchange","wellHourlySnapshots(where:{well_:{isBeanstalk:true} hour:"+str(int(time.time()/3600)-1)+"}){well{id} deltaTradeVolumeUSD}")
    ]:
        try:
            print(path,str(post("https://graph.pinto.money/"+path,{"query":"{"+query+"}"}))[:700])
        except Exception as err:
            print(path,type(err).__name__)

    for endpoint in (PUBLIC_RPC, "https://mainnet.base.org", "https://base.drpc.org"):
        try:
            state = words(call(endpoint, "getSeasonStruct()"))
            if state:
                break
        except Exception as err:
            print(endpoint, str(err))
    else:
        raise RuntimeError("Base unavailable")
    print("Season data", state[:11])
    b = hex(state[5])
    logs = rpc(endpoint, "eth_getLogs", [{"address": BEANSTALK_ADDR, "fromBlock": b, "toBlock": b, "topics": [SUNRISE]}])
    print("Sunrise", logs)
    receipt = rpc(endpoint, "eth_getTransactionReceipt", [logs[0]["transactionHash"]])
    for log in receipt["logs"]:
        if log["address"].lower() == BEANSTALK_ADDR.lower():
            print(log["topics"][0][:12], [int(x,16) for x in log["topics"][1:]], words(log["data"])[:16])
    for name in ("getAutoConvertState", "getAutoConvertFlowState", "getAutoConvertSchedule", "getAutoConvertFlowWindow","getWhitelistedWellLpTokens","getTotalSiloDepositedBdv","price"):
        try:
            print(name, words(call(endpoint,name+"()",b,BEANSTALK_PRICE_ADDR if name=="price" else BEANSTALK_ADDR))[:24])
        except Exception as err:
            print(name, type(err).__name__)
