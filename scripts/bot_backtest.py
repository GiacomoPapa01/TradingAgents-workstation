#!/usr/bin/env python
"""Backtest of the demo bot "Rimbalzo nel trend" (docs/BOT_SPEC.md section 11) and its report.

    python scripts/bot_backtest.py                 # reuse the newest data snapshot
    python scripts/bot_backtest.py --refresh       # download a new snapshot first
    python scripts/bot_backtest.py --seeds 100 --out docs/BOT_BACKTEST.md

Blind procedure: the 9 grid points run on the TRAIN period only (BASE costs), the choice
is written to ``selezione.json`` with the data fingerprint, and only then the test period
runs. A second run on the same snapshot recomputes the choice and checks it is identical;
with other data it refuses unless ``--force``.

No LLM, no broker, no eToro call: Yahoo daily bars through yfinance, simulator, rule and
risk modules of ``tradingagents/quant``. Everything is written under
``~/.tradingagents/bot/``; only the Markdown report goes to the repository.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from tradingagents import paths  # noqa: E402
from tradingagents.quant import bot_eval  # noqa: E402
from tradingagents.quant.bb_rule import BollingerRule, RandomDipRule, RuleParams  # noqa: E402
from tradingagents.quant.bot_risk import CircuitBreaker, RiskLimits, RiskSelector  # noqa: E402
from tradingagents.quant.trade_sim import (  # noqa: E402
    BASE_COSTS,
    OPTIMISTIC_COSTS,
    STRESS_COSTS,
    market_benchmark,
    simulate,
)
from tradingagents.quant.walkforward import (  # noqa: E402
    NoEligiblePoint,
    data_fingerprint,
    evaluate_grid,
    freeze_selection,
    grid_points,
    pick_by_neighbourhood,
)

UNIVERSE = {
    "IWDA.AS": "EUR", "CSPX.L": "USD", "CNDX.L": "USD", "EIMI.L": "USD", "EXS1.DE": "EUR",
    "EXSA.DE": "EUR", "IUSN.DE": "EUR", "VGWD.DE": "EUR", "IGLN.L": "USD", "EUNA.DE": "EUR",
    "XY4P.DE": "EUR",
}
FX_TICKER, VIX_TICKER = "EURUSD=X", "^VIX"
DATA_START = "2012-01-01"
GRID = {"bb_k": [1.8, 2.0, 2.2], "sl_atr": [2.0, 2.5, 3.0]}
TRAIN = ("2013-01-01", "2020-12-31")
TEST_START = "2021-01-01"
WF_FIRST_YEAR, WF_ORIGIN = 2017, "2013-01-01"
BUDGET, MAX_POS, MAX_POS_EUR, MIN_ORDER = 1000.0, 3, 300.0, 100.0
SCENARIOS = {"BASE": BASE_COSTS, "STRESS": STRESS_COSTS, "OPTIMISTIC": OPTIMISTIC_COSTS}
TAX_RATE = 0.26
DEFAULT_SEEDS = 200
SLOW_RUN_SECONDS = 5.0

BOT_DIR = paths.home() / "bot"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ======================================================================================
# Data
# ======================================================================================


def today_rome():
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Rome")).date()
    except Exception:  # noqa: BLE001 - no tz database: fall back to the local date
        return datetime.now().date()


def _safe(ticker: str) -> str:
    return ticker.replace("^", "_").replace("=", "_")


def _clean_download(df: pd.DataFrame, today) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    df = df[[c for c in ("Open", "High", "Low", "Close", "Volume") if c in df.columns]].copy()
    df.index = pd.DatetimeIndex(pd.to_datetime(df.index)).tz_localize(None).normalize()
    df.index.name = "Date"
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    return df[df.index.date < today]  # a bar dated today may be partial


def download_snapshot(root: Path) -> Path:
    import yfinance as yf

    today = today_rome()
    dest = root / f"snapshot-{today:%Y%m%d}"
    dest.mkdir(parents=True, exist_ok=True)
    manifest = {"created_utc": datetime.now(timezone.utc).isoformat(), "dropped_after": str(today),
                "tickers": {}}
    for tk in [*UNIVERSE, FX_TICKER, VIX_TICKER]:
        log(f"download {tk}")
        raw = yf.download(tk, start=DATA_START, auto_adjust=True, progress=False)
        if raw is None or len(raw) == 0:
            raise SystemExit(f"Nessun dato scaricato per {tk}: snapshot non creato.")
        df = _clean_download(raw, today)
        df.to_csv(dest / f"{_safe(tk)}.csv")
        manifest["tickers"][tk] = {"bars": int(len(df)), "first": str(df.index[0].date()),
                                   "last": str(df.index[-1].date())}
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return dest


def newest_snapshot(root: Path) -> Path | None:
    snaps = sorted(p for p in root.glob("snapshot-*") if (p / "manifest.json").exists())
    return snaps[-1] if snaps else None


class Market:
    """Data of one snapshot: universe frames, EUR value of 1 USD per USD listing, VIX."""

    def __init__(self, snap: Path) -> None:
        self.snapshot = snap
        self.data = {tk: self._read(snap / f"{_safe(tk)}.csv") for tk in UNIVERSE}
        eurusd = self._read(snap / f"{_safe(FX_TICKER)}.csv")["Close"]
        self.usd_in_eur = (1.0 / eurusd).rename("usd_eur")
        self.vix = self._read(snap / f"{_safe(VIX_TICKER)}.csv")["Close"]
        self.fx = {tk: self.usd_in_eur for tk, cur in UNIVERSE.items() if cur == "USD"}
        self.last_date = max(df.index[-1] for df in self.data.values())

    @staticmethod
    def _read(path: Path) -> pd.DataFrame:
        return pd.read_csv(path, index_col=0, parse_dates=True).sort_index()

    def checks(self) -> list[dict]:
        rows = []
        for tk, df in self.data.items():
            move = df["Close"].pct_change().abs()
            rows.append({"ticker": tk, "currency": UNIVERSE[tk], "first": str(df.index[0].date()),
                         "last": str(df.index[-1].date()), "bars": int(len(df)),
                         "max_move": float(move.max()),
                         "max_move_date": str(move.idxmax().date()) if move.notna().any() else ""})
        return rows


# ======================================================================================
# Running the simulator (in worker processes: one run takes several seconds)
# ======================================================================================

_MK: Market | None = None
_MARKETS: dict = {}


def _init_worker(snapshot: str) -> None:
    global _MK
    _MK = Market(Path(snapshot))
    _MARKETS.clear()


def rule_for(params: dict):
    return BollingerRule(RuleParams(bb_k=float(params["bb_k"]), sl_atr=float(params["sl_atr"])))


def simulate_with(mk: Market, rule, costs, start: str, end: str, breaker=None):
    return simulate(
        mk.data, rule, RiskSelector(RiskLimits()), costs=costs, start=start, end=end, fx=mk.fx,
        budget_eur=BUDGET, max_positions=MAX_POS, max_position_eur=MAX_POS_EUR,
        min_order_eur=MIN_ORDER, breaker=breaker)


def market_for(mk: Market, start: str, end: str) -> pd.Series:
    key = (start, end)
    if key not in _MARKETS:
        _MARKETS[key] = market_benchmark(mk.data, mk.fx, start, end, BUDGET)
    return _MARKETS[key]


def run_task(spec: dict) -> dict:
    """One simulation described by a small picklable dict; returns its metrics and extras."""
    mk = _MK
    params = spec["params"]
    kind = spec.get("rule", "bollinger")
    if kind == "random":
        base = RuleParams(bb_k=float(params["bb_k"]), sl_atr=float(params["sl_atr"]))
        rule = RandomDipRule(base, spec["probs"], spec["seed"])
    elif kind == "vix":
        rule = bot_eval.VixFilterRule(rule_for(params), mk.vix)
    else:
        rule = rule_for(params)
    breaker = CircuitBreaker(auto_reset_after=20) if spec.get("breaker") else None
    res = simulate_with(mk, rule, SCENARIOS[spec["scenario"]], spec["start"], spec["end"], breaker)
    market = market_for(mk, spec["start"], spec["end"]) if spec.get("market") else None
    out = {"metrics": res.metrics(market),
           "rejected": {str(k): int(v) for k, v in res.rejected["reason"].value_counts().items()},
           "halts": [str(h["date"].date()) for h in res.halts],
           "blocked_days": len(rule.blocked_days) if kind == "vix" else 0}
    if spec.get("save_trades"):
        res.trades.to_csv(spec["save_trades"], index=False)
    return out


class Runner:
    """Runs batches of specs in a process pool (or inline with ``workers=1``)."""

    def __init__(self, snapshot: Path, workers: int) -> None:
        self.pool = None
        if workers > 1:
            from concurrent.futures import ProcessPoolExecutor

            self.pool = ProcessPoolExecutor(workers, initializer=_init_worker,
                                            initargs=(str(snapshot),))
        else:
            _init_worker(str(snapshot))

    def map(self, specs: list[dict]) -> list[dict]:
        if self.pool is None:
            return [run_task(s) for s in specs]
        return list(self.pool.map(run_task, specs, chunksize=1))

    def close(self) -> None:
        if self.pool is not None:
            self.pool.shutdown()


class _Done:
    """Stands in for a ``TradeSimResult`` whose metrics were already computed."""

    def __init__(self, m: dict) -> None:
        self._m = m

    def metrics(self) -> dict:
        return self._m


def _key(params: dict) -> tuple:
    return tuple(sorted(params.items()))


def grid_frame(runner: Runner, scenario: str, start: str, end: str) -> pd.DataFrame:
    """The grid on ``[start, end]``: ``evaluate_grid`` over simulations done in parallel."""
    points = grid_points(GRID)
    specs = [{"params": p, "scenario": scenario, "start": start, "end": end} for p in points]
    done = {_key(p): r["metrics"] for p, r in zip(points, runner.map(specs), strict=True)}
    return evaluate_grid(lambda params, s, e: _Done(done[_key(params)]), points, start, end)


# ======================================================================================
# Selection (blind) and its frozen file
# ======================================================================================


def pick(results: pd.DataFrame) -> tuple[dict, pd.DataFrame, dict]:
    info = {"min_trades_required": 100, "fallback_no_min_trades": False}
    try:
        params, table = pick_by_neighbourhood(results, GRID, min_trades=100)
    except NoEligiblePoint:
        params, table = pick_by_neighbourhood(results, GRID, min_trades=0)
        info.update(min_trades_required=0, fallback_no_min_trades=True)
    return params, table, info


def freeze_or_check(mk: Market, params: dict, info: dict, table: pd.DataFrame, force: bool) -> dict:
    sel_path = BOT_DIR / "selezione.json"
    fingerprint = data_fingerprint(mk.data, TRAIN[0], TRAIN[1])
    extra = {"scenario": "BASE", "snapshot": mk.snapshot.name, "train": list(TRAIN),
             "grid": GRID, "selection": info,
             "table": json.loads(table.to_json(orient="records"))}
    status = "creata"
    if sel_path.exists():
        frozen = json.loads(sel_path.read_text(encoding="utf-8"))
        if frozen["fingerprint"] != fingerprint:
            if not force:
                raise SystemExit(
                    f"{sel_path} esiste con un'impronta dei dati diversa dalla snapshot attuale.\n"
                    "Rifiuto di procedere: la scelta congelata non vale per questi dati. "
                    "Usa --force per sostituirla (e dichiaralo nel report).")
            freeze_selection(sel_path, params, fingerprint, extra, overwrite=True)
            status = "sostituita con --force (impronta diversa)"
        else:
            if {k: float(v) for k, v in frozen["params"].items()} != \
                    {k: float(v) for k, v in params.items()}:
                raise SystemExit(
                    f"Scelta non riproducibile: congelata {frozen['params']}, ricalcolata {params} "
                    "con la stessa impronta dei dati.")
            status = "riprodotta: ricalcolo identico alla scelta congelata"
    else:
        BOT_DIR.mkdir(parents=True, exist_ok=True)
        freeze_selection(sel_path, params, fingerprint, extra)
    return {"path": str(sel_path), "fingerprint": fingerprint, "status": status}


# ======================================================================================
# The experiments
# ======================================================================================


def yearly_walkforward(runner: Runner, last_date: pd.Timestamp) -> list[dict]:
    """Anchored yearly: choose on [origin, Y-1], run year Y once per cost scenario."""
    years = list(range(WF_FIRST_YEAR, last_date.year + 1))
    points = grid_points(GRID)
    specs = [{"params": p, "scenario": "BASE", "start": WF_ORIGIN, "end": f"{y - 1}-12-31"}
             for y in years for p in points]
    done = runner.map(specs)
    chosen = {}
    for i, y in enumerate(years):
        block = done[i * len(points):(i + 1) * len(points)]
        cache = {_key(p): r["metrics"] for p, r in zip(points, block, strict=True)}
        results = evaluate_grid(lambda params, s, e, c=cache: _Done(c[_key(params)]),
                                points, WF_ORIGIN, f"{y - 1}-12-31")
        params, _, info = pick(results)
        chosen[y] = (params, info["fallback_no_min_trades"])
    oos = [{"params": chosen[y][0], "scenario": name, "start": f"{y}-01-01", "end": f"{y}-12-31"}
           for y in years for name in SCENARIOS]
    oos_done = runner.map(oos)
    rows = []
    for i, y in enumerate(years):
        row = {"year": y, "params": chosen[y][0], "selection_end": f"{y - 1}-12-31",
               "fallback": chosen[y][1],
               "partial": y == last_date.year and last_date < pd.Timestamp(f"{y}-12-31")}
        for j, name in enumerate(SCENARIOS):
            m = oos_done[i * len(SCENARIOS) + j]["metrics"]
            row[name] = {"pnl_eur": m["pnl_eur"], "n_trades": m["n_trades"],
                         "max_drawdown": m["max_drawdown"]}
        log(f"walk-forward {y}: {row['params']} P&L base {row['BASE']['pnl_eur']:.2f}"
            f"{' (scelta senza minimo trade)' if row['fallback'] else ''}")
        rows.append(row)
    return rows


def tax_line(pnl: float) -> dict:
    tax = max(pnl, 0.0) * TAX_RATE  # no tax on a loss; losses are not carried over here
    return {"pnl_gross": pnl, "tax": tax, "pnl_after_tax": pnl - tax}


def run_everything(mk: Market, args) -> dict:
    t_start = time.time()
    last = mk.last_date
    test = (TEST_START, str(last.date()))
    periods = {"train": TRAIN, "test": test}
    out: dict = {"snapshot": mk.snapshot.name, "last_bar": str(last.date()),
                 "checks": mk.checks(), "periods": {k: list(v) for k, v in periods.items()}}

    runner = Runner(mk.snapshot, args.workers)
    try:
        # 1. blind selection on train; the choice is written before anything touches the test
        log("selezione cieca: 9 combinazioni sull'addestramento (costi BASE)")
        t0 = time.time()
        results = grid_frame(runner, "BASE", TRAIN[0], TRAIN[1])
        params, table, info = pick(results)
        out["grid_base"] = json.loads(table.to_json(orient="records"))
        out["selection_info"] = info
        out["params"] = params
        out["selection_file"] = freeze_or_check(mk, params, info, table, args.force)
        log(f"scelta: {params} ({time.time() - t0:.0f} s) - file: {out['selection_file']['status']}")
        if info["fallback_no_min_trades"]:
            log("ATTENZIONE: nessuna combinazione con 100 trade: scelta senza minimo "
                "(il criterio 4 fallira')")

        # 2. chosen params, three scenarios, both periods
        trades_dir = BOT_DIR / "backtest"
        trades_dir.mkdir(parents=True, exist_ok=True)
        keys, specs = [], []
        for name in SCENARIOS:
            for per, (a, b) in periods.items():
                keys.append((name, per))
                specs.append({"params": params, "scenario": name, "start": a, "end": b,
                              "market": True,
                              "save_trades": str(trades_dir / f"trades-{name.lower()}-{per}.csv")})
        out["runs"], out["rejections"] = {}, {}
        for (name, per), r in zip(keys, runner.map(specs), strict=True):
            m = r["metrics"]
            m["tax"] = tax_line(m["pnl_eur"])
            out["runs"][f"{name}/{per}"] = m
            if name == "BASE":
                out["rejections"][per] = r["rejected"]
            log(f"{name} {per}: {m['n_trades']} trade, P&L {m['pnl_eur']:.2f} EUR, "
                f"CAGR {m['cagr']:.2%}, maxDD {m['max_drawdown']:.2%}")

        # 3. anchored yearly walk-forward
        log("walk-forward anno per anno")
        out["yearly"] = yearly_walkforward(runner, last)

        # 4. grid under the other scenarios (criterion 8 as information)
        out["grid_scenarios"] = {"BASE": [float(v) for v in results["pnl_eur"]]}
        for name in ("STRESS", "OPTIMISTIC"):
            g = grid_frame(runner, name, TRAIN[0], TRAIN[1])
            out["grid_scenarios"][name] = [float(v) for v in g["pnl_eur"]]

        # 5. random control on the test period
        prepared = {tk: rule_for(params).prepare(df) for tk, df in mk.data.items()}
        probs = bot_eval.random_probabilities(prepared, test[0], test[1])
        t0 = time.time()
        one = RandomDipRule(RuleParams(bb_k=float(params["bb_k"]), sl_atr=float(params["sl_atr"])),
                            probs, 0)
        simulate_with(mk, one, BASE_COSTS, test[0], test[1])
        one_run = time.time() - t0
        seeds = args.seeds or (100 if one_run > SLOW_RUN_SECONDS else DEFAULT_SEEDS)
        out["random"] = {"probabilities": probs, "one_run_seconds": one_run, "seeds": seeds,
                         "reduced_for_time": bool(not args.seeds and seeds != DEFAULT_SEEDS)}
        log(f"controllo casuale: una prova {one_run:.1f} s, {seeds} semi per scenario")
        rand = {}
        for name in SCENARIOS:
            specs = [{"params": params, "rule": "random", "probs": probs, "seed": s,
                      "scenario": name, "start": test[0], "end": test[1]} for s in range(seeds)]
            rand[name] = [r["metrics"]["pnl_eur"] for r in runner.map(specs)]
            log(f"  controllo casuale {name}: mediana {np.median(rand[name]):.2f} EUR")
        out["random"]["pnls"] = rand
        for name in SCENARIOS:
            bot_pnl = out["runs"][f"{name}/test"]["pnl_eur"]
            out["random"][name] = {**bot_eval.random_summary(rand[name]), "bot_pnl": bot_pnl,
                                   "percentile": bot_eval.percentile_of(bot_pnl, rand[name])}

        # 6. sensitivity (information only)
        keys, specs = [], []
        for per, (a, b) in periods.items():
            for label, extra in (("breaker", {"breaker": True}), ("vix", {"rule": "vix"})):
                keys.append(f"{label}/{per}")
                specs.append({"params": params, "scenario": "BASE", "start": a, "end": b,
                              "market": True, **extra})
        out["sensitivity"] = {}
        for key, r in zip(keys, runner.map(specs), strict=True):
            m = r["metrics"]
            out["sensitivity"][key] = {
                "pnl_eur": m["pnl_eur"], "n_trades": m["n_trades"], "max_drawdown": m["max_drawdown"],
                "halts": len(r["halts"]), "halt_dates": r["halts"], "blocked_days": r["blocked_days"]}
    finally:
        runner.close()

    # 7. criteria (BASE decides; STRESS and OPTIMISTIC are information)
    out["criteria"] = {}
    stress_tr, stress_te = out["runs"]["STRESS/train"], out["runs"]["STRESS/test"]
    for name in SCENARIOS:
        out["criteria"][name] = bot_eval.evaluate_criteria(
            train=out["runs"][f"{name}/train"], test=out["runs"][f"{name}/test"],
            stress_train=stress_tr, stress_test=stress_te,
            yearly_pnl=[r[name]["pnl_eur"] for r in out["yearly"]],
            random_percentile=out["random"][name]["percentile"],
            grid_pnl=out["grid_scenarios"][name], budget_eur=BUDGET)
    out["verdict"] = out["criteria"]["BASE"]["verdict"]
    log(f"ESITO: {out['verdict']}")
    out["runtime_seconds"] = time.time() - t_start
    return out



# ======================================================================================
# Report (Italian)
# ======================================================================================


def _f(x, nd=2, pct=False, sign=False) -> str:
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "n.d." if x is None or (isinstance(x, float) and math.isnan(x)) else ("inf" if x > 0 else "-inf")
    if pct:
        return f"{x * 100:+.{nd}f}%" if sign else f"{x * 100:.{nd}f}%"
    return f"{x:+.{nd}f}" if sign else f"{x:.{nd}f}"


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def _crit_value(c: dict) -> str:
    v, cid = c["values"], c["id"]
    if cid == "1a":
        return f"addestr. {_f(v['train'], 3, pct=True, sign=True)}; test {_f(v['test'], 3, pct=True, sign=True)}"
    if cid == "1b":
        return (f"addestr. bot {_f(v['train_bot'], 2, pct=True)} vs mercato {_f(v['train_market_matched'], 2, pct=True)}; "
                f"test bot {_f(v['test_bot'], 2, pct=True)} vs mercato {_f(v['test_market_matched'], 2, pct=True)}")
    if cid == "2":
        return (f"{v['positive_years']} anni positivi su {v['n_years']}; peggiore {_f(v['worst'], 2, sign=True)} EUR; "
                f"somma senza il migliore {_f(v['sum_without_best'], 2, sign=True)} EUR")
    if cid == "3":
        return f"addestr. {_f(v['train'], 2, pct=True)}; test {_f(v['test'], 2, pct=True)}"
    if cid == "4":
        return f"addestr. {v['train']}; test {v['test']}"
    if cid == "5":
        return f"test {_f(v['test'], 2)}"
    if cid == "6":
        return f"percentile {_f(v['percentile'], 1)}"
    if cid == "7":
        return (f"{v['n_positive']} positivi su {v['n_eligible']} strumenti con almeno 5 trade "
                f"({_f(v['share'], 0, pct=True)})")
    if cid == "8":
        return f"{v['n_positive']} positive su {v['n_points']}"
    if cid == "9":
        return f"addestr. {_f(v['train'], 2, sign=True)} EUR; test {_f(v['test'], 2, sign=True)} EUR"
    return str(v)


def _crit_table(res: dict, only_1_8: bool = False) -> str:
    rows = []
    for c in res["criteria"]:
        if only_1_8 and c["id"] == "9":
            continue
        rows.append([c["id"], c["description"], _crit_value(c), c["threshold"],
                     "SI" if c["passed"] else "NO"])
    return _table(["#", "Criterio", "Misurato", "Soglia", "Superato"], rows)


def build_report(out: dict, args) -> str:  # noqa: C901 - one long document, kept linear
    runs, crit = out["runs"], out["criteria"]
    verdict = out["verdict"]
    base = crit["BASE"]
    p = out["params"]
    train, test = out["periods"]["train"], out["periods"]["test"]
    L: list[str] = []
    L.append("# Backtest del bot \"Rimbalzo nel trend\" (demo)")
    L.append("")
    L.append(f"Generato da `scripts/bot_backtest.py` il {datetime.now():%Y-%m-%d %H:%M}. "
             f"Dati: snapshot `{out['snapshot']}`, ultima barra completa {out['last_bar']}. "
             "Ogni numero viene dal run: non è scritto a mano.")
    L.append("")
    L.append("## 1. Esito")
    L.append("")
    L.append(f"**{verdict}**")
    L.append("")
    failed = base["failed"]
    if verdict == bot_eval.VERDICT_PASS:
        L.append("Tutti i criteri 1-9 sono superati nello scenario base (0,35% a giro) e sotto stress. "
                 "Il demo è una validazione vera. Il passaggio al reale resta una decisione separata.")
    else:
        L.append("**Il demo è solo una prova tecnica del percorso degli ordini: non è una prova che "
                 "la strategia guadagni.**")
        L.append("")
        if verdict == bot_eval.VERDICT_FAIL:
            L.append(f"Criteri non superati: {', '.join(failed)}.")
        else:
            L.append("I criteri 1-8 sono superati ma il criterio 9 no: la strategia regge solo se i costi "
                     "veri restano bassi.")
    b_te, b_tr = runs["BASE/test"], runs["BASE/train"]
    edge_lines = []
    for lab, m in (("addestramento", b_tr), ("test", b_te)):
        edge_lines.append(f"{lab}: {_f(m['expectancy_pct'], 3, pct=True, sign=True)} netto a trade, "
                          f"{_f(m['excess_pct'], 3, pct=True, sign=True)} oltre lo stesso ETF per gli stessi giorni, "
                          f"{_f(m['pnl_eur'], 2, sign=True)} EUR in {m['n_trades']} trade")
    L.append("")
    L.append("Margine allo 0,35% a giro (scenario base): " + "; ".join(edge_lines) + ".")
    near_zero = [lab for lab, m in (("addestramento", b_tr), ("test", b_te))
                 if m["excess_pct"] == m["excess_pct"] and abs(m["excess_pct"]) < 0.001]
    if near_zero or any(not c["passed"] for c in base["criteria"] if c["id"] in ("1a", "1b")):
        L.append("")
        L.append("Il vantaggio rispetto al mercato a questi costi è nullo o troppo piccolo per essere "
                 "distinto dal caso: in termini pratici, con costi dello 0,35% a giro il margine è "
                 "praticamente zero." if near_zero else
                 "Il vantaggio rispetto al mercato a pari esposizione non c'è in almeno uno dei due "
                 "periodi.")
    if out["selection_info"]["fallback_no_min_trades"]:
        L.append("")
        L.append("**ATTENZIONE: nessuna combinazione della griglia ha raggiunto 100 trade in "
                 "addestramento.** La scelta è stata fatta senza il minimo di trade; il criterio 4 "
                 "non può essere superato (\"prove insufficienti\").")

    L.append("")
    L.append("## 2. Criteri di accettazione")
    L.append("")
    L.append("Scenario base (0,35% a giro), interruttore spento, parametri scelti sull'addestramento. "
             "Il criterio 9 usa lo stress (0,40%).")
    L.append("")
    L.append(_crit_table(base))
    for name, lab in (("STRESS", "di stress (0,40% a giro)"), ("OPTIMISTIC", "ottimistici (0,10% a giro)")):
        L.append("")
        L.append(f"### Criteri 1-8 con costi {lab}, solo informazione")
        L.append("")
        L.append("Stessi parametri; anno per anno con le scelte fatte nello scenario base; il "
                 "criterio 6 rifà i bot casuali con questi costi. Non è un giudizio.")
        L.append("")
        L.append(_crit_table(crit[name], only_1_8=True))

    L.append("")
    L.append("## 3. Risultati per periodo e scenario")
    L.append("")
    L.append(f"Addestramento {train[0]} - {train[1]}; test {test[0]} - {test[1]}. "
             "Ogni periodo parte da 1.000 EUR.")
    L.append("")
    rows = []
    for scen in SCENARIOS:
        for per in ("train", "test"):
            m = runs[f"{scen}/{per}"]
            rows.append([scen, "addestr." if per == "train" else "test", str(m["n_trades"]),
                         _f(m["win_rate"], 1, pct=True), _f(m["expectancy_pct"], 3, pct=True, sign=True),
                         _f(m["excess_pct"], 3, pct=True, sign=True), _f(m["profit_factor"], 2),
                         _f(m["pnl_eur"], 2, sign=True), _f(m["cagr"], 2, pct=True, sign=True),
                         _f(m["max_drawdown"], 2, pct=True), _f(m["avg_exposure_fraction"], 1, pct=True),
                         _f(m.get("market_cagr"), 2, pct=True, sign=True),
                         _f(m.get("market_cagr_matched"), 2, pct=True, sign=True)])
    L.append(_table(["Scenario", "Periodo", "Trade", "Vincenti", "Attesa/trade", "Oltre mercato/trade",
                     "Profit factor", "P&L EUR", "CAGR", "Max DD", "Esposizione media",
                     "CAGR mercato", "CAGR mercato a pari esposizione"], rows))
    L.append("")
    L.append("Il mercato è un paniere a pesi uguali degli stessi ETF, ribilanciato ogni mese, senza costi. "
             "\"A pari esposizione\" lo scala per la quota media del budget che il bot ha tenuto investita.")

    L.append("")
    L.append("## 4. Parametri scelti")
    L.append("")
    sel = out["selection_file"]
    L.append(f"Scelti sull'addestramento con costi base, media con le combinazioni vicine: "
             f"**bb_k = {p['bb_k']}**, **sl_atr = {p['sl_atr']}**.")
    L.append("")
    L.append(f"- File congelato prima del test: `{sel['path']}` ({sel['status']}).")
    L.append(f"- Impronta dei dati di addestramento: `{sel['fingerprint']}`.")
    L.append("")
    rows = [[str(r["bb_k"]), str(r["sl_atr"]), str(int(r["n_trades"])), _f(r["pnl_eur"], 2, sign=True),
             _f(r["expectancy_pct"], 3, pct=True, sign=True), _f(r["profit_factor"], 2),
             _f(r["max_drawdown"], 2, pct=True), _f(r["score"], 2, sign=True),
             "si" if r["eligible"] else "no",
             "**scelta**" if (r["bb_k"], r["sl_atr"]) == (p["bb_k"], p["sl_atr"]) else ""]
            for r in out["grid_base"]]
    L.append(_table(["bb_k", "stop ATR", "Trade", "P&L EUR", "Attesa/trade", "Profit factor", "Max DD",
                     "Media dei vicini EUR", "Ammessa (>=100 trade)", ""], rows))

    L.append("")
    L.append("## 5. Anno per anno (walk-forward ancorato)")
    L.append("")
    L.append("Per ogni anno la scelta usa solo gli anni precedenti (dal 2013), poi si applica all'anno "
             "senza guardarlo. Costi base, tranne le due colonne finali.")
    L.append("")
    rows = []
    for r in out["yearly"]:
        flags = []
        if r["fallback"]:
            flags.append("scelta senza minimo trade")
        if r["partial"]:
            flags.append("anno parziale")
        rows.append([str(r["year"]), f"k {r['params']['bb_k']}, stop {r['params']['sl_atr']}",
                     str(r["BASE"]["n_trades"]), _f(r["BASE"]["pnl_eur"], 2, sign=True),
                     _f(r["BASE"]["max_drawdown"], 2, pct=True), _f(r["STRESS"]["pnl_eur"], 2, sign=True),
                     _f(r["OPTIMISTIC"]["pnl_eur"], 2, sign=True), "; ".join(flags)])
    L.append(_table(["Anno", "Parametri scelti", "Trade", "P&L base EUR", "Max DD", "P&L stress EUR",
                     "P&L ottimistico EUR", "Note"], rows))

    L.append("")
    L.append("## 6. Per strumento, uscite e scarti")
    L.append("")
    for per, lab in (("train", "Addestramento"), ("test", "Test")):
        m = runs[f"BASE/{per}"]
        L.append(f"### {lab} (costi base)")
        L.append("")
        rows = [[tk, str(v["n_trades"]), _f(v["mean_ret_net"], 3, pct=True, sign=True),
                 _f(v["pnl_eur"], 2, sign=True)] for tk, v in sorted(m["by_instrument"].items())]
        L.append(_table(["Strumento", "Trade", "Rendimento netto medio", "P&L EUR"], rows))
        L.append("")
        L.append("Motivi di uscita: " + (", ".join(f"{k} {v}" for k, v in sorted(m["exit_reasons"].items()))
                                          or "nessun trade") + ".")
        rej = out["rejections"][per]
        L.append("")
        L.append("Segnali scartati dal portafoglio: " + (", ".join(f"{k} {v}" for k, v in sorted(rej.items()))
                                                          or "nessuno") + ".")
        L.append("")

    L.append("## 7. Controllo del caso")
    L.append("")
    r = out["random"]
    L.append(f"{r['seeds']} bot casuali sul periodo di test (costi base): comprano un ribasso nel trend "
             "(chiusura sotto la media a 20 e sopra la media a 200) con la stessa frequenza dei segnali veri "
             "per strumento, stesse uscite, taglia e costi."
             + (f" Una prova durava {r['one_run_seconds']:.1f} s: ridotti a {r['seeds']} semi per il tempo."
                if r["reduced_for_time"] else ""))
    L.append("")
    rows = []
    for name in SCENARIOS:
        s = r[name]
        rows.append([name, _f(s["min"], 2, sign=True), _f(s["median"], 2, sign=True),
                     _f(s["p75"], 2, sign=True), _f(s["p90"], 2, sign=True), _f(s["max"], 2, sign=True),
                     _f(s["bot_pnl"], 2, sign=True), _f(s["percentile"], 1)])
    L.append(_table(["Scenario", "Minimo EUR", "Mediana", "75° perc.", "90° perc.", "Massimo",
                     "Bot EUR (test)", "Percentile del bot"], rows))
    L.append("")
    L.append("Il percentile conta i casuali sotto il bot, con i pari merito a metà.")

    L.append("")
    L.append("## 8. Sensibilità (solo informazione, non decide nulla)")
    L.append("")
    s = out["sensitivity"]
    rows = []
    for per, lab in (("train", "addestr."), ("test", "test")):
        ref = runs[f"BASE/{per}"]
        rows.append(["senza filtri (riferimento)", lab, str(ref["n_trades"]), _f(ref["pnl_eur"], 2, sign=True),
                     _f(ref["max_drawdown"], 2, pct=True), ""])
        b = s[f"breaker/{per}"]
        rows.append(["interruttore acceso (sblocco dopo 20 giorni)", lab, str(b["n_trades"]),
                     _f(b["pnl_eur"], 2, sign=True), _f(b["max_drawdown"], 2, pct=True),
                     f"{b['halts']} blocchi" + (f" ({', '.join(b['halt_dates'][:8])}"
                                               + (", ..." if len(b["halt_dates"]) > 8 else "") + ")"
                                               if b["halts"] else "")])
        v = s[f"vix/{per}"]
        rows.append([f"filtro VIX > {bot_eval.VIX_LIMIT:g} (chiusura del giorno precedente)", lab,
                     str(v["n_trades"]), _f(v["pnl_eur"], 2, sign=True), _f(v["max_drawdown"], 2, pct=True),
                     f"{v['blocked_days']} giorni con segnale bloccato"])
    L.append(_table(["Variante", "Periodo", "Trade", "P&L EUR", "Max DD", "Nota"], rows))

    L.append("")
    L.append("## 9. Costi veri misurati su eToro")
    L.append("")
    L.append(READINESS_COSTS)
    L.append("")
    L.append(FEE_FINDING)

    L.append("")
    L.append("## 10. Tasse")
    L.append("")
    tt, tr_ = runs["BASE/test"]["tax"], runs["BASE/train"]["tax"]
    L.append(f"Con un'aliquota del 26% sui guadagni (nessuna imposta sulle perdite, nessun riporto): "
             f"test {_f(tt['pnl_gross'], 2, sign=True)} EUR lordi -> {_f(tt['pnl_after_tax'], 2, sign=True)} EUR "
             f"dopo le tasse; addestramento {_f(tr_['pnl_gross'], 2, sign=True)} EUR -> "
             f"{_f(tr_['pnl_after_tax'], 2, sign=True)} EUR.")

    L.append("")
    L.append("## 11. Limiti di questi numeri")
    L.append("")
    for cav in CAVEATS:
        L.append(f"- {cav}")
    L.append("")
    L.append("## Dati di controllo")
    L.append("")
    rows = [[c["ticker"], c["currency"], c["first"], c["last"], str(c["bars"]),
             f"{c['max_move'] * 100:.1f}% ({c['max_move_date']})"] for c in out["checks"]]
    L.append(_table(["Strumento", "Valuta", "Prima barra", "Ultima barra", "Barre", "Massima variazione giornaliera"],
                    rows))
    L.append("")
    L.append(f"Tempo di calcolo: {out['runtime_seconds'] / 60:.1f} minuti. Risultati JSON in "
             f"`{BOT_DIR / 'backtest'}`.")
    L.append("")
    return "\n".join(L)


READINESS_COSTS = """Misurati con l'endpoint eToro dei costi ipotetici (demo, 27 novembre 2026, acquisto da 350 $). Fonte: `docs/BOT_READINESS.md`, sezione 6.

