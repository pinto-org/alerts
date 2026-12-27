from abc import abstractmethod

from bots.util import *
from data_access.contracts.erc20 import get_erc20_info, get_erc20_total_supply
from data_access.subgraphs.basin import BasinGraphClient
from data_access.subgraphs.bean import BeanGraphClient
from data_access.subgraphs.season_stats import silo_assets_seasonal_changes
from monitors.messages.gauge import seasonal_gauge_str
from monitors.messages.group_convert import WELLS, fmt
from monitors.messages.silo import silo_totals
from monitors.messages.sunrise import oracle_line, temperature_line
from data_access import season_chain
from monitors.monitor import Monitor, exception_location
from data_access.contracts.util import *
from data_access.contracts.eth_events import *
from data_access.contracts.bean import BeanClient
from data_access.contracts.beanstalk import BeanstalkClient
from data_access.subgraphs.beanstalk import BeanstalkGraphClient
from data_access.util import *
from constants.addresses import *
from constants.config import *

# Time to wait for the subgraphs after a Sunrise is expected, before the delay is reported as an error.
# Reported again every Season for as long as it lasts.
SUBGRAPH_DELAY_ALERT = 15 * 60


def sunrise_state(block, logs):
    """Keep independent Field reads even if part of the Silo snapshot fails."""
    best, totals, source = {}, None, None
    views = season_chain.sunrise_views(WELLS)
    views["price"] = season_chain.view("price", season_chain.PRICES, target=BEANSTALK_PRICE_ADDR)
    for endpoint in season_chain.providers():
        try:
            now = season_chain.batch(endpoint, block, views)
            current_totals = silo_totals(now)
            if current_totals is not None or ("temperature" in now and totals is None):
                best, totals, source = now, current_totals, endpoint
            if totals is not None and "temperature" in best:
                break
        except Exception as error:
            logging.warning("Sunrise read unavailable (%s)", type(error).__name__)
    if totals is None:
        logging.warning("Incomplete Silo data at block %s. Omitting Mown Stalk.", block)
    if "supply" in best:
        best["capture_supply"] = season_chain.capture_supply(source, logs, best["supply"])
    return best, totals


def previous_silo(current, previous):
    """Compare two consecutive Sunrise blocks, never an end-of-Season index row."""
    block = previous.sunrise_block
    if previous.season != current.season - 1 or not 0 < block < current.sunrise_block:
        return None
    for endpoint in season_chain.providers():
        try:
            state = season_chain.batch(endpoint, block, season_chain.sunrise_views(WELLS))
            totals = silo_totals(state)
            if totals is not None:
                return state["stalk"], totals.pdv
        except Exception as error:
            logging.warning("Previous Silo read unavailable (%s)", type(error).__name__)
    return None


def silo_change(delta, decimals):
    if not delta:
        return "\n> 📊 No change this Season"
    icon, direction = ("📈", "increase") if delta > 0 else ("📉", "decrease")
    return f"\n> {icon} {fmt(abs(delta), decimals, 0)} {direction} this Season"


