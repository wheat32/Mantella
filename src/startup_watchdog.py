"""Tells the user what Mantella is busy with when starting up takes unusually long."""
import logging
import sys
import threading
import traceback

logger = logging.getLogger("Mantella")

# How long a start may take before it is reported, and how often it is reported after that
SLOW_START_SECONDS = 15.0
# How many of the innermost function calls are shown
SHOWN_CALLS = 8


class StartupWatchdog:
    def __init__(self, slow_start_seconds: float = SLOW_START_SECONDS) -> None:
        self.__slow_start_seconds = slow_start_seconds
        self.__finished = threading.Event()
        self.__watched_thread_id: int | None = None
        self.__thread: threading.Thread | None = None

    def start(self) -> None:
        """Watches the thread this is called from until stop() is called"""
        if self.__thread is not None:
            return
        self.__watched_thread_id = threading.get_ident()
        self.__thread = threading.Thread(target=self.__watch, name='startup-watchdog', daemon=True)
        self.__thread.start()

    def stop(self) -> None:
        self.__finished.set()

    def __watch(self) -> None:
        waited = 0.0
        while not self.__finished.wait(self.__slow_start_seconds):
            waited += self.__slow_start_seconds
            try:
                logger.info(f'Mantella has been starting for {round(waited)} seconds. It is currently busy with:\n{self.describe_thread(self.__watched_thread_id)}')
            except Exception as e:
                logger.debug(f'Could not report what startup is busy with: {e}')

    @staticmethod
    def describe_thread(thread_id: int | None) -> str:
        """The innermost function calls of a thread, outermost first, one per line"""
        frame = sys._current_frames().get(thread_id) if thread_id is not None else None
        if frame is None:
            return '  (unknown)'
        calls = traceback.extract_stack(frame)[-SHOWN_CALLS:]
        return '\n'.join(f'  {call.name} ({call.filename}:{call.lineno})' for call in calls)


_watchdog = StartupWatchdog()

def get_startup_watchdog() -> StartupWatchdog:
    return _watchdog
