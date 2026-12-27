[discord-badge]: https://img.shields.io/discord/1308123512216748105?label=Pinto%20Discord
[discord-url]: https://pinto.money/discord

# Pinto Alert Bots

[![Discord][discord-badge]][discord-url]

**Alerts upon events emitted by [Pinto](https://github.com/pinto-org/protocol).**

## Bots

Follow Pinto activity on Discord and Telegram.

- [Join the Pinto Discord](https://pinto.money/discord)
- [Discord Everything](https://discord.com/channels/1308123512216748105/1395203589588385894) for contract events
- [Telegram Seasons](https://t.me/pintoseasons) for Sunrise and Auto Convert reports
- [Telegram Announcements](https://t.me/pintoannouncements) for project updates

Included in this repo is a set of bots that disseminate information to Pinto Telegram and Discord channels.
- **discord_bot** - Sends messages upon for various contract events, including swaps and protocol interactions.
- **telegram_bot** - Publishes Sunrise and Group Convert reports to @pintoseasons.
- **twitter_bot** - Legacy client for short Season summaries.
- **discord_eth_bot** - Displays the current eth price and gas cost. Does not send messages.
- **discord_price_bot** - Displays the current Pinto price and other daily statistics. Does not send messages.
- **discord_basin_status_bot** - Displays current liquidity and trading information. Does not send messages.

Underlying each of these bots is a set of monitors. Each monitor is designed such that it is can serve multiple of these output channels.

This project is forked from Beanstalk. The original project can be found [here](https://github.com/BeanstalkFarms/Beanstalk-Py). The structure of this project is kept similar to the original - from a technical perspective this will allow either repository to benefit from future developments to the other. There are other bots in this repository that are unused by Pinto.

### Running locally
First, install the necessary requirements using `pip3.11 install -r requirements.txt`.

Create an `.env.dev` file using the provided example and place your varaibles there. Then, execute `./dev.sh <module>`. For example, to run the main set of bots, execute `./dev.sh bots.discord_bot`.

To test specific transaction(s), use `./dev.sh bots.discord_bot <txn hashes here>` with a list of comma separated hashes.

Bots can also be run in a docker container. See the docker directory for further information.

### Telegram Seasons

Run `PYTHONPATH=src python -m bots.season_report` to preview the latest confirmed Base Sunrise without posting. Run `PYTHONPATH=src python -m unittest discover -s tests -v` for offline tests. The Docker image includes the required ABI codec.

The Telegram process is `bots.telegram_bot` in `ENABLED_MODULES`. It uses the existing `TELEGRAM_BS_BOT_TOKEN`, `RPC_URL` and `IS_PROD` settings. Any nonempty `DRY_RUN` prints one preview and exits. The production destination is @pintoseasons. Non-production uses the staging channel. No inbound Telegram polling is needed.

On startup the publisher checks the current hour only. It uses the Sunrise transaction for Group Convert decisions, positions, and Well amounts, and the Sunrise block for policy, flow, queue and gauge views. The three subgraphs supply optional historical activity. The configured provider is preferred, with public Base RPC fallback. The publisher stores its last acknowledged Season and multi-part delivery progress in the mounted `logs/pinto-seasons-prod.json`. Keep this volume across restarts. A network timeout after Telegram accepts a message but before acknowledgement can cause a retry.

### Independent Season delivery check

Run `PYTHONPATH=src python -m bots.check_season_delivery` to check delivery without publishing. The **Season delivery** workflow runs off the bot host at minutes 23 and 48 of each hour. It checks the confirmed Base Sunrise against the public Telegram Season heading and final BaseScan transaction link, including split reports. A missing or incomplete report after 15 minutes fails the job. An unreadable feed or an unconfirmed Sunrise also fails, with a separate explanation. A late GitHub runner checks the current hour only.

For Discord coverage, set the optional Actions secret `DISCORD_SEASON_READER_TOKEN` on the default branch using a separate observer with View Channel, Read Message History and Message Content access for Seasons and Gauges. It needs no send permission. The check verifies the Season and Sunrise transaction in Seasons and the corresponding Seed Gauge heading in Gauges. Missing reader credentials produce an explicit unchecked warning. The scheduled check never reads a publisher token.

Subscribe to failed workflow runs for notifications. Check BaseScan and the affected channel before retrying a publication. This check sends no messages, retries no posts and cannot detect a stopped Actions scheduler.

## License

[MIT](https://github.com/pinto-org/alerts/blob/main/LICENSE.txt)
