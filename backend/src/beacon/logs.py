"""One logging setup for both processes (the app and the worker)."""

import logging

from beacon.config import Settings

FORMAT = "%(levelname)s %(name)s: %(message)s"


def configure(settings: Settings) -> None:
    # basicConfig does nothing if the root logger already has a handler (a
    # second create_app in one test process, say), so calling it twice is safe.
    logging.basicConfig(level=settings.log_level, format=FORMAT)
