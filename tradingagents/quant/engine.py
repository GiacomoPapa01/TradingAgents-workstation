"""Portfolio execution engine: target weights become trades, fees, taxes and an equity curve.

Everything is decided causally: a decision taken with data up to one close is
executed ``lag`` rows later at that row's close. The engine never looks at a
price after the close it is processing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

from tradingagents.quant.costs import ASSET_KINDS, TradingCosts

TargetFn = Callable[[pd.Timestamp, pd.Series, pd.DataFrame], "pd.Series | Mapping | None"]

TRADE_COLUMNS = ["date", "ticker", "side", "units", "price", "notional", "fee", "tax", "reason"]

# Relative size under which an order is treated as zero (floating-point dust).
_DUST = 1e-10


@dataclass
class SimResult:
    """Outcome of one simulation; every series is indexed by the price dates.

    ``invested`` is net of withdrawals (deposits gross of their fee, minus cash taken out);
    ``taxes`` adds the capital-gains tax of the trades and the tax withheld on dividends.
    ``twr`` charges the costs paid on a flow day (deposit fee, trading) to the money present
    after that day's flows, not to the previous close (see ``_time_weighted``).
    """

    equity: pd.Series
    twr: pd.Series
    cash: pd.Series
    units: pd.DataFrame
    weights: pd.DataFrame
    trades: pd.DataFrame
    invested: pd.Series
    dividends: pd.Series
    fees: float
    taxes: float
    deposit_fees: float
    turnover: float

    def cash_flows(self) -> pd.Series:
        """External flows from the investor's side (negative = paid in), final value included."""
        inv = self.invested.to_numpy(dtype=float)
        flows = -np.diff(inv, prepend=0.0)
        flows[-1] += float(self.equity.iloc[-1])
        cf = pd.Series(flows, index=self.invested.index, dtype=float)
        keep = cf != 0.0
        keep.iloc[-1] = True
        return cf[keep]

    def money_weighted_return(self) -> float:
        """Annual money-weighted return (XIRR) of the external flows and the final value."""
        from tradingagents.quant import metrics

        cf = self.cash_flows()
        if len(cf) < 2:
            return float("nan")
        return float(metrics.xirr(cf))

    def metrics(self, benchmark: pd.Series | None = None, rf: float = 0.0) -> dict:
        """``metrics.summary`` of the time-weighted index plus money, cost and activity figures."""
        from tradingagents.quant import metrics

        out = dict(metrics.summary(self.twr, benchmark, rf))
        final_value = float(self.equity.iloc[-1])
        invested = float(self.invested.iloc[-1])
        out.update(
            final_value=final_value,
            invested=invested,
            profit=final_value - invested,
            fees=float(self.fees),
            taxes=float(self.taxes),
            deposit_fees=float(self.deposit_fees),
            dividends_received=float(self.dividends.sum()),
            turnover=float(self.turnover),
            trades=int(len(self.trades)),
            money_weighted_return=self.money_weighted_return(),
        )
        return out


def _empty_trades(date_dtype) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.Series(dtype=date_dtype),
            "ticker": pd.Series(dtype="str"),
            "side": pd.Series(dtype="str"),
            "units": pd.Series(dtype=float),
            "price": pd.Series(dtype=float),
            "notional": pd.Series(dtype=float),
            "fee": pd.Series(dtype=float),
            "tax": pd.Series(dtype=float),
            "reason": pd.Series(dtype="str"),
        }
    )


def _check_prices(prices: pd.DataFrame) -> np.ndarray:
    if not isinstance(prices, pd.DataFrame) or prices.empty:
        raise ValueError("Prezzi mancanti: serve almeno una riga e una colonna.")
    if not isinstance(prices.index, pd.DatetimeIndex):
        raise ValueError("L'indice dei prezzi deve essere composto da date.")
    if not prices.index.is_unique:
        raise ValueError("L'indice dei prezzi contiene date duplicate.")
    if not prices.index.is_monotonic_increasing:
        raise ValueError("L'indice dei prezzi deve essere in ordine crescente.")
    if not prices.columns.is_unique:
        raise ValueError("I prezzi contengono colonne duplicate.")
    try:
        values = prices.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("I prezzi devono essere numerici.") from exc
    if not np.isfinite(values).all():
        raise ValueError("I prezzi contengono valori mancanti o non finiti.")
    if (values <= 0).any():
        raise ValueError("I prezzi devono essere tutti positivi.")
    return values


