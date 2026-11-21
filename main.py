"""Avvio della dashboard locale dal terminale.

Esempi:
    python main.py
    python main.py --port 9000 --no-browser
"""

from __future__ import annotations

import sys

from scripts.dashboard import main as dashboard_main

if __name__ == "__main__":
    sys.exit(dashboard_main())
