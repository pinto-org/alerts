import logging
from bots.util import get_logs_by_names, round_num
from constants.addresses import BEAN_ADDR
from constants.config import SILO_TOKENS_MAP
from data_access.contracts.beanstalk import BeanstalkClient
from data_access.contracts.erc20 import get_erc20_info
from data_access.contracts.eth_events import EthEventsClient, EventClientType
from data_access.contracts.util import get_web3_instance, token_to_float
from data_access.util import execute_lambdas
from eth_abi import decode as decode_abi
from tools.util import get_txn_receipt

def seasonal_gauge_str(sunrise_receipt):
    beanstalk_client = BeanstalkClient()
    season_client = EthEventsClient([EventClientType.SEASON])

    seasons_info = get_seasons_and_blocks(season_client.logs_from_receipt(sunrise_receipt))
    b = seasons_info["current"]["block"]
    b_prev = seasons_info["prev"]["block"]

    # Parallelize all necessary rpc calls together
    parallelized = []
    parallelized.append(lambda: beanstalk_client.get_deposited_bdv_totals(b_prev))
    parallelized.append(lambda: beanstalk_client.get_deposited_bdv_totals(b))
    parallelized.append(lambda: beanstalk_client.get_gauge_value(0, b_prev))
    parallelized.append(lambda: beanstalk_client.get_gauge_value(0, b))
    parallelized.append(lambda: beanstalk_client.get_gauge_data(0, b_prev))
    parallelized.append(lambda: beanstalk_client.get_gauge_data(0, b))
    parallelized.append(lambda: beanstalk_client.get_gauge_value(1, b_prev))
    parallelized.append(lambda: beanstalk_client.get_gauge_value(1, b))
    parallelized.append(lambda: beanstalk_client.get_gauge_value(2, b_prev))
    parallelized.append(lambda: beanstalk_client.get_gauge_value(2, b))

    async_values = execute_lambdas(*parallelized)

    asset_bdvs = async_values[:2]
    gauge_state = []
    gauge_state.append({ "values": async_values[2:4], "data": async_values[4:6] })
    gauge_state.append({ "values": async_values[6:8] })
    gauge_state.append({ "values": async_values[8:10] })

    gauge_strs = []
    gauge_strs.append(f"🌅 Season {seasons_info['current']['season']}\n")
    gauge_strs.append("**Seed Gauge**")
    gauge_strs.append(seed_gauge_str(seasons_info, asset_bdvs))

    gauge_strs.append("\n**Other Gauges**")
    gauge_strs.append(cultivation_gauge_str(gauge_state[0]))
    gauge_strs.append(convert_down_penalty_str(gauge_state[1]))
    gauge_strs.append(convert_up_bonus_str(gauge_state[2]))
    return "\n".join(gauge_strs)

def get_seasons_and_blocks(current_logs):
    """Gets the season number and block associated with the current and previous season"""
    evt_sunrise = get_logs_by_names(["Sunrise"], current_logs)[0]
    current_season_number = evt_sunrise.args.season

    # Right before this Sunrise, the contract still reports the block of the previous one. Do not search
    # for it in a fixed number of blocks: the number of blocks per Season changes with the chain's block time.
    block = evt_sunrise.blockNumber
    prev_sunrise_block = BeanstalkClient().get_season_block(block - 1)
    if not 0 < prev_sunrise_block < block:
        raise ValueError(f"No Sunrise found before Season {current_season_number}")

    return {
        "prev": { "season": current_season_number-1, "block": prev_sunrise_block },
        "current": { "season": current_season_number, "block": block },
    }

def seed_gauge_str(seasons_info, asset_bdvs):
    beanstalk_client = BeanstalkClient()
    b = seasons_info["current"]["block"]
    b_prev = seasons_info["prev"]["block"]

    # The assets whitelisted at this Sunrise. The whitelist can change at any time, so do not use a fixed list.
    assets = [BEAN_ADDR, *[token for token in asset_bdvs[1] if token != BEAN_ADDR]]
    parallelized = []
    parallelized.append(lambda: beanstalk_client.get_crop_ratio(b_prev))
    parallelized.append(lambda: beanstalk_client.get_crop_ratio(b))
    # Get seeds/gauge point info for every asset
    for asset in assets:
        parallelized.append(lambda token=asset, block=b_prev: beanstalk_client.get_seeds(token, block))
        parallelized.append(lambda token=asset, block=b: beanstalk_client.get_seeds(token, block))
        parallelized.append(lambda token=asset, block=b_prev: beanstalk_client.get_gauge_points(token, block))
        parallelized.append(lambda token=asset, block=b: beanstalk_client.get_gauge_points(token, block))

    async_values = execute_lambdas(*parallelized)
    crop_ratios = async_values[:2]
    gauge_values = async_values[2:]

    total_lp_bdvs = [sum(season[token] for token in season if token != BEAN_ADDR) for season in asset_bdvs]

    strs = []
    lp_strs = []
    strs.append((
        f"🌾 Crop Ratio: {round_num(crop_ratios[1], precision=1)}%"
        f"\n> {amt_change_str(crop_ratios[0], crop_ratios[1], precision=1, is_percent=True, use_emoji=True)}"
    ))

    for i in range(len(assets)):
        asset_str = (
            f"{SILO_TOKENS_MAP.get(assets[i].lower()) or get_erc20_info(assets[i]).symbol}"
            f"\n> {round_num(gauge_values[4 * i + 1], 3)} Seeds ({amt_change_str(gauge_values[4 * i], gauge_values[4 * i + 1], precision=3, is_percent=False, use_emoji=False)})"
        )
        # For LP: add gauge info
        if assets[i] != BEAN_ADDR:
            # An asset that was added during the last Season has no value for the previous Sunrise.
            bdv_pcts = [
                100 * asset_bdvs[j].get(assets[i], 0) / total if total else 0
                for j, total in enumerate(total_lp_bdvs)
            ]
            asset_str += (
                f"\n> {round_num(gauge_values[4 * i + 3], 0)} Gauge Points ({amt_change_str(gauge_values[4 * i + 2], gauge_values[4 * i + 3], precision=0, is_percent=False, use_emoji=False)})"
                f"\n> {round_num(bdv_pcts[1], 2)}% of Deposited LP PDV ({amt_change_str(bdv_pcts[0], bdv_pcts[1], precision=2, is_percent=True, use_emoji=False)})"
            )
            lp_strs.append(asset_str)
        else:
            strs.append(asset_str)

    # Sort lp tokens by highest seeds
    paired = [(lp_strs[i], gauge_values[4 * (i + 1) + 1]) for i in range(len(lp_strs))]
    paired.sort(key=lambda x: x[1], reverse=True)
    strs.extend([item[0] for item in paired])

    return "\n".join(strs)