def _as_dates(index: pd.Index, dates: pd.DatetimeIndex, what: str) -> pd.DatetimeIndex:
    """``index`` read as dates comparable with the price dates; a readable error otherwise."""
    if len(index) and (pd.api.types.is_numeric_dtype(index.dtype)
                       or pd.api.types.is_bool_dtype(index.dtype)):
        raise ValueError(f"L'indice {what} deve essere composto da date, non da numeri.")
    try:
        when = pd.DatetimeIndex(pd.to_datetime(index))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"L'indice {what} deve essere composto da date.") from exc
    if when.isna().any():
        raise ValueError(f"L'indice {what} contiene date mancanti.")
    if (when.tz is None) != (dates.tz is None):
        raise ValueError(f"Le date {what} e quelle dei prezzi devono avere lo stesso fuso orario "
                         "(entrambe con fuso o entrambe senza).")
    if when.tz is not None:
        when = when.tz_convert(dates.tz)
    return when


def _roll_forward(dates: pd.DatetimeIndex, when: pd.DatetimeIndex) -> np.ndarray:
    """Row position of the first trading day on or after each date (len(dates) when none)."""
    return dates.searchsorted(when, side="left")


def _target_row(row, assets: list, pos: dict) -> np.ndarray:
    """A target as a weight vector over the assets, NaN where the asset is not to be traded."""
    if isinstance(row, Mapping) and not isinstance(row, pd.Series):
        row = pd.Series(row, dtype=float)
    if not isinstance(row, pd.Series):
        raise ValueError("Il target deve essere una serie di pesi per titolo, oppure None.")
    unknown = [str(k) for k in row.index if k not in pos]
    if unknown:
        raise ValueError(f"Target per titoli non presenti nei prezzi: {', '.join(unknown)}.")
    if not row.index.is_unique:
        raise ValueError("Il target contiene titoli duplicati.")
    out = np.full(len(assets), np.nan)
    try:
        vals = row.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("I pesi target devono essere numerici.") from exc
    for key, val in zip(row.index, vals, strict=True):
        out[pos[key]] = val
    _check_weights(out)
    return out


def _check_weights(w: np.ndarray) -> None:
    spec = w[~np.isnan(w)]
    if np.isinf(spec).any():
        raise ValueError("I pesi target non possono essere infiniti.")
    if (spec < 0).any():
        raise ValueError("I pesi target non possono essere negativi (niente vendite allo scoperto).")


def _frame_schedule(targets: pd.DataFrame, dates: pd.DatetimeIndex, assets: list,
                    lag: int) -> dict[int, np.ndarray]:
    """Execution row -> merged target vector; later decisions override earlier ones per asset."""
    pos = {a: i for i, a in enumerate(assets)}
    if not targets.columns.is_unique:
        raise ValueError("I target contengono colonne duplicate.")
    unknown = [str(c) for c in targets.columns if c not in pos]
    if unknown:
        raise ValueError(f"Target per titoli non presenti nei prezzi: {', '.join(unknown)}.")
    when = _as_dates(targets.index, dates, "dei target")
    try:
        vals = targets.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("I pesi target devono essere numerici.") from exc
    full = np.full((len(targets), len(assets)), np.nan)
    for k, col in enumerate(targets.columns):
        full[:, pos[col]] = vals[:, k]
    _check_weights(full)
    order = np.argsort(when.asi8, kind="stable")
    exec_rows = _roll_forward(dates, when) + lag
    schedule: dict[int, np.ndarray] = {}
    for k in order:
        row = full[k]
        ex = int(exec_rows[k])
        if ex >= len(dates) or np.isnan(row).all():
            continue
        if ex in schedule:
            merged = schedule[ex].copy()
            spec = ~np.isnan(row)
            merged[spec] = row[spec]
            schedule[ex] = merged
        else:
            schedule[ex] = row.copy()
    return schedule


