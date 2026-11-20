"""Render a backtest output directory as a self-contained HTML report.

The page is written for the person who ran the backtest: it explains how the
run was set up, which look-ahead guards were active, how the portfolio did
against buy-and-hold after broker fees and the LLM bill, and then lets the
reader walk the portfolio decision by decision, with every agent's text one
click away.

Everything is inlined (CSS, SVG charts, data) so the file can be published or
mailed as a single page. The layout stays readable at phone width.
"""

from __future__ import annotations

import html
import json
import math
import os
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from tradingagents.backtest import (
    DEFAULT_CAPITAL_USD,
    RATING_TO_POSITION,
    RATING_TO_WEIGHT,
    SimulationResult,
    TradingCosts,
    api_cost_usd,
    evaluate,
    load_prices,
    read_decisions,
    read_run_meta,
)

RATING_ORDER = ("Buy", "Overweight", "Hold", "Underweight", "Sell")
RATING_IT = {
    "Buy": "Compra", "Overweight": "Sovrappesa", "Hold": "Mantieni",
    "Underweight": "Sottopesa", "Sell": "Vendi",
}
RATING_LETTER = {"Buy": "B", "Overweight": "O", "Hold": "H", "Underweight": "U", "Sell": "S"}

MONTHS_IT = [
    "gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic",
]

STATE_FIELDS = {
    "final_trade_decision": "Decisione del Portfolio Manager",
    "investment_plan": "Piano del Research Manager",
    "trader_investment_decision": "Proposta del Trader",
    "market_report": "Analista tecnico",
    "fundamentals_report": "Analista fondamentale",
    "news_report": "Analista news e macro",
    "sentiment_report": "Analista sentiment",
}


# ---------------------------------------------------------------------------
# Data collection
# ---------------------------------------------------------------------------


def state_path(out_dir: str | os.PathLike, ticker: str, date: str) -> Path:
    return (
        Path(out_dir) / "logs" / ticker / "TradingAgentsStrategy_logs"
        / f"full_states_log_{date}.json"
    )


def load_state(out_dir: str | os.PathLike, ticker: str, date: str) -> dict[str, str]:
    """The texts of one run (empty strings when the log is missing)."""
    path = state_path(out_dir, ticker, date)
    if not path.exists():
        return dict.fromkeys(STATE_FIELDS, "")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {key: str(raw.get(key) or "") for key in STATE_FIELDS}


_FIELD_RE = re.compile(r"\*\*([^*\n]{2,40})\*\*\s*:\s*")


def parse_fields(markdown: str) -> dict[str, str]:
    """Split a ``**Label**: text`` markdown block into an ordered label -> text map."""
    fields: dict[str, str] = {}
    matches = list(_FIELD_RE.finditer(markdown))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(markdown)
        fields[match.group(1).strip()] = markdown[match.end():end].strip()
    return fields


def memory_entries(out_dir: str | os.PathLike) -> dict[tuple[str, str], dict]:
    """(date, ticker) -> memory-log entry, with realised return and reflection when resolved."""
    from tradingagents.agents.utils.memory import TradingMemoryLog

    log = TradingMemoryLog({"memory_log_path": str(Path(out_dir) / "memory.md")})
    return {(e["date"], e["ticker"]): e for e in log.load_entries()}


def _close_after(px: pd.Series, date: str) -> tuple[str, float] | None:
    """First close strictly after ``date`` (next-close execution)."""
    after = px.loc[px.index > pd.Timestamp(date)]
    if after.empty:
        return None
    return after.index[0].strftime("%Y-%m-%d"), float(after.iloc[0])


def _close_on_or_before(px: pd.Series, date: str) -> float | None:
    before = px.loc[px.index <= pd.Timestamp(date)]
    return None if before.empty else float(before.iloc[-1])