| eToro | Serie Yahoo | Prezzo eToro / Yahoo | Spread % | Costo d'ingresso % | Voci |
|---|---|---|---|---|---|
| IWDA.NV | IWDA.AS | 0,9994 | 0,016 | 0,017 | solo spread |
| CSPX.L | CSPX.L | 0,9988 | 0,011 | 0,011 | solo spread |
| CNDX.L | CNDX.L | 0,9984 | 0,026 | 0,026 | solo spread |
| EIMI.L | EIMI.L | 0,9989 | 0,042 | 0,043 | solo spread |
| DAXEX.DE | EXS1.DE | 0,9994 | 0,024 | 0,026 | solo spread |
| SXXPIEX.DE | EXSA.DE | 1,0002 | 0,031 | 0,031 | solo spread |
| IUSN.DE | IUSN.DE | 0,9999 | 0,011 | 0,034 | solo spread |
| VGWD.DE | VGWD.DE | 0,9995 | 0,024 | 0,026 | solo spread |
| IGLN.L | IGLN.L | 0,9996 | 0,018 | 0,017 | solo spread |
| EUNA.DE | EUNA.DE | 0,9999 | 0,043 | 0,040 | solo spread |
| XY4P.DE | XY4P.DE | 1,0001 | 0,034 | 0,023 | solo spread |
| SXR8.DE | SXR8.DE | 0,9991 | 0,011 | 0,300 | commissione fissa 1 $: scartato |
| IS3N.DE | IS3N.DE | 0,9990 | 0,055 | 0,340 | commissione fissa 1 $: scartato |
| PPFB.DE | PPFB.DE | 1,0000 | 0,031 | 0,303 | commissione fissa 1 $: scartato |
| VUSA.NV | VUSA.AS | 0,9986 | 0,029 | 0,306 | commissione fissa 1 $: scartato |
| WGLD.L | WGLD.L | 0,9994 | 0,036 | 0,306 | commissione fissa 1 $: scartato |
| EXIE.DE | EXSA.DE | 0,1219 | 0,103 | 0,091 | prezzo diverso: altro strumento, scartato |

