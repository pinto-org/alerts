"""Match the three logs emitted by each successful Silo LP redemption."""
from typing import NamedTuple

from eth_abi import decode_abi
from eth_abi.exceptions import DecodingError
from hexbytes import HexBytes
from web3 import Web3

from constants.addresses import BEAN_ADDR, BEANSTALK_ADDR
from data_access.contracts.eth_events import BEANSTALK_EVENT_MAP, WELL_EVENT_MAP


# ISiloRedemption. The existing RemoveDeposits and RemoveLiquidityOneToken
# filters already deliver these receipts to the Silo and Well monitors.
_TO_PINTO = Web3.keccak(text="SiloDepositsRedeemed(address,address,uint256,uint256,uint8)")
_TO_PAIRED = Web3.keccak(
    text="SiloDepositsRedeemedToPairedToken(address,address,address,uint256,uint256,uint8)"
)
_WITHDRAW = HexBytes(BEANSTALK_EVENT_MAP["RemoveDeposits"])
_REMOVE = HexBytes(WELL_EVENT_MAP["RemoveLiquidityOneToken"])


class Redemption(NamedTuple):
    well_index: int
    account: str
    well: str
    lp_amount: int
    token: str
    output: int
    mode: int


def _match(withdraw, remove, redeemed):
    topics = redeemed.topics
    paired = HexBytes(topics[0]) == _TO_PAIRED
    if len(topics) != (4 if paired else 3) or len(withdraw.topics) != 3:
        return
    if list(map(HexBytes, withdraw.topics[1:])) != list(map(HexBytes, topics[1:3])):
        return
    account, well = [Web3.toChecksumAddress(HexBytes(t)[-20:]) for t in topics[1:3]]
    token = Web3.toChecksumAddress(HexBytes(topics[3])[-20:]) if paired else BEAN_ADDR
    if remove.address.lower() != well.lower() or len(remove.topics) != 1:
        return

    lp, output, mode = decode_abi(["uint256", "uint256", "uint8"], HexBytes(redeemed.data))
    if not lp or mode not in (0, 1):
        return
    _, amounts, total, _ = decode_abi(
        ["int96[]", "uint256[]", "uint256", "uint256[]"], HexBytes(withdraw.data)
    )
    if lp != total or lp != sum(amounts):
        return
    removal = decode_abi(
        ["uint256", "address", "uint256", "address"], HexBytes(remove.data)
    )
    if removal != (lp, token.lower(), output, BEANSTALK_ADDR.lower()):
        return
    return Redemption(remove.logIndex, account, well, lp, token, output, mode)


def redemptions_by_withdrawal(receipt):
    """Key by withdrawal index so each Tractor slice consumes only its own legs."""
    result = {}
    withdraw = remove = None
    for log in sorted(getattr(receipt, "logs", ()), key=lambda item: item.logIndex):
        if not getattr(log, "topics", None):
            continue
        signature = HexBytes(log.topics[0])
        if signature == _REMOVE:
            remove = log
        elif log.address.lower() == BEANSTALK_ADDR.lower():
            if signature == _WITHDRAW:
                withdraw, remove = log, None
            elif signature in (_TO_PINTO, _TO_PAIRED):
                if withdraw is not None and remove is not None:
                    try:
                        match = _match(withdraw, remove, log)
                    except (DecodingError, TypeError, ValueError):
                        match = None  # Keep ordinary alerts on malformed logs.
                    if match:
                        result[withdraw.logIndex] = match
                withdraw = remove = None
    return result