class _Book:
    """Mutable portfolio state during one simulation."""

    def __init__(self, assets: list, fixed: np.ndarray, pct: np.ndarray, *, tax_rate: float,
                 min_trade: float):
        m = len(assets)
        self.assets = assets
        self.fixed = fixed
        self.pct = pct
        self.tax_rate = tax_rate
        self.min_trade = min_trade
        self.cash = 0.0
        self.units = np.zeros(m)
        self.avg = np.zeros(m)
        self.trades: list[tuple] = []
        self.fees = 0.0
        self.taxes = 0.0
        self.traded = 0.0

    def value(self, p: np.ndarray) -> float:
        return self.cash + float(self.units @ p)

    def _record(self, date, j, side, q, price, notional, fee, tax, reason):
        self.trades.append((date, self.assets[j], side, q, price, notional, fee, tax, reason))
        self.fees += fee
        self.taxes += tax
        self.traded += notional

    def sell(self, date, j: int, q: float, price: float, reason: str) -> None:
        notional = q * price
        fee = self.fixed[j] + self.pct[j] * notional
        gain = q * (price - self.avg[j])
        tax = gain * self.tax_rate if gain > 0 else 0.0
        if self.cash + notional - fee - tax < 0:
            return
        self.cash += notional - fee - tax
        left = self.units[j] - q
        if left <= self.units[j] * 1e-12:
            left = 0.0
            self.avg[j] = 0.0
        self.units[j] = left
        self._record(date, j, "sell", q, price, notional, fee, tax, reason)

    def buy(self, date, j: int, notional: float, price: float, fixed: float, reason: str) -> None:
        q = notional / price
        fee = fixed + self.pct[j] * notional
        held = self.units[j]
        self.avg[j] = (held * self.avg[j] + notional) / (held + q)
        self.units[j] = held + q
        self.cash -= notional + fee
        self._record(date, j, "buy", q, price, notional, fee, 0.0, reason)

    def execute(self, date, w: np.ndarray, p: np.ndarray) -> np.ndarray:
        """Trade towards target ``w`` at prices ``p``; returns the mask of specified assets."""
        spec = ~np.isnan(w)
        total = self.value(p)
        if total <= 0 or not spec.any():
            return spec
        current = self.units * p
        other = float(current[~spec].sum()) / total
        ws = np.where(spec, w, 0.0)
        cap = max(1.0 - other, 0.0)
        wsum = float(ws.sum())
        if wsum > cap and wsum > 0:
            ws = ws * (cap / wsum)
        diff = np.where(spec, ws * total - current, 0.0)
        dust = _DUST * total

        for j in np.flatnonzero(spec & (diff < 0)):
            if current[j] <= dust:
                continue
            if ws[j] == 0.0:
                q = self.units[j]
            else:
                notional = -diff[j]
                if notional <= dust:
                    continue
                q = min(notional / p[j], self.units[j])
            if q * p[j] < self.min_trade:
                continue
            self.sell(date, j, q, p[j], "target")

        buys = [(j, float(diff[j])) for j in np.flatnonzero(spec & (diff > 0))
                if diff[j] > dust and diff[j] >= self.min_trade]
        scale = 1.0
        while buys:
            gross = sum(b * (1.0 + self.pct[j]) for j, b in buys)
            fixed = sum(self.fixed[j] for j, _ in buys)
            if gross + fixed <= self.cash:
                scale = 1.0
                break
            scale = (self.cash - fixed) / gross
            if scale <= 0:
                buys = []
                break
            kept = [(j, b) for j, b in buys if scale * b >= self.min_trade and scale * b > dust]
            if len(kept) == len(buys):
                break
            buys = kept
        for j, b in buys:
            self.buy(date, j, scale * b, p[j], self.fixed[j], "target")
        if self.cash < 0:
            self.cash = 0.0
        return spec

    def reinvest(self, date, j: int, amount: float, price: float) -> None:
        amount = min(amount, self.cash)
        notional = amount / (1.0 + self.pct[j])
        if notional <= 0 or notional < self.min_trade:
            return
        self.buy(date, j, notional, price, 0.0, "dividend")
        if self.cash < 0:
            self.cash = 0.0


