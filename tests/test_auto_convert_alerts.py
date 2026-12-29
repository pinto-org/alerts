import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("RPC_URL", "localhost:8545")
os.environ.setdefault("ENS_RPC_URL", "http://localhost:8545")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from eth_abi import encode as encode_abi
from hexbytes import HexBytes
from web3.datastructures import AttributeDict

from constants.addresses import (
    BEAN_ADDR,
    BEANSTALK_ADDR,
    PINTO_CBETH_ADDR,
    PINTO_CBBTC_ADDR,
    PINTO_USDC_ADDR,
    WETH,
)
from constants.config import (
    AUTO_CONVERT_POSITION_EVENT_SIG,
    AUTO_CONVERT_WELL_EVENT_SIG,
)
from data_access.contracts.eth_events import BEANSTALK_EVENT_MAP, WELL_EVENT_MAP
from monitors.beanstalk import (
    BeanstalkMonitor,
    consume_auto_convert_silo_logs,
    extract_auto_convert_positions,
    filter_auto_convert_positions_for_slice,
)
from monitors.well import (
    WellEventData,
    WellsMonitor,
    is_auto_convert_lp_removal,
    map_auto_convert_lp_removals,
    single_event_str,
)


def _pad_addr(addr):
    return HexBytes("0x" + "0" * 24 + addr.lower().replace("0x", ""))


def _pad_u32(n):
    return HexBytes("0x" + f"{n:064x}")


def _remove_one_raw_log(log_index, well, lp_amount, token_out, token_amount_out, recipient):
    data = encode_abi(
        ["uint256", "address", "uint256", "address"],
        [lp_amount, token_out, token_amount_out, recipient],
    )
    return AttributeDict({
        "logIndex": log_index,
        "address": well,
        "topics": [HexBytes(WELL_EVENT_MAP["RemoveLiquidityOneToken"])],
        "data": "0x" + data.hex(),
    })


def _ac_well_log(log_index, well, lp_amount, bean_amount=1000, bdv=500):
    data = encode_abi(
        ["uint256", "uint256", "uint256", "(uint256,uint256,uint256,uint256,uint8)"],
        [lp_amount, bean_amount, bdv, (0, 0, 0, 0, 0)],
    )
    return AttributeDict({
        "logIndex": log_index,
        "address": BEANSTALK_ADDR,
        "topics": [
            HexBytes(AUTO_CONVERT_WELL_EVENT_SIG),
            _pad_u32(1),
            _pad_u32(18168),
            _pad_addr(well),
        ],
        "data": "0x" + data.hex(),
    })


def _ac_position_log(log_index, account, well, stem, lp_amount, bean_amount, bdv):
    data = encode_abi(
        ["int96", "uint256", "uint256", "uint256"],
        [stem, lp_amount, bean_amount, bdv],
    )
    return AttributeDict({
        "logIndex": log_index,
        "address": BEANSTALK_ADDR,
        "topics": [
            HexBytes(AUTO_CONVERT_POSITION_EVENT_SIG),
            _pad_u32(1),
            _pad_addr(account),
            _pad_addr(well),
        ],
        "data": "0x" + data.hex(),
    })


def _tractor_raw_log(log_index, event_name, operator, publisher, blueprint_hash, nonce):
    data = encode_abi(["uint256", "uint256"], [nonce, 100000])
    return AttributeDict({
        "logIndex": log_index,
        "address": BEANSTALK_ADDR,
        "topics": [
            HexBytes(BEANSTALK_EVENT_MAP[event_name]),
            _pad_addr(operator),
            _pad_addr(publisher),
            HexBytes(blueprint_hash),
        ],
        "data": "0x" + data.hex(),
    })