def cultivation_gauge_str(gauge_state):
    percent_factors = [token_to_float(decode_abi(['uint256'], v)[0], 6) for v in gauge_state['values']]
    cultivation_temperatures = [token_to_float(
        decode_abi(['uint256', 'uint256', 'uint256', 'uint256', 'uint256', 'uint256'], bytes)[4], 6
    ) for bytes in gauge_state['data']]
    return (
        f"🪱 Cultivation Factor: {round_num(percent_factors[1], precision=2)}%"
        f"\n> {amt_change_str(percent_factors[0], percent_factors[1], precision=2, is_percent=True, use_emoji=True)}"
        f"\n> ☀️ Cultivation Temperature: {round_num(cultivation_temperatures[1], precision=2)}% ({amt_change_str(cultivation_temperatures[0], cultivation_temperatures[1], precision=2, is_percent=True)})"
    )

def convert_down_penalty_str(gauge_state):
    decoded = [decode_abi(['uint256', 'uint256'], bytes) for bytes in gauge_state['values']]
    percent_penalties = [token_to_float(v[0], 18 - 2) for v in decoded]
    blight_factors = [v[1] for v in decoded]
    return (
        f"🔄 Convert Down Penalty: {round_num(percent_penalties[1], precision=2)}%"
        f"\n> {amt_change_str(percent_penalties[0], percent_penalties[1], precision=2, is_percent=True, use_emoji=True)}"
        f"\n> 🥀 Blight Factor: {blight_factors[1]} ({amt_change_str(blight_factors[0], blight_factors[1], precision=0)})"
    )

def convert_up_bonus_str(gauge_state):
    decoded = [decode_abi(['uint256', 'uint256', 'uint256'], bytes) for bytes in gauge_state['values']]
    bonus_stalk_per_bdv = [token_to_float(v[0], 10) for v in decoded]
    max_convert_capacity = [token_to_float(v[1], 6) for v in decoded]
    return (
        f"⬆️ Convert Up Bonus: {round_num(bonus_stalk_per_bdv[1], precision=2)} Stalk per PDV"
        f"\n> {amt_change_str(bonus_stalk_per_bdv[0], bonus_stalk_per_bdv[1], scientific=True, use_emoji=True)}"
        f"\n> 🛢️ Seasonal Capacity: {round_num(max_convert_capacity[1], precision=0)} PDV ({amt_change_str(max_convert_capacity[0], max_convert_capacity[1], precision=0)})"
    )

def amt_change_str(before, after, precision=2, is_percent=False, use_emoji=False, scientific=False):
    diff = abs(after - before)
    if before < after:
        if not scientific:
            diff_str = round_num(diff, precision=precision, avoid_zero=True)
            return f"{'📈 ' if use_emoji else ''}+{' ' if diff_str.startswith('<') else ''}{diff_str}{'%' if is_percent else ''} this Season"
        else:
            return f"{'📈 ' if use_emoji else ''}+{diff:.2e} this Season"
    elif after < before:
        if not scientific:
            diff_str = round_num(diff, precision=precision, avoid_zero=True)
            return f"{'📉 ' if use_emoji else ''}-{' ' if diff_str.startswith('<') else ''}{diff_str}{'%' if is_percent else ''} this Season"
        else:
            return f"{'📉 ' if use_emoji else ''}-{diff:.2e} this Season"
    else:
        return f"{'📊 ' if use_emoji else ''}No change this Season"

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # receipt = get_txn_receipt(get_web3_instance(), "0x0bbf37cf9f8e5e21867679bf2d8734695d018b89bd2c34b44d1d899d75edfb9b")
    receipt = get_txn_receipt(get_web3_instance(), "0x095bed5217a03ef8beff957534381a2babf64171c02f824152e3fa51133055c4")
    gauge_str = seasonal_gauge_str(receipt)
    logging.info(gauge_str)
