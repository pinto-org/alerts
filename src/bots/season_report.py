from data_access.season_chain import current, receipt, snapshot, providers, post
from constants.addresses import (PINTO_CBETH_ADDR, PINTO_CBBTC_ADDR, PINTO_USDC_ADDR,
                                  PINTO_WSTETH_ADDR, PINTO_WSOL_ADDR, PINTO_WETH_ADDR, BEANSTALK_ADDR)


if __name__ == "__main__":
    for endpoint in providers():
        try:
            number, block, stamp, raining = current(endpoint)
            tx, logs = receipt(endpoint, number, block)
            print(number, block, tx, logs.keys())
            wells = [PINTO_CBETH_ADDR, PINTO_CBBTC_ADDR, PINTO_USDC_ADDR, PINTO_WSTETH_ADDR, PINTO_WSOL_ADDR, PINTO_WETH_ADDR]
            now, prev = snapshot(endpoint, block, wells)
            print("Previous snapshot fields:", list(prev))
            for k,v in now.items():
                print(k, v.hex() if isinstance(v,bytes) else v)
            break
        except Exception as e:
            print("Base query failed", type(e).__name__, str(e)[:100])
    else:
        raise RuntimeError("No Base snapshot")
    d = BEANSTALK_ADDR.lower()
    print(str(post("https://graph.pinto.money/pintostalk",{"query":'{fieldHourlySnapshots(first:3,where:{field:"'+d+'"},orderBy:season,orderDirection:desc){id season deltaSownBeans deltaPodIndex}}'}))[:600])
