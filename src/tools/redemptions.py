"""Match the three logs emitted by each successful Qualified Redemption."""
from typing import NamedTuple

from eth_abi import decode as decode_abi
from eth_abi.exceptions import DecodingError
from hexbytes import HexBytes
from web3 import Web3

from constants.addresses import BEAN_ADDR, BEANSTALK_ADDR
from data_access.contracts.eth_events import BEANSTALK_EVENT_MAP, WELL_EVENT_MAP


# The existing RemoveDeposits, RemoveLiquidityOneToken and Swap filters
# already deliver these receipts to the Silo and Well monitors.
_TO_PINTO = Web3.keccak(text="SiloDepositsRedeemed(address,address,uint256,uint256,uint8)")
_TO_PAIRED = Web3.keccak(
    text="SiloDepositsRedeemedToPairedToken(address,address,address,uint256,uint256,uint8)"
)
_PINTO_SWAP = Web3.keccak(
    text="SiloPintoDepositsSwapped(address,address,address,uint256,uint256,uint8)"
)
_SWAP = HexBytes(WELL_EVENT_MAP["Swap"])
_WITHDRAW = HexBytes(BEANSTALK_EVENT_MAP["RemoveDeposits"])
_REMOVE = HexBytes(WELL_EVENT_MAP["RemoveLiquidityOneToken"])


class Redemption(NamedTuple):
    well_index: int
    account: str
    well: str
    input_token: str
    input_amount: int
    token: str
    output: int
    mode: int


def _match(withdraw, action, redeemed):
    topics = redeemed.topics
    signature = HexBytes(topics[0])
    swap = signature == _PINTO_SWAP
    paired = signature != _TO_PINTO
    if len(topics) != (4 if paired else 3) or len(withdraw.topics) != 3:
        return
    if HexBytes(withdraw.topics[1]) != HexBytes(topics[1]):
        return
    account, well = [Web3.to_checksum_address(HexBytes(t)[-20:]) for t in topics[1:3]]
    token = Web3.to_checksum_address(HexBytes(topics[3])[-20:]) if paired else BEAN_ADDR
    # LP redemptions remove the Well's LP. A PINTO swap removes a PINTO
    # deposit, but the corresponding Swap still has to come from this Well.
    input_token = BEAN_ADDR if swap else well
    if HexBytes(withdraw.topics[2]) != bytes(12) + HexBytes(input_token):
        return
    if action.address.lower() != well.lower() or len(action.topics) != 1:
        return
    if HexBytes(action.topics[0]) != (_SWAP if swap else _REMOVE):
        return

    amount, output, mode = decode_abi(["uint256", "uint256", "uint8"], HexBytes(redeemed.data))
    if not amount or mode not in (0, 1):
        return
    _, amounts, total, _ = decode_abi(
        ["int96[]", "uint256[]", "uint256", "uint256[]"], HexBytes(withdraw.data)
    )
    if amount != total or amount != sum(amounts):
        return
    if swap:
        details = decode_abi(
            ["address", "address", "uint256", "uint256", "address"], HexBytes(action.data)
        )
        expected = (BEAN_ADDR.lower(), token.lower(), amount, output, BEANSTALK_ADDR.lower())
    else:
        details = decode_abi(
            ["uint256", "address", "uint256", "address"], HexBytes(action.data)
        )
        expected = (amount, token.lower(), output, BEANSTALK_ADDR.lower())
    if details != expected:
        return
    return Redemption(action.logIndex, account, well, input_token, amount, token, output, mode)


def redemptions_by_withdrawal(receipt):
    """Key by withdrawal index so each Tractor slice consumes only its own legs."""
    result = {}
    withdraw = action = None
    for log in sorted(getattr(receipt, "logs", ()), key=lambda item: item.logIndex):
        if not getattr(log, "topics", None):
            continue
        signature = HexBytes(log.topics[0])
        if signature in (_REMOVE, _SWAP):
            action = log
        elif log.address.lower() == BEANSTALK_ADDR.lower():
            if signature == _WITHDRAW:
                withdraw, action = log, None
            elif signature in (_TO_PINTO, _TO_PAIRED, _PINTO_SWAP):
                if withdraw is not None and action is not None:
                    try:
                        match = _match(withdraw, action, log)
                    except (DecodingError, TypeError, ValueError):
                        match = None  # Keep ordinary alerts on malformed logs.
                    if match:
                        result[withdraw.logIndex] = match
                withdraw = action = None
    return result
