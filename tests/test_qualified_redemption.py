import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("RPC_URL", "localhost:8545")
os.environ.setdefault("ENS_RPC_URL", "http://localhost:8545")

from eth_abi import encode as encode_abi
from hexbytes import HexBytes
from web3 import Web3
from web3.datastructures import AttributeDict

from constants.addresses import BEAN_ADDR, BEANSTALK_ADDR, PINTO_WETH_ADDR, WETH
from data_access.contracts.eth_events import EthEventsClient, EventClientType, TxnPair
from data_access.contracts.tractor_events import TractorEvents
from monitors.beanstalk import BeanstalkMonitor
from monitors.event_dispatcher import EventDispatcher, main_discord_event_routes
from monitors.well import WellsMonitor
from tools.redemptions import redemptions_by_withdrawal


USER = "0x" + "11" * 20
OTHER = "0x" + "22" * 20
WELL = PINTO_WETH_ADDR
TX = HexBytes("0x" + "ab" * 32)
LP = 2 * 10**18


def log(index, address, signature, indexed, types, values):
    return AttributeDict(dict(
        address=address, logIndex=index, blockNumber=42, transactionIndex=0,
        transactionHash=TX, blockHash=TX,
        topics=[Web3.keccak(text=signature)] + [HexBytes(encode_abi(["address"], [a])) for a in indexed],
        data="0x" + encode_abi(types, values).hex(),
    ))


def batch(index=1, paired=False, account=USER, recipient=BEANSTALK_ADDR):
    token, amount = (WETH, 125 * 10**15) if paired else (BEAN_ADDR, 2_345_678)
    return [
        log(index, BEANSTALK_ADDR, "RemoveDeposits(address,address,int96[],uint256[],uint256,uint256[])",
            [account, WELL], ["int96[]", "uint256[]", "uint256", "uint256[]"],
            [[-5, 7], [LP-1, 1], LP, [45, 1]]),
        log(index+1, WELL, "RemoveLiquidityOneToken(uint256,address,uint256,address)",
            [], ["uint256", "address", "uint256", "address"], [LP, token, amount, recipient]),
        log(index+2, BEANSTALK_ADDR,
            "SiloDepositsRedeemedToPairedToken(address,address,address,uint256,uint256,uint8)"
            if paired else "SiloDepositsRedeemed(address,address,uint256,uint256,uint8)",
            [USER, WELL, token] if paired else [USER, WELL],
            ["uint256", "uint256", "uint8"], [LP, amount, int(paired)]),
    ]


def swap_batch(index=1, account=USER, deposit=BEAN_ADDR, source=BEAN_ADDR, target=WETH,
               amount_in=2_500_000, amount_out=125 * 10**15, recipient=BEANSTALK_ADDR):
    return [
        log(index, BEANSTALK_ADDR, "RemoveDeposits(address,address,int96[],uint256[],uint256,uint256[])",
            [account, deposit], ["int96[]", "uint256[]", "uint256", "uint256[]"],
            [[-5, 7], [500_000, 2_000_000], 2_500_000, [500_000, 2_000_000]]),
        log(index+1, WELL, "Swap(address,address,uint256,uint256,address)", [],
            ["address", "address", "uint256", "uint256", "address"],
            [source, target, amount_in, amount_out, recipient]),
        log(index+2, BEANSTALK_ADDR, "SiloPintoDepositsSwapped(address,address,address,uint256,uint256,uint8)",
            [USER, WELL, WETH], ["uint256", "uint256", "uint8"], [2_500_000, 125 * 10**15, 1]),
    ]


def metadata(addr):
    info = {WELL: ("PINTOWETH", 18), WETH: ("WETH", 18), BEAN_ADDR: ("PINTO", 6)}
    symbol, decimals = info[addr]
    return SimpleNamespace(symbol=symbol, decimals=decimals)


def receipt(logs):
    return AttributeDict({"from": USER, "transactionHash": TX, "blockNumber": 42, "logs": logs})


