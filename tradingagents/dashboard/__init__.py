"""Local investment workstation in the browser: free quantitative pages, the
optional LLM agents and, when configured, the eToro order desk.

* :mod:`tradingagents.dashboard.http` - request, response, router, error mapping.
* :mod:`tradingagents.dashboard.jobs` - background computations polled by the page.
* :mod:`tradingagents.dashboard.app` - the :class:`Workspace` every route uses and
  :func:`build_router`, which loads every ``routes_*`` module that exists.
* :mod:`tradingagents.dashboard.server` - the loopback-only HTTP server, its
  request guard and the static files.
* :mod:`tradingagents.dashboard.snapshot` - the instant, model-free snapshot.
* :mod:`tradingagents.dashboard.service` - the pay-per-use agent analyses, a JSON
  archive per ticker and a shared memory log.
"""