class SeasonsMonitor(Monitor):
    def __init__(
        self, msg_seasons, msg_gauges, short_msgs=False, prod=False, dry_run=None
    ):
        super().__init__(
            "Seasons", None, None, prod=prod, dry_run=dry_run
        )
        self.msg_seasons = msg_seasons
        self.msg_gauges = msg_gauges
        # Toggle shorter messages (must fit into <280 character safely).
        self.short_msgs = short_msgs
        self._eth_event_client = EthEventsClient([EventClientType.SEASON], install_filters=False)
        self.beanstalk_latest = BeanstalkClient(block_number="latest")
        self.bean_latest = BeanClient(block_number="latest")
        self.beanstalk_graph_latest = BeanstalkGraphClient(block_number="latest")
        self.bean_graph_latest = BeanGraphClient(block_number="latest")
        self.basin_graph_latest = BasinGraphClient(block_number="latest")
        # Most recent season processed. Do not initialize.
        self.current_season_id = None
        # Last season the message was actually sent. Used for rate limiting twitter
        self.last_sent_season = None

    def _monitor_method(self):
        while self._thread_active:
            # Wait until the eligible for a sunrise.
            self._wait_until_expected_sunrise()
            # Once the sunrise is complete, get the season stats.
            seasonal_sg = self._block_and_get_season_stats()
            # A new season has begun.
            if seasonal_sg:
                season = seasonal_sg.beanstalks[0].season
                block = seasonal_sg.beanstalks[0].sunrise_block
                # Get the txn hash + any flood events for this sunrise call
                sunrise_txns = self._eth_event_client.get_log_range(block, block)
                if len(sunrise_txns) > 0:
                    txn_hash, sunrise_logs = sunrise_txns[0].txn_hash, sunrise_txns[0].logs

                    self._send_gauges(season, sunrise_logs[0].receipt)

                    seasonal_sg.beanstalks[0].sunrise_hash = txn_hash.to_0x_hex()
                    try:
                        seasonal_sg.beanstalks[0].sunrise_events = season_chain.sunrise_logs(sunrise_logs[0].receipt, season)
                    except Exception as error:
                        logging.warning("Sunrise receipt unavailable (%s)", type(error).__name__)
                else:
                    logging.error(f"No Sunrise transaction found in block {block}. No gauges message for Season {season}.")

                # Twitter sends messages every 4 seasons, or if there is a positive delta_b
                # This frequency can be exceeded due to redeployment that forfeits runtime variables
                if (
                    not self.short_msgs
                    or (
                        (self.last_sent_season is None and season % 4 == 0)
                        or (self.last_sent_season is not None and season - 4 >= self.last_sent_season)
                        or seasonal_sg.beanstalks[0].delta_b > 0
                    )
                ):
                    self.last_sent_season = season
                    self.msg_seasons(self.season_summary_string(seasonal_sg))

    def _send_gauges(self, season, sunrise_receipt):
        """Send the gauges message. A failure is reported, but does not prevent the Season message."""
        try:
            self.msg_gauges(seasonal_gauge_str(sunrise_receipt))
        except Exception as e:
            logging.error(f"No gauges message for Season {season}: {exception_location(e)}")
            logging.warning(e, exc_info=True)

    def _wait_until_expected_sunrise(self):
        """Wait until the top of the hour where a sunrise call is expected"""
        if self._dry_run == ["seasons"]:
            time.sleep(1)
            return

        while self._thread_active:
            seconds_until_next_sunrise = SEASON_DURATION - time.time() % SEASON_DURATION
            if seconds_until_next_sunrise < 60:
                time.sleep(seconds_until_next_sunrise)
                break
            time.sleep(60)

    def _block_and_get_season_stats(self):
        """Blocks until sunrise is complete, then returns stats of current and previous season.

        Repeatedly makes graph calls to check sunrise status.
        """
        next_alert = time.time() + SUBGRAPH_DELAY_ALERT
        while self._thread_active:
            # Proceed once a new season is processed in each subgraph
            beanstalk_stats = self.beanstalk_graph_latest.season_stats(num_seasons=3)
            bean_stats = self.bean_graph_latest.season_stats()
            well_hourly_stats = self.basin_graph_latest.get_well_hourlies(time.time() - SEASON_DURATION)

            beanstalk_ready = int(beanstalk_stats[0].created_at) > time.time() - SEASON_DURATION / 2
            bean_ready = beanstalk_stats[0].season == bean_stats[0].season
            # There may be more wells than the known ones, but all of the known wells are required.
            missing_wells = (
                {well.lower() for well in [*WHITELISTED_WELLS, *DEWHITELISTED_WELLS]}
                - {stats["well"]["id"].lower() for stats in well_hourly_stats}
            )
            basin_ready = not missing_wells
            if (
                self.current_season_id != beanstalk_stats[0].season
                and beanstalk_ready and bean_ready and basin_ready
            ) or self._dry_run:
                self.current_season_id = beanstalk_stats[0].season
                logging.info(f"New season detected with id {self.current_season_id}")
                return SeasonalData(beanstalk_stats, bean_stats, well_hourly_stats)
            logging.info(f"Sunrise blocking, waiting for subgraphs:\nbeanstalk: {beanstalk_ready}, bean: {bean_ready}, basin: {basin_ready}\n")
            if time.time() > next_alert:
                next_alert += SEASON_DURATION
                logging.error(
                    f"The Season message is more than {SUBGRAPH_DELAY_ALERT // 60} minutes late. "
                    f"Latest Season in the subgraphs: beanstalk {beanstalk_stats[0].season} (recent: {beanstalk_ready}), "
                    f"bean {bean_stats[0].season}, wells without an hourly snapshot: {sorted(missing_wells) or 'none'}. "
                    f"Still waiting."
                )
            time.sleep(5)
        return None

    def season_summary_string(self, sg):
        # eth_price = self.beanstalk_client.get_token_usd_twap(WETH, 3600)
        # wsteth_price = self.beanstalk_client.get_token_usd_twap(WSTETH, 3600)
        # wsteth_eth_price = wsteth_price / eth_price

        # If generic season number message is desired: sg object can have a block number
        # and use that value instantiate the rpc objects

        # new_farmable_beans = float(s.beanstalks[0].silo_hourly_bean_mints)
        season_block = sg.beanstalks[0].sunrise_block
        logs = getattr(sg.beanstalks[0], "sunrise_events", {})
        silo, totals = sunrise_state(season_block, logs)
        if logs.get("Incentivization"):
            reward_beans = bean_to_float(sum(row[1] for row in logs.get("Shipped", ())))
            incentive_beans = bean_to_float(logs["Incentivization"][0][1])
        else:
            reward_beans = sg.beanstalks[0].reward_beans
            incentive_beans = sg.beanstalks[0].incentive_beans
        # Use the same post-Sunrise price and supply as Telegram, even when a
        # Convert changes the Well balances during the Sunrise transaction.
        quote = silo.get("price")
        price = fmt(quote[0], 6, 6) if quote else f"{sg.beanstalks[0].price:,.6f} (indexed)"
        delta_b = sg.beanstalks[0].delta_b
        issued_soil = sg.beanstalks[0].issued_soil
        new_pods = sg.beanstalks[1].new_pods
        sown_beans = sg.beanstalks[1].sown_beans
        delta_cultivation_factor = sg.beanstalks[0].cultivation_factor - sg.beanstalks[1].cultivation_factor

        silo_assets_changes = silo_assets_seasonal_changes(sg.beanstalks[0].pre_assets, sg.beanstalks[1].pre_assets)
        silo_assets_changes.sort(key=lambda a: int(a.final_season_asset["depositedBDV"]), reverse=True)

        new_season = sg.beanstalks[0].season
        ret_string = f"⏱ Season {new_season} has started!"
        ret_string += f"\n💵 Pinto price is ${price}"
        ret_string += "\n⚖️ " + oracle_line(new_season, logs, silo, delta_b)

        supply = bean_to_float(silo["supply"]) if "supply" in silo else get_erc20_total_supply(BEAN_ADDR, block_number=season_block)
        if quote and "supply" in silo:
            cap = fmt(silo["supply"] * quote[0], 12, 0)
        else:
            unit_price = bean_to_float(quote[0]) if quote else sg.beanstalks[0].price
            cap = round_num(supply * unit_price, precision=0)
        ret_string += f"\n🪙 {round_num(supply, precision=0)} Pinto Supply (${cap})"

        # The five-field Well event includes the amount of PINTO sold.
        # Swap order in a receipt can differ or include unrelated swaps.
        is_raining = self.beanstalk_latest.is_raining(block_number=season_block)
        rain_flood_string = ""
        floods = logs.get("SeasonOfPlentyWell", ())
        flood_field_beans = bean_to_float(sum(row[0] for row in logs.get("SeasonOfPlentyField", ())))
        flood_well_beans = bean_to_float(sum(row[4] for row in floods))
        flood_beans = flood_field_beans + flood_well_beans
        if flood_beans:
            pre_flood_price = self.bean_latest.block_price(block_number=season_block - 1)
            rain_flood_string += f"\n\n**It is Flooding!**"
            rain_flood_string += f"\nPinto price was {round_num(pre_flood_price, precision=4, incl_dollar=True)}"
            if flood_field_beans:
                rain_flood_string += f"\n{round_num(flood_field_beans, 0)} Pinto minted to the Field"
            if floods:
                rain_flood_string += f"\n{round_num(flood_well_beans, 0)} Pinto minted and sold for:"
            for _, _, asset, plenty_amount, _ in floods:
                token = Web3.to_checksum_address(asset)
                erc20_info = get_erc20_info(token)
                amount = round_token(plenty_amount, erc20_info.decimals, token)
                token_price = self.beanstalk_latest.get_token_usd_price(token, block_number=season_block)
                value = plenty_amount * token_price / 10 ** erc20_info.decimals
                rain_flood_string += f"\n> {amount} {erc20_info.symbol} ({round_num(value, precision=0, incl_dollar=True)})"
        elif is_raining:
            rain_flood_string += f"\n\n☔ **It is Raining!** ☔"

        # Well info.
        wells_info = []
        for well_addr in [*WHITELISTED_WELLS, *DEWHITELISTED_WELLS]:
            wells_info.append(self.bean_latest.get_pool_info(well_addr, block_number=season_block))

        # Sort highest liquidity wells first
        wells_info = sorted(wells_info, key=lambda x: x['liquidity'], reverse=True)

        total_liquidity = 0
        for well_info in wells_info:
            total_liquidity += token_to_float(well_info['liquidity'], 6)
        total_liquidity = round_num(total_liquidity, 0, incl_dollar=True)

        wells_volume = 0
        for stats in sg.well:
            wells_volume += float(stats.get("deltaTradeVolumeUSD"))

        # Full string message.
        if not self.short_msgs:

            ret_string += f"\n🎯 {sg.beans[1].crosses} (+{sg.beans[1].deltaCrosses}) Target crosses"

            # Flood
            ret_string += rain_flood_string

            # ret_string += f"\n🪙 TWA ETH price is ${round_num(eth_price, 2)}"
            # ret_string += f"\n🪙 TWA wstETH price is ${round_num(wsteth_price, 2)} (1 wstETH = {round_num(wsteth_eth_price, 4)} ETH)"
            # Bean Supply stats.
            ret_string += f"\n\n**Supply**"
            if logs.get("Incentivization"):
                ret_string += f"\n🌱 :PINTO: {round_num(reward_beans + flood_beans + incentive_beans, 0, avoid_zero=True)} total Pinto minted"
            ret_string += f"\n> 🌱 :PINTO: {round_num(reward_beans, 0, avoid_zero=True)} PINTO shipped"
            if flood_beans > 0:
                ret_string += f"\n> 🌊 :PINTO: {round_num(flood_field_beans, 0, avoid_zero=True)} minted to Field from Flood"
                ret_string += f"\n> 🌊 :PINTO: {round_num(flood_well_beans, 0, avoid_zero=True)} minted and sold from Flood"
            ret_string += f"\n> ☀️ :PINTO: {round_num(incentive_beans, 0)} gm reward"
            ret_string += f"\n🚜 {round_num(sown_beans, 0, avoid_zero=True)} Pinto Sown"

            # Liquidity stats.
            ret_string += f"\n\n**Liquidity**"
            ret_string += f"\n🌊 :PINTO: Total Liquidity: {total_liquidity}"

            for well_info in wells_info:
                ret_string += f"\n> {SILO_TOKENS_MAP[well_info['pool'].lower()]}: ${round_num(token_to_float(well_info['liquidity'], 6), 0)} - "
                if well_info['pool'] in WHITELISTED_WELLS:
                    ret_string += (
                        f"_ΔP [{round_num(token_to_float(well_info['delta_b'], 6), 0)}],_ "
                    )
                ret_string += f"_price [${round_num(token_to_float(well_info['price'], 6), 4)}]_"
            ret_string += f"\n⚖️ :PINTO: Hourly volume: {round_num(wells_volume, 0, incl_dollar=True)}"

            # Silo stats.
            crop_ratio = BeanstalkClient.calc_crop_ratio(sg.beanstalks[0].beanToMaxLpGpPerBdvRatio, is_raining)
            crop_change = ""
            try:
                was_raining = self.beanstalk_latest.is_raining(block_number=sg.beanstalks[1].sunrise_block)
                prev_crop_ratio = BeanstalkClient.calc_crop_ratio(sg.beanstalks[1].beanToMaxLpGpPerBdvRatio, was_raining)
                crop_ratio_delta = crop_ratio - prev_crop_ratio
                crop_change = f" ({'+' if crop_ratio_delta >= 0 else ''}{round_num(crop_ratio_delta * 100, 2)}%)"
            except Exception as error:
                logging.warning("Previous crop ratio unavailable (%s)", type(error).__name__)

            # Keep the current totals independent of the historical read.
            prior = previous_silo(sg.beanstalks[0], sg.beanstalks[1]) if totals is not None else None
            if totals is not None:
                current_stalk = fmt(silo["stalk"], 16, 0)
                current_pdv = fmt(totals.pdv, 6, 0)
            else:
                current_stalk = round_num(sg.beanstalks[0].stalk, 0)
                current_pdv = round_num(sg.beanstalks[0].deposited_bdv, 0)

            ret_string += f"\n\n**Silo**"
            ret_string += f"\n🌱 {current_stalk} Stalk Supply"
            if prior is not None:
                ret_string += silo_change(silo["stalk"] - prior[0], 16)

            if silo.get("germinating"):
                ret_string += f"\n> ⏰ {fmt(silo['germinating'], 16, 0)} Stalk is Germinating"

            if totals is not None:
                ret_string += f"\n🌱 {fmt(totals.mown, 16, 0)} total Mown Stalk"
                if silo["stalk"]:
                    ret_string += f" ({round_num(100 * totals.mown / silo['stalk'], 2)}% of Stalk supply)"
                if "growth" in silo:
                    growth = fmt(silo["growth"] * totals.active_pdv, 22, 0)
                    ret_string += f"\n> 🌱 +{growth} claimable Grown Stalk this Season"

            ret_string += f"\n🏦 {current_pdv} PDV in Silo"
            if prior is not None:
                ret_string += silo_change(totals.pdv - prior[1], 6)

            ret_string += f"\n🧽 {round_num(sg.beans[0].l2sr * 100, 2)}% Liquidity to Supply Ratio"
            ret_string += f"\n🌾 {round_num(crop_ratio * 100, 2)}%{crop_change} Crop Ratio"

            # Gets current and previous season seeds for each asset
            parallelized = []
            for asset_changes in silo_assets_changes:
                parallelized.append(lambda token=asset_changes.token: self.beanstalk_latest.get_seeds(token))
                parallelized.append(lambda token=asset_changes.token, block=season_block - 1: self.beanstalk_latest.get_seeds(token, block_number=block))

            # seed_results = execute_lambdas(*parallelized)

            # for i in range(len(silo_assets_changes)):

            #     asset_changes = silo_assets_changes[i]
            #     seeds_now = seed_results[2*i]
            #     seeds_prev = seed_results[2*i + 1]

            #     ret_string += f"\n"
            #     _, _, token_symbol, decimals = get_erc20_info(asset_changes.token).parse()
            #     delta_asset = token_to_float(asset_changes.delta_asset, decimals)
            #     delta_seeds = seeds_now - seeds_prev
            #     # Asset BDV at final season end, deduced from subgraph data.
            #     asset_bdv = bean_to_float(
            #         asset_changes.final_season_asset["depositedBDV"]
            #     ) / token_to_float(asset_changes.final_season_asset["depositedAmount"], decimals)
            #     # asset_bdv = bean_to_float(asset_changes.final_season_bdv)
            #     current_bdv = asset_changes.final_season_asset["depositedBDV"]

            #     ret_string += f"{token_symbol}:"

            #     # BDV
            #     if delta_asset < 0:
            #         ret_string += f"\n\t📉 PDV: {round_num(abs(delta_asset * asset_bdv), 0)}"
            #     elif delta_asset == 0:
            #         ret_string += f"\n\t📊 PDV: No change"
            #     else:
            #         ret_string += f"\n\t📈 PDV: {round_num(abs(delta_asset * asset_bdv), 0)}"

            #     # Seeds
            #     if delta_seeds < 0:
            #         ret_string += f"\n\t📉 Seeds: {round_num(abs(delta_seeds), 3, avoid_zero=True)}"
            #     elif delta_seeds == 0:
            #         ret_string += f"\n\t📊 Seeds: No change"
            #     else:
            #         ret_string += f"\n\t📈 Seeds: {round_num(abs(delta_seeds), 3, avoid_zero=True)}"

            #     # ret_string += f' — {token_symbol}  ({round_num(bean_to_float(current_bdv)/current_silo_bdv*100, 1)}% of Silo)'
            #     ret_string += f"\n\t📊 Totals: {round_num_abbreviated(bean_to_float(current_bdv))} PDV, {round_num(seeds_now, 3)} Seeds, {round_num(bean_to_float(current_bdv)/current_silo_bdv*100, 1)}% of Silo"

            # Field.
            podline_length = self.beanstalk_latest.get_podline_length(block_number=season_block)
            # The supply in the Pintostalk subgraph is too low, and so its Pod Rate is too high.
            pod_rate = 100 * podline_length / supply if supply else 0
            ret_string += f"\n\n**Field**"
            ret_string += (
                f"\n🌾 {round_num(new_pods, 0, avoid_zero=True)} Pods minted "
                f"({round_num_abbreviated(podline_length, precision=3)} in Line)"
            )
            ret_string += f"\n🏞 "
            if issued_soil == 0:
                ret_string += f"No"
            else:
                ret_string += f"{round_num(issued_soil, 0, avoid_zero=True)}"
            ret_string += f" Soil in Field"
            ret_string += "\n🌡 " + temperature_line(logs, silo)
            ret_string += f"\n🪱 {round_num(sg.beanstalks[0].cultivation_factor, 2)}% ({'+' if delta_cultivation_factor >= 0 else ''}{round_num(delta_cultivation_factor, 2)}%) Cultivation Factor"
            ret_string += f"\n🧮 {round_num(pod_rate, 2)}% Pod Rate"

            # Barn.
            # ret_string += f"\n\n**Barn**"
            # ret_string += f"\n{percent_to_moon_emoji(percent_recap)} {round_num(fertilizer_bought, 0)} Fertilizer sold ({round_num(percent_recap*100, 2)}% recapitalized)"

            # Txn hash of sunrise/gm call.
            if hasattr(sg.beanstalks[0], 'sunrise_hash'):
                txn_hash = sg.beanstalks[0].sunrise_hash
                ret_string += f"\n\n[basescan.org/tx/{shorten_hash(txn_hash)}](<https://basescan.org/tx/{txn_hash}>)"
                ret_string += "\n_ _"  # Empty line that does not get stripped.

        # Short string version (for Twitter).
        else:
            # Display total liquidity only
            ret_string += f"\n\n🌊 Total Liquidity: {total_liquidity}"

            # if wells_volume > 0:
            #     ret_string += f"\n📊 Hourly volume: {round_num(wells_volume, 0, incl_dollar=True)}"

            ret_string += f"\n"
            if reward_beans > 0:
                ret_string += f"\n🌱 {round_num(reward_beans + flood_beans, 0, avoid_zero=True)} Pinto Minted"
                if flood_beans > 0:
                    ret_string += f" (💧 {round_num(flood_beans, 0)} from Flood)"
            if sown_beans > 0:
                ret_string += f"\n🚜 {round_num(sown_beans, 0, avoid_zero=True)} Pinto Sown for {round_num(new_pods, 0, avoid_zero=True)} Pods"

            ret_string += "\n🌡 " + temperature_line(logs, silo)
            # ret_string += f"\n🧮 {round_num(pod_rate, 0)}% Pod Rate"
        return ret_string

    @abstractmethod
    def silo_balance_str(name, deposits=None, bdv=None):
        """Return string representing the total deposited amount of a token."""
        ret_string = f"\n"
        if deposits is not None:
            ret_string += f"🏦 {round_num(deposits, 0)} {name} in Silo"
        elif bdv is not None:
            ret_string += f"🏦 {round_num(bdv, 0)} PDV worth of {name} in Silo"
        else:
            raise ValueError("Must specify either delta_deposits or pdv (Pinto denominated value)")
        return ret_string

class SeasonalData:
    def __init__(self, beanstalks, beans, well):
        self.beanstalks = beanstalks
        self.beans = beans
        self.well = well
