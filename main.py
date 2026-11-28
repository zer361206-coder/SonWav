from __future__ import annotations

import sys

from sonwav.app import SonWavApplication
from sonwav.config import setup_logging


def main() -> int:
    setup_logging()
    app = SonWavApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
