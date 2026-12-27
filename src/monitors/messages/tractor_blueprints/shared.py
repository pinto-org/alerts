from bots.util import round_num
from constants.config import SILO_TOKENS_MAP, SOURCE_TOKEN_INDEX_MAPPING, WHITELISTED_WELLS
from data_access.contracts.util import bean_to_float


def operator_execution_str(execution, order):
    tip_usd = execution.get("tipUsd")
    gas_usd = execution.get("gasCostUsd")
    amount = order.get("beanTip")
    if amount is not None:
        tip = round_num(bean_to_float(int(amount)), precision=2, avoid_zero=True)
        # A configured tip alone does not establish what the operator received.
        text = f"Order tip {tip} Pinto (USD unavailable)" if tip_usd is None else f"Operator received {tip} Pinto"
    elif tip_usd is not None:
        text = f"Operator received ~{round_num(tip_usd, precision=2, incl_dollar=True)}"
    else:
        text = "Operator tip unavailable"

    if gas_usd is None:
        return f"{text} · Gas cost unavailable"
    gas = round_num(gas_usd, precision=3, incl_dollar=True)
    if tip_usd is None:
        return f"{text} · Gas ~{gas}"

    profit = tip_usd - gas_usd
    return f"{text} and spent ~{gas} in gas ({'+' if profit > 0 else ''}{round_num(profit, precision=2, incl_dollar=True)})"


def lp_icon_str_from_source_token_indices(source_token_indices):
    if source_token_indices[0] >= 254:
        # 254/255 are the lowest seed/price sorting strategies, supports all tokens
        return " ".join([f":{SILO_TOKENS_MAP[well.lower()].upper()}:" for well in WHITELISTED_WELLS])
    # Return the actual tokens used
    return " ".join([f":{SILO_TOKENS_MAP[SOURCE_TOKEN_INDEX_MAPPING[index].lower()].upper()}:" for index in source_token_indices])

def lp_icon_str_from_used_tokens(used_tokens):
    return " ".join([f":{SILO_TOKENS_MAP[token.lower()].upper()}:" for token in used_tokens])