def simulate(
    prices: pd.DataFrame,
    targets: pd.DataFrame | TargetFn,
    *, initial: float = 10_000.0,
    costs: TradingCosts | None = None,
    kinds: Mapping[str, str] | None = None,
    lag: int = 1,
    contributions: pd.Series | None = None,
    deposit_fee_pct: float = 0.0,
    cash_rate: float = 0.0,
    tax_rate: float = 0.0,
    min_trade: float = 0.0,
    dividends: pd.DataFrame | None = None, dividend_tax: float = 0.0, reinvest_dividends: bool = False,
) -> SimResult:
    """Run target weights through daily closes with fees, taxes, cash flows and dividends."""
    p_all = _check_prices(prices)
    dates = prices.index
    assets = list(prices.columns)
    n, m = p_all.shape
    pos = {a: i for i, a in enumerate(assets)}

    if isinstance(lag, bool) or int(lag) != lag:
        raise ValueError("Il ritardo di esecuzione (lag) deve essere un numero intero.")
    lag = int(lag)
    if lag < 0:
        raise ValueError("Il ritardo di esecuzione (lag) non può essere negativo.")
    if not np.isfinite(initial) or initial < 0:
        raise ValueError("Il capitale iniziale non può essere negativo.")
    if not 0.0 <= deposit_fee_pct < 1.0:
        raise ValueError("La commissione sui versamenti deve essere tra 0 e 1.")
    if not 0.0 <= tax_rate <= 1.0:
        raise ValueError("L'aliquota sulle plusvalenze deve essere tra 0 e 1.")
    if not 0.0 <= dividend_tax <= 1.0:
        raise ValueError("L'aliquota sui dividendi deve essere tra 0 e 1.")
    if not np.isfinite(cash_rate) or cash_rate <= -1.0:
        raise ValueError("Il tasso sulla liquidità deve essere maggiore di -100%.")
    if not np.isfinite(min_trade) or min_trade < 0:
        raise ValueError("L'importo minimo per ordine non può essere negativo.")

    costs = TradingCosts() if costs is None else costs
    kinds = kinds or {}
    bad_kinds = sorted({str(kinds[a]) for a in assets if a in kinds and kinds[a] not in ASSET_KINDS})
    if bad_kinds:
        raise ValueError(f"Tipo di strumento sconosciuto: {', '.join(bad_kinds)} "
                         f"(ammessi: {', '.join(ASSET_KINDS)}).")
    per_side = [costs.per_side(kinds.get(a, "stock")) for a in assets]
    fixed = np.array([f for f, _ in per_side], dtype=float)
    pct = np.array([c for _, c in per_side], dtype=float)

    schedule: dict[int, np.ndarray] = {}
    target_fn = None
    if callable(targets) and not isinstance(targets, pd.DataFrame):
        target_fn = targets
    elif isinstance(targets, pd.DataFrame):
        schedule = _frame_schedule(targets, dates, assets, lag)
    else:
        raise ValueError("I target devono essere una tabella di pesi o una funzione.")

    flows_in = np.zeros(n)
    if contributions is not None and len(contributions):
        if not isinstance(contributions, pd.Series):
            raise ValueError("I versamenti devono essere una serie di importi indicizzata per data.")
        c_when = _as_dates(contributions.index, dates, "dei versamenti")
        try:
            c_vals = contributions.to_numpy(dtype=float)
        except (TypeError, ValueError) as exc:
            raise ValueError("I versamenti devono essere importi indicizzati per data.") from exc
        if not np.isfinite(c_vals).all():
            raise ValueError("I versamenti contengono importi mancanti o non finiti.")
        rows = _roll_forward(dates, c_when)
        ok = rows < n
        np.add.at(flows_in, rows[ok], c_vals[ok])

    div_all = None
    if dividends is not None:
        if (not isinstance(dividends, pd.DataFrame) or dividends.shape != prices.shape
                or not dividends.index.equals(dates)
                or set(dividends.columns) != set(assets) or not dividends.columns.is_unique):
            raise ValueError("I dividendi devono avere le stesse date e gli stessi titoli dei prezzi.")
        try:
            div_all = dividends[assets].fillna(0.0).to_numpy(dtype=float)
        except (TypeError, ValueError) as exc:
            raise ValueError("I dividendi devono essere numerici.") from exc
        if not np.isfinite(div_all).all() or (div_all < 0).any():
            raise ValueError("I dividendi devono essere importi finiti e non negativi.")

    days = np.zeros(n)
    if n > 1:
        days[1:] = np.asarray((dates[1:] - dates[:-1]).total_seconds(), dtype=float) / 86_400
    growth = (1.0 + cash_rate) ** (days / 365.25)

    book = _Book(assets, fixed, pct, tax_rate=tax_rate, min_trade=min_trade)
    equity = np.zeros(n)
    cash_out = np.zeros(n)
    units_out = np.zeros((n, m))
    flow = np.zeros(n)
    pre_flow = np.zeros(n)
    post_flow = np.zeros(n)
    paid_in = np.zeros(n)
    fee_in = np.zeros(n)
    div_net = np.zeros(n)
    deposit_fees = 0.0
    div_taxes = 0.0

    for i in range(n):
        date = dates[i]
        p = p_all[i]
        if i:
            book.cash *= growth[i]

        div_cash = None
        if div_all is not None and book.units.any():
            gross = book.units * div_all[i]
            if gross.any():
                div_cash = gross * (1.0 - dividend_tax)
                div_taxes += float((gross - div_cash).sum())
                div_net[i] = float(div_cash.sum())
                book.cash += div_net[i]

        pre_flow[i] = book.value(p)
        for paid in ((initial, flows_in[0]) if i == 0 else (flows_in[i],)):
            if paid > 0:
                fee = paid * deposit_fee_pct
                deposit_fees += fee
                fee_in[i] += fee
                paid_in[i] += paid
                book.cash += paid - fee
                flow[i] += paid
            elif paid < 0:
                out = min(-paid, max(book.cash, 0.0))
                book.cash -= out
                flow[i] -= out
        post_flow[i] = book.value(p)

        traded = np.zeros(m, dtype=bool)
        if target_fn is not None and lag == 0:
            row = _call(target_fn, date, book, p, prices, i, assets, pos)
            if row is not None:
                schedule[i] = row
        if i in schedule:
            traded = book.execute(date, schedule.pop(i), p)
        if reinvest_dividends and div_cash is not None:
            for j in np.flatnonzero((div_cash > 0) & ~traded):
                book.reinvest(date, int(j), float(div_cash[j]), p[j])
        if target_fn is not None and lag > 0:
            row = _call(target_fn, date, book, p, prices, i, assets, pos)
            if row is not None and i + lag < n:
                schedule[i + lag] = row

        cash_out[i] = book.cash
        units_out[i] = book.units
        equity[i] = book.value(p)

    twr = _time_weighted(equity, pre_flow, paid_in, fee_in, post_flow)

    with np.errstate(invalid="ignore", divide="ignore"):
        weights = np.where(equity[:, None] > 0, units_out * p_all / equity[:, None], 0.0)

    if book.trades:
        trades = pd.DataFrame(book.trades, columns=TRADE_COLUMNS)
        trades = trades.astype({"ticker": "str", "side": "str", "reason": "str",
                                "units": float, "price": float, "notional": float,
                                "fee": float, "tax": float})
    else:
        trades = _empty_trades(dates.dtype)

    years = (dates[-1] - dates[0]).days / 365.25
    mean_equity = float(equity.mean())
    turnover = (book.traded / mean_equity / years
                if years > 0 and mean_equity > 0 else float("nan"))

    return SimResult(
        equity=pd.Series(equity, index=dates, name="equity"),
        twr=pd.Series(twr, index=dates, name="twr"),
        cash=pd.Series(cash_out, index=dates, name="cash"),
        units=pd.DataFrame(units_out, index=dates, columns=prices.columns),
        weights=pd.DataFrame(weights, index=dates, columns=prices.columns),
        trades=trades,
        invested=pd.Series(np.cumsum(flow), index=dates, name="invested"),
        dividends=pd.Series(div_net, index=dates, name="dividends"),
        fees=float(book.fees),
        taxes=float(book.taxes + div_taxes),
        deposit_fees=float(deposit_fees),
        turnover=float(turnover),
    )


