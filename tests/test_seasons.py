import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from eth_abi import encode as encode_abi
from bots import telegram_bot
from bots.season_report import gauges, render, report
from constants.addresses import BEAN_ADDR, PINTO_USDC_ADDR
from data_access import season_chain as chain
from monitors.messages.group_convert import group_convert


WELL = PINTO_USDC_ADDR.lower()
FARMER = "0x" + "12" * 20
EMPTY = "0x" + "00" * 20
SEASON = 18083
DECISION = (1, SEASON, 1, 0, 6, EMPTY, 0, 0, bytes(4), 0)
STATE = (True, True, False, 1, 1, 18076, 0, 0, [WELL])


def event_log(name, values):
    topic, (_, indexed, types) = next((k, v) for k, v in chain.EVENTS.items() if v[0] == name)
    topics = [topic] + ["0x" + encode_abi([t], [v]).hex() for t, v in zip(types[:indexed], values)]
    return {"topics": topics, "data": "0x" + encode_abi(types[indexed:], values[indexed:]).hex()}


class SunriseTest(unittest.TestCase):
    def test_live_topics(self):
        self.assertEqual(chain.SUNRISE, "0xb360bcf4b60112f485fd94b599df45181250ef0e80538be7b334728ab0990b1a")
        self.assertEqual(chain.EVENTS["0x22049f9c9f46cf69fd6f84c6ea937bd05863836df49d81e5aa20e3fa51f00735"][0],
                         "AutoConvertDecision")
        self.assertEqual(chain.EVENTS["0x45351a8e4803bc8d331928d19be18e224a0e2d3a574cbc6044f877386465c7e7"][0],
                         "AutoConvertBatch")

    def test_warming_up_and_wrong_season(self):
        opening = (288, 264, False, False, False, 24793919529, 165881461807, False, 0, 0, 0, True, 15359, 100000000)
        logs = chain.decode_logs([
            event_log("AutoConvertDecision", DECISION),
            event_log("AutoConvertDecision", (1, SEASON-1, 1, 3) + DECISION[4:]),
            event_log("AutoConvertFlowState", (1, SEASON, 1, 1, opening)),
        ], SEASON)
        text = group_convert(SEASON, logs, {"window": (False, 6, 1797192061, 1797213688, -604364, 0),
                                            "multiplier": 30000, "state": STATE, "minimum": (10000000, False)})
        for value in ("264 / 288", "6.0 / 24h", "Skipped · Qualifying", "$100.00/hr", "$300.00/hr", "$10.00"):
            self.assertIn(value, text)
        self.assertNotIn("24h net flow", text)

    def test_pause_and_failed_execution(self):
        now = {"reset": (True, 18100), "window": (True, 24, 1, 86401, -9000000000, -375000000)}
        for outcome, reason, label in [(0, 4, "Schedule reset pause"), (0, 5, "Outflow pause"),
                                       (0, 15, "No positions selected"), (1, 12, "Oracle unavailable"),
                                       (2, 0, "Execution failed"), (0, 99, "Unknown (99)")]:
            row = DECISION[:3] + (outcome, reason) + DECISION[5:]
            text = group_convert(SEASON, {"AutoConvertDecision": [row]}, now)
            self.assertIn(label, text)
            self.assertIn("18100", text)
            self.assertIn("−$375.00/hr", text)
            self.assertNotIn("Executed", text)

    def test_execution_counts_positions_but_not_zero_legs(self):
        before, after = 15000000000000000, 15300000000000000
        logs = chain.decode_logs([
            event_log("AutoConvertDecision", DECISION[:3] + (3, 0) + DECISION[5:]),
            event_log("AutoConvertBatch", (1, SEASON, 2, 42000000, FARMER, 0, (1, 2, after, after, 0, True))),
            event_log("AutoConvertWell", (1, SEASON, WELL, 10**18, 43000000, 42000000, (before, after, 645000, 0, 0))),
            event_log("AutoConvertWell", (1, SEASON, EMPTY, 0, 0, 0, (before, before, 0, 0, 1))),
            event_log("AutoConvertPosition", (1, FARMER, WELL, -2, 10**17, 4000000, 3000000)),
            event_log("AutoConvertPosition", (1, FARMER, WELL, -1, 9*10**17, 39000000, 39000000)),
        ], SEASON)
        text = group_convert(SEASON, logs, {"schedule": (18080, 15000, 160, 1010000000000000000)})
        for value in ("Executed", "42.00 PDV", "43.00 PINTO", "Farmers 1 · Positions 2 · Wells 1 of 2",
                      "+2.000%", "limited", "+1.0000%/Season"):
            self.assertIn(value, text)
        self.assertNotIn(FARMER, text)

    def test_dewhitelisted_well_missing_and_zero_lp(self):
        text = gauges({"tokens": [BEAN_ADDR.lower(), WELL], "balances": [2, 0],
                       "seeds": (1234567, 8900000), WELL: 3*10**18}, {})
        self.assertIn("8.900 Seeds", text)
        self.assertNotIn("wstETH", text)
        self.assertNotIn("of LP PDV", text)

    def test_long_message_and_invalid_optional_data(self):
        now = {"state": STATE, "cultivation": b"bad", "seeds": [1]*100, "tokens": [WELL]*100}
        messages = render(SEASON, "0x"+"1"*64, {"AutoConvertDecision": [DECISION]}, now, {}, {}, False)
        self.assertIn("Skipped", messages[0])
        self.assertIn("Sunrise on BaseScan", messages[-1])
        for m in messages:
            self.assertLess(len(m.encode("utf-16-le")) // 2, 4096)
            self.assertEqual(m.count("<b>"), m.count("</b>"))

    @patch("bots.season_report.graph", side_effect=TimeoutError())
    @patch("bots.season_report.snapshot", side_effect=TimeoutError())
    @patch("bots.season_report.receipt", return_value=("0x"+"a"*64, {"AutoConvertDecision": [DECISION]}))
    @patch("bots.season_report.current", return_value=(SEASON, 70116566, 1797213688, False))
    def test_receipt_only_fallback_and_duplicate(self, current, receipt, snapshot, graph):
        self.assertIsNone(report(SEASON))
        receipt.assert_not_called()
        season, parts = report(SEASON-900)
        self.assertEqual(season, SEASON)
        self.assertIn("Qualifying", parts[0])
        self.assertNotIn("Hourly volume", parts[0])

    def test_rejects_stale_sunrise(self):
        with patch.object(chain, "read", return_value=encode_abi(["uint256"]*10, [1]*10)):
            with self.assertRaises(ValueError):
                chain.current("unused")

    @patch("bots.telegram_bot.time.sleep")
    @patch("bots.telegram_bot.report")
    def test_resume_after_failed_second_part(self, generate, sleep):
        generate.return_value = (SEASON, ["one", "two"])
        sent = []
        with TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"

            def first(message):
                if message == "two":
                    raise TimeoutError()
                sent.append(message)
                return 1

            with self.assertRaises(TimeoutError):
                telegram_bot.publish(path, first)
            telegram_bot.publish(path, lambda m: sent.append(m) or 2)
            self.assertEqual(sent, ["one", "two"])
            self.assertEqual(json.loads(path.read_text())["sent"], SEASON)
            generate.assert_called_once()

    @patch("bots.telegram_bot.send")
    @patch("bots.telegram_bot.report", return_value=(SEASON, ["dry run"]))
    def test_dry_run_never_posts(self, generate, send):
        with patch.dict("os.environ", DRY_RUN="seasons", IS_PROD="true"):
            telegram_bot.main()
        send.assert_not_called()

    def test_telegram_acknowledgement_required(self):
        with patch("bots.telegram_bot.post", return_value={"ok": False}):
            with self.assertRaises(RuntimeError):
                telegram_bot.send("test", "test", "test")
