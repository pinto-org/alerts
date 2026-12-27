import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("RPC_URL", "localhost:8545")
os.environ.setdefault("ENS_RPC_URL", "http://localhost:8545")

from bots.season_report import farm, market
from data_access import season_chain
from monitors import seasons

from constants.addresses import BEAN_ADDR, PINTO_USDC_ADDR, PINTO_WSTETH_ADDR
from monitors.messages.group_convert import WELLS
from monitors.messages.silo import silo_totals


class SiloTotalsTest(unittest.TestCase):
    def setUp(self):
        # Model the 100,455 PDV gap observed at Season 18,393, using synthetic balances.
        self.now = {
            "tokens": [BEAN_ADDR.lower(), PINTO_USDC_ADDR.lower()],
            "balances": [700_000 * 10**6, 300_000 * 10**6],
            "stalk": 33_848_406 * 10**16,
            "growth": 2 * 10**10,
            **{"pdv:" + well: 0 for well in WELLS},
        }
        self.now["pdv:" + PINTO_USDC_ADDR.lower()] = 300_000 * 10**6
        self.now["pdv:" + PINTO_WSTETH_ADDR.lower()] = 100_455 * 10**6

    def test_inactive_deposits_contribute_base_stalk_but_do_not_grow(self):
        silo = silo_totals(self.now)
        self.assertEqual(silo.pdv, 1_100_455 * 10**6)
        self.assertEqual(silo.mown, 32_747_951 * 10**16)
        self.assertEqual(silo.active_pdv, 1_000_000 * 10**6)

    def test_reactivated_well_counted_once(self):
        self.now["tokens"].append(PINTO_WSTETH_ADDR.lower())
        self.now["balances"].append(100_455 * 10**6)
        silo = silo_totals(self.now)
        self.assertEqual(silo.pdv, silo.active_pdv)
        self.assertEqual(silo.mown, 32_747_951 * 10**16)

    def test_no_partial_total_after_failed_view(self):
        for key in ("tokens", "balances", "stalk", "pdv:" + PINTO_WSTETH_ADDR.lower()):
            with self.subTest(key=key):
                self.assertIsNone(silo_totals({k: v for k, v in self.now.items() if k != key}))
        self.assertIsNone(silo_totals({**self.now, "balances": [0]}))

    def test_raw_precision_before_rounding(self):
        self.now["balances"][0] += 1
        self.now["stalk"] += 9
        self.assertEqual(silo_totals(self.now).mown, 32_747_951 * 10**16 - 10**10 + 9)

    def discord(self, now, logs=None):
        block = 75_000_000
        row = SimpleNamespace(
            season=18_393, sunrise_block=block, reward_beans=0, incentive_beans=0, price=1,
            delta_b=-811_500, issued_soil=0, new_pods=0, sown_beans=0, temperature=999, sunrise_events=logs or {},
            cultivation_factor=0, deposited_bdv=10, stalk=20, pre_assets=[],
            beanToMaxLpGpPerBdvRatio=0, l2sr=0, crosses=0, deltaCrosses=0,
        )
        stats = SimpleNamespace(beanstalks=[row]*3, beans=[row]*2, well=[])
        monitor = SimpleNamespace(short_msgs=False, beanstalk_latest=SimpleNamespace(
            is_raining=lambda **kwargs: False, get_token_usd_price=lambda *args, **kwargs: 1,
            get_podline_length=lambda: 1,
        ), bean_latest=SimpleNamespace(block_price=lambda **kwargs: 1))
        with patch.object(seasons, "get_erc20_total_supply", return_value=1), \
                patch.object(seasons, "WHITELISTED_WELLS", []), \
                patch.object(seasons, "DEWHITELISTED_WELLS", []), \
                patch.object(season_chain, "providers", return_value=["test"]), \
                patch.object(season_chain, "batch", return_value=now) as read:
            result = seasons.SeasonsMonitor.season_summary_string(monitor, stats)
        read.assert_called_once_with("test", block, season_chain.sunrise_views(WELLS))
        self.assertEqual(read.call_args[0][2]["temperature"], season_chain.view("maxTemperature"))
        return result

    def test_both_channels_report_the_same_totals_at_sunrise(self):
        telegram = farm({}, self.now, {}, {})
        discord = self.discord(self.now)
        self.assertIn("Silo PDV 1,100,455 · Mown Stalk 32,747,951", telegram)
        self.assertIn("1,100,455 PDV in Silo", discord)
        self.assertIn("32,747,951 total Mown Stalk", discord)
        self.assertIn("Grown Stalk this Season +2", telegram)
        self.assertIn("+2 claimable Grown Stalk this Season", discord)

    def test_partial_snapshot_does_not_suppress_season_or_report_false_total(self):
        del self.now["pdv:" + PINTO_WSTETH_ADDR.lower()]
        with self.assertLogs(level="WARNING"):
            discord = self.discord(self.now)
        self.assertIn("Season 18393 has started", discord)
        self.assertNotIn("Mown Stalk", discord)
        self.assertNotIn("Mown Stalk", farm({}, self.now, {}, {}))

    def test_sunrise_reports_agree_despite_stale_index_and_zero_shipped(self):
        well = PINTO_USDC_ADDR.lower()
        logs = {
            "WellOracle": [(18_393, well, -300_000 * 10**6, b"")],
            "TemperatureChange": [(18_393, 12, 250_000, 0)],
            "Incentivization": [(well, 2 * 10**6)],
        }
        self.now.update(temperature=101_250_000, oracle_wells=[well],
                        supply=11_000_002 * 10**6, capture_supply=11_000_000 * 10**6)
        with patch.object(season_chain, "capture_supply", return_value=self.now["capture_supply"]):
            discord = self.discord(self.now, logs)
        telegram = market(18_393, logs, self.now, {}, False) + farm(logs, self.now, {}, {})
        for text in (telegram, discord):
            self.assertIn("Sunrise TWAΔP -220,000 (raw Well sum -300,000)", text)
            self.assertIn("Max Temperature 101.25% (+0.25 pp)", text)
            self.assertNotIn("999.00%", text)
            self.assertNotIn("0 TWAΔP", text)
        self.assertIn("0 PINTO shipped", discord)
        self.assertIn("2 total Pinto minted", discord)

    def test_missing_receipt_and_missing_max_temperature_are_explicit(self):
        result = self.discord(self.now)
        self.assertIn("Well TWAΔP -811,500 (indexed sum before caps)", result)
        self.assertIn("Max Temperature unavailable", result)
        self.assertNotIn("999.00%", result)
        self.assertNotIn("total Pinto minted", result)

    def test_flood_totals_use_the_event_amount_sold_and_exclude_it_from_shipped(self):
        well = PINTO_USDC_ADDR.lower()
        logs = {
            "Incentivization": [(well, 2 * 10**6)],
            "Shipped": [(18_393, 5 * 10**6)],
            "SeasonOfPlentyField": [(3 * 10**6,)],
            "SeasonOfPlentyWell": [(18_393, well, BEAN_ADDR, 100 * 10**6, 10 * 10**6)],
        }
        with patch.object(seasons, "get_erc20_info", return_value=SimpleNamespace(decimals=6, symbol="TEST")):
            discord = self.discord(self.now, logs)
        self.assertIn("20 total Pinto minted", discord)
        self.assertIn("5 PINTO shipped", discord)
        self.assertIn("10 minted and sold from Flood", discord)
        self.assertIn("20.00 PINTO minted", market(18_393, logs, self.now, {}, False))
