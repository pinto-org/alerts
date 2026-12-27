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

    def discord(self, now, logs=None, previous=None):
        block = 75_000_000
        row = SimpleNamespace(
            season=18_393, sunrise_block=block, reward_beans=0, incentive_beans=0, price=1,
            delta_b=-811_500, issued_soil=0, new_pods=0, sown_beans=0, temperature=999, sunrise_events=logs or {},
            cultivation_factor=0, deposited_bdv=10, stalk=20, pre_assets=[],
            beanToMaxLpGpPerBdvRatio=0, l2sr=0, crosses=0, deltaCrosses=0,
        )
        stats = SimpleNamespace(beanstalks=[row]*3, beans=[row]*2, well=[])
        if previous is not None:
            stats.beanstalks[1] = SimpleNamespace(**{**vars(row), "season": row.season - 1,
                                                     "sunrise_block": block - 18_000})
        def is_raining(block_number):
            if block_number < block and isinstance(previous, Exception):
                raise previous
            return False

        monitor = SimpleNamespace(short_msgs=False, beanstalk_latest=SimpleNamespace(
            is_raining=is_raining, get_token_usd_price=lambda *args, **kwargs: 1,
            get_podline_length=lambda block_number: 1 if block_number == block else self.fail("wrong Pod Line block"),
        ), bean_latest=SimpleNamespace(block_price=lambda **kwargs: 1))
        with patch.object(seasons, "get_erc20_total_supply", return_value=1), \
                patch.object(seasons, "WHITELISTED_WELLS", []), \
                patch.object(seasons, "DEWHITELISTED_WELLS", []), \
                patch.object(season_chain, "providers", return_value=["test"]), \
                patch.object(season_chain, "batch", side_effect=[now, previous]) as read:
            result = seasons.SeasonsMonitor.season_summary_string(monitor, stats)
        if previous is None:
            expected = season_chain.sunrise_views(WELLS)
            expected["price"] = season_chain.view("price", season_chain.PRICES, target=season_chain.BEANSTALK_PRICE_ADDR)
            read.assert_called_once_with("test", block, expected)
        else:
            self.assertEqual([call.args[1] for call in read.call_args_list], [block, block - 18_000])
        self.assertEqual(read.call_args[0][2]["temperature"], season_chain.view("maxTemperature"))
        return result

    def test_sunrise_price_and_market_cap_agree_despite_stale_index(self):
        now = {**self.now, "supply": 10_734_901 * 10**6, "price": (54_207, 0, 0, [])}
        with patch.object(season_chain, "capture_supply", return_value=now["supply"]):
            discord = self.discord(now)
        for text in (discord, market(18_396, {}, now, {}, False)):
            self.assertIn("$0.054207", text)
            self.assertIn("$581,907", text)
        self.assertNotIn("indexed", discord.split("TWAΔP")[0])

    def test_missing_price_labels_index_fallback_and_keeps_silo(self):
        text = self.discord(self.now)
        self.assertIn("Pinto price is $1.000000 (indexed)", text)
        self.assertIn("total Mown Stalk", text)

    def test_changes_use_the_previous_sunrise_despite_stale_index(self):
        prior = {**self.now, "balances": [698_880 * 10**6, 300_000 * 10**6],
                 "stalk": self.now["stalk"] - 1_220 * 10**16}
        telegram = farm({}, self.now, prior, {})
        discord = self.discord(self.now, previous=prior)
        self.assertIn("Stalk 33,848,406 (+1,220)", telegram)
        self.assertIn("Whitelisted PDV 1,000,000 (+1,120)", telegram)
        self.assertIn("1,220 increase this Season", discord)
        self.assertIn("1,120 increase this Season", discord)

    def test_total_pdv_counts_inactive_deposit_changes_and_uses_contract_precision(self):
        inactive = "pdv:" + PINTO_WSTETH_ADDR.lower()
        prior = {**self.now, inactive: self.now[inactive] + 5 * 10**6,
                 "stalk": self.now["stalk"] - 1}
        result = self.discord(self.now, previous=prior)
        self.assertIn("5 decrease this Season", result)
        self.assertIn("<1 increase this Season", result)

    def test_no_delta_for_nonconsecutive_seasons(self):
        with patch.object(season_chain, "batch") as batch:
            prior = seasons.previous_silo(SimpleNamespace(season=18_395, sunrise_block=75_000_000),
                                          SimpleNamespace(season=18_393, sunrise_block=74_964_000))
        batch.assert_not_called()
        self.assertIsNone(prior)

    def test_unavailable_history_keeps_totals_without_mixed_source_changes(self):
        for prior in ({}, RuntimeError("history unavailable")):
            with self.subTest(prior=prior):
                result = self.discord(self.now, previous=prior)
                self.assertIn("1,100,455 PDV in Silo", result)
                self.assertIn("32,747,951 total Mown Stalk", result)
                self.assertIn("Liquidity to Supply Ratio", result)
                self.assertIn("Crop Ratio", result)
                self.assertNotIn("increase this Season", result)
                self.assertNotIn("decrease this Season", result)
                self.assertNotIn("No change this Season", result)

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