def collect(
    out_dir: str | os.PathLike,
    *,
    capital: float = DEFAULT_CAPITAL_USD,
    costs: TradingCosts | None = None,
    etfs: Sequence[str] = (),
    expected_runs: int | None = None,
    prices_loader: Callable[[Sequence[str], str, str], pd.DataFrame] = load_prices,
    end: str | None = None,
    models: str = "",
) -> dict[str, Any]:
    """Gather everything the page needs from ``out_dir``."""
    out = Path(out_dir)
    costs = costs or TradingCosts()
    decisions = read_decisions(out)
    ok = decisions[decisions["status"] == "ok"].drop_duplicates(
        subset=["ticker", "date"], keep="last"
    )
    if ok.empty:
        raise ValueError(f"no successful decisions in {out}")
    ok = ok.sort_values(["date", "ticker"]).reset_index(drop=True)

    tickers = sorted(ok["ticker"].unique())
    dates = sorted(ok["date"].unique())
    start = (pd.Timestamp(dates[0]) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    end = end or (pd.Timestamp.today() + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    prices = prices_loader(tickers, start, end)
    results = evaluate(
        out, prices_loader=lambda t, s, e: prices, end=end,
        capital=capital, costs=costs, etfs=etfs,
    )

    meta = read_run_meta(out)
    aware = "initial_position" in meta
    weights = meta.get("weights") or (RATING_TO_WEIGHT if aware else RATING_TO_POSITION)

    memory = memory_entries(out)
    trail: list[dict[str, Any]] = []
    for row in ok.itertuples():
        ticker, date = row.ticker, row.date
        state = load_state(out, ticker, date)
        px = prices[ticker].dropna() if ticker in prices.columns else pd.Series(dtype=float)
        later = [d for d in ok.loc[ok["ticker"] == ticker, "date"] if d > date]
        entry = _close_after(px, date) if not px.empty else None
        exit_ = _close_after(px, later[0]) if (later and not px.empty) else (
            (px.index[-1].strftime("%Y-%m-%d"), float(px.iloc[-1])) if not px.empty else None
        )
        hold_return = (exit_[1] / entry[1] - 1) if entry and exit_ else None
        pm = parse_fields(state["final_trade_decision"])
        trader = parse_fields(state["trader_investment_decision"])
        plan = parse_fields(state["investment_plan"])
        mem = memory.get((date, ticker), {})
        trail.append({
            "ticker": ticker,
            "date": date,
            "rating": row.rating,
            "position": weights.get(row.rating),
            "position_label": position_label(weights.get(row.rating), aware),
            "close_on_date": _close_on_or_before(px, date) if not px.empty else None,
            "entry": entry,
            "exit": exit_,
            "hold_return": hold_return,
            "next_date": later[0] if later else None,
            "summary": pm.get("Executive Summary", ""),
            "thesis": pm.get("Investment Thesis", ""),
            "price_target": pm.get("Price Target", ""),
            "horizon": pm.get("Time Horizon", ""),
            "trader_action": trader.get("Action", ""),
            "trader_reasoning": trader.get("Reasoning", ""),
            "plan_recommendation": plan.get("Recommendation", ""),
            "realised": None if mem.get("pending", True) else {
                "raw": mem.get("raw"), "alpha": mem.get("alpha"),
                "holding": mem.get("holding"), "reflection": mem.get("reflection", ""),
            },
            "cost_usd": float(row.cost_usd) if row.cost_usd else None,
            "tokens_in": int(row.tokens_in or 0),
            "tokens_out": int(row.tokens_out or 0),
            "seconds": float(row.seconds or 0),
            "state": state,
        })

    return {
        "out_dir": str(out),
        "capital": capital,
        "costs": costs,
        "etfs": sorted({t.upper() for t in etfs}),
        "models": models or ";".join(sorted(set(";".join(ok["models"]).split(";")) - {""})),
        "decisions": decisions,
        "ok": ok,
        "tickers": tickers,
        "dates": dates,
        "expected_runs": expected_runs,
        "api_cost": api_cost_usd(decisions),
        "results": results,
        "execution": "weights" if aware else "binary",
        "initial_position": float(meta["initial_position"]) if aware else None,
        "weights": dict(weights),
        "memory_days": int(meta.get("memory_holding_days") or 5),
        "trail": trail,
        "price_end": prices.index[-1].strftime("%Y-%m-%d") if len(prices.index) else end,
    }


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def fmt_usd(x: float | None) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/d"
    return f"${x:,.2f}"


def fmt_pct(x: float | None, signed: bool = True) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/d"
    return f"{x * 100:+.1f}%" if signed else f"{x * 100:.1f}%"


def fmt_date(iso: str) -> str:
    ts = pd.Timestamp(iso)
    return f"{ts.day} {MONTHS_IT[ts.month - 1]} {ts.year}"


def fmt_date_short(iso: str) -> str:
    ts = pd.Timestamp(iso)
    return f"{ts.day} {MONTHS_IT[ts.month - 1]}"


_INLINE_BOLD = re.compile(r"\*\*(.+?)\*\*")
_INLINE_CODE = re.compile(r"`([^`]+)`")


def _inline(text: str) -> str:
    out = esc(text)
    out = _INLINE_BOLD.sub(r"<strong>\1</strong>", out)
    out = _INLINE_CODE.sub(r"<code>\1</code>", out)
    return out


def md_to_html(markdown: str) -> str:
    """A small markdown subset (headings, bullets, numbered lists, pipe tables,
    bold, code, rules, paragraphs), HTML-escaped, for the agents' reports."""
    lines = markdown.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    para: list[str] = []
    list_tag: str | None = None
    table: list[list[str]] = []

    def flush_para() -> None:
        if para:
            out.append(f"<p>{_inline(' '.join(para))}</p>")
            para.clear()

    def flush_list() -> None:
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = None

    def flush_table() -> None:
        if not table:
            return
        head, *body = table
        rows = ["<tr>" + "".join(f"<th>{_inline(c)}</th>" for c in head) + "</tr>"]
        rows += [
            "<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in body
        ]
        out.append('<div class="tablewrap"><table class="md">' + "".join(rows) + "</table></div>")
        table.clear()

    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            flush_para()
            flush_list()
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                continue
            table.append(cells)
            continue
        flush_table()
        if not stripped:
            flush_para()
            flush_list()
            continue
        if re.fullmatch(r"-{3,}|\*{3,}", stripped):
            flush_para()
            flush_list()
            out.append("<hr>")
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            flush_para()
            flush_list()
            level = min(len(heading.group(1)) + 3, 6)
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            continue
        bullet = re.match(r"^[-*•]\s+(.*)$", stripped)
        numbered = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if bullet or numbered:
            flush_para()
            tag = "ul" if bullet else "ol"
            if list_tag != tag:
                flush_list()
                out.append(f"<{tag}>")
                list_tag = tag
            out.append(f"<li>{_inline((bullet or numbered).group(1))}</li>")
            continue
        if list_tag and line.startswith(("  ", "\t")):
            out[-1] = out[-1][:-5] + " " + _inline(stripped) + "</li>"
            continue
        flush_list()
        para.append(stripped)
    flush_para()
    flush_list()
    flush_table()
    return "\n".join(out)


def nice_ticks(lo: float, hi: float, count: int = 5) -> list[float]:
    """Round tick values covering [lo, hi]."""
    if hi <= lo:
        hi = lo + 1
    raw_step = (hi - lo) / max(count - 1, 1)
    magnitude = 10 ** math.floor(math.log10(raw_step))
    for mult in (1, 2, 2.5, 5, 10):
        step = mult * magnitude
        if step >= raw_step:
            break
    first = math.floor(lo / step) * step
    ticks = []
    value = first
    while value <= hi + step * 0.5:
        ticks.append(round(value, 10))
        value += step
    return ticks


# ---------------------------------------------------------------------------
# Charts (inline SVG)
# ---------------------------------------------------------------------------

def start_short(initial: float) -> str:
    """Italian label of a starting weight: in liquidità, investiti, al 50%."""
    if initial == 0:
        return "partenza in liquidità"
    if initial == 1:
        return "partenza investiti"
    return f"partenza al {round(float(initial) * 100)}%"


def start_label_it(initial: float) -> str:
    return "Strategia, " + start_short(initial)


def position_label(weight: float | None, aware: bool) -> str:
    """What a rating does to the sleeve, in words, for the decision cards."""
    if weight is None:
        return "non muove"
    if not aware:
        return "entra o resta investito" if weight else "esce o resta in liquidità"
    return f"porta la quota al {round(float(weight) * 100)}%"


def series_for(results: dict[float, SimulationResult]) -> list[tuple[str, str, str]]:
    """(key, label, colour) per line: one strategy line per start, then buy-and-hold."""
    palette = ["var(--s1)", "var(--s2)"]
    lines = [
        (f"s{i}", start_label_it(initial), palette[i % len(palette)])
        for i, initial in enumerate(sorted(results))
    ]
    lines.append(("hold", "Buy-and-hold", "var(--s-muted)"))
    return lines


def _method_paragraph(data: dict[str, Any], initial: float) -> str:
    common = (
        "L'ordine viene eseguito alla chiusura del primo giorno di borsa dopo la decisione. "
        "Il capitale è diviso in parti uguali una volta sola e non viene mai ribilanciato. "
        "Il confronto è con il buy-and-hold degli stessi titoli, comprati alla prima data e mai toccati."
    )
    if data.get("execution") != "weights":
        return (
            "<p>Il simulatore traduce il rating in una posizione per titolo: Compra e Sovrappesa entrano, "
            "Vendi e Sottopesa escono, Mantieni non muove nulla. " + common +
            ' "Partenza in liquidità" significa che ogni titolo parte in cassa e serve un Compra per '
            'entrare; "partenza investiti" significa che si parte già dentro e serve un Vendi per uscire.</p>'
        )
    weights = data["weights"]

    def pct(x: float | None) -> str:
        return "lascia il peso corrente" if x is None else f"{round(float(x) * 100)}%"

    rule = ", ".join(f"{RATING_IT[r]} {pct(weights.get(r))}" for r in RATING_ORDER)
    return (
        f"<p>Il simulatore traduce il rating in un peso obiettivo della quota di ogni titolo: {esc(rule)}. "
        "Ogni analisi riceve nel prompt la posizione corrente della quota e questa regola di esecuzione, "
        "quindi Mantieni e Sottopesa hanno un significato concreto invece di un portafoglio immaginato. "
        f"Ogni quota parte investita al {round(float(initial) * 100)}%; tra una decisione e l'altra il peso "
        "segue il prezzo senza ribilanciamenti e le commissioni si pagano sul controvalore scambiato. "
        + common + "</p>"
    )


def equity_chart(results: dict[float, SimulationResult], capital: float) -> tuple[str, str]:
    """Line chart of the value curves. Returns (svg+legend html, json data)."""
    series = series_for(results)
    starts = sorted(results)
    frame = pd.DataFrame({
        **{f"s{i}": results[initial].daily["strategy_value"] for i, initial in enumerate(starts)},
        "hold": results[starts[0]].daily["buy_hold_value"],
    }).sort_index().ffill()
    dates = [d.strftime("%Y-%m-%d") for d in frame.index]
    w, h = 880, 340
    ml, mr, mt, mb = 64, 24, 16, 36
    pw, ph = w - ml - mr, h - mt - mb
    lo = float(min(frame.min().min(), capital))
    hi = float(max(frame.max().max(), capital))
    pad = (hi - lo) * 0.08 or 1.0
    ticks = nice_ticks(lo - pad, hi + pad)
    y0, y1 = ticks[0], ticks[-1]
    n = len(frame)
    t0 = frame.index[0].value
    t1 = frame.index[-1].value if n > 1 else t0 + 1

    def x_of(ts: pd.Timestamp) -> float:
        return ml + (ts.value - t0) / (t1 - t0) * pw

    def y_of(v: float) -> float:
        return mt + (y1 - v) / (y1 - y0) * ph

    parts = [f'<svg class="chart" viewBox="0 0 {w} {h}" role="img" tabindex="0" '
             f'aria-label="Valore del portafoglio nel tempo" data-chart="equity">']
    for tick in ticks:
        y = y_of(tick)
        parts.append(f'<line class="grid" x1="{ml}" y1="{y:.1f}" x2="{w - mr}" y2="{y:.1f}"/>')
        parts.append(f'<text class="tick" x="{ml - 8}" y="{y + 4:.1f}" text-anchor="end">'
                     f'{tick:,.0f}</text>')
    # x ticks: first of each month present
    seen = set()
    for ts in frame.index:
        key = (ts.year, ts.month)
        if key in seen:
            continue
        seen.add(key)
        x = x_of(ts)
        parts.append(f'<text class="tick" x="{x:.1f}" y="{h - 12}" text-anchor="middle">'
                     f'{MONTHS_IT[ts.month - 1]}</text>')
    parts.append(f'<line class="axis" x1="{ml}" y1="{mt + ph}" x2="{w - mr}" y2="{mt + ph}"/>')
    cap_y = y_of(capital)
    parts.append(f'<line class="capital" x1="{ml}" y1="{cap_y:.1f}" x2="{w - mr}" y2="{cap_y:.1f}"/>')
    parts.append(f'<text class="tick" x="{w - mr}" y="{cap_y - 4:.1f}" text-anchor="end">capitale iniziale</text>')

    end_labels = []
    for key, _label, color in series:
        pts = [(x_of(ts), y_of(float(v))) for ts, v in frame[key].items()]
        d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        parts.append(f'<path class="line" d="{d}" style="stroke:{color}"/>')
        ex, ey = pts[-1]
        parts.append(f'<circle class="dot" cx="{ex:.1f}" cy="{ey:.1f}" r="4" style="fill:{color}"/>')
        end_labels.append((ey, fmt_usd(float(frame[key].iloc[-1])), ex))
    ys = sorted(y for y, _, _ in end_labels)
    if all(b - a >= 14 for a, b in zip(ys, ys[1:], strict=False)):
        for ey, text, ex in end_labels:
            parts.append(f'<text class="endlabel" x="{ex + 8:.1f}" y="{ey + 4:.1f}">{text}</text>')
    parts.append(f'<line class="crosshair" x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt + ph}" hidden/>')
    for key, _label, color in series:
        parts.append(f'<circle class="hoverdot" data-key="{key}" r="5" style="fill:{color}" hidden/>')
    parts.append(f'<rect class="hit" x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="transparent"/>')
    parts.append("</svg>")

    legend = '<ul class="legend">' + "".join(
        f'<li><span class="key" style="background:{color}"></span>{esc(label)}</li>'
        for _k, label, color in series
    ) + "</ul>"
    data = json.dumps({
        "dates": dates,
        "x": [round(x_of(ts), 1) for ts in frame.index],
        "series": {key: [round(float(v), 2) for v in frame[key]] for key, _, _ in series},
        "y": {key: [round(y_of(float(v)), 1) for v in frame[key]] for key, _, _ in series},
        "labels": {key: label for key, label, _ in series},
        "colors": {key: color[4:-1] for key, _, color in series},
        "plot": {"left": ml, "right": w - mr},
    })
    # table twin: weekly samples plus the last day
    rows = []
    for i, ts in enumerate(frame.index):
        if i % 5 == 0 or i == n - 1:
            rows.append(
                f"<tr><td>{esc(fmt_date(ts.strftime('%Y-%m-%d')))}</td>"
                + "".join(f"<td>{fmt_usd(float(frame[k].iloc[i]))}</td>" for k, _, _ in series)
                + "</tr>"
            )
    table = (
        '<details class="twin"><summary>Valori in tabella (campione settimanale)</summary>'
        '<div class="tablewrap"><table class="num"><thead><tr><th>Data</th>'
        + "".join(f"<th>{esc(label)}</th>" for _, label, _ in series)
        + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div></details>"
    )
    return legend + "\n".join(parts) + table, data


def ticker_bars(result: SimulationResult, label: str = "Strategia") -> str:
    """Grouped horizontal bars: strategy vs buy-and-hold return per ticker."""
    table = result.per_ticker.sort_values("strategy_return", ascending=False)
    names = list(table.index)
    vals_s = [float(v) for v in table["strategy_return"]]
    vals_h = [float(v) for v in table["buy_hold_return"]]
    lo = min(0.0, min(vals_s + vals_h))
    hi = max(0.0, max(vals_s + vals_h))
    span = (hi - lo) or 0.01
    lo -= span * 0.12
    hi += span * 0.12
    w = 880
    ml, mr, mt, mb = 70, 70, 8, 28
    group_h, bar_h, gap = 34, 12, 2
    h = mt + mb + group_h * len(names)
    pw = w - ml - mr

    def x_of(v: float) -> float:
        return ml + (v - lo) / (hi - lo) * pw

    parts = [f'<svg class="chart bars" viewBox="0 0 {w} {h}" role="img" '
             f'aria-label="Rendimento per titolo, strategia contro buy-and-hold">']
    for tick in nice_ticks(lo, hi, 6):
        if tick < lo or tick > hi:
            continue
        x = x_of(tick)
        parts.append(f'<line class="grid" x1="{x:.1f}" y1="{mt}" x2="{x:.1f}" y2="{h - mb}"/>')
        parts.append(f'<text class="tick" x="{x:.1f}" y="{h - 10}" text-anchor="middle">'
                     f'{tick * 100:+.0f}%</text>')
    x0 = x_of(0.0)
    parts.append(f'<line class="axis" x1="{x0:.1f}" y1="{mt}" x2="{x0:.1f}" y2="{h - mb}"/>')

    def bar(y: float, value: float, color: str, label: str, series: str) -> str:
        x1 = x_of(value)
        left, right = min(x0, x1), max(x0, x1)
        width = max(right - left, 0.5)
        r = min(4.0, width)
        if value >= 0:
            d = (f"M{left:.1f},{y:.1f} h{width - r:.1f} a{r},{r} 0 0 1 {r},{r} "
                 f"v{bar_h - 2 * r:.1f} a{r},{r} 0 0 1 -{r},{r} h-{width - r:.1f} z")
        else:
            d = (f"M{right:.1f},{y:.1f} h-{width - r:.1f} a{r},{r} 0 0 0 -{r},{r} "
                 f"v{bar_h - 2 * r:.1f} a{r},{r} 0 0 0 {r},{r} h{width - r:.1f} z")
        tip_x = right + 6 if value >= 0 else left - 6
        anchor = "start" if value >= 0 else "end"
        return (
            f'<g class="bar" tabindex="0" data-label="{esc(label)}" data-series="{esc(series)}" '
            f'data-value="{fmt_pct(value)}">'
            f'<rect class="hitbar" x="{ml}" y="{y - gap:.1f}" width="{pw}" height="{bar_h + 2 * gap}" '
            f'fill="transparent"/>'
            f'<path d="{d}" style="fill:{color}"/>'
            f'<text class="value" x="{tip_x:.1f}" y="{y + bar_h - 2:.1f}" text-anchor="{anchor}">'
            f'{fmt_pct(value)}</text></g>'
        )

    for i, name in enumerate(names):
        top = mt + i * group_h + 3
        parts.append(f'<text class="cat" x="{ml - 10}" y="{top + bar_h + 2:.1f}" text-anchor="end">'
                     f'{esc(name)}</text>')
        parts.append(bar(top, vals_s[i], "var(--s1)", name, "Strategia"))
        parts.append(bar(top + bar_h + gap, vals_h[i], "var(--s-muted)", name, "Buy-and-hold"))
    parts.append("</svg>")
    legend = (
        '<ul class="legend"><li><span class="key swatch" style="background:var(--s1)"></span>'
        f'{esc(label)}</li><li><span class="key swatch" '
        'style="background:var(--s-muted)"></span>Buy-and-hold</li></ul>'
    )
    return legend + "\n".join(parts)


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def _pill(rating: str) -> str:
    cls = rating.lower() if rating in RATING_ORDER else "unknown"
    return (f'<span class="pill r-{cls}"><span class="letter">{RATING_LETTER.get(rating, "?")}'
            f'</span>{esc(RATING_IT.get(rating, rating or "n/d"))}</span>')


def _stat(label: str, value: str, delta: str = "", tone: str = "") -> str:
    delta_html = f'<span class="delta {tone}">{delta}</span>' if delta else ""
    return (f'<div class="stat"><span class="label">{esc(label)}</span>'
            f'<span class="value">{value}</span>{delta_html}</div>')


def _tone(x: float | None) -> str:
    if x is None:
        return ""
    return "up" if x > 0 else "down" if x < 0 else ""


def _per_ticker_table(result: SimulationResult) -> str:
    rows = []
    for ticker, r in result.per_ticker.sort_values("strategy_return", ascending=False).iterrows():
        rows.append(
            f"<tr><td class=\"mono\">{esc(ticker)}</td><td>{esc(r['kind'])}</td>"
            f"<td class=\"{_tone(r['strategy_return'])}\">{fmt_pct(r['strategy_return'])}</td>"
            f"<td class=\"{_tone(r['buy_hold_return'])}\">{fmt_pct(r['buy_hold_return'])}</td>"
            f"<td>{fmt_pct(r['strategy_max_dd'])}</td><td>{fmt_pct(r['buy_hold_max_dd'])}</td>"
            f"<td>{int(r['trades'])}</td><td>{fmt_usd(r['fees_usd'])}</td>"
            f"<td>{fmt_pct(r['time_invested'], signed=False)}</td></tr>"
        )
    return (
        '<div class="tablewrap"><table class="num"><thead><tr><th>Titolo</th><th>Tipo</th>'
        '<th>Strategia</th><th>Buy-and-hold</th><th>Max drawdown strat.</th>'
        '<th>Max drawdown B&amp;H</th><th>Ordini</th><th>Commissioni</th><th>Tempo investito</th>'
        '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>"
    )


def _matrix(data: dict[str, Any]) -> str:
    by_key = {(t["ticker"], t["date"]): t for t in data["trail"]}
    head = "".join(
        f'<th><span class="vdate">{esc(fmt_date_short(d))}</span></th>' for d in data["dates"]
    )
    rows = []
    for ticker in data["tickers"]:
        cells = []
        for date in data["dates"]:
            t = by_key.get((ticker, date))
            if not t:
                cells.append('<td class="cell empty" title="non analizzato">·</td>')
                continue
            cls = t["rating"].lower() if t["rating"] in RATING_ORDER else "unknown"
            cells.append(
                f'<td><a class="cell r-{cls}" href="#d-{esc(ticker)}-{esc(date)}" '
                f'title="{esc(ticker)} {esc(fmt_date(date))}: {esc(RATING_IT.get(t["rating"], t["rating"]))}">'
                f'{RATING_LETTER.get(t["rating"], "?")}</a></td>'
            )
        rows.append(f'<tr><th class="mono">{esc(ticker)}</th>{"".join(cells)}</tr>')
    legend = '<ul class="legend">' + "".join(
        f'<li>{_pill(r)}</li>' for r in RATING_ORDER
    ) + "</ul>"
    return (legend + '<div class="tablewrap"><table class="matrix"><thead><tr><th></th>'
            + head + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def _card(t: dict[str, Any]) -> str:
    cid = f"d-{t['ticker']}-{t['date']}"
    meta = []
    if t["close_on_date"] is not None:
        meta.append(f"Chiusura del giorno {fmt_usd(t['close_on_date'])}")
    if t["entry"]:
        meta.append(f"Esecuzione {fmt_date_short(t['entry'][0])} a {fmt_usd(t['entry'][1])}")
    if t["hold_return"] is not None:
        until = fmt_date_short(t["next_date"]) if t["next_date"] else "fine periodo"
        meta.append(
            f'Fino alla decisione successiva ({until}): '
            f'<span class="{_tone(t["hold_return"])}">{fmt_pct(t["hold_return"])}</span>'
        )
    if t["realised"]:
        r = t["realised"]
        meta.append(
            f"Verifica a {esc(r['holding'] or '5d')}: {esc(r['raw'] or 'n/d')} "
            f"(alpha {esc(r['alpha'] or 'n/d')})"
        )
    action = t["trader_action"] or "n/d"
    plan = t["plan_recommendation"] or "n/d"
    position = t["position_label"]
    details = []
    if t["realised"] and t["realised"]["reflection"]:
        details.append(
            '<details><summary>Riflessione a posteriori (memoria dell\'agente)</summary>'
            f'<div class="prose">{md_to_html(t["realised"]["reflection"])}</div></details>'
        )
    for key, label in STATE_FIELDS.items():
        text = t["state"].get(key, "")
        if text:
            details.append(
                f'<details><summary>{esc(label)}</summary>'
                f'<div class="prose">{md_to_html(text)}</div></details>'
            )
    cost = f" · {fmt_usd(t['cost_usd'])} API" if t["cost_usd"] is not None else ""
    return (
        f'<article class="card" id="{esc(cid)}" data-ticker="{esc(t["ticker"])}" '
        f'data-rating="{esc(t["rating"])}">'
        f'<header><span class="ticker mono">{esc(t["ticker"])}</span>{_pill(t["rating"])}'
        f'<span class="pos">{esc(position)}</span></header>'
        f'<p class="summary">{_inline(t["summary"] or t["thesis"][:400] or "Testo della decisione non disponibile.")}</p>'
        f'<dl class="facts"><div><dt>Research Manager</dt><dd>{esc(plan)}</dd></div>'
        f'<div><dt>Trader</dt><dd>{esc(action)}</dd></div>'
        f'<div><dt>Target</dt><dd>{esc(t["price_target"] or "n/d")}</dd></div>'
        f'<div><dt>Orizzonte</dt><dd>{esc(t["horizon"] or "n/d")}</dd></div></dl>'
        f'<p class="meta">{" · ".join(meta) if meta else "Prezzi non disponibili"}'
        f'<span class="cost">{int(t["seconds"])}s · {t["tokens_in"]:,} / {t["tokens_out"]:,} token{cost}</span></p>'
        + "".join(details) + "</article>"
    )


def _decisions_table(decisions: pd.DataFrame) -> str:
    rows = []
    for r in decisions.itertuples():
        rows.append(
            f'<tr><td>{esc(r.date)}</td><td class="mono">{esc(r.ticker)}</td><td>{esc(r.rating)}</td>'
            f'<td>{esc(r.status)}</td><td>{esc(r.llm_calls)}</td><td>{esc(r.tokens_in)}</td>'
            f'<td>{esc(r.tokens_out)}</td><td>{esc(r.cost_usd)}</td><td>{esc(r.seconds)}</td>'
            f'<td class="err">{esc(r.error)}</td></tr>'
        )
    return (
        '<div class="tablewrap"><table class="num"><thead><tr><th>Data</th><th>Titolo</th>'
        '<th>Rating</th><th>Stato</th><th>Chiamate</th><th>Token in</th><th>Token out</th>'
        '<th>Costo $</th><th>Secondi</th><th>Errore</th></tr></thead><tbody>'
        + "".join(rows) + "</tbody></table></div>"
    )


def render(data: dict[str, Any]) -> str:
    """The whole page as HTML (no document skeleton: the publisher adds it)."""
    starts = sorted(data["results"])
    res_cash: SimulationResult = data["results"][starts[0]]
    res_inv: SimulationResult | None = data["results"][starts[1]] if len(starts) > 1 else None
    p = res_cash.portfolio
    q = res_inv.portfolio if res_inv else None
    first_start = start_short(starts[0])
    sleeve_note = f" ({first_start})" if q else ""
    method_html = _method_paragraph(data, starts[0])
    dd_html = f"Drawdown massimo: strategia {fmt_pct(p['strategy_max_dd'])}"
    if q:
        dd_html += f" ({first_start}), {fmt_pct(q['strategy_max_dd'])} ({start_short(starts[1])})"
    dd_html += f", buy-and-hold {fmt_pct(p['buy_hold_max_dd'])}."
    costs: TradingCosts = data["costs"]
    ok = data["ok"]
    n_ok = len(ok)
    n_err = int((data["decisions"]["status"] == "error").sum())
    counts = ok["rating"].value_counts()
    hold_share = counts.get("Hold", 0) / n_ok if n_ok else 0
    first, last = data["dates"][0], data["dates"][-1]
    chart_html, chart_json = equity_chart(data["results"], data["capital"])
    expected = data["expected_runs"]
    progress = ""
    if expected and n_ok < expected:
        progress = (
            f'<p class="banner">Backtest in corso: {n_ok} analisi su {expected} completate'
            + (f", {n_err} fallite" if n_err else "") + ". Le cifre si aggiornano a fine corsa.</p>"
        )

    by_date: dict[str, list[dict[str, Any]]] = {}
    for t in data["trail"]:
        by_date.setdefault(t["date"], []).append(t)
    trail_html = []
    for date in data["dates"]:
        items = by_date.get(date, [])
        n_moves = sum(1 for t in items if t["position"] is not None)
        trail_html.append(
            f'<section class="day" id="g-{esc(date)}"><h3>{esc(fmt_date(date))}'
            f'<span class="daymeta">{len(items)} decisioni, {n_moves} segnali di movimento</span></h3>'
            f'<div class="cards">{"".join(_card(t) for t in items)}</div></section>'
        )

    ticker_options = "".join(f'<option value="{esc(t)}">{esc(t)}</option>' for t in data["tickers"])
    rating_checks = "".join(
        f'<label><input type="checkbox" id="f-{r.lower()}" name="rating" value="{r}" checked> '
        f'{esc(RATING_IT[r])}</label>' for r in RATING_ORDER
    )
    rating_counts = ", ".join(
        f"{esc(RATING_IT[r])} {int(counts.get(r, 0))}" for r in RATING_ORDER if counts.get(r, 0)
    )
    etf_note = ", ".join(data["etfs"]) if data["etfs"] else "nessuno"

    return f"""<title>Portafoglio 2026 TradingAgents</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap">
<style>
/* Layout: one reading column (72ch) for prose, full width for charts and the decision grid. */
:root {{
  --bg: #f9f9f7; --surface: #fcfcfb; --fg: #0b0b0b; --fg-2: #52514e; --muted: #898781;
  --grid: #e1e0d9; --axis: #c3c2b7; --border: rgba(11,11,11,0.10);
  --s1: #2a78d6; --s2: #eb6834; --s-muted: #a3a29b;
  --up: #006300; --down: #b42318; --accent: #2a78d6;
  --r-buy-bg: #1c5cab; --r-buy-fg: #ffffff; --r-over-bg: #86b6ef; --r-over-fg: #0b0b0b;
  --r-hold-bg: #e6e5df; --r-hold-fg: #0b0b0b; --r-under-bg: #f3b4b4; --r-under-fg: #0b0b0b;
  --r-sell-bg: #c53030; --r-sell-fg: #ffffff;
  --font: "IBM Plex Sans", system-ui, -apple-system, "Segoe UI", sans-serif;
  --mono: "IBM Plex Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
}}
@media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) {{
  --bg: #0d0d0d; --surface: #1a1a19; --fg: #f0efec; --fg-2: #c3c2b7; --muted: #898781;
  --grid: #2c2c2a; --axis: #383835; --border: rgba(255,255,255,0.10);
  --s1: #3987e5; --s2: #d95926; --s-muted: #7a796f;
  --up: #0ca30c; --down: #e66767; --accent: #3987e5;
  --r-buy-bg: #3987e5; --r-buy-fg: #ffffff; --r-over-bg: #1c5cab; --r-over-fg: #ffffff;
  --r-hold-bg: #383835; --r-hold-fg: #f0efec; --r-under-bg: #7a2e2e; --r-under-fg: #f0efec;
  --r-sell-bg: #e66767; --r-sell-fg: #0b0b0b;
  color-scheme: dark;
}} }}
:root[data-theme="dark"] {{
  --bg: #0d0d0d; --surface: #1a1a19; --fg: #f0efec; --fg-2: #c3c2b7; --muted: #898781;
  --grid: #2c2c2a; --axis: #383835; --border: rgba(255,255,255,0.10);
  --s1: #3987e5; --s2: #d95926; --s-muted: #7a796f;
  --up: #0ca30c; --down: #e66767; --accent: #3987e5;
  --r-buy-bg: #3987e5; --r-buy-fg: #ffffff; --r-over-bg: #1c5cab; --r-over-fg: #ffffff;
  --r-hold-bg: #383835; --r-hold-fg: #f0efec; --r-under-bg: #7a2e2e; --r-under-fg: #f0efec;
  --r-sell-bg: #e66767; --r-sell-fg: #0b0b0b;
  color-scheme: dark;
}}
body {{ background: var(--bg); color: var(--fg); font-family: var(--font); font-size: 15px; line-height: 1.5;
  padding-block: 32px 64px; padding-left: max(16px, env(safe-area-inset-left, 0px));
  padding-right: max(16px, env(safe-area-inset-right, 0px)); }}
main {{ max-width: 1040px; margin: 0 auto; display: grid; gap: 40px; }}
h1, h2, h3 {{ text-wrap: balance; line-height: 1.2; margin: 0; }}
h1 {{ font-size: clamp(26px, 4vw, 36px); font-weight: 600; letter-spacing: -0.01em; }}
h2 {{ font-size: 22px; font-weight: 600; margin-bottom: 14px; }}
h3 {{ font-size: 17px; font-weight: 600; }}
.prose, .intro {{ max-width: 72ch; }}
.intro p, .prose p {{ margin: 0 0 10px; }}
.eyebrow {{ color: var(--fg-2); font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em; margin-bottom: 8px; }}
.mono {{ font-family: var(--mono); }}
.banner {{ background: var(--surface); border: 1px solid var(--border); border-left: 4px solid var(--s2); padding: 10px 14px; border-radius: 6px; margin: 14px 0 0; }}
.stats {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-top: 18px; }}
.stat {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; display: grid; gap: 2px; }}
.stat .label {{ font-size: 12px; color: var(--fg-2); }}
.stat .value {{ font-size: 24px; font-weight: 600; }}
.stat .delta {{ font-size: 13px; color: var(--fg-2); }}
.up {{ color: var(--up); }} .down {{ color: var(--down); }}
ul.facts-list {{ padding-left: 20px; margin: 0; }} ul.facts-list li {{ margin-bottom: 6px; }}
.chartbox {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 14px; position: relative; }}
.chart {{ width: 100%; height: auto; display: block; overflow: visible; }}
.chart .grid {{ stroke: var(--grid); stroke-width: 1; }} .chart .axis {{ stroke: var(--axis); stroke-width: 1; }}
.chart .capital {{ stroke: var(--axis); stroke-width: 1; stroke-dasharray: 2 3; }}
.chart .tick, .chart .cat, .chart .value, .chart .endlabel {{ fill: var(--muted); font-size: 11px; font-family: var(--font); font-variant-numeric: tabular-nums; }}
.chart .cat {{ fill: var(--fg); font-family: var(--mono); font-size: 12px; }}
.chart .value {{ fill: var(--fg-2); }} .chart .endlabel {{ fill: var(--fg); font-weight: 500; }}
.chart .line {{ fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }}
.chart .dot, .chart .hoverdot {{ stroke: var(--surface); stroke-width: 2; }}
.chart .crosshair {{ stroke: var(--fg-2); stroke-width: 1; }}
.chart:focus {{ outline: 2px solid var(--accent); outline-offset: 2px; }}
.bar {{ cursor: default; }} .bar:hover path, .bar:focus path {{ filter: brightness(1.15); }} .bar:focus {{ outline: none; }}
.legend {{ list-style: none; padding: 0; margin: 0 0 10px; display: flex; flex-wrap: wrap; gap: 6px 18px; font-size: 13px; color: var(--fg-2); }}
.legend li {{ display: flex; align-items: center; gap: 8px; }}
.legend .key {{ display: inline-block; width: 18px; height: 3px; border-radius: 2px; }} .legend .key.swatch {{ height: 10px; }}
.tooltip {{ position: absolute; pointer-events: none; background: var(--surface); color: var(--fg); border: 1px solid var(--border); border-radius: 6px; padding: 8px 10px; font-size: 12px; box-shadow: 0 4px 16px rgba(0,0,0,0.12); min-width: 160px; z-index: 5; }}
.tooltip .t {{ color: var(--fg-2); margin-bottom: 4px; }}
.tooltip .row {{ display: flex; align-items: center; gap: 8px; justify-content: space-between; }}
.tooltip .row .k {{ display: inline-block; width: 14px; height: 2px; border-radius: 1px; margin-right: 6px; }}
.tooltip .row b {{ font-variant-numeric: tabular-nums; }}
.tablewrap {{ overflow-x: auto; max-width: 100%; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
table.num td, table.num th {{ padding: 6px 10px; text-align: right; border-bottom: 1px solid var(--grid); white-space: nowrap; font-variant-numeric: tabular-nums; }}
table.num td:first-child, table.num th:first-child, table.num td:nth-child(2), table.num th:nth-child(2) {{ text-align: left; }}
table.num th {{ color: var(--fg-2); font-weight: 500; }} table.num td.err {{ white-space: normal; text-align: left; color: var(--down); font-size: 12px; }}
table.md td, table.md th {{ padding: 4px 8px; border-bottom: 1px solid var(--grid); text-align: left; vertical-align: top; }}
.twin {{ margin-top: 10px; }} .twin summary, details summary {{ cursor: pointer; color: var(--fg-2); font-size: 13px; }}
.matrix th, .matrix td {{ padding: 3px; text-align: center; }}
.matrix thead th {{ height: 56px; vertical-align: bottom; font-weight: 500; color: var(--fg-2); font-size: 11px; }}
.matrix .vdate {{ display: inline-block; writing-mode: vertical-rl; transform: rotate(180deg); }}
.matrix tbody th {{ text-align: left; padding-right: 10px; font-size: 13px; }}
.cell {{ display: inline-flex; width: 28px; height: 28px; align-items: center; justify-content: center; border-radius: 6px; font-family: var(--mono); font-size: 12px; font-weight: 500; text-decoration: none; }}
.cell.empty {{ color: var(--muted); }} a.cell:hover, a.cell:focus {{ outline: 2px solid var(--accent); outline-offset: 1px; }}
.r-buy {{ background: var(--r-buy-bg); color: var(--r-buy-fg); }} .r-overweight {{ background: var(--r-over-bg); color: var(--r-over-fg); }}
.r-hold {{ background: var(--r-hold-bg); color: var(--r-hold-fg); }} .r-underweight {{ background: var(--r-under-bg); color: var(--r-under-fg); }}
.r-sell {{ background: var(--r-sell-bg); color: var(--r-sell-fg); }} .r-unknown {{ background: var(--grid); color: var(--fg); }}
.pill {{ display: inline-flex; align-items: center; gap: 6px; border-radius: 999px; padding: 2px 10px 2px 4px; font-size: 12px; font-weight: 500; }}
.pill .letter {{ display: inline-flex; width: 18px; height: 18px; border-radius: 50%; align-items: center; justify-content: center; background: rgba(255,255,255,0.25); font-family: var(--mono); font-size: 11px; }}
.filters {{ display: flex; flex-wrap: wrap; gap: 10px 18px; align-items: center; margin-bottom: 18px; font-size: 13px; }}
.filters select {{ font: inherit; padding: 4px 8px; border-radius: 6px; border: 1px solid var(--axis); background: var(--surface); color: var(--fg); }}
.filters label {{ display: inline-flex; align-items: center; gap: 4px; }}
.day {{ margin-bottom: 26px; }} .day h3 {{ display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: baseline; margin-bottom: 10px; }}
.daymeta {{ font-size: 13px; font-weight: 400; color: var(--fg-2); }}
.cards {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 12px; }}
.card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; display: grid; gap: 8px; min-width: 0; align-content: start; }}
.card header {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
.card .ticker {{ font-weight: 600; font-size: 16px; }} .card .pos {{ color: var(--fg-2); font-size: 12px; margin-left: auto; }}
.card .summary {{ margin: 0; font-size: 14px; }}
.facts {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 12px; margin: 0; font-size: 12px; }}
.facts dt {{ color: var(--fg-2); }} .facts dd {{ margin: 0; font-weight: 500; }}
.card .meta {{ margin: 0; font-size: 12px; color: var(--fg-2); display: grid; gap: 2px; }}
.card .meta .cost {{ color: var(--muted); font-variant-numeric: tabular-nums; }}
.card details {{ border-top: 1px solid var(--grid); padding-top: 6px; }}
.card details .prose {{ font-size: 13px; margin-top: 6px; }}
.prose h4, .prose h5, .prose h6 {{ font-size: 13px; margin: 10px 0 4px; }}
.prose ul, .prose ol {{ padding-left: 18px; margin: 4px 0 8px; }}
.prose code {{ font-family: var(--mono); font-size: 12px; }}
.card[hidden] {{ display: none; }}
.fees {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px 24px; margin: 0; font-size: 14px; }}
.fees div {{ display: flex; justify-content: space-between; gap: 12px; border-bottom: 1px solid var(--grid); padding: 4px 0; }}
.fees dt {{ color: var(--fg-2); }} .fees dd {{ margin: 0; font-variant-numeric: tabular-nums; }}
.guard {{ display: grid; gap: 8px; padding: 0; margin: 0; list-style: none; max-width: 72ch; }}
.guard li {{ padding-left: 18px; position: relative; }} .guard li::before {{ content: ""; position: absolute; left: 0; top: 9px; width: 8px; height: 8px; border-radius: 50%; background: var(--accent); }}
footer {{ color: var(--muted); font-size: 12px; }}
@media (prefers-reduced-motion: no-preference) {{ .bar path {{ transition: filter 120ms; }} }}
@media (max-width: 520px) {{ .facts {{ grid-template-columns: 1fr; }} .stat .value {{ font-size: 20px; }} }}
</style>
<main>
<header class="intro">
  <p class="eyebrow">Backtest TradingAgents · {esc(fmt_date(first))} → {esc(fmt_date(last))}</p>
  <h1>Portafoglio 2026, decisione per decisione</h1>
  <p>Dieci strumenti analizzati ogni due settimane da un gruppo di agenti LLM (modelli {esc(data["models"] or "n/d")}).
  Le decisioni sono state eseguite su un conto simulato da {fmt_usd(data["capital"])} con le commissioni eToro,
  e il costo delle chiamate API è stato sottratto dal risultato. Prezzi aggiornati al {esc(fmt_date(data["price_end"]))}.</p>
  {progress}
  <div class="stats">
    {_stat(start_label_it(starts[0]), fmt_usd(p["strategy_value"]), fmt_pct(p["strategy_return"]) + " sul capitale", _tone(p["strategy_return"]))}
    {_stat(start_label_it(starts[1]), fmt_usd(q["strategy_value"]), fmt_pct(q["strategy_return"]) + " sul capitale", _tone(q["strategy_return"])) if q else ""}
    {_stat("Buy-and-hold sugli stessi titoli", fmt_usd(p["buy_hold_value"]), fmt_pct(p["buy_hold_return"]) + " sul capitale", _tone(p["buy_hold_return"]))}
    {_stat("Netto dopo il costo API", fmt_usd(p["net_value"]), f"API {fmt_usd(data['api_cost'])} su {n_ok} analisi", _tone(p["net_return"]))}
    {_stat("Commissioni broker pagate", fmt_usd(p["strategy_fees"]), f"{int(p['strategy_trades'])} ordini, più {fmt_usd(p['deposit_fee'])} di cambio")}
    {_stat("Decisioni Hold", fmt_pct(hold_share, signed=False), rating_counts)}
  </div>
</header>

<section>
  <h2>Come è stato fatto</h2>
  <div class="intro">
  <p>Per ogni data della griglia e per ogni titolo, quattro analisti (tecnico, fondamentale, news e macro, sentiment) scrivono un rapporto a partire dai dati disponibili a quella data. Un ricercatore rialzista e uno ribassista discutono i rapporti, il Research Manager sintetizza un piano, il Trader lo traduce in una proposta, tre analisti di rischio (aggressivo, conservativo, neutrale) la contestano e il Portfolio Manager decide con un rating a cinque livelli: Compra, Sovrappesa, Mantieni, Sottopesa, Vendi.</p>
  {method_html}
  </div>
  <h3 style="margin-top:18px">Protezioni contro il look-ahead</h3>
  <ul class="guard" style="margin-top:8px">
    <li>Prezzi e indicatori tecnici sono calcolati solo sulle barre fino alla data analizzata.</li>
    <li>Le news vengono filtrate sulla finestra che termina alla data analizzata; gli articoli senza data vengono scartati nelle date storiche.</li>
    <li>I bilanci sono filtrati per data di pubblicazione; i dati "istantanei" di yfinance (capitalizzazione, P/E, massimi a 52 settimane) vengono omessi nelle date storiche perché descrivono il presente.</li>
    <li>StockTwits, Reddit e Polymarket servono solo dati di oggi: nelle date storiche vengono saltati e l'agente lo vede scritto nel rapporto.</li>
    <li>I dati macro FRED sono richiesti con fine finestra alla data analizzata.</li>
    <li>La memoria dell'agente (decisioni passate e rendimenti realizzati a {data["memory_days"]} giorni di borsa) viene costruita percorrendo le date in ordine cronologico e non consulta mai prezzi successivi alla data analizzata, quindi contiene solo il passato.</li>
    <li>Limite non eliminabile: i modelli possono aver visto nel loro addestramento una parte del 2026. Le date più recenti sono le più pulite.</li>
  </ul>
</section>

<section>
  <h2>Andamento del portafoglio</h2>
  <div class="chartbox" id="equity">{chart_html}</div>
  <p class="intro" style="margin-top:12px">{dd_html} Uscire del tutto costerebbe altri {fmt_usd(p["exit_costs"])} tra prelievo e cambio.</p>
</section>

<section>
  <h2>Per titolo</h2>
  <p class="intro">Rendimento di ogni sleeve{esc(sleeve_note)} al netto delle commissioni, contro il buy-and-hold dello stesso titolo. ETF con commissione zero: {esc(etf_note)}.</p>
  <div class="chartbox" id="bars">{ticker_bars(res_cash, "Strategia" + sleeve_note)}</div>
  <div style="margin-top:12px">{_per_ticker_table(res_cash)}</div>
</section>

<section>
  <h2>La mappa delle decisioni</h2>
  <p class="intro">Una lettera per decisione: righe per titolo, colonne per data. Clicca una cella per andare alla scheda.</p>
  {_matrix(data)}
</section>

<section id="trail">
  <h2>Decisione per decisione</h2>
  <form class="filters" onsubmit="return false">
    <label for="f-ticker">Titolo <select id="f-ticker"><option value="">tutti</option>{ticker_options}</select></label>
    {rating_checks}
  </form>
  {"".join(trail_html)}
</section>

<section>
  <h2>Costi</h2>
  <dl class="fees">
    <div><dt>Chiamate API, totale</dt><dd>{fmt_usd(data["api_cost"])}</dd></div>
    <div><dt>Chiamate API, media per analisi</dt><dd>{fmt_usd(data["api_cost"] / n_ok if n_ok else 0)}</dd></div>
    <div><dt>Azioni (per ordine)</dt><dd>{fmt_usd(costs.stock_commission)}</dd></div>
    <div><dt>ETF (per ordine)</dt><dd>{fmt_usd(costs.etf_commission)}</dd></div>
    <div><dt>Crypto (per lato)</dt><dd>{fmt_pct(costs.crypto_fee_pct, signed=False)}</dd></div>
    <div><dt>Spread di mercato (per lato)</dt><dd>{costs.spread_pct * 100:.3f}%</dd></div>
    <div><dt>Cambio EUR/USD</dt><dd>{fmt_pct(costs.fx_fee_pct, signed=False)}</dd></div>
    <div><dt>Prelievo</dt><dd>{fmt_usd(costs.withdrawal_fee)}</dd></div>
  </dl>
  <details style="margin-top:14px"><summary>Tutte le analisi eseguite ({len(data["decisions"])} righe, {n_err} fallite)</summary>
  <div style="margin-top:8px">{_decisions_table(data["decisions"])}</div></details>
</section>

<footer>Generato da scripts/backtest_report.py da {esc(data["out_dir"])}. Strumento di ricerca: non è un consiglio di investimento.</footer>
</main>
<script id="equity-data" type="application/json">{chart_json}</script>
<script>
(function () {{
  function tooltipFor(box) {{
    var tip = box.querySelector('.tooltip');
    if (!tip) {{ tip = document.createElement('div'); tip.className = 'tooltip'; tip.hidden = true; box.appendChild(tip); }}
    return tip;
  }}
  function place(tip, box, clientX, clientY) {{
    var r = box.getBoundingClientRect();
    var x = clientX - r.left + 14, y = clientY - r.top + 14;
    if (x + tip.offsetWidth > r.width - 8) x = clientX - r.left - tip.offsetWidth - 14;
    if (y + tip.offsetHeight > r.height - 8) y = Math.max(8, clientY - r.top - tip.offsetHeight - 14);
    tip.style.left = x + 'px'; tip.style.top = y + 'px';
  }}
  function row(tip, color, label, value) {{
    var div = document.createElement('div'); div.className = 'row';
    var left = document.createElement('span');
    var key = document.createElement('span'); key.className = 'k'; key.style.background = color; left.appendChild(key);
    left.appendChild(document.createTextNode(label));
    var b = document.createElement('b'); b.textContent = value;
    div.appendChild(left); div.appendChild(b); tip.appendChild(div);
  }}
  // Equity line chart: crosshair snaps to the nearest date, tooltip lists every series.
  var dataEl = document.getElementById('equity-data');
  var box = document.getElementById('equity');
  if (dataEl && box) {{
    var data = JSON.parse(dataEl.textContent);
    var svg = box.querySelector('svg'), hit = svg.querySelector('.hit'), cross = svg.querySelector('.crosshair');
    var dots = {{}}; svg.querySelectorAll('.hoverdot').forEach(function (d) {{ dots[d.dataset.key] = d; }});
    var colors = {{}};
    Object.keys(data.colors).forEach(function (k) {{ colors[k] = getComputedStyle(document.documentElement).getPropertyValue(data.colors[k]); }});
    var tip = tooltipFor(box), current = -1;
    function show(i, clientX, clientY) {{
      current = i; var x = data.x[i];
      cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.hidden = false;
      tip.innerHTML = ''; var t = document.createElement('div'); t.className = 't'; t.textContent = data.dates[i]; tip.appendChild(t);
      Object.keys(data.series).forEach(function (k) {{
        dots[k].setAttribute('cx', x); dots[k].setAttribute('cy', data.y[k][i]); dots[k].hidden = false;
        row(tip, colors[k], data.labels[k], '$' + data.series[k][i].toLocaleString('en-US', {{minimumFractionDigits: 2, maximumFractionDigits: 2}}));
      }});
      tip.hidden = false;
      if (clientX === undefined) {{ var r = svg.getBoundingClientRect(); clientX = r.left + x * r.width / svg.viewBox.baseVal.width; clientY = r.top + r.height / 2; }}
      place(tip, box, clientX, clientY);
    }}
    function hide() {{ cross.hidden = true; tip.hidden = true; Object.keys(dots).forEach(function (k) {{ dots[k].hidden = true; }}); current = -1; }}
    hit.addEventListener('pointermove', function (ev) {{
      var r = svg.getBoundingClientRect(); var vx = (ev.clientX - r.left) * svg.viewBox.baseVal.width / r.width;
      var best = 0, dist = Infinity;
      for (var i = 0; i < data.x.length; i++) {{ var d = Math.abs(data.x[i] - vx); if (d < dist) {{ dist = d; best = i; }} }}
      show(best, ev.clientX, ev.clientY);
    }});
    hit.addEventListener('pointerleave', hide);
    svg.addEventListener('keydown', function (ev) {{
      if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') {{
        ev.preventDefault(); var i = current < 0 ? data.x.length - 1 : current + (ev.key === 'ArrowRight' ? 1 : -1);
        i = Math.max(0, Math.min(data.x.length - 1, i)); show(i);
      }} else if (ev.key === 'Escape') {{ hide(); }}
    }});
    svg.addEventListener('blur', hide);
  }}
  // Bars: each bar is its own hit target.
  var barsBox = document.getElementById('bars');
  if (barsBox) {{
    var btip = tooltipFor(barsBox);
    barsBox.querySelectorAll('.bar').forEach(function (g) {{
      function open(ev) {{
        btip.innerHTML = ''; var t = document.createElement('div'); t.className = 't'; t.textContent = g.dataset.label; btip.appendChild(t);
        var color = g.querySelector('path').style.fill;
        row(btip, color, g.dataset.series, g.dataset.value); btip.hidden = false;
        var r = g.getBoundingClientRect();
        place(btip, barsBox, ev && ev.clientX !== undefined ? ev.clientX : r.right, ev && ev.clientY !== undefined ? ev.clientY : r.top);
      }}
      g.addEventListener('pointermove', open); g.addEventListener('focus', open);
      g.addEventListener('pointerleave', function () {{ btip.hidden = true; }});
      g.addEventListener('blur', function () {{ btip.hidden = true; }});
    }});
  }}
  // Filters scope the decision cards.
  var select = document.getElementById('f-ticker');
  var checks = Array.prototype.slice.call(document.querySelectorAll('input[name="rating"]'));
  function applyFilters() {{
    var ticker = select ? select.value : '';
    var allowed = {{}}; checks.forEach(function (c) {{ allowed[c.value] = c.checked; }});
    document.querySelectorAll('.card').forEach(function (card) {{
      card.hidden = (ticker && card.dataset.ticker !== ticker) || !allowed[card.dataset.rating];
    }});
    document.querySelectorAll('.day').forEach(function (day) {{
      day.hidden = day.querySelectorAll('.card:not([hidden])').length === 0;
    }});
  }}
  if (select) select.addEventListener('change', applyFilters);
  checks.forEach(function (c) {{ c.addEventListener('change', applyFilters); }});
}})();
</script>
"""


def write_report(path: str | os.PathLike, data: dict[str, Any]) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(data), encoding="utf-8")
    return out
