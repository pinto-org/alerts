"""Send the latest confirmed Season to the dedicated Telegram channel only."""
import fcntl
import json
import logging
import os
from pathlib import Path
import time
from urllib.error import HTTPError

from bots.season_report import report
from constants.channels import BS_TELE_CHAT_ID_SEASONS, BS_TELE_CHAT_ID_STAGING
from data_access.season_chain import post


def send(token, chat, body):
    try:
        response = post("https://api.telegram.org/bot" + token + "/sendMessage", {
            "chat_id": chat, "text": body, "parse_mode": "HTML", "disable_web_page_preview": True,
        })
    except HTTPError as error:
        # Never log an exception URL (the Bot API token is part of its path).
        raise RuntimeError("Telegram HTTP %s" % error.code) from None
    if not response.get("ok") or not response.get("result", {}).get("message_id"):
        raise RuntimeError("No Telegram acknowledgement")
    return response["result"]["message_id"]


def save(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(path)


def publish(path, deliver):
    # logs/ is the existing persistent Compose volume. Retain the exact message
    # parts across retries, and advance only on Telegram acknowledgement.
    state = json.loads(path.read_text()) if path.exists() else {}
    hour = int(time.time() // 3600)
    if state.get("hour") == hour and state.get("sent") == state.get("season"):
        return
    if not state.get("pending") or hour != state.get("hour"):
        result = report(state.get("sent", 0))
        if not result or int(time.time() // 3600) != hour:
            return
        season, parts = result
        state.update(season=season, hour=hour, pending=parts)
        save(path, state)
    while state["pending"]:
        mid = deliver(state["pending"][0])
        state["pending"].pop(0)
        state["message_id"] = mid
        if not state["pending"]:
            state["sent"] = state["season"]
        save(path, state)
        logging.info("Telegram acknowledged Season %s, message %s", state["season"], mid)
        if state["pending"]:
            time.sleep(2)


def main():
    if os.getenv("DRY_RUN"):
        for body in report()[1]:
            print(body)
        return

    production = os.getenv("IS_PROD", "false").lower() == "true"
    chat = BS_TELE_CHAT_ID_SEASONS if production else BS_TELE_CHAT_ID_STAGING
    token = os.environ["TELEGRAM_BS_BOT_TOKEN"]
    path = Path("logs") / ("pinto-seasons-prod.json" if production else "pinto-seasons-dev.json")
    path.parent.mkdir(exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        delay = 15
        while True:
            try:
                publish(path, lambda body: send(token, chat, body))
                delay = 15
                # Recheck during the Sunrise window if the chain has not advanced.
                elapsed = time.time() % 3600
                state = json.loads(path.read_text()) if path.exists() else {}
                if state.get("hour") == time.time() // 3600 and state.get("sent") == state.get("season"):
                    time.sleep(3600 - elapsed + 25)
                else:
                    time.sleep(30)
            except Exception as error:
                detail = str(error) if isinstance(error, RuntimeError) else type(error).__name__
                logging.error("Season delivery failed (%s). Retrying in %ss", detail, delay)
                time.sleep(delay)
                delay = min(delay * 2, 180)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="Pinto Seasons %(asctime)s %(levelname)s %(message)s")
    main()
