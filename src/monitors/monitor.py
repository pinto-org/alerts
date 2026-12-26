from abc import abstractmethod
import asyncio.exceptions
import os
import traceback

from bots.util import *

def exception_location(e):
    """
    Describe an exception by its type and the last line of our own code that it passed through. The message of
    the exception is left out as it can contain the RPC url, and errors are sent to a Discord channel.
    """
    frames = [f for f in traceback.extract_tb(e.__traceback__) if f"{os.sep}site-packages{os.sep}" not in f.filename]
    if not frames:
        return type(e).__name__
    return f"{type(e).__name__} at {os.path.basename(frames[-1].filename)}:{frames[-1].lineno} in {frames[-1].name}"

class Monitor:
    """Base class for monitors. Do not use directly.

    Args:
        name: simple human readable name string to use for logging.
        message_function: fun(str) style function to send application messages.
        query_rate: int representing rate monitored data should be queried (in seconds).
        prod: bool indicating if this is a production instance or not.
    """

    def __init__(self, name, message_function, query_rate, prod=False, dry_run=None):
        self.name = name
        self.message_function = message_function
        self.query_rate = query_rate
        self.prod = prod
        self._dry_run = dry_run
        self.last_check_time = 0
        # Time to wait before restarting monitor after an unhandled exception. Exponential backoff.
        self.monitor_reset_delay = RESET_MONITOR_DELAY_INIT
        self._thread_active = False
        self._thread_started = False
        self._thread_wrapper = threading.Thread(target=self._thread_wrapper_method)
        self._web3 = get_web3_instance()

    @abstractmethod
    def _monitor_method(self):
        pass

    def start(self):
        logging.info(f"Starting {self.name} monitoring thread{' (with simulated data)' if self._dry_run else ''}...")
        self._thread_active = True
        self._thread_started = True
        self._thread_wrapper.start()

    def stop(self):
        logging.info(f"Stopping {self.name} monitoring thread...")
        if not self.prod and self.message_function is not None:
            self.message_function(f"{self.name} monitoring stopped.")
        self._thread_active = False
        if self._thread_started:
            self._thread_wrapper.join(3 * self.query_rate if self.query_rate else 3)

    def _thread_wrapper_method(self):
        """
        If an unhandled exception occurred in the monitor and it is killed, log the exception here
        and restart the monitor.
        """
        retry_time = 0
        while self._thread_active:
            if time.time() < retry_time:
                logging.info(
                    f"Waiting {retry_time - time.time()} more seconds before restarting "
                    f"monitor on {self.name} thread."
                )
                time.sleep(1)
                continue
            logging.info(f"Starting monitor on {self.name} thread.")
            try:
                self._web3 = get_web3_instance()
                self._monitor_method()
            # Websocket disconnects are expected occasionally.
            except websockets.exceptions.ConnectionClosedError as e:
                logging.error(f"Websocket connection closed error\n{e}\n**restarting the monitor**")
                logging.warning(e, exc_info=True)
            # Timeouts on data access are expected occasionally.
            except asyncio.exceptions.TimeoutError as e:
                logging.error(f"Asyncio timeout error:\n{e}\n**restarting the monitor**")
                logging.warning(e, exc_info=True)
            except Exception as e:
                logging.error(
                    f"Unhandled exception in the {self.name} thread: {exception_location(e)}"
                    f"\n**restarting the monitor**."
                )
                logging.warning(e, exc_info=True)
            # Reset the restart delay after a stretch of successful running.
            if time.time() > retry_time + 3600:
                self.monitor_reset_delay = RESET_MONITOR_DELAY_INIT
            elif self.monitor_reset_delay < 120:
                self.monitor_reset_delay += RESET_MONITOR_DELAY_INIT
            retry_time = time.time() + self.monitor_reset_delay
        logging.warning("Thread wrapper returned.")