class QualifiedRedemptionTest(unittest.TestCase):
    def setUp(self):
        self.silo = BeanstalkMonitor.__new__(BeanstalkMonitor)
        self.silo.msg_silo = Mock()
        self.client = EthEventsClient([EventClientType.BEANSTALK], install_filters=False)

    def test_both_routes_in_one_receipt_ordered_without_generic_withdrawals(self):
        tx = receipt(batch() + batch(5, paired=True))
        logs = self.client.logs_from_receipt(tx)
        with patch("monitors.beanstalk.get_erc20_info", side_effect=metadata), \
             patch("monitors.beanstalk.links_footer", return_value="") as footer:
            self.silo._handle_txn_logs(logs)
        self.assertEqual([c.args[0] for c in self.silo.msg_silo.call_args_list], [
            "📤 Qualified Redemption - 2 PINTOWETH LP → 2.345678 PINTO (Wallet)",
            "📤 Qualified Redemption - 2 PINTOWETH LP → 0.125 WETH (Internal Balance)",
        ])
        footer.assert_called_with(tx, farmer=USER)
        self.assertEqual(logs, [])

    def test_dispatcher_routes_all_three_actions_once_and_preserves_unrelated_legs(self):
        # The last two logs have identical amounts but no corresponding redemption.
        tx = receipt(batch() + swap_batch(5) + batch(9, paired=True) + swap_batch(13)[:2])
        client = EthEventsClient(
            [EventClientType.WELL, EventClientType.BEANSTALK, EventClientType.MARKET,
             EventClientType.INTEGRATIONS], [WELL], combine_filters=True, install_filters=False
        )
        events = TractorEvents(tx, client.logs_from_receipt(tx)).all_separated_events()
        pairs = [TxnPair(TX, sorted(logs, key=lambda l: l.logIndex)) for logs in events]
        wells = WellsMonitor.__new__(WellsMonitor)
        wells.pool_addresses, wells.bean_reporting, wells._web3 = [WELL], True, None
        wells.on_event_dispatcher_cycle = Mock()
        dispatcher = EventDispatcher.__new__(EventDispatcher)
        dispatcher.routes = main_discord_event_routes(wells, self.silo, SimpleNamespace(), SimpleNamespace())
        with patch("monitors.beanstalk.get_erc20_info", side_effect=metadata), \
             patch("monitors.beanstalk.links_footer", return_value=""), \
             patch("monitors.beanstalk.net_deposit_withdrawal_stalk", return_value={}) as ordinary, \
             patch("monitors.well.parse_event_data", return_value=None) as parse:
            counts = dispatcher._dispatch(pairs)

        self.assertTrue(all(route["errors"] == 0 for route in counts.values()))
        self.assertEqual(self.silo.msg_silo.call_count, 3)
        self.assertEqual(self.silo.msg_silo.call_args_list[1].args[0],
                         "📤 Qualified Redemption - 2.5 PINTO → 0.125 WETH (Internal Balance)")
        self.assertEqual([e.logIndex for e in ordinary.call_args.kwargs["event_logs"]], [13])
        self.assertEqual([call.args[0].logIndex for call in parse.call_args_list], [14])

    def test_swaps_require_the_correct_input_output_recipient_and_emitters(self):
        withdrawal, swap, done = swap_batch()
        for logs in [
            [withdrawal, swap], [swap, done], [withdrawal, done],
            swap_batch(account=OTHER), swap_batch(deposit=WELL), swap_batch(source=WETH),
            swap_batch(target=OTHER), swap_batch(amount_in=1), swap_batch(amount_out=1),
            swap_batch(recipient=OTHER), [withdrawal, batch(paired=True)[1], done],
            [withdrawal, AttributeDict({**swap, "address": OTHER}), done],
            [withdrawal, swap, AttributeDict({**done, "address": OTHER})],
            [withdrawal, swap, AttributeDict({**done, "data": "0xff"})],
        ]:
            with self.subTest(logs=logs):
                self.assertEqual(redemptions_by_withdrawal(receipt(logs)), {})

    def test_tractor_slice_and_identical_ordinary_withdrawal_are_isolated(self):
        tx = receipt(batch()[:1] + batch(4) + batch(7, paired=True))
        logs = self.client.logs_from_receipt(tx)
        with patch.object(self.silo, "silo_redemption_str", return_value="redeemed"), \
             patch("monitors.beanstalk.net_deposit_withdrawal_stalk", return_value={}) as ordinary:
            self.silo._handle_txn_logs(logs[:2])
        self.silo.msg_silo.assert_called_once_with("redeemed")
        ordinary.assert_called_once_with(event_logs=logs[:1], remove_from_logs=True)

    def test_only_matched_well_leg_is_suppressed_on_pinto(self):
        tx = receipt(batch() + batch(5, paired=True) + batch(8)[1:2])
        events = [AttributeDict({**entry, "receipt": tx}) for entry in tx.logs if entry.address == WELL]
        monitor = WellsMonitor.__new__(WellsMonitor)
        monitor.pool_addresses, monitor._web3 = [WELL], None
        with patch("monitors.well.parse_event_data", return_value=None) as parse:
            monitor.bean_reporting = True
            monitor._handle_txn_logs(TX, events)
            parse.assert_called_once_with(events[2], 6, web3=None)
            monitor.bean_reporting = False
            parse.reset_mock()
            monitor._handle_txn_logs(TX, events)
            self.assertEqual(parse.call_count, 3)

    def test_ignore_incomplete_spoofed_and_mismatched_legs(self):
        first, second, third = batch()
        for logs in [
            [first, second], [first, third], [second, third],
            batch(account=OTHER), batch(recipient=OTHER),
            [first, second, AttributeDict({**third, "address": OTHER})],
            [first, second, AttributeDict({**third, "data": "0x12"})],
            [first, AttributeDict({**second, "address": OTHER}), third],
            [first, second, batch(paired=True)[2]],
            [first, second, AttributeDict({**third, "topics": [Web3.keccak(
                text="SiloPintoDepositsSwapped(address,address,address,uint256,uint256,uint8)"
            )] + third.topics[1:]})],
        ]:
            with self.subTest(logs=logs):
                self.assertEqual(redemptions_by_withdrawal(receipt(logs)), {})