class AutoConvertAlertTests(unittest.TestCase):
    def test_is_auto_convert_lp_removal_one_to_one_and_strict_fields(self):
        lp = 2571336292760908778
        beans = 1402992319
        receipt = SimpleNamespace(logs=[
            # Earlier identical removal before the real Auto Convert leg
            _remove_one_raw_log(100, PINTO_CBETH_ADDR, lp, BEAN_ADDR, beans, BEANSTALK_ADDR),
            # Wrong tokenOut removal right before Auto Convert
            _remove_one_raw_log(104, PINTO_CBETH_ADDR, lp, WETH, beans, BEANSTALK_ADDR),
            # Real Auto Convert removal (closest preceding valid candidate)
            _remove_one_raw_log(108, PINTO_CBETH_ADDR, lp, BEAN_ADDR, beans, BEANSTALK_ADDR),
            _ac_well_log(114, PINTO_CBETH_ADDR, lp, bean_amount=beans),
        ])

        self.assertEqual(map_auto_convert_lp_removals(receipt, PINTO_CBETH_ADDR), {108})

        good_log = AttributeDict({
            "event": "RemoveLiquidityOneToken",
            "address": PINTO_CBETH_ADDR,
            "logIndex": 108,
            "args": AttributeDict({
                "lpAmountIn": lp,
                "tokenOut": BEAN_ADDR,
                "tokenAmountOut": beans,
                "recipient": BEANSTALK_ADDR,
            }),
            "receipt": receipt,
        })
        self.assertTrue(is_auto_convert_lp_removal(good_log))

        # Earlier removal must NOT also be classified by the same AutoConvertWell event
        earlier_log = AttributeDict({**good_log, "logIndex": 100})
        self.assertFalse(is_auto_convert_lp_removal(earlier_log))

        # Wrong output token must NOT match
        wrong_token_log = AttributeDict({
            **good_log,
            "logIndex": 104,
            "args": AttributeDict({
                "lpAmountIn": lp,
                "tokenOut": WETH,
                "tokenAmountOut": beans,
                "recipient": BEANSTALK_ADDR,
            }),
        })
        self.assertFalse(is_auto_convert_lp_removal(wrong_token_log))

        # Manual user withdrawal (recipient != Beanstalk)
        manual_log = AttributeDict({
            **good_log,
            "args": AttributeDict({
                "lpAmountIn": lp,
                "tokenOut": BEAN_ADDR,
                "tokenAmountOut": beans,
                "recipient": "0x1111111111111111111111111111111111111111",
            }),
        })
        self.assertFalse(is_auto_convert_lp_removal(manual_log))

        # Different Well
        other_well = AttributeDict({**good_log, "address": PINTO_USDC_ADDR})
        self.assertFalse(is_auto_convert_lp_removal(other_well))

        # Different beanAmount in receipt -> no match
        bad_bean_receipt = SimpleNamespace(logs=[
            _remove_one_raw_log(108, PINTO_CBETH_ADDR, lp, BEAN_ADDR, beans + 1, BEANSTALK_ADDR),
            _ac_well_log(114, PINTO_CBETH_ADDR, lp, bean_amount=beans),
        ])
        self.assertFalse(is_auto_convert_lp_removal(AttributeDict({**good_log, "receipt": bad_bean_receipt})))

        # Non-RemoveLiquidityOneToken event
        prop_log = AttributeDict({**good_log, "event": "RemoveLiquidity"})
        self.assertFalse(is_auto_convert_lp_removal(prop_log))

    def test_leading_swaps_do_not_suppress_trailing_auto_convert_lp_removal(self):
        receipt = AttributeDict({
            "from": "0x1111111111111111111111111111111111111111",
            "blockNumber": 12345,
            "transactionHash": HexBytes("0x" + "ab" * 32),
            "logs": [],
        })
        swap1 = WellEventData(
            receipt=receipt,
            logIndex=10,
            event_type="SWAP",
            well_address=PINTO_CBETH_ADDR,
            token_in=WETH,
            token_out=BEAN_ADDR,
            amount_in=10**18,
            amount_out=2000 * 10**6,
            bdv=2000.0,
            value=2000.0,
        )
        swap2 = WellEventData(
            receipt=receipt,
            logIndex=20,
            event_type="SWAP",
            well_address=PINTO_USDC_ADDR,
            token_in=BEAN_ADDR,
            token_out=PINTO_USDC_ADDR,
            amount_in=2000 * 10**6,
            amount_out=2000 * 10**6,
            bdv=2000.0,
            value=2000.0,
        )
        ac_lp = WellEventData(
            receipt=receipt,
            logIndex=30,
            event_type="LP",
            well_address=PINTO_CBETH_ADDR,
            well_tokens=[BEAN_ADDR, WETH],
            token_amounts_out=[1400 * 10**6, 0],
            bdv=1400.0,
            value=1400.0,
            is_auto_convert=True,
        )

        monitor = WellsMonitor.__new__(WellsMonitor)
        monitor.msg_exchange = "exchange_cb"
        monitor.msg_arbitrage = "arb_cb"
        monitor.pool_addresses = [PINTO_CBETH_ADDR, PINTO_USDC_ADDR]
        monitor.arbitrage_senders = []
        monitor.bean_reporting = True
        monitor._web3 = None

        raw_logs = [
            AttributeDict({"address": PINTO_CBETH_ADDR, "logIndex": 10, "receipt": receipt}),
            AttributeDict({"address": PINTO_USDC_ADDR, "logIndex": 20, "receipt": receipt}),
            AttributeDict({"address": PINTO_CBETH_ADDR, "logIndex": 30, "receipt": receipt}),
        ]

        with patch("monitors.well.event_sig_in_receipt", return_value=False), \
             patch("monitors.well.parse_event_data", side_effect=[swap1, swap2, ac_lp]), \
             patch("monitors.well.multi_trade_event_str", return_value="MULTI_TRADE") as multi_mock, \
             patch("monitors.well.single_event_str", return_value="AUTO_CONVERT_LP"):
            messages = monitor._handle_txn_logs(receipt["transactionHash"], raw_logs)

        # multi_trade_event_str receives ONLY the 2 leading swaps, not the trailing LP event
        multi_mock.assert_called_once_with([swap1, swap2])
        self.assertEqual(
            messages,
            [
                ("arb_cb", "MULTI_TRADE", True),
                ("exchange_cb", "AUTO_CONVERT_LP", False),
            ],
        )

    def test_consume_auto_convert_requires_both_legs_nearest_preceding_and_bdv(self):
        farmer_a = "0xf7994eA20eCFC924371d72C73764Aa49Ae8cF2Eb"
        farmer_b = "0x16726aF09e99d5189A3c76eAfcCdAc89f431E01A"
        receipt = SimpleNamespace(logs=[
            _ac_position_log(113, farmer_a, PINTO_CBETH_ADDR, -42, 2500, 1400, 376),
            _ac_position_log(122, farmer_b, PINTO_CBBTC_ADDR, 3515848081, 4600, 1300, 488),
        ])
        positions = extract_auto_convert_positions(receipt)
        self.assertEqual(len(positions), 2)
        self.assertEqual(positions[0]["stem"], -42)
        self.assertEqual(positions[0]["account"], farmer_a)
        self.assertEqual(positions[1]["account"], farmer_b)

        # Earlier identical deposit for farmer_a must NOT be consumed instead of the closer Auto Convert deposit
        earlier_same_deposit = AttributeDict({
            "event": "AddDeposit",
            "logIndex": 40,
            "args": AttributeDict({"account": farmer_a, "token": BEAN_ADDR, "amount": 1400, "bdv": 1400}),
        })
        unrelated_deposit = AttributeDict({
            "event": "AddDeposit",
            "logIndex": 50,
            "args": AttributeDict({"account": farmer_a, "token": PINTO_USDC_ADDR, "amount": 999, "bdv": 999}),
        })
        wrong_bdv_remove = AttributeDict({
            "event": "RemoveDeposits",
            "logIndex": 90,
            "args": AttributeDict({
                "account": farmer_a,
                "token": PINTO_CBETH_ADDR,
                "stems": [-42],
                "amounts": [2500],
                "amount": 2500,
                "bdvs": [999],
            }),
        })
        event_logs = [
            earlier_same_deposit,
            unrelated_deposit,
            wrong_bdv_remove,
            AttributeDict({
                "event": "RemoveDeposits",
                "logIndex": 93,
                "args": AttributeDict({
                    "account": farmer_a,
                    "token": PINTO_CBETH_ADDR,
                    "stems": [-42],
                    "amounts": [2500],
                    "amount": 2500,
                    "bdvs": [376],
                }),
            }),
            AttributeDict({
                "event": "AddDeposit",
                "logIndex": 111,
                "args": AttributeDict({"account": farmer_a, "token": BEAN_ADDR, "amount": 1400, "bdv": 1400}),
            }),
            # Only withdrawal for farmer_b (missing AddDeposit) -> must NOT match or consume
            AttributeDict({
                "event": "RemoveDeposits",
                "logIndex": 98,
                "args": AttributeDict({
                    "account": farmer_b,
                    "token": PINTO_CBBTC_ADDR,
                    "stems": [3515848081],
                    "amounts": [4600],
                    "amount": 4600,
                    "bdvs": [488],
                }),
            }),
        ]

        matched = consume_auto_convert_silo_logs(event_logs, positions)
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["account"], farmer_a)
        # Earlier same deposit, unrelated deposit, wrong-bdv remove, and farmer_b's one-sided remove all stay intact
        self.assertEqual(len(event_logs), 4)
        self.assertIn(earlier_same_deposit, event_logs)
        self.assertIn(unrelated_deposit, event_logs)
        self.assertIn(wrong_bdv_remove, event_logs)

    def test_tractor_slice_scoping_prevents_cross_slice_duplicate_alerts(self):
        farmer_a = "0xf7994eA20eCFC924371d72C73764Aa49Ae8cF2Eb"
        op = "0x2222222222222222222222222222222222222222"
        bp1 = "0x" + "11" * 32
        bp2 = "0x" + "22" * 32

        receipt = SimpleNamespace(logs=[
            _tractor_raw_log(10, "TractorExecutionBegan", op, farmer_a, bp1, 0),
            _ac_position_log(25, farmer_a, PINTO_CBETH_ADDR, 100, 2500, 1400, 376),
            _tractor_raw_log(30, "Tractor", op, farmer_a, bp1, 0),
            _tractor_raw_log(40, "TractorExecutionBegan", op, farmer_a, bp2, 1),
            _tractor_raw_log(60, "Tractor", op, farmer_a, bp2, 1),
        ])
        positions = extract_auto_convert_positions(receipt)

        slice1 = [
            AttributeDict({"event": "TractorExecutionBegan", "logIndex": 10, "args": AttributeDict({"blueprintHash": HexBytes(bp1), "nonce": 0})}),
            AttributeDict({"event": "Tractor", "logIndex": 30, "args": AttributeDict({"blueprintHash": HexBytes(bp1), "nonce": 0})}),
        ]
        slice2 = [
            AttributeDict({"event": "TractorExecutionBegan", "logIndex": 40, "args": AttributeDict({"blueprintHash": HexBytes(bp2), "nonce": 1})}),
            AttributeDict({"event": "Tractor", "logIndex": 60, "args": AttributeDict({"blueprintHash": HexBytes(bp2), "nonce": 1})}),
        ]
        outer_slice = [
            AttributeDict({"event": "AddDeposit", "logIndex": 70, "args": AttributeDict({"account": farmer_a, "token": BEAN_ADDR, "amount": 1400, "bdv": 1400})}),
        ]

        self.assertEqual(len(filter_auto_convert_positions_for_slice(slice1, positions, receipt)), 1)
        self.assertEqual(filter_auto_convert_positions_for_slice(slice2, positions, receipt), [])
        self.assertEqual(filter_auto_convert_positions_for_slice(outer_slice, positions, receipt), [])

    def test_multicall_auto_convert_before_plant_and_ordinary_convert_preserves_chronological_order(self):
        farmer_a = "0xf7994eA20eCFC924371d72C73764Aa49Ae8cF2Eb"
        farmer_b = "0x16726aF09e99d5189A3c76eAfcCdAc89f431E01A"
        receipt = AttributeDict({
            "blockNumber": 12345,
            "transactionHash": HexBytes("0x" + "cd" * 32),
            "logs": [
                _ac_position_log(26, farmer_a, PINTO_CBETH_ADDR, 100, 2500, 1400, 376),
            ],
        })
        event_logs = [
            AttributeDict({
                "event": "RemoveDeposits",
                "logIndex": 20,
                "receipt": receipt,
                "args": AttributeDict({
                    "account": farmer_a,
                    "token": PINTO_CBETH_ADDR,
                    "stems": [100],
                    "amounts": [2500],
                    "amount": 2500,
                    "bdvs": [376],
                }),
            }),
            AttributeDict({
                "event": "AddDeposit",
                "logIndex": 25,
                "receipt": receipt,
                "args": AttributeDict({"account": farmer_a, "token": BEAN_ADDR, "amount": 1400, "bdv": 1400}),
            }),
            # Plant with identical amount later in the same tx must NOT steal Auto Convert's AddDeposit
            AttributeDict({
                "event": "Plant",
                "logIndex": 28,
                "receipt": receipt,
                "args": AttributeDict({"account": farmer_b, "beans": 1400}),
            }),
            AttributeDict({
                "event": "AddDeposit",
                "logIndex": 29,
                "receipt": receipt,
                "args": AttributeDict({"account": farmer_b, "token": BEAN_ADDR, "amount": 1400, "bdv": 1400}),
            }),
            # Ordinary Convert after Auto Convert must NOT swallow Auto Convert logs
            AttributeDict({
                "event": "RemoveDeposits",
                "logIndex": 32,
                "receipt": receipt,
                "args": AttributeDict({
                    "account": farmer_b,
                    "token": PINTO_USDC_ADDR,
                    "stems": [200],
                    "amounts": [5000],
                    "amount": 5000,
                    "bdvs": [5000],
                }),
            }),
            AttributeDict({
                "event": "AddDeposit",
                "logIndex": 35,
                "receipt": receipt,
                "args": AttributeDict({"account": farmer_b, "token": BEAN_ADDR, "amount": 5000, "bdv": 5000}),
            }),
            AttributeDict({
                "event": "Convert",
                "logIndex": 36,
                "receipt": receipt,
                "args": AttributeDict({
                    "account": farmer_b,
                    "fromToken": PINTO_USDC_ADDR,
                    "toToken": BEAN_ADDR,
                    "fromAmount": 5000,
                    "toAmount": 5000,
                }),
            }),
        ]

        silo_msgs = []
        monitor = BeanstalkMonitor.__new__(BeanstalkMonitor)
        monitor.msg_silo = silo_msgs.append
        monitor.msg_field = lambda _: None
        monitor.msg_tractor = lambda _: None

        with patch.object(monitor, "silo_auto_convert_str", return_value="AUTO_CONVERT_MSG") as ac_mock, \
             patch.object(monitor, "silo_conversion_str", return_value=("ORDINARY_CONVERT_MSG", False)) as conv_mock:
            monitor._handle_txn_logs(event_logs)

        ac_mock.assert_called_once_with(farmer_a, PINTO_CBETH_ADDR, 2500, 1400, receipt)
        conv_mock.assert_called_once()
        # Ordinary convert batch must NOT contain the Auto Convert logs
        batch_log_indices = [l.logIndex for l in conv_mock.call_args[0][0]]
        self.assertNotIn(20, batch_log_indices)
        self.assertNotIn(25, batch_log_indices)
        # Auto Convert (logIndex 26) emitted BEFORE ordinary Convert (logIndex 36)
        self.assertEqual(silo_msgs, ["AUTO_CONVERT_MSG", "ORDINARY_CONVERT_MSG"])

    def test_silo_auto_convert_str_avoids_zero_pdv_for_dust_position(self):
        receipt = AttributeDict({
            "blockNumber": 12345,
            "transactionHash": HexBytes("0x" + "ef" * 32),
            "logs": [],
        })
        monitor = BeanstalkMonitor.__new__(BeanstalkMonitor)
        fake_bean_client = SimpleNamespace(avg_bean_price=lambda: 1.0)
        fake_well_info = SimpleNamespace(parse=lambda: (PINTO_CBETH_ADDR, "PINTOCBETH", "PINTOCBETH", 18))
        fake_bean_info = SimpleNamespace(parse=lambda: (BEAN_ADDR, "PINTO", "PINTO", 6))

        with patch("monitors.beanstalk.BeanClient", return_value=fake_bean_client), \
             patch("monitors.beanstalk.get_erc20_info", side_effect=[fake_well_info, fake_bean_info]), \
             patch("monitors.beanstalk.latest_pool_price_str", return_value="price [$1.0000]"), \
             patch("monitors.beanstalk.links_footer", return_value=""):
            msg = monitor.silo_auto_convert_str(
                "0xf7994eA20eCFC924371d72C73764Aa49Ae8cF2Eb",
                PINTO_CBETH_ADDR,
                10**15,
                100000,  # 0.1 PINTO -> should display <1 PDV, not 0 PDV
                receipt,
            )

        self.assertIn("Auto-Converted to", msg)
        self.assertIn("(<1 PDV)", msg)
        self.assertNotIn("(0 PDV)", msg)

    def test_sync_fallback_empty_token_amounts_does_not_raise(self):
        receipt = AttributeDict({
            "blockNumber": 12345,
            "transactionHash": HexBytes("0x" + "fa" * 32),
            "logs": [],
        })
        sync_evt = WellEventData(
            receipt=receipt,
            logIndex=40,
            event_type="LP",
            well_address=PINTO_CBETH_ADDR,
            well_tokens=[BEAN_ADDR, WETH],
            token_amounts_in=[],
            bdv=50.0,
            value=50.0,
        )
        sync_evt.bean_price_str = "Pinto: price [$1.0000]"
        sync_evt.well_price_str = "Well: price [$1.0000]"
        fake_bean = SimpleNamespace(addr=BEAN_ADDR, symbol="PINTO", decimals=6)
        fake_weth = SimpleNamespace(addr=WETH, symbol="WETH", decimals=18)

        with patch("monitors.well.get_erc20_info", side_effect=[fake_bean, fake_weth]), \
             patch("monitors.well.withdraw_sow_info", return_value=None), \
             patch("monitors.well.links_footer", return_value=""):
            msg = single_event_str(sync_evt, bean_reporting=True, is_convert=False)

        self.assertIn("LP added - PINTO and WETH", msg)


if __name__ == "__main__":
    unittest.main()
