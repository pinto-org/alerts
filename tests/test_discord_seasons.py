import asyncio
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

from bots.discord_bot import DiscordClient
from constants.addresses import (
    BEAN_ADDR,
    PINTO_CBBTC_ADDR,
    PINTO_CBETH_ADDR,
    PINTO_USDC_ADDR,
    PINTO_WSTETH_ADDR,
)
from constants.config import DEWHITELISTED_WELLS, WHITELISTED_WELLS
from data_access.contracts.beanstalk import BeanstalkClient
from monitors import seasons
from monitors.messages import gauge
from monitors.monitor import exception_location
from monitors.seasons import SUBGRAPH_DELAY_ALERT, SeasonsMonitor

SEASON = 17164
BLOCK = 53574396
# Base moved from 1,800 to 18,000 blocks per hour during Season 17163.
PREV_BLOCK = 53556394
NEW_WELL = "0x" + "12" * 20


def sunrise_log():
    return SimpleNamespace(event="Sunrise", args=SimpleNamespace(season=SEASON), blockNumber=BLOCK)


class FakeBeanstalk:
    """Contract state per block. The whitelist can differ between the two Sunrises."""

    whitelist = {}

    def get_season_block(self, block):
        return {BLOCK - 1: PREV_BLOCK, BLOCK: BLOCK}[block]

    def get_deposited_bdv_totals(self, block):
        return self.whitelist[block]

    def get_gauge_value(self, gauge_id, block):
        types = [["uint256"], ["uint256", "uint256"], ["uint256", "uint256", "uint256"]][gauge_id]
        return encode_abi(types, [10 ** 6] * len(types))

    def get_gauge_data(self, gauge_id, block):
        return encode_abi(["uint256"] * 6, [10 ** 6] * 6)

    def get_crop_ratio(self, block):
        return 100

    def get_seeds(self, token, block):
        return 3 if token in self.whitelist[block] else 0

    def get_gauge_points(self, token, block):
        return 1000 if token in self.whitelist[block] else 0


class GaugesMessageTest(unittest.TestCase):
    def message(self, before, after):
        FakeBeanstalk.whitelist = {PREV_BLOCK: before, BLOCK: after}
        events = SimpleNamespace(logs_from_receipt=lambda receipt: [sunrise_log()])
        with patch.object(gauge, "BeanstalkClient", FakeBeanstalk), \
                patch.object(gauge, "EthEventsClient", lambda types: events), \
                patch.object(gauge, "get_erc20_info", lambda token: SimpleNamespace(symbol="NEWWELL")):
            return gauge.seasonal_gauge_str(None)

    def test_previous_sunrise_is_found_at_any_block_time(self):
        with patch.object(gauge, "BeanstalkClient", FakeBeanstalk):
            info = gauge.get_seasons_and_blocks([sunrise_log()])
        self.assertEqual(info["prev"], {"season": SEASON - 1, "block": PREV_BLOCK})
        self.assertEqual(info["current"], {"season": SEASON, "block": BLOCK})

    def test_missing_previous_sunrise(self):
        for block in (0, BLOCK):
            with patch.object(FakeBeanstalk, "get_season_block", lambda self, b, block=block: block), \
                    patch.object(gauge, "BeanstalkClient", FakeBeanstalk):
                with self.assertRaises(ValueError):
                    gauge.get_seasons_and_blocks([sunrise_log()])

    def test_dewhitelisted_well(self):
        now = {BEAN_ADDR: 50, PINTO_CBETH_ADDR: 25, PINTO_USDC_ADDR: 75}
        # Both in the Season that it leaves the whitelist, and in the Seasons after that.
        for before in ({**now, PINTO_WSTETH_ADDR: 100}, now):
            text = self.message(before, now)
            self.assertIn("Season 17164", text)
            self.assertIn("PINTOcbETH\n> 3.000 Seeds (No change this Season)", text)
            self.assertIn("75.00% of Deposited LP PDV", text)
            self.assertNotIn("wstETH", text)
            self.assertIn("Convert Up Bonus", text)

    def test_newly_whitelisted_well(self):
        text = self.message({BEAN_ADDR: 50, PINTO_USDC_ADDR: 75},
                            {BEAN_ADDR: 50, PINTO_USDC_ADDR: 75, NEW_WELL: 25})
        self.assertIn("NEWWELL\n> 3.000 Seeds (+3.000 this Season)", text)
        self.assertIn("25.00% of Deposited LP PDV (+25.00% this Season)", text)

    def test_no_lp_deposits(self):
        self.assertIn("0% of Deposited LP PDV", self.message({BEAN_ADDR: 1, PINTO_USDC_ADDR: 0},
                                                             {BEAN_ADDR: 1, PINTO_USDC_ADDR: 0}))


class WhitelistTest(unittest.TestCase):
    def test_wsteth_is_dewhitelisted(self):
        self.assertEqual(set(WHITELISTED_WELLS), {PINTO_CBETH_ADDR, PINTO_CBBTC_ADDR, PINTO_USDC_ADDR})
        self.assertIn(PINTO_WSTETH_ADDR, DEWHITELISTED_WELLS)

    def test_no_pdv_call_for_dewhitelisted_well(self):
        # The contract reverts for a token that is not whitelisted.
        with patch("data_access.contracts.beanstalk.call_contract_function_with_retry") as call:
            self.assertEqual(BeanstalkClient().get_bdv(PINTO_WSTETH_ADDR), 0)
        call.assert_not_called()


class SeasonsMonitorTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.monitor = SeasonsMonitor(lambda msg: self.send("season", msg), lambda msg: self.send("gauges", msg))
        self.monitor._thread_active = True

    def send(self, channel, msg):
        self.sent.append((channel, msg))
        if channel == "season":
            self.monitor._thread_active = False

    def run_season(self, gauges, txns):
        stats = SimpleNamespace(beanstalks=[SimpleNamespace(season=SEASON, sunrise_block=BLOCK, delta_b=0)])
        with patch.object(self.monitor, "_wait_until_expected_sunrise"), \
                patch.object(self.monitor, "_block_and_get_season_stats", return_value=stats), \
                patch.object(self.monitor, "season_summary_string", return_value="summary"), \
                patch.object(self.monitor._eth_event_client, "get_log_range", return_value=txns), \
                patch.object(seasons, "seasonal_gauge_str", gauges):
            self.monitor._monitor_method()

    def test_both_messages(self):
        log = SimpleNamespace(event="Sunrise", receipt="receipt")
        self.run_season(lambda receipt: "gauges of " + receipt, [SimpleNamespace(txn_hash=HexBytes("0x01"), logs=[log])])
        self.assertEqual(self.sent, [("gauges", "gauges of receipt"), ("season", "summary")])

    def test_season_message_is_sent_when_the_gauges_fail(self):
        def failing(receipt):
            raise IndexError("list index out of range")
        log = SimpleNamespace(event="Sunrise", receipt=None)
        with self.assertLogs(level="ERROR") as logs:
            self.run_season(failing, [SimpleNamespace(txn_hash=HexBytes("0x01"), logs=[log])])
        self.assertEqual(self.sent, [("season", "summary")])
        self.assertIn("No gauges message for Season 17164: IndexError at test_discord_seasons.py", logs.output[0])

    def test_missing_sunrise_transaction_is_reported(self):
        with self.assertLogs(level="ERROR") as logs:
            self.run_season(None, [])
        self.assertEqual(self.sent, [("season", "summary")])
        self.assertIn(f"No Sunrise transaction found in block {BLOCK}", logs.output[0])

    def wait_for_subgraphs(self, wells, now, stop_after=None):
        """Returns the result of the wait. The clock advances by 5 minutes on every attempt."""
        clock = [now]

        def sleep(_):
            clock[0] += 300
            if stop_after and clock[0] >= now + stop_after:
                self.monitor._thread_active = False

        hourlies = [{"well": {"id": well.lower()}, "deltaTradeVolumeUSD": "0"} for well in wells]
        self.monitor.beanstalk_graph_latest = SimpleNamespace(
            season_stats=lambda num_seasons: [SimpleNamespace(season=SEASON, created_at=str(now))])
        self.monitor.bean_graph_latest = SimpleNamespace(season_stats=lambda: [SimpleNamespace(season=SEASON)])
        self.monitor.basin_graph_latest = SimpleNamespace(get_well_hourlies=lambda timestamp: hourlies)
        with patch.object(seasons, "time", SimpleNamespace(time=lambda: clock[0], sleep=sleep)):
            return self.monitor._block_and_get_season_stats()

    def test_an_unknown_well_does_not_block_the_season(self):
        stats = self.wait_for_subgraphs([*WHITELISTED_WELLS, *DEWHITELISTED_WELLS, NEW_WELL], 1793905254)
        self.assertEqual(stats.beanstalks[0].season, SEASON)
        self.assertEqual(self.monitor.current_season_id, SEASON)

    def test_a_long_wait_is_reported_every_season(self):
        known = [*WHITELISTED_WELLS, *DEWHITELISTED_WELLS]
        with self.assertLogs(level="ERROR") as logs:
            self.assertIsNone(self.wait_for_subgraphs(known[1:], 1793905254, SUBGRAPH_DELAY_ALERT + 2 * 3600))
        self.assertEqual(len(logs.output), 2)
        self.assertIn("15 minutes late", logs.output[0])
        self.assertIn(known[0].lower(), logs.output[0])


class ErrorReportTest(unittest.TestCase):
    def test_exception_text_is_not_reported(self):
        # The text of an HTTP error contains the RPC url, and the errors are sent to a Discord channel.
        try:
            raise ValueError("https://node.example/secret-key")
        except ValueError as e:
            text = exception_location(e)
        self.assertTrue(text.startswith("ValueError at test_discord_seasons.py:"))
        self.assertNotIn("secret-key", text)

    def test_unreachable_channel_is_reported(self):
        names = ("report", "peg", "seasons", "exchange", "arbitrage", "silo", "field", "market", "barn_raise",
                 "contract_migrated", "spectra", "gauges", "tractor", "everything", "whale")
        client = SimpleNamespace(channel_to_wallets={}, guilds=[], **{
            f"_chat_id_{name}": 0 if name in ("barn_raise", "contract_migrated") else i + 1
            for i, name in enumerate(names)
        })
        client.get_channel = lambda id: None if id in (0, client._chat_id_seasons) else f"channel {id}"
        with self.assertLogs(level="ERROR") as logs:
            asyncio.run(DiscordClient.on_ready(client))
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f"The seasons channel ({client._chat_id_seasons}) does not exist", logs.output[0])


if __name__ == "__main__":
    unittest.main()
