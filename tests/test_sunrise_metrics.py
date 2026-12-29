import unittest
from unittest.mock import patch

from eth_abi import encode as encode_abi
from hexbytes import HexBytes

from bots.season_report import farm, market
from constants.addresses import BEANSTALK_ADDR, BEAN_ADDR
from data_access import season_chain as chain
from monitors.messages.sunrise import capped_delta, oracle_line, temperature_line


SEASON = 18_394
UNIT = 10**6
WELLS = ["0x" + ("%02x" % i) * 20 for i in range(1, 6)]
HASH = "0x" + "ab" * 32


def event(name, values, index):
    topic, (_, indexed, types) = next((k, v) for k, v in chain.EVENTS.items() if v[0] == name)
    topics = [topic] + ["0x" + encode_abi([t], [v]).hex() for t, v in zip(types[:indexed], values)]
    return {"address": BEANSTALK_ADDR, "topics": topics, "logIndex": hex(index),
            "data": "0x" + encode_abi(types[indexed:], values[indexed:]).hex()}


def sunrise():
    return {"blockHash": HASH, "logs": [
        {"address": BEANSTALK_ADDR, "topics": [chain.SUNRISE, "0x%064x" % SEASON], "data": "0x"},
        event("WellOracle", (SEASON, WELLS[0], -300_000 * UNIT, b""), 3),
        event("WellOracle", (SEASON, WELLS[1], 20_000 * UNIT, b""), 4),
        event("TemperatureChange", (SEASON, 12, -250_000, 0), 5),
        event("Incentivization", (WELLS[1], 2 * UNIT), 6),
    ]}


class SunriseMetricsTest(unittest.TestCase):
    def test_caps_each_well_before_summing_then_applies_global_limit(self):
        for sign in (-1, 1):
            self.assertEqual(capped_delta([sign * 500_000 * UNIT, -sign * 25_000 * UNIT], 9_000_000 * UNIT),
                             sign * 175_000 * UNIT)
            self.assertEqual(capped_delta([sign * 700_000 * UNIT] * 5, 9_000_000 * UNIT), sign * 800_000 * UNIT)
            self.assertEqual(capped_delta([sign * 900_000 * UNIT] * 3, 25_000_000 * UNIT + 49),
                             sign * (1_000_000 * UNIT + 1))

    def test_rpc_and_web3_receipts_match_and_ignore_other_contracts(self):
        receipt = sunrise()
        receipt["logs"].append({**receipt["logs"][1], "address": WELLS[0]})
        decoded = chain.sunrise_logs(receipt, SEASON)
        self.assertEqual(len(decoded["WellOracle"]), 2)
        for item in receipt["logs"]:
            item["topics"] = [HexBytes(t) for t in item["topics"]]
            item["data"] = HexBytes(item["data"])
            item["logIndex"] = int(item.get("logIndex", "0x1"), 16)
        receipt["blockHash"] = HexBytes(HASH)
        self.assertEqual(decoded, chain.sunrise_logs(receipt, SEASON))
        with self.assertRaises(ValueError):
            chain.sunrise_logs(receipt, SEASON + 1)

    def test_supply_rolls_back_only_mints_and_burns_after_capture(self):
        logs = chain.sunrise_logs(sunrise(), SEASON)
        address = "0x" + "01" * 32

        def transfer(i, left, right, value):
            return {"topics": [chain.TRANSFER, left, right], "logIndex": hex(i),
                    "address": BEAN_ADDR, "blockHash": HASH, "data": "0x%064x" % (value * UNIT)}
        transfers = [transfer(1, chain.ZERO, address, 100), transfer(7, chain.ZERO, address, 2),
                     transfer(8, address, address, 10), transfer(9, address, chain.ZERO, 1)]
        with patch.object(chain, "rpc", return_value=transfers) as rpc:
            supply = chain.capture_supply("test", logs, 11_000_001 * UNIT)
        self.assertEqual(rpc.call_args[0][2][0]["blockHash"], HASH)
        self.assertEqual(supply, 11_000_000 * UNIT)
        now = {"capture_supply": supply, "oracle_wells": WELLS[:2]}
        self.assertIn("Sunrise TWAΔP -200,000", oracle_line(SEASON, logs, now))
        self.assertIn("raw Well sum -280,000", oracle_line(SEASON, logs, now))
        for incomplete in ([], transfers + [transfers[1]], [{**transfers[1], "removed": True}]):
            with patch.object(chain, "rpc", return_value=incomplete), self.assertLogs(level="WARNING"):
                self.assertIsNone(chain.capture_supply("test", logs, 11_000_001 * UNIT))
        with patch.object(chain, "rpc", side_effect=TimeoutError()), self.assertLogs(level="WARNING"):
            self.assertIsNone(chain.capture_supply("test", logs, now["capture_supply"]))

    def test_never_calls_a_partial_sum_the_sunrise_value(self):
        logs = chain.sunrise_logs(sunrise(), SEASON)
        for now in ({}, {"oracle_wells": WELLS[:2]}, {"oracle_wells": WELLS, "capture_supply": UNIT}):
            self.assertNotIn("Sunrise TWAΔP -", oracle_line(SEASON, logs, now))
        self.assertIn("before caps", oracle_line(SEASON, logs, {}, -280000))
        self.assertIn("unavailable", oracle_line(SEASON, logs, {"oracle_wells": WELLS, "capture_supply": UNIT}))

    def test_telegram_reports_zero_shipped_separately_from_gm_and_oracles(self):
        logs = chain.sunrise_logs(sunrise(), SEASON)
        now = {"capture_supply": 11_000_000 * UNIT, "oracle_wells": WELLS[:2], "temperature": 123_750_000}
        summary = market(SEASON, logs, now, {}, False)
        self.assertIn("Sunrise TWAΔP -200,000", summary)
        self.assertIn("0.00 PINTO shipped", summary)
        self.assertIn("2.00 gm reward", summary)
        self.assertIn("Max Temperature 123.75% (-0.25 pp)", farm(logs, now, {}, {}))
        self.assertIn("Max Temperature unavailable", farm(logs, {}, {}, {}))

    def test_wrong_season_cannot_change_the_shipped_total_or_temperature(self):
        receipt = sunrise()
        receipt["logs"].extend([
            event("Shipped", (SEASON - 1, 500 * UNIT), 7),
            event("TemperatureChange", (SEASON - 1, 3, 10 * UNIT, 0), 8),
            event("WellOracle", (SEASON - 1, WELLS[0], 500 * UNIT, b"snapshot"), 9),
        ])
        logs = chain.sunrise_logs(receipt, SEASON)
        self.assertNotIn("Shipped", logs)
        self.assertNotIn("capture_index", logs)
        self.assertEqual(len(logs["WellOracle"]), 2)
        self.assertIn("-0.25 pp", temperature_line(logs, {"temperature": UNIT}))

    def test_no_change_invented_when_event_missing(self):
        self.assertEqual(temperature_line({}, {"temperature": UNIT}), "Max Temperature 1.00%")
        self.assertIn("unavailable", temperature_line({}, {}))