Ricarico di eToro e di cambio: zero su tutti. Costo notturno: zero (strumenti reali). Gli strumenti scelti sono reali, frazionabili, con minimo 10 $."""

FEE_FINDING = """Commissione (`docs/BOT_SPEC.md`, sezione 8): il what-if stima una `transactionFee` dello 0,15% per lato quando l'ordine non indica il tipo di regolamento (è il caso del broker per gli strumenti offerti solo come reali), e nessuna commissione se indica `settlementType: "real"`. Su una posizione demo vera (CSPX.L, 100 $) all'apertura le commissioni erano 0,0; non sappiamo ancora se compaiono alla chiusura (posizione lasciata aperta di proposito). Per questo lo scenario base assume la commissione dello 0,15% per lato (0,35% a giro con lo slippage), lo stress 0,40%, e lo 0,10% è solo informativo (commissione assente)."""

CAVEATS = [
    "La regola è stata scelta **dopo** che la ricerca aveva già visto anche il 2021-2026: il periodo di "
    "test non è davvero \"nuovo\". L'unico dato nuovo sarà il demo.",
    "Il backtest riempie gli ordini all'apertura di Yahoo; il bot vero eseguirà tra le 09:15 e le 10:30, "
    "con una dispersione di prezzo non modellata (in media zero, ma è rumore in più).",
    "Dati Yahoo corretti per i dividendi (`auto_adjust`): non coincidono esattamente con i prezzi che "
    "eToro mostra; le barre di un listing possono avere errori che non vedo.",
    "Cambio: i listing in dollari si convertono con il cambio EUR/USD di chiusura di Yahoo, senza "
    "margine prudenziale e senza spread di cambio; segnali, stop e target restano nel prezzo in dollari.",
    "IUSN, VGWD ed EUNA hanno storia breve (dal 2017-2018): pesano poco sull'addestramento.",
    "Stop e target sono simulati con massimo e minimo della barra; se nella stessa barra si toccano "
    "entrambi vince lo stop (prudente). Lo stop eToro reale può scattare con uno scivolamento diverso.",
    "Le tasse non sono nei criteri; il margine a 0,35% a giro è piccolo rispetto all'incertezza dei costi veri.",
]


# ======================================================================================
# Main
# ======================================================================================


def _json_default(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (pd.Timestamp,)):
        return str(o)
    if isinstance(o, set):
        return sorted(o)
    return str(o)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refresh", action="store_true", help="scarica una nuova snapshot dei dati")
    ap.add_argument("--force", action="store_true",
                    help="sostituisce selezione.json se l'impronta dei dati è diversa")
    ap.add_argument("--seeds", type=int, default=0, help=f"bot casuali (default {DEFAULT_SEEDS})")
    ap.add_argument("--workers", type=int, default=max(1, min(6, (os.cpu_count() or 2) - 2)),
                    help="processi paralleli (1 = nessun parallelismo)")
    ap.add_argument("--out", default="docs/BOT_BACKTEST.md", help="report Markdown")
    args = ap.parse_args(argv)

    t0 = time.time()
    data_root = BOT_DIR / "data"
    data_root.mkdir(parents=True, exist_ok=True)
    snap = None if args.refresh else newest_snapshot(data_root)
    if snap is None:
        snap = download_snapshot(data_root)
    log(f"snapshot: {snap}")
    mk = Market(snap)
    for c in mk.checks():
        log(f"  {c['ticker']:8s} {c['currency']} dal {c['first']} barre {c['bars']:5d} "
            f"max |mov| {c['max_move'] * 100:5.1f}% ({c['max_move_date']})")

    out = run_everything(mk, args)
    out["runtime_seconds"] = time.time() - t0

    res_dir = BOT_DIR / "backtest"
    res_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = res_dir / f"risultati-{stamp}.json"
    path.write_text(json.dumps(out, indent=2, default=_json_default, ensure_ascii=False), encoding="utf-8")
    (res_dir / "risultati-ultimo.json").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")

    report = build_report(out, args)
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.write_text(report, encoding="utf-8")
    log(f"risultati: {path}")
    log(f"report: {out_path}")
    log(f"tempo totale: {(time.time() - t0) / 60:.1f} minuti. ESITO: {out['verdict']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
