"""Runtime setup shared by every Yahoo Finance integration."""

import os
from pathlib import Path


def configure_yfinance_cache() -> Path:
    """Put yfinance's SQLite caches in a directory the application can write.

    yfinance stores cookies and timezone data in SQLite.  Its platform default
    can be unavailable in sandboxed or service accounts, which makes even a
    read-only market request fail before it reaches Yahoo.  An explicit
    location also makes the deployment requirement visible and configurable.
    """
    configured = os.environ.get("TRADINGAGENTS_YFINANCE_CACHE_DIR")
    cache_dir = Path(configured) if configured else Path.cwd() / ".tradingagents" / "yfinance"
    cache_dir.mkdir(parents=True, exist_ok=True)

    import yfinance as yf

    yf.set_tz_cache_location(str(cache_dir))
    return cache_dir
