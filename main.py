from __future__ import annotations

import sys

from sonwav.config import setup_logging
from sonwav.fonts import install_bundled_font


def main() -> int:
    setup_logging()
    # Fontconfig must be configured before GTK/Pango creates its font map.
    install_bundled_font()

    from sonwav.app import SonWavApplication

    app = SonWavApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
