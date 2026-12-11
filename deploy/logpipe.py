"""Copy stdin to a size-capped, rotating log file.

Used by macos-run.sh so a launchd service does not grow one log file forever:
each file is capped at 10 MB and five old files are kept.
"""

import logging
import sys
from logging.handlers import RotatingFileHandler

MAX_BYTES = 10 * 1024 * 1024
BACKUPS = 5


def main(path):
    handler = RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    log = logging.getLogger("logpipe")
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    sys.stdin.reconfigure(errors="replace")
    for line in sys.stdin:
        log.info(line.rstrip("\n"))


if __name__ == "__main__":
    main(sys.argv[1])