def _time_weighted(equity: np.ndarray, pre_flow: np.ndarray, paid_in: np.ndarray,
                   fee_in: np.ndarray, post_flow: np.ndarray) -> np.ndarray:
    """Value index of one unit invested, with each close split at its external flows.

    Three links per close: the market move on the money already there
    (``pre_flow / equity[t-1]``), the deposit fee on the money after the deposit,
    and the trading costs on the money left after the flows
    (``equity / post_flow``). Without costs on a flow day this is exactly
    ``(equity[t] - flow[t]) / equity[t-1]``; with costs it charges them to the
    money they were paid on, so a large deposit after a small balance cannot
    push the index below zero, and a close that empties the account keeps it.
    """
    n = len(equity)
    twr = np.ones(n)
    level = 1.0
    for i in range(n):
        if i and equity[i - 1] > 0:
            level *= pre_flow[i] / equity[i - 1]
        base = pre_flow[i] + paid_in[i]
        if base > 0 and fee_in[i] > 0:
            level *= (base - fee_in[i]) / base
        if post_flow[i] > 0:
            level *= equity[i] / post_flow[i]
        twr[i] = level
    return twr


def _call(fn, date, book: _Book, p: np.ndarray, prices: pd.DataFrame, i: int, assets: list,
          pos: dict) -> np.ndarray | None:
    total = book.value(p)
    w = book.units * p / total if total > 0 else np.zeros(len(assets))
    row = fn(date, pd.Series(w, index=prices.columns, dtype=float), prices.iloc[: i + 1])
    if row is None:
        return None
    vec = _target_row(row, assets, pos)
    if np.isnan(vec).all():
        return None
    return vec
