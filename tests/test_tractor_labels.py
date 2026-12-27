import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("RPC_URL", "localhost:8545")
os.environ.setdefault("ENS_RPC_URL", "http://localhost:8545")

from monitors.messages import tractor


class TractorLabelsTest(unittest.TestCase):
    def setUp(self):
        digest = bytes.fromhex("12" * 32)
        self.event = SimpleNamespace(
            args=SimpleNamespace(requisition=SimpleNamespace(blueprintHash=digest), blueprintHash=digest, nonce=7),
            receipt=object(), blockNumber=75_000_001,
        )
        self.order = {"blueprintHash": "0x" + digest.hex(), "orderType": None, "publisher": "farmer"}
        self.execution = {"blueprintHash": self.order["blueprintHash"], "nonce": "7", "orderInfo": {"orderType": None}}

    def render(self, formatter):
        with patch.object(tractor, "find_tractor_order", return_value=self.order) as get_order, \
                patch.object(tractor, "find_tractor_execution", return_value=self.execution) as get_execution, \
                patch.object(tractor, "links_footer", return_value=" [links]") as footer:
            text = formatter(self.event)
        get_order.assert_called_once_with(self.order["blueprintHash"], self.event.blockNumber)
        if formatter is tractor.tractor_str:
            get_execution.assert_called_once_with(self.order["blueprintHash"], 7, self.event.blockNumber)
        else:
            get_execution.assert_not_called()
        footer.assert_called_once_with(self.event.receipt, farmer="farmer")
        self.assertTrue(text.endswith(" [links]"))
        return text

    def test_publication_cancellation_and_execution_use_the_order_label(self):
        self.order["blueprintType"] = "MOW_PLANT_HARVEST"
        for formatter, verb in ((tractor.publish_requisition_str, "Published"),
                                (tractor.cancel_blueprint_str, "Cancelled"), (tractor.tractor_str, "Executed")):
            with self.subTest(verb=verb):
                self.assertIn(f"{verb} Mow, Plant and Harvest order 0x1212...1212", self.render(formatter))

    def test_execution_can_use_the_label_from_the_joined_order(self):
        self.execution["orderInfo"]["blueprintType"] = "MOW_PLANT_HARVEST"
        self.assertIn("Executed Mow, Plant and Harvest order", self.render(tractor.tractor_str))
        self.execution["blueprintHash"] = "0x" + "ff" * 32
        self.assertIn("Executed unknown order", self.render(tractor.tractor_str))

    def test_missing_unrecognized_or_conflicting_types_stay_unknown(self):
        for order in ({}, {"blueprintType": "OTHER"}, {"blueprintType": []}, {"data": "0xa58acd60"},
                      {"orderType": "OTHER", "blueprintType": "MOW_PLANT_HARVEST"}):
            with self.subTest(order=order):
                with patch.dict(self.order, order):
                    for formatter in (tractor.publish_requisition_str, tractor.cancel_blueprint_str, tractor.tractor_str):
                        self.assertIn("unknown order", self.render(formatter))
        self.order["blueprintType"] = "MOW_PLANT_HARVEST"
        self.execution["orderInfo"]["blueprintType"] = "OTHER"
        self.assertIn("Executed unknown order", self.render(tractor.tractor_str))

    def test_existing_order_formatters_keep_precedence(self):
        for order_type, method in (("SOW", "sow"), ("CONVERT_UP", "convert_up")):
            self.order.update(orderType=order_type, blueprintType="MOW_PLANT_HARVEST")
            for verb, formatter in (("publish", tractor.publish_requisition_str),
                                    ("cancel", tractor.cancel_blueprint_str), ("execute", tractor.tractor_str)):
                with patch.object(tractor, f"{verb}_{method}_str", return_value="original"):
                    self.assertEqual("original [links]", self.render(formatter))

    def test_execution_costs_preserve_known_values_and_only_show_supported_profit(self):
        for order_type, label, details in (
            ("SOW", "Sow", {"beans": "1000000", "pods": "2000000"}),
            ("CONVERT_UP", "Convert Up", {
                "beansConverted": "1000000", "usedTokens": [], "beanPriceBefore": 0.95,
                "beanPriceAfter": 0.96, "gsBonusStalk": "10000000000", "gsBonusBdv": "1000000",
            }),
        ):
            self.order.update(orderType=order_type, beanTip="1250000", blueprintData={
                "orderComplete": True, "pintoSownCounter": "1000000",
                "totalBeanAmountToConvert": "1000000", "beansLeftToConvert": "0",
            })
            for costs, expected in (
                ({"tipUsd": None, "gasCostUsd": 0.125}, "Order tip 1.25 Pinto (USD unavailable) · Gas ~$0.125"),
                ({"gasCostUsd": 0}, "Order tip 1.25 Pinto (USD unavailable) · Gas ~$0.000"),
                ({"tipUsd": 1.25, "gasCostUsd": None}, "Operator received 1.25 Pinto · Gas cost unavailable"),
                ({}, "Order tip 1.25 Pinto (USD unavailable) · Gas cost unavailable"),
                ({"tipUsd": 1.25, "gasCostUsd": 0.25}, "Operator received 1.25 Pinto and spent ~$0.250 in gas (+$1.00)"),
                ({"tipUsd": 0.5, "gasCostUsd": 0.75}, "Operator received 1.25 Pinto and spent ~$0.750 in gas ($-0.25)"),
            ):
                with self.subTest(order=order_type, costs=costs), patch.dict(self.execution, costs, blueprintData=details):
                    text = self.render(tractor.tractor_str)
                    self.assertIn(f"Executed {label} Order", text)
                    self.assertIn(f"\n> 🤖 {expected}\n", text)
                    self.assertIn("Order is fulfilled", text)
                    self.assertIn("executed 8 times", text)

    def test_missing_tip_amount_and_usd_do_not_invent_a_payout(self):
        self.order.update(orderType="SOW", beanTip=None, blueprintData={
            "orderComplete": True, "pintoSownCounter": "1000000",
        })
        self.execution.update(blueprintData={"beans": "1000000", "pods": "2000000"}, tipUsd=None)
        self.assertIn("Operator tip unavailable · Gas cost unavailable", self.render(tractor.tractor_str))
        self.execution.update(tipUsd=1.25, gasCostUsd=0.25)
        self.assertIn("Operator received ~$1.25 and spent ~$0.250 in gas (+$1.00)", self.render(tractor.tractor_str))

        self.order["beanTip"] = "0"
        self.execution.update(tipUsd=0, gasCostUsd=0)
        self.assertIn("Operator received 0.00 Pinto and spent ~$0.000 in gas ($0.00)", self.render(tractor.tractor_str))

    def test_mow_plant_harvest_needs_no_execution_costs(self):
        self.order["blueprintType"] = "MOW_PLANT_HARVEST"
        self.execution.update(tipUsd=None, gasCostUsd=None)
        self.assertEqual("💥🚜 Executed Mow, Plant and Harvest order 0x1212...1212 [links]",
                         self.render(tractor.tractor_str))
