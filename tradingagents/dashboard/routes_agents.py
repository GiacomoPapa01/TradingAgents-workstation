"""The optional, pay-per-use LLM analyses (moved from the old single-page server).

Starting an analysis spends money and needs the provider's API key; reading
the archive of past analyses is free and works without one.
"""

from __future__ import annotations

import re
from typing import Any

from tradingagents.backtest_report import md_to_html
from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import HttpError, Request, Response, Router, json_response
from tradingagents.dashboard.service import (
    REPORT_LABELS,
    STAGES,
    AnalysisRecord,
    AnalysisStore,
    settings_for,
)

_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-]+")


def record_payload(record: AnalysisRecord) -> dict[str, Any]:
    """An analysis for the page: the record, its reports as HTML, labels and stages."""
    data = record.to_dict()
    data["html"] = {k: md_to_html(v) for k, v in record.reports.items()}
    data["labels"] = REPORT_LABELS
    data["stages"] = list(STAGES)
    return data


def report_markdown(record: AnalysisRecord) -> str:
    """The complete analysis as one markdown document."""
    lines = [
        f"# {record.ticker} - analisi TradingAgents del {record.date}",
        "",
        f"Rating: {record.rating or 'n/d'}  |  profilo: {record.profile}  |  "
        f"costo API: {'n/d' if record.cost_usd is None else f'${record.cost_usd:.2f}'}  |  "
        f"durata: {record.seconds:.0f}s",
        "",
    ]
    if record.position_text:
        lines += ["## Posizione comunicata agli agenti", "", record.position_text, ""]
    for key, label in REPORT_LABELS.items():
        text = record.reports.get(key)
        if text:
            lines += [f"## {label}", "", text, ""]
    return "\n".join(lines)


def _amount(data: dict[str, Any], key: str, label: str) -> float | None:
    value = data.get(key)
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError(f"Il campo {label} deve essere un numero.")
    try:
        out = float(str(value).replace(",", ".")) if isinstance(value, str) else float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Il campo {label} deve essere un numero.") from exc
    if out != out or out in (float("inf"), float("-inf")):
        raise ValueError(f"Il campo {label} deve essere un numero.")
    if out < 0:
        raise ValueError(f"Il campo {label} non può essere negativo.")
    return out


def register(router: Router, ws: Workspace) -> None:
    """Add the agents' routes to ``router``."""

    def _record(analysis_id: str) -> AnalysisRecord:
        if not AnalysisStore.valid_id(analysis_id):
            raise HttpError(404, "Analisi non trovata.", "not_found")
        record = ws.agents(require_key=False).get(analysis_id)
        if record is None:
            raise HttpError(404, "Analisi non trovata.", "not_found")
        return record

    def settings(req: Request) -> dict[str, Any]:
        """Fornitore, profili con il costo stimato e disponibilità delle analisi con gli agenti."""
        status = ws.agents_status()
        out = settings_for(ws.config, ws.dirs["dashboard"])
        out.update(available=status["available"], reason=status["reason"],
                   api_key_present=status["available"], api_key_env=status["key_env"])
        return out

    def start(req: Request) -> Any:
        """Avvia un'analisi con gli agenti (costa denaro: richiede la chiave del fornitore)."""
        data = req.json()
        service = ws.agents()
        try:
            record = service.start_analysis(
                str(data.get("ticker") or ""),
                profile=(str(data["profile"]) if data.get("profile") else None),
                shares=_amount(data, "shares", "quote possedute (shares)"),
                avg_price=_amount(data, "avg_price", "prezzo medio (avg_price)"),
                note=str(data.get("note") or "")[:1000],
            )
        except RuntimeError as exc:
            raise HttpError(409, str(exc), "busy") from exc
        return json_response(record_payload(record), 202)

    def get(req: Request) -> dict[str, Any]:
        """Un'analisi con i rapporti degli agenti in HTML e lo stato di avanzamento."""
        return record_payload(_record(req.params["id"]))

    def report(req: Request) -> Response:
        """Il rapporto completo di un'analisi come file markdown da scaricare."""
        record = _record(req.params["id"])
        name = _FILENAME_RE.sub("_", record.id) or "analisi"
        return Response(
            status=200, body=report_markdown(record).encode("utf-8"),
            content_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}.md"'},
        )

    def history(req: Request) -> dict[str, Any]:
        """Le analisi passate di un ticker con il loro esito misurato."""
        service = ws.agents(require_key=False)
        ticker = service.normalise_ticker(req.arg("ticker", ""))
        return {"ticker": ticker, "analyses": service.history(ticker)}

    def recent(req: Request) -> dict[str, Any]:
        """Le analisi più recenti di tutti i ticker."""
        limit = req.arg("limit", 12, cast=int)
        if not 1 <= limit <= 100:
            raise ValueError("Il parametro limit deve essere tra 1 e 100.")
        return {"analyses": ws.agents(require_key=False).recent(limit)}

    router.add("GET", "/api/agents/settings", settings)
    router.add("POST", "/api/agents/analyses", start)
    router.add("GET", "/api/agents/analyses/{id}", get)
    router.add("GET", "/api/agents/analyses/{id}/report.md", report)
    router.add("GET", "/api/agents/history", history)
    router.add("GET", "/api/agents/recent", recent)
