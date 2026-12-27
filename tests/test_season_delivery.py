import os
import unittest
from unittest.mock import patch

from bots import check_season_delivery as watch


TX = "0x" + "ab" * 32
HEADER = "<b>🌅 Season 18394 has started!</b>"
FOOTER = f'<a href="https://basescan.org/tx/{TX}">Sunrise on BaseScan</a>'


def page(*posts):
    return "".join(f'<div class="tgme_widget_message_text js-message_text">{p}</div>'
                   for p in posts).encode()


class SeasonDeliveryTest(unittest.TestCase):
    @patch("bots.check_season_delivery.requests.get")
    def test_public_feed_requires_header_and_exact_sunrise_footer_in_order(self, get):
        for posts, expected in [
            ([HEADER + "<br/>" + FOOTER], True),
            ([HEADER, "Details", FOOTER], True),
            ([HEADER], False),
            ([HEADER, FOOTER.replace(TX, TX + "0")], False),
            ([FOOTER, HEADER], False),
            ([HEADER, HEADER.replace("18394", "18395"), FOOTER], False),
            ([HEADER.replace("18394", "183940") + FOOTER], False),
        ]:
            with self.subTest(posts=posts):
                get.return_value.content = page(*posts)
                self.assertEqual(watch.telegram_delivered(18394, TX), expected)
        get.return_value.content = (HEADER + FOOTER).encode()
        with self.assertRaises(ValueError):
            watch.telegram_delivered(18394, TX)

    @patch("bots.check_season_delivery.requests.get")
    def test_duplicate_current_headers_fail_even_after_a_complete_report(self, get):
        short = "🌅 Season 18394"
        older = HEADER.replace("18394", "18393")
        for posts in ([HEADER, HEADER, FOOTER], [HEADER + FOOTER, short], [short, FOOTER, older, HEADER]):
            with self.subTest(posts=posts):
                get.return_value.content = page(*posts)
                with self.assertRaises(watch.DuplicateSeasonHeader):
                    watch.telegram_delivered(18394, TX)
        get.return_value.content = page(older, older, HEADER, FOOTER, "Recap: Season 18394 has started!")
        self.assertTrue(watch.telegram_delivered(18394, TX))

    @patch("bots.check_season_delivery.requests.get")
    def test_require_only_guaranteed_sections_of_the_current_report(self, get):
        from bots.season_report import render

        report = render(18394, TX, {}, {}, {}, {}, False)
        get.return_value.content = page(*report)
        self.assertTrue(watch.telegram_delivered(18394, TX))
        # Force a real three-post split, then remove just the Group Convert post.
        filler = "\n" + "x" * 2600
        with patch("bots.season_report.market", return_value="🌅 Season 18394 has started!" + filler), \
             patch("bots.season_report.group_convert", return_value="🔄 Group Convert" + filler), \
             patch("bots.season_report.liquidity", return_value="🌊 Liquidity" + filler):
            first, middle, last = render(18394, TX, {}, {}, {}, {}, False)
        get.return_value.content = page(first, middle, last)
        self.assertTrue(watch.telegram_delivered(18394, TX))
        get.return_value.content = page(first, last)
        self.assertFalse(watch.telegram_delivered(18394, TX))

        footer = report[-1][report[-1].index('<a href="https://basescan.org/'):]
        group = "<b>🔄 Group Convert · Cycle 1</b><br/>Decision unavailable"
        short = "🌅 Season 18394"
        for posts, expected in [
            ([HEADER, group, footer], True),
            ([short, "Group Convert details unavailable", footer], True),
            ([HEADER, "🔄 Group Convert<br/>Details in Explorer", footer], True),
            ([HEADER, "🌱 Gauges", footer], False),
            ([group, HEADER, footer], False),
            ([HEADER, footer, group], False),
            ([HEADER, group, "🌅 Season 18395", footer], False),
        ]:
            with self.subTest(posts=posts):
                get.return_value.content = page(*posts)
                self.assertEqual(watch.telegram_delivered(18394, TX), expected)

    @patch.dict(os.environ, {"DISCORD_SEASON_READER_TOKEN": ""})
    @patch.object(watch, "confirmed_sunrise", return_value=(18394, TX, 1000))
    @patch.object(watch.time, "time", return_value=1001)
    @patch("bots.check_season_delivery.requests.get")
    def test_duplicate_headers_report_a_delivery_error_even_during_grace(self, get, *_):
        get.return_value.content = page(HEADER + FOOTER, HEADER)
        with self.assertRaisesRegex(RuntimeError, "Telegram Seasons duplicate Season headers"):
            watch.check()

    @patch("bots.check_season_delivery.requests.get")
    def test_discord_seasons_and_gauges_checked_separately(self, get):
        def delivered(channel, content, bot=True):
            get.return_value.json.return_value = [{"content": content, "author": {"bot": bot}}]
            return watch.discord_delivered("reader", channel, 18394, TX)

        gauges = watch.BS_DISCORD_CHANNEL_ID_GAUGES
        seasons = watch.BS_DISCORD_CHANNEL_ID_SEASONS
        message = f"⏱ Season 18394 has started!\n{TX}"
        self.assertTrue(delivered(seasons, message))
        self.assertFalse(delivered(seasons, message, bot=False))
        self.assertFalse(delivered(seasons, message.replace(TX, "")))
        self.assertFalse(delivered(gauges, message))
        self.assertTrue(delivered(gauges, "🌅 Season 18394\n\n**Seed Gauge**\nmore"))
        self.assertFalse(delivered(gauges, "🌅 Season 183940\n\n**Seed Gauge**"))
        with self.assertRaises(ValueError):
            delivered(gauges, "")

    @patch.dict(os.environ, {"DISCORD_SEASON_READER_TOKEN": "reader"})
    @patch.object(watch, "confirmed_sunrise", return_value=(18394, TX, 1000))
    @patch.object(watch, "discord_delivered", side_effect=[True, PermissionError("private")])
    @patch.object(watch, "telegram_delivered", return_value=False)
    @patch.object(watch.time, "time", return_value=1900)
    def test_missed_and_unreadable_checks_both_fail_without_sensitive_details(self, *_):
        with self.assertRaises(RuntimeError) as exc:
            watch.check()
        self.assertIn("Telegram Seasons missing", str(exc.exception))
        self.assertIn("Discord Gauges unreadable", str(exc.exception))
        self.assertNotIn("private", str(exc.exception))

    @patch.dict(os.environ, {"DISCORD_SEASON_READER_TOKEN": ""})
    @patch.object(watch, "confirmed_sunrise", return_value=(18394, TX, 1000))
    @patch.object(watch, "telegram_delivered", return_value=False)
    @patch.object(watch.time, "time", return_value=1899)
    @patch("builtins.print")
    def test_grace_period_and_absent_reader_are_explicit(self, output, *_):
        watch.check()
        self.assertIn("pending", str(output.call_args_list))
        self.assertIn("unchecked", str(output.call_args_list))

    def test_provider_fallback_and_missing_sunrise(self):
        chain = watch.season_chain
        with patch.object(chain, "providers", return_value=["first", "second"]), \
             patch.object(chain, "current", return_value=(18394, 55, 1000, False)), \
             patch.object(chain, "receipt", side_effect=[ValueError(), (TX, {})]) as receipt:
            self.assertEqual(watch.confirmed_sunrise(), (18394, TX, 1000))
            receipt.assert_called_with("second", 18394, 55)
            receipt.side_effect = ValueError("private")
            with self.assertRaisesRegex(RuntimeError, "Delivery is unverified"):
                watch.confirmed_sunrise()
