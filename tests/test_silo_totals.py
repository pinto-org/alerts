import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("RPC_URL", "localhost:8545")
os.environ.setdefault("ENS_RPC_URL", "http://localhost:8545")

from bots.season_report import farm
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

    def discord(self, now):
        block = 75_000_000
        row = SimpleNamespace(
            season=18_393, sunrise_block=block, reward_beans=0, incentive_beans=0, price=1,
            delta_b=0, issued_soil=0, new_pods=0, sown_beans=0, temperature=1,
            cultivation_factor=0, deposited_bdv=10, stalk=20, pre_assets=[],
            beanToMaxLpGpPerBdvRatio=0, l2sr=0, crosses=0, deltaCrosses=0,
        )
        stats = SimpleNamespace(beanstalks=[row]*3, beans=[row]*2, well=[])
        monitor = SimpleNamespace(short_msgs=False, beanstalk_latest=SimpleNamespace(
            get_season_block=lambda: block + 1, is_raining=lambda **kwargs: False,
            get_podline_length=lambda: 1,
        ))
        with patch.object(seasons, "get_erc20_total_supply", return_value=1), \
                patch.object(seasons, "WHITELISTED_WELLS", []), \
                patch.object(seasons, "DEWHITELISTED_WELLS", []), \
                patch.object(season_chain, "providers", return_value=["test"]), \
                patch.object(season_chain, "batch", return_value=now) as read:
            result = seasons.SeasonsMonitor.season_summary_string(monitor, stats)
        read.assert_called_once_with("test", block, season_chain.silo_views(WELLS))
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
