"""Long-only portfolio optimisation with numpy only, and the out-of-sample checks that keep it honest.

Every optimiser works on the set ``{w : sum(w) = 1, min_weight <= w_i <= max_weight}``.
The quadratic problems (minimum variance, mean-variance) are solved exactly
by a primal active-set method; the best-ratio mixes (maximum Sharpe, maximum
diversification) are found exactly as a root on the mean-variance path.
Expected returns are the weakest input of all: every result that depends on
them says so.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from tradingagents.quant import metrics as qm
from tradingagents.quant.costs import TradingCosts
from tradingagents.quant.engine import simulate
from tradingagents.quant.portfolio import (
    REBALANCE_LABELS,
    _common_window,
    diversification_ratio,
    effective_bets,
    rebalance_dates,
    risk_contributions,
)
from tradingagents.quant.util import downsample, periods_per_year, to_jsonable

MU_NOTE = ("Questo metodo usa i rendimenti medi del passato, che sono l'input più debole: pochi "
           "anni diversi bastano a cambiare molto i pesi. Il risultato è una stima basata su "
           "ipotesi, non una previsione.")
DEGENERATE_NOTE = ("La matrice di covarianza non è utilizzabile (valori mancanti oppure prezzi "
                   "tutti fermi): al suo posto si usano pesi uguali.")
NOT_CONVERGED_NOTE = ("L'ottimizzazione si è fermata prima della piena convergenza: i pesi sono "
                      "una buona approssimazione, non la soluzione esatta.")

METHODS: dict[str, dict] = {
    "equal_weight": {
        "label": "Pesi uguali",
        "description": "Ogni titolo riceve la stessa quota. Non usa nessuna stima: è il "
                       "confronto più onesto per qualunque metodo più complicato.",
        "needs_expected_returns": False,
    },
    "inverse_volatility": {
        "label": "Inverso della volatilità",
        "description": "Ogni titolo pesa in proporzione inversa alla sua oscillazione: i titoli "
                       "più tranquilli ricevono di più. Ignora le correlazioni.",
        "needs_expected_returns": False,
    },
    "min_variance": {
        "label": "Varianza minima",
        "description": "Cerca la combinazione che nel passato ha oscillato meno, tenendo conto "
                       "di come i titoli si muovono insieme. Non usa i rendimenti attesi.",
        "needs_expected_returns": False,
    },
    "risk_parity": {
        "label": "Parità di rischio",
        "description": "Ogni titolo contribuisce in parti uguali al rischio totale del "
                       "portafoglio, invece che al capitale.",
        "needs_expected_returns": False,
    },
    "max_diversification": {
        "label": "Massima diversificazione",
        "description": "Cerca la combinazione in cui le oscillazioni dei titoli si compensano "
                       "di più tra loro (massimo rapporto di diversificazione).",
        "needs_expected_returns": False,
    },
    "max_sharpe": {
        "label": "Massimo Sharpe (stima)",
        "description": "Cerca il miglior rapporto tra rendimento atteso e rischio. Dipende dai "
                       "rendimenti medi del passato, che sono molto instabili.",
        "needs_expected_returns": True,
    },
}

METRICS: dict[str, dict] = {
    "sharpe": {"label": "indice di Sharpe", "higher_is_better": True, "fmt": "ratio"},
    "sortino": {"label": "indice di Sortino", "higher_is_better": True, "fmt": "ratio"},
    "cagr": {"label": "rendimento annuo composto", "higher_is_better": True, "fmt": "pct"},
    "total_return": {"label": "rendimento totale", "higher_is_better": True, "fmt": "pct"},
    "volatility": {"label": "volatilità", "higher_is_better": False, "fmt": "pct"},
    "max_drawdown": {"label": "calo massimo", "higher_is_better": True, "fmt": "pct"},
    "calmar": {"label": "indice di Calmar", "higher_is_better": True, "fmt": "ratio"},
}

_TOL = 1e-10
_MAX_ITER = 20_000


# --------------------------------------------------------------------------- formatting


def _pct(x: float, digits: int = 1) -> str:
    if x is None or not math.isfinite(x):
        return "n/d"
    return f"{x * 100:.{digits}f}%".replace(".", ",")


def _num(x: float, digits: int = 2) -> str:
    if x is None or not math.isfinite(x):
        return "n/d"
    return f"{x:.{digits}f}".replace(".", ",")


def _fmt_metric(metric: str, x: float) -> str:
    return _pct(x) if METRICS[metric]["fmt"] == "pct" else _num(x)


# Sharpe ratios closer than this are reported as a tie: the estimate is noisier than that.
_SHARPE_TIE = 0.05


def _sharpe_compare(a: float, b: float) -> str:
    """``better``, ``worse``, ``tie`` or ``unknown`` for Sharpe ``a`` against ``b``."""
    if not (math.isfinite(a) and math.isfinite(b)):
        return "unknown"
    if a - b > _SHARPE_TIE:
        return "better"
    if b - a > _SHARPE_TIE:
        return "worse"
    return "tie"


# --------------------------------------------------------------------------- estimates


def _clean_returns(returns: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(returns, pd.DataFrame) or returns.shape[1] == 0:
        raise ValueError("Rendimenti mancanti: serve una tabella con una colonna per titolo.")
    r = returns.astype(float).replace([np.inf, -np.inf], np.nan).dropna(how="any")
    if len(r) < 3:
        raise ValueError("Servono almeno tre rendimenti comuni a tutti i titoli per stimare il "
                         "rischio.")
    return r


def _ppy_of(r: pd.DataFrame, ppy: float | None) -> float:
    p = periods_per_year(r.index) if ppy is None else float(ppy)
    return p if math.isfinite(p) and p > 0 else 252.0


def ledoit_wolf_shrinkage(returns: pd.DataFrame) -> float:
    """Ledoit-Wolf (2004) intensity towards the constant-correlation target, in [0, 1]."""
    r = _clean_returns(returns)
    x = r.to_numpy(dtype=float)
    t, n = x.shape
    if n < 2:
        return 0.0
    x = x - x.mean(axis=0)
    s = x.T @ x / t
    var = np.diag(s).copy()
    if not (var > 0).all():
        return 0.0
    sd = np.sqrt(var)
    corr = s / np.outer(sd, sd)
    rbar = (corr.sum() - n) / (n * (n - 1))
    f = rbar * np.outer(sd, sd)
    np.fill_diagonal(f, var)
    y = x ** 2
    pi_mat = y.T @ y / t - s ** 2
    pi_hat = float(pi_mat.sum())
    theta = (x ** 3).T @ x / t - var[:, None] * s
    np.fill_diagonal(theta, 0.0)
    rho = float(np.trace(pi_mat) + rbar * np.sum(np.outer(1.0 / sd, sd) * theta))
    gamma = float(np.sum((f - s) ** 2))
    if not gamma > 0:
        return 0.0
    kappa = (pi_hat - rho) / gamma
    return float(min(1.0, max(0.0, kappa / t)))


def covariance(returns: pd.DataFrame, *, method: str = "ledoit_wolf", ppy: float | None = None,
               shrinkage: float | None = None) -> pd.DataFrame:
    """Annualised covariance of periodic returns: ``sample`` or ``ledoit_wolf``.

    ``ledoit_wolf`` shrinks the sample covariance towards the
    constant-correlation matrix with the intensity estimated from the data
    (``shrinkage`` forces it). The intensity is kept in ``attrs["shrinkage"]``.
    """
    if method not in ("sample", "ledoit_wolf"):
        raise ValueError(f"Stima della covarianza sconosciuta: {method!r} (ammesse: sample, "
                         "ledoit_wolf).")
    r = _clean_returns(returns)
    p = _ppy_of(r, ppy)
    sample = r.cov().to_numpy(dtype=float)
    delta = 0.0
    out = sample
    if method == "ledoit_wolf" and r.shape[1] >= 2:
        var = np.diag(sample)
        if (var > 0).all():
            delta = ledoit_wolf_shrinkage(r) if shrinkage is None else \
                float(min(1.0, max(0.0, float(shrinkage))))
            sd = np.sqrt(var)
            n = len(var)
            rbar = ((sample / np.outer(sd, sd)).sum() - n) / (n * (n - 1))
            target = rbar * np.outer(sd, sd)
            np.fill_diagonal(target, var)
            out = delta * target + (1.0 - delta) * sample
    cov = pd.DataFrame(out * p, index=r.columns, columns=r.columns)
    cov.attrs["method"] = method
    cov.attrs["shrinkage"] = delta
    cov.attrs["periods_per_year"] = p
    return cov


def expected_returns(returns: pd.DataFrame, *, method: str = "shrunk",
                     ppy: float | None = None) -> pd.Series:
    """Annualised mean returns; ``shrunk`` moves each halfway towards the average of all assets."""
    if method not in ("mean", "shrunk"):
        raise ValueError(f"Stima dei rendimenti sconosciuta: {method!r} (ammesse: mean, shrunk).")
    r = _clean_returns(returns)
    mu = r.mean() * _ppy_of(r, ppy)
    if method == "shrunk":
        mu = 0.5 * mu + 0.5 * float(mu.mean())
    mu.attrs["method"] = method
    return mu.astype(float)


# --------------------------------------------------------------------------- feasible set


def _bounds(n: int, min_weight: float, max_weight: float) -> tuple[float, float]:
    lo, hi = float(min_weight), float(max_weight)
    if n < 1:
        raise ValueError("Serve almeno un titolo.")
    if not (math.isfinite(lo) and math.isfinite(hi)) or lo < 0 or hi <= 0 or lo > hi:
        raise ValueError("Pesi minimo e massimo non validi: servono 0 <= minimo <= massimo, con "
                         "massimo maggiore di zero.")
    if hi * n < 1.0 - 1e-12:
        raise ValueError(f"Con {n} titoli e un peso massimo del {_pct(hi)} non si arriva al 100%: "
                         f"il peso massimo deve essere almeno {_pct(1.0 / n)}.")
    if lo * n > 1.0 + 1e-12:
        raise ValueError(f"Con {n} titoli e un peso minimo del {_pct(lo)} si supera il 100%: il "
                         f"peso minimo può essere al massimo {_pct(1.0 / n)}.")
    return lo, min(hi, 1.0)


def project_bounded_simplex(v: np.ndarray | Sequence[float], min_weight: float = 0.0,
                            max_weight: float = 1.0) -> np.ndarray:
    """Closest point (Euclidean) to ``v`` with weights summing to 1 inside the bounds.

    The solution is ``clip(v - tau, lo, hi)``; the shift ``tau`` is found by
    bisection over the sorted breakpoints of that piecewise-linear sum, then
    solved exactly on the last linear piece.
    """
    v = np.asarray(v, dtype=float)
    n = v.shape[0]
    lo, hi = _bounds(n, min_weight, max_weight)
    if hi - lo <= 1e-15:
        return np.full(n, lo)
    bps = np.sort(np.concatenate([v - lo, v - hi]))

    def total(tau: float) -> float:
        return float(np.clip(v - tau, lo, hi).sum())

    a, b = 0, len(bps) - 1
    while b - a > 1:
        m = (a + b) // 2
        if total(bps[m]) >= 1.0:
            a = m
        else:
            b = m
    ta, tb = bps[a], bps[b]
    fa, fb = total(ta), total(tb)
    tau = ta if fa == fb else ta + (fa - 1.0) * (tb - ta) / (fa - fb)
    return np.clip(v - tau, lo, hi)


def _project_rows(v: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """Row-wise projection onto the bounded simplex by plain bisection on the shift."""
    t_lo = v.min(axis=1) - hi
    t_hi = v.max(axis=1) - lo
    for _ in range(100):
        mid = 0.5 * (t_lo + t_hi)
        s = np.clip(v - mid[:, None], lo, hi).sum(axis=1)
        above = s > 1.0
        t_lo = np.where(above, mid, t_lo)
        t_hi = np.where(above, t_hi, mid)
    return np.clip(v - (0.5 * (t_lo + t_hi))[:, None], lo, hi)


def _corner(c: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """The feasible point that maximises ``c . w`` (fill the best assets up to the cap)."""
    n = len(c)
    w = np.full(n, lo)
    left = 1.0 - lo * n
    for i in np.argsort(-c, kind="stable"):
        add = min(hi - lo, left)
        w[i] += add
        left -= add
        if left <= 1e-15:
            break
    return w


def _solve_qp(q: np.ndarray, c: np.ndarray, lo: float, hi: float,
              x0: np.ndarray | None = None) -> tuple[np.ndarray, bool]:
    """Minimise ``0.5 w'Qw - c.w`` on the bounded simplex, exactly (primal active set).

    Each step solves the equality-constrained problem on the free weights
    with the others held at their bound, moves as far as feasibility allows,
    and frees the bound with the most negative multiplier at a stationary
    point. A tiny ridge keeps a singular covariance solvable. Falls back to
    projected gradient descent if the active set cycles.
    """
    n = len(c)
    if n == 1:
        return np.ones(1), True
    if hi - lo <= 1e-15:
        return np.full(n, lo), True
    ridge = 1e-12 * max(float(np.trace(q)) / n, 1e-300)
    qr = np.array(q, dtype=float)
    qr.flat[:: n + 1] += ridge
    if x0 is None:
        x = project_bounded_simplex(np.full(n, 1.0 / n), lo, hi)
    else:
        x = np.array(x0, dtype=float)
        if not (abs(float(x.sum()) - 1.0) < 1e-12 and float(x.min()) >= lo - 1e-13
                and float(x.max()) <= hi + 1e-13):
            x = project_bounded_simplex(x, lo, hi)
    snap = 1e-13
    status = np.where(x <= lo + snap, -1, np.where(x >= hi - snap, 1, 0))
    x = np.where(status < 0, lo, np.where(status > 0, hi, x))
    if (status == 0).any():
        x[status == 0] += (1.0 - x.sum()) / int((status == 0).sum())
    for _ in range(20 * n + 50):
        free = np.flatnonzero(status == 0)
        g = qr @ x - c
        gscale = 1.0 + float(np.max(np.abs(g)))
        if free.size:
            k = free.size
            kkt = np.zeros((k + 1, k + 1))
            kkt[:k, :k] = qr[free][:, free]
            kkt[:k, k] = 1.0
            kkt[k, :k] = 1.0
            rhs = np.zeros(k + 1)
            rhs[:k] = -g[free]
            try:
                sol = np.linalg.solve(kkt, rhs)
            except np.linalg.LinAlgError:
                sol = np.linalg.lstsq(kkt, rhs, rcond=None)[0]
            p, nu = sol[:k], float(sol[k])
            if np.max(np.abs(p)) > 1e-14:
                with np.errstate(divide="ignore", invalid="ignore"):
                    room = np.where(p < 0, (lo - x[free]) / p, np.where(p > 0, (hi - x[free]) / p,
                                                                       np.inf))
                room = np.maximum(room, 0.0)
                j = int(np.argmin(room))
                alpha = min(1.0, float(room[j]))
                x[free] += alpha * p
                if alpha < 1.0:
                    status[free[j]] = -1 if p[j] < 0 else 1
                    x[free[j]] = lo if p[j] < 0 else hi
                continue
            at_lo, at_hi = status < 0, status > 0
            mult = np.where(at_lo, g + nu, np.where(at_hi, -(g + nu), np.inf))
            worst = int(np.argmin(mult))
            if mult[worst] >= -1e-12 * gscale:
                break
            status[worst] = 0
            continue
        # Every weight sits on a bound: the budget multiplier is any value in an interval.
        lo_set, hi_set = status < 0, status > 0
        nu_min = float(np.max(-g[lo_set])) if lo_set.any() else -np.inf
        nu_max = float(np.min(-g[hi_set])) if hi_set.any() else np.inf
        if nu_min <= nu_max + 1e-12 * gscale:
            break
        cand = np.flatnonzero(lo_set)
        status[cand[int(np.argmin(g[cand]))]] = 0
    else:
        return _solve_qp_fista(q, c, lo, hi, x)
    x = np.clip(x, lo, hi)
    free = status == 0
    drift = 1.0 - float(x.sum())
    if free.any() and abs(drift) > 0:
        x[free] = np.clip(x[free] + drift / int(free.sum()), lo, hi)
    return x, True


def _solve_qp_fista(q: np.ndarray, c: np.ndarray, lo: float, hi: float,
                    x0: np.ndarray | None = None, *, lmax: float | None = None, tol: float = _TOL,
                    max_iter: int = _MAX_ITER) -> tuple[np.ndarray, bool]:
    """Minimise ``0.5 w'Qw - c.w`` on the bounded simplex (FISTA with adaptive restart)."""
    n = len(c)
    if lmax is None:
        lmax = float(np.linalg.eigvalsh(q)[-1]) if n else 0.0
    if not lmax > 0:
        return _corner(c, lo, hi), True
    step = 1.0 / lmax
    x = project_bounded_simplex(np.full(n, 1.0 / n) if x0 is None else x0, lo, hi)
    y = x.copy()
    t = 1.0
    for _ in range(max_iter):
        x_new = project_bounded_simplex(y - step * (q @ y - c), lo, hi)
        diff = x_new - x
        if np.max(np.abs(diff)) < tol:
            return x_new, True
        if float(np.dot(y - x_new, diff)) > 0:
            t = 1.0
            y = x_new
        else:
            t_new = 0.5 * (1.0 + math.sqrt(1.0 + 4.0 * t * t))
            y = x_new + ((t - 1.0) / t_new) * diff
            t = t_new
        x = x_new
    return x, False


def _cov_array(cov: pd.DataFrame) -> tuple[list, np.ndarray, bool]:
    if not isinstance(cov, pd.DataFrame) or cov.shape[0] != cov.shape[1] or cov.shape[0] == 0:
        raise ValueError("La matrice di covarianza deve essere una tabella quadrata non vuota.")
    if list(cov.index) != list(cov.columns):
        cov = cov.loc[cov.index, cov.index]
    c = cov.to_numpy(dtype=float)
    bad = not np.isfinite(c).all()
    if not bad:
        c = 0.5 * (c + c.T)
        bad = not float(np.max(np.diag(c))) > 0
    return list(cov.index), c, bad


def _series(w: np.ndarray, names: list, notes: list[str] | None = None) -> pd.Series:
    s = pd.Series(np.asarray(w, dtype=float), index=names, dtype=float)
    s.attrs["notes"] = list(notes or [])
    return s


def _cap_redistribute(raw: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """Weights proportional to ``raw``; any that break a bound are pinned there and the rest rescaled."""
    raw = np.maximum(np.asarray(raw, dtype=float), 0.0)
    n = len(raw)
    at_hi = np.zeros(n, dtype=bool)
    at_lo = np.zeros(n, dtype=bool)
    w = np.full(n, 1.0 / n)
    for _ in range(2 * n + 2):
        free = ~(at_hi | at_lo)
        w = np.where(at_hi, hi, np.where(at_lo, lo, 0.0))
        if not free.any():
            return w
        rem = 1.0 - hi * at_hi.sum() - lo * at_lo.sum()
        base = raw[free]
        w[free] = base / base.sum() * rem if base.sum() > 0 else rem / free.sum()
        new_hi = free & (w > hi + 1e-12)
        new_lo = free & (w < lo - 1e-12)
        if not new_hi.any() and not new_lo.any():
            return w
        at_hi |= new_hi
        at_lo |= new_lo
    return project_bounded_simplex(w, lo, hi)


def _align_mu(mu: pd.Series, names: list) -> np.ndarray:
    if not isinstance(mu, pd.Series):
        raise ValueError("I rendimenti attesi devono essere una serie con un valore per titolo.")
    missing = [str(n) for n in names if n not in mu.index]
    if missing:
        raise ValueError(f"Rendimento atteso mancante per: {', '.join(missing)}.")
    m = mu.reindex(names).to_numpy(dtype=float)
    if not np.isfinite(m).all():
        raise ValueError("I rendimenti attesi contengono valori non validi.")
    return m


# --------------------------------------------------------------------------- optimisers


def equal_weight(assets: Sequence[str]) -> pd.Series:
    """The same weight for every asset."""
    names = list(assets)
    if not names:
        raise ValueError("Serve almeno un titolo.")
    return _series(np.full(len(names), 1.0 / len(names)), names)


def inverse_volatility(cov: pd.DataFrame, *, max_weight: float = 1.0,
                       min_weight: float = 0.0) -> pd.Series:
    """Weights proportional to one over each asset's volatility, capped at ``max_weight``."""
    names, c, bad = _cov_array(cov)
    lo, hi = _bounds(len(names), min_weight, max_weight)
    sd = np.sqrt(np.clip(np.diag(c), 0.0, None)) if not bad else np.zeros(len(names))
    if bad or not (sd > 0).all():
        return _series(project_bounded_simplex(np.full(len(names), 1.0 / len(names)), lo, hi),
                       names, [DEGENERATE_NOTE])
    return _series(_cap_redistribute(1.0 / sd, lo, hi), names)


def min_variance(cov: pd.DataFrame, *, max_weight: float = 1.0,
                 min_weight: float = 0.0) -> pd.Series:
    """The fully invested long-only mix with the lowest variance."""
    names, c, bad = _cov_array(cov)
    lo, hi = _bounds(len(names), min_weight, max_weight)
    n = len(names)
    if bad:
        return _series(project_bounded_simplex(np.full(n, 1.0 / n), lo, hi), names,
                       [DEGENERATE_NOTE])
    w, ok = _min_variance_np(c, lo, hi)
    return _series(w, names, [] if ok else [NOT_CONVERGED_NOTE])


def _min_variance_np(c: np.ndarray, lo: float, hi: float) -> tuple[np.ndarray, bool]:
    sd = np.sqrt(np.clip(np.diag(c), 0.0, None))
    x0 = _cap_redistribute(np.where(sd > 0, 1.0 / np.where(sd > 0, sd, 1.0), 1.0), lo, hi)
    return _solve_qp(c, np.zeros(len(c)), lo, hi, x0)


def _erc_sweeps(c: np.ndarray, y: np.ndarray, free: np.ndarray, b: float,
                max_sweeps: int = 5000) -> tuple[np.ndarray, bool]:
    """Cyclical coordinate descent on ``0.5 y'Cy - b * sum(log y_free)`` with the other entries fixed.

    At the optimum every free asset has the same absolute risk contribution
    ``y_i (C y)_i = b``. The problem is strictly convex, so the sweeps converge.
    """
    y = y.copy()
    idx = np.flatnonzero(free)
    diag = np.diag(c)
    for _ in range(max_sweeps):
        biggest = 0.0
        for i in idx:
            s = float(c[i] @ y) - diag[i] * y[i]
            new = (-s + math.sqrt(s * s + 4.0 * diag[i] * b)) / (2.0 * diag[i])
            biggest = max(biggest, abs(new - y[i]) / max(new, 1e-300))
            y[i] = new
        if biggest < 1e-12:
            return y, True
    return y, False


def risk_parity(cov: pd.DataFrame, *, max_weight: float = 1.0) -> pd.Series:
    """Equal risk contributions, long-only; a binding cap pins the asset and the rest share the risk.

    Solved by cyclical coordinate descent on the convex risk-budgeting problem
    (Spinu 2013; Griveau-Billion, Richard and Roncalli 2013), which always
    converges. With a binding ``max_weight`` the capped assets stay at the cap
    and the others keep equal contributions among themselves.
    """
    names, c, bad = _cov_array(cov)
    n = len(names)
    lo, hi = _bounds(n, 0.0, max_weight)
    var_i = np.diag(c) if not bad else np.zeros(n)
    if bad or not (var_i > 0).all():
        return _series(project_bounded_simplex(np.full(n, 1.0 / n), lo, hi), names,
                       [DEGENERATE_NOTE])
    w, ok = _risk_parity_np(c, hi)
    return _series(w, names, [] if ok else [NOT_CONVERGED_NOTE])


def _risk_parity_np(c: np.ndarray, hi: float) -> tuple[np.ndarray, bool]:
    n = len(c)
    sd = np.sqrt(np.diag(c))
    free = np.ones(n, dtype=bool)
    y, ok = _erc_sweeps(c, 1.0 / sd / n, free, 1.0 / n)
    w = y / y.sum()
    pinned = np.zeros(n, dtype=bool)
    for _ in range(n):
        over = ~pinned & (w > hi + 1e-12)
        if not over.any():
            break
        pinned |= over
        free = ~pinned
        rem = 1.0 - hi * pinned.sum()
        if rem <= 1e-12 or not free.any():
            w = np.where(pinned, hi, 0.0)
            break
        w, ok_b = _erc_capped(c, w, pinned, hi, rem)
        ok = ok and ok_b
    return w, ok


def _erc_capped(c: np.ndarray, w: np.ndarray, pinned: np.ndarray, hi: float,
                rem: float) -> tuple[np.ndarray, bool]:
    """Free weights with equal risk contributions summing to ``rem``; pinned ones held at ``hi``."""
    free = ~pinned
    y = np.where(pinned, hi, np.maximum(w, 1e-12))
    y[free] *= rem / y[free].sum()

    def solve(b: float) -> tuple[np.ndarray, bool]:
        return _erc_sweeps(c, y, free, b)

    lo_b, hi_b = 1e-12, 1e-12
    x, ok = solve(hi_b)
    while x[free].sum() < rem and hi_b < 1e6:
        lo_b, hi_b = hi_b, hi_b * 10.0
        x, ok = solve(hi_b)
    if x[free].sum() < rem:
        return np.where(pinned, hi, x) / max(x.sum(), 1e-300), False
    for _ in range(100):
        mid = math.sqrt(lo_b * hi_b)
        x, ok = solve(mid)
        if x[free].sum() < rem:
            lo_b = mid
        else:
            hi_b = mid
        y = x
        if hi_b / lo_b < 1.0 + 1e-13:
            break
    out = np.where(pinned, hi, x)
    out[free] *= rem / out[free].sum()
    return out, ok


def _path_point(m: np.ndarray, c: np.ndarray, lo: float, hi: float, t: float,
                x0: np.ndarray | None) -> np.ndarray:
    """The mean-variance mix ``argmin 0.5 w'Cw - t mu.w`` (t = 0 is the minimum-variance mix)."""
    return _solve_qp(c, t * m, lo, hi, x0)[0]


def _path_root(m: np.ndarray, c: np.ndarray, lo: float, hi: float,
               g: Callable[[np.ndarray, float], float], a: float, wa: np.ndarray, ga: float,
               b: float, wb: np.ndarray, gb: float, scale: float) -> np.ndarray:
    """The mix ``w(t)`` on the mean-variance path where ``g(w(t), t) = 0``, with ``ga > 0 > gb``.

    ``w(t)`` is piecewise linear in ``t`` and every ``g`` used here is affine
    on each piece, so false position is exact once both ends share a piece;
    a bisection step is taken whenever one end keeps moving alone.
    """
    side = 0
    for _ in range(200):
        if b - a <= 1e-15 * b:
            break
        t = a + ga * (b - a) / (ga - gb)
        if abs(side) >= 2 or not a < t < b:
            t = math.sqrt(a * b) if a > 0 and b > 8.0 * a else (0.25 * b if a == 0 else 0.5 * (a + b))
            side = 0
        w = _path_point(m, c, lo, hi, t, wa if t - a < b - t else wb)
        gt = g(w, t)
        if abs(gt) <= 1e-13 * scale:
            return w
        if gt > 0:
            a, wa, ga = t, w, gt
            side = side + 1 if side > 0 else 1
        else:
            b, wb, gb = t, w, gt
            side = side - 1 if side < 0 else -1
    return wa if abs(ga) <= abs(gb) else wb


def _path_end(m: np.ndarray, c: np.ndarray, lo: float, hi: float,
              g: Callable[[np.ndarray, float], float], w0: np.ndarray,
              t: float | None = None) -> tuple[float, np.ndarray, float, float, np.ndarray, float]:
    """A bracket on the path: the last ``t`` tried with ``g >= 0`` and one with ``g < 0``.

    Returns ``(a, w(a), g(a), b, w(b), g(b))``; the caller makes sure that
    ``g(w(0), 0) > 0`` and that ``g`` turns negative for a large enough ``t``.
    """
    if t is None or not (math.isfinite(t) and t > 0):
        var_scale = max(float(np.max(np.diag(c))), 1e-300)
        t = var_scale / max(float(np.max(m) - np.min(m)), 1e-300)
    a, wa, ga = 0.0, w0, g(w0, 0.0)
    w = w0
    for _ in range(200):
        w = _path_point(m, c, lo, hi, t, w)
        gt = g(w, t)
        if gt < 0:
            return a, wa, ga, t, w, gt
        a, wa, ga = t, w, gt
        t *= 4.0
    return a, wa, ga, t, w, gt


def _max_ratio(m: np.ndarray, c: np.ndarray, rf: float, lo: float, hi: float) -> np.ndarray:
    """The feasible mix with the best ``(mu.w - rf) / sqrt(w'Cw)``, exactly.

    The best ratio lies on the mean-variance path at the ``t`` where
    ``t = w'Cw / (mu.w - rf)`` (its optimality conditions coincide with the
    path's there), and any such point is the global maximum because the ratio
    is pseudo-concave. That ``t`` is found as a root on the path.
    """
    w0, _ = _min_variance_np(c, lo, hi)
    top = _corner(m, lo, hi)
    if float(m @ top) <= rf + 1e-15:
        cands = [w0, top]
        return max(cands, key=lambda w: _stats(w, m, c, rf)[2]
                   if math.isfinite(_stats(w, m, c, rf)[2]) else -math.inf)

    def g(w: np.ndarray, t: float) -> float:
        return float(w @ c @ w) - t * (float(m @ w) - rf)

    var0, excess0 = float(w0 @ c @ w0), float(m @ w0) - rf
    if var0 <= 0:
        return w0
    # First guess: the t at which w0 itself would satisfy the condition.
    a, wa, ga, b, wb, gb = _path_end(m, c, lo, hi, g, w0,
                                     var0 / excess0 if excess0 > 0 else None)
    if not gb < 0:
        return max((w0, wb), key=lambda w: _stats(w, m, c, rf)[2])
    w = _path_root(m, c, lo, hi, g, a, wa, ga, b, wb, gb,
                   max(float(np.max(np.diag(c))), 1e-300))
    return max((w, w0, top), key=lambda x: _stats(x, m, c, rf)[2]
               if math.isfinite(_stats(x, m, c, rf)[2]) else -math.inf)


def _stats(w: np.ndarray, mu: np.ndarray, c: np.ndarray, rf: float) -> tuple[float, float, float]:
    ret = float(mu @ w)
    vol = math.sqrt(max(float(w @ c @ w), 0.0))
    sh = (ret - rf) / vol if vol > 1e-12 else float("nan")
    return ret, vol, sh


def efficient_frontier(mu: pd.Series, cov: pd.DataFrame, *, points: int = 30,
                       max_weight: float = 1.0, min_weight: float = 0.0,
                       rf: float = 0.0) -> pd.DataFrame:
    """Efficient long-only mixes sorted by volatility: expected_return, volatility, sharpe, weights.

    The points are spaced evenly in expected return, from the
    minimum-variance mix to the highest-return mix with the least variance;
    each is the lowest-variance mix for its return. Expected returns are an
    estimate.
    """
    names, c, bad = _cov_array(cov)
    m = _align_mu(mu, names)
    lo, hi = _bounds(len(names), min_weight, max_weight)
    if bad:
        raise ValueError("La matrice di covarianza non è utilizzabile per la frontiera efficiente.")
    points = max(int(points), 2)
    w_min, _ = _min_variance_np(c, lo, hi)
    r_min = float(m @ w_min)
    r_max = float(m @ _corner(m, lo, hi))
    sols = [w_min]
    if r_max - r_min > 1e-12 * max(1.0, abs(r_max)):
        def above(target: float) -> Callable[[np.ndarray, float], float]:
            return lambda w, t: target - float(m @ w)

        tol = 1e-12 * max(1.0, abs(r_max))
        t_end, w_end = _path_end(m, c, lo, hi, above(r_max - tol), w_min)[3:5]
        for target in np.linspace(r_min, r_max, points)[1:-1]:
            g = above(float(target))
            sols.append(_path_root(m, c, lo, hi, g, 0.0, w_min, g(w_min, 0.0), t_end, w_end,
                                   g(w_end, t_end), max(1.0, abs(r_max))))
        sols.append(w_end)
    rows = []
    for w in sols:
        ret, vol, sh = _stats(w, m, c, rf)
        rows.append((vol, ret, sh, w))
    rows.sort(key=lambda r: (r[0], -r[1]))
    kept: list[tuple] = []
    for row in rows:
        if kept and row[1] <= kept[-1][1] + 1e-12:
            continue
        kept.append(row)
    data = {
        "expected_return": [r[1] for r in kept],
        "volatility": [r[0] for r in kept],
        "sharpe": [r[2] for r in kept],
    }
    for j, name in enumerate(names):
        data[name] = [float(r[3][j]) for r in kept]
    out = pd.DataFrame(data)
    out.attrs["notes"] = [MU_NOTE]
    return out


def max_sharpe(mu: pd.Series, cov: pd.DataFrame, *, rf: float = 0.0, max_weight: float = 1.0,
               min_weight: float = 0.0) -> pd.Series:
    """The long-only mix with the best estimated ``(return - rf) / volatility``."""
    names, c, bad = _cov_array(cov)
    m = _align_mu(mu, names)
    n = len(names)
    lo, hi = _bounds(n, min_weight, max_weight)
    if bad:
        return _series(project_bounded_simplex(np.full(n, 1.0 / n), lo, hi), names,
                       [DEGENERATE_NOTE, MU_NOTE])
    w, notes = _max_sharpe_np(m, c, float(rf), lo, hi)
    return _series(w, names, notes)


_NO_EXCESS_NOTE = ("Nessun titolo ha un rendimento atteso superiore al tasso privo di rischio: il "
                   "'massimo Sharpe' in questo caso non ha un significato utile.")


def _max_sharpe_np(m: np.ndarray, c: np.ndarray, rf: float, lo: float,
                   hi: float) -> tuple[np.ndarray, list[str]]:
    notes = [MU_NOTE]
    if float(np.max(m)) <= rf:
        notes.append(_NO_EXCESS_NOTE)
    return _max_ratio(m, c, rf, lo, hi), notes


def max_diversification(cov: pd.DataFrame, *, max_weight: float = 1.0,
                        min_weight: float = 0.0) -> pd.Series:
    """The mix with the highest diversification ratio ``(w . sigma) / sqrt(w'Cov w)``."""
    names, c, bad = _cov_array(cov)
    n = len(names)
    lo, hi = _bounds(n, min_weight, max_weight)
    if bad:
        return _series(project_bounded_simplex(np.full(n, 1.0 / n), lo, hi), names,
                       [DEGENERATE_NOTE])
    sd = np.sqrt(np.clip(np.diag(c), 0.0, None))
    return _series(_max_ratio(sd, c, 0.0, lo, hi), names)


def random_portfolios(mu: pd.Series, cov: pd.DataFrame, *, n: int = 2000, seed: int = 0,
                      max_weight: float = 1.0, min_weight: float = 0.0,
                      rf: float = 0.0) -> pd.DataFrame:
    """Random feasible mixes (uniform on the simplex, then projected into the bounds)."""
    names, c, bad = _cov_array(cov)
    m = _align_mu(mu, names)
    lo, hi = _bounds(len(names), min_weight, max_weight)
    if bad:
        raise ValueError("La matrice di covarianza non è utilizzabile.")
    rng = np.random.default_rng(seed)
    w = rng.dirichlet(np.ones(len(names)), size=max(int(n), 1))
    if hi < 1.0 or lo > 0.0:
        w = _project_rows(w, lo, hi)
    ret = w @ m
    vol = np.sqrt(np.clip(np.einsum("ij,jk,ik->i", w, c, w), 0.0, None))
    with np.errstate(divide="ignore", invalid="ignore"):
        sh = np.where(vol > 1e-12, (ret - rf) / vol, np.nan)
    out = pd.DataFrame({"expected_return": ret, "volatility": vol, "sharpe": sh})
    for j, name in enumerate(names):
        out[name] = w[:, j]
    return out


# --------------------------------------------------------------------------- one method by key


def _weights_for(method: str, rets: pd.DataFrame, *, rf: float, max_weight: float,
                 cov: pd.DataFrame | None = None, mu: pd.Series | None = None) -> pd.Series:
    if method not in METHODS:
        raise ValueError(f"Metodo sconosciuto: {method!r} (ammessi: {', '.join(METHODS)}).")
    names = list(rets.columns)
    if method == "equal_weight":
        _bounds(len(names), 0.0, max_weight)
        return equal_weight(names)
    if cov is None:
        cov = covariance(rets)
    if method == "inverse_volatility":
        return inverse_volatility(cov, max_weight=max_weight)
    if method == "min_variance":
        return min_variance(cov, max_weight=max_weight)
    if method == "risk_parity":
        return risk_parity(cov, max_weight=max_weight)
    if method == "max_diversification":
        return max_diversification(cov, max_weight=max_weight)
    if mu is None:
        mu = expected_returns(rets)
    return max_sharpe(mu, cov, rf=rf, max_weight=max_weight)


def _weights_np(method: str, c: np.ndarray, m: np.ndarray | None, *, rf: float,
                hi: float) -> tuple[np.ndarray, list[str]]:
    """``_weights_for`` on plain arrays (a symmetric covariance block), for loops over many subsets."""
    n = len(c)
    if method == "equal_weight":
        return np.full(n, 1.0 / n), []
    finite = bool(np.isfinite(c).all())
    sd = np.sqrt(np.clip(np.diag(c), 0.0, None)) if finite else np.zeros(n)
    strict = method in ("inverse_volatility", "risk_parity")
    if not finite or not ((sd > 0).all() if strict else float(sd.max()) > 0):
        notes = [DEGENERATE_NOTE] + ([MU_NOTE] if method == "max_sharpe" else [])
        return project_bounded_simplex(np.full(n, 1.0 / n), 0.0, hi), notes
    if method == "inverse_volatility":
        return _cap_redistribute(1.0 / sd, 0.0, hi), []
    if method == "min_variance":
        w, ok = _min_variance_np(c, 0.0, hi)
    elif method == "risk_parity":
        w, ok = _risk_parity_np(c, hi)
    elif method == "max_diversification":
        w, ok = _max_ratio(sd, c, 0.0, 0.0, hi), True
    else:
        return _max_sharpe_np(m, c, rf, 0.0, hi)
    return w, [] if ok else [NOT_CONVERGED_NOTE]


def _equity_stats(values: pd.Series, start: pd.Timestamp, rf: float) -> dict:
    eq = pd.concat([pd.Series([1.0], index=[start]), values])
    r = qm.simple_returns(eq)
    return {"total_return": qm.total_return(eq), "cagr": qm.cagr(eq),
            "volatility": qm.ann_volatility(r), "sharpe": qm.sharpe(r, rf),
            "max_drawdown": qm.max_drawdown(eq)}


def _out_of_sample(px: pd.DataFrame, method: str, *, rf: float, max_weight: float,
                   split: float = 0.7) -> dict | None:
    rets = qm.simple_returns(px)
    s = int(round(len(rets) * split))
    if s < 126 or len(rets) - s < 63:
        return None
    train, test = rets.iloc[:s], rets.iloc[s:]
    w = _weights_for(method, train, rf=rf, max_weight=max_weight)
    ew = np.full(len(px.columns), 1.0 / len(px.columns))
    start = train.index[-1]
    m_stats = _equity_stats(fast_mix_equity(test, w.to_numpy()), start, rf)
    e_stats = _equity_stats(fast_mix_equity(test, ew), start, rf)
    label = METHODS[method]["label"]
    verdict = _sharpe_compare(m_stats["sharpe"], e_stats["sharpe"])
    better = verdict == "better"
    head = (f"Verifica fuori campione: pesi calcolati solo sui dati fino al "
            f"{start.date().isoformat()} e poi tenuti fermi (ribilanciati ogni mese, senza costi). ")
    if method == "equal_weight":
        text = head + (f"Nel periodo successivo i pesi uguali hanno reso {_pct(m_stats['cagr'])} "
                       f"l'anno con un calo massimo di {_pct(m_stats['max_drawdown'])}.")
    else:
        text = head + (
            f"Nel periodo successivo il metodo '{label}' ha reso {_pct(m_stats['cagr'])} l'anno "
            f"con un calo massimo di {_pct(m_stats['max_drawdown'])}; i pesi uguali "
            f"{_pct(e_stats['cagr'])} con un calo massimo di {_pct(e_stats['max_drawdown'])}. "
            + {"better": "Il metodo ha avuto un rapporto rendimento/rischio migliore dei pesi "
                         "uguali.",
               "worse": "Il metodo ha avuto un rapporto rendimento/rischio peggiore dei pesi "
                        "uguali.",
               "tie": "Il rapporto rendimento/rischio è stato praticamente uguale a quello dei "
                      "pesi uguali.",
               "unknown": "Il rapporto rendimento/rischio non è misurabile su questo periodo."
               }[verdict])
    return {
        "train_start": train.index[0].date().isoformat(), "train_end": start.date().isoformat(),
        "test_start": test.index[0].date().isoformat(), "test_end": test.index[-1].date().isoformat(),
        "weights": {str(k): float(v) for k, v in w.items()},
        "test": m_stats, "equal_weight_test": e_stats, "beats_equal_weight": bool(better),
        "text": text,
    }


def optimise(prices: pd.DataFrame, method: str, *, rf: float = 0.0, max_weight: float = 1.0,
             lookback: int | None = None) -> dict:
    """Weights of one method on the price history, with estimates, risk split and an out-of-sample check.

    JSON-safe. ``lookback`` limits the estimate to the last rows.
    """
    if method not in METHODS:
        raise ValueError(f"Metodo sconosciuto: {method!r} (ammessi: {', '.join(METHODS)}).")
    px, window = _common_window(prices)
    if lookback is not None:
        if int(lookback) < 20:
            raise ValueError("Il periodo di stima deve essere di almeno 20 giorni.")
        px = px.iloc[-(int(lookback) + 1):]
    rets = qm.simple_returns(px)
    if len(rets) < 20:
        raise ValueError("Servono almeno 20 giorni di prezzi comuni per stimare i pesi.")
    _bounds(px.shape[1], 0.0, max_weight)
    cov = covariance(rets)
    mu = expected_returns(rets)
    w = _weights_for(method, rets, rf=rf, max_weight=max_weight, cov=cov, mu=mu)
    names = list(cov.index)
    c = cov.to_numpy()
    ret, vol, sh = _stats(w.reindex(names).to_numpy(), mu.reindex(names).to_numpy(), c, rf)
    notes = list(w.attrs.get("notes") or [])
    if METHODS[method]["needs_expected_returns"] and MU_NOTE not in notes:
        notes.append(MU_NOTE)
    notes.append(f"Rischio stimato su {len(rets)} giorni di borsa (dal "
                 f"{px.index[0].date().isoformat()} al {px.index[-1].date().isoformat()}) con la covarianza di Ledoit-Wolf: la "
                 f"matrice storica è avvicinata per il {_pct(cov.attrs.get('shrinkage', 0.0), 0)} "
                 "a una a correlazione costante, per ridurre l'errore di stima.")
    notes.append("Rendimento atteso, volatilità e Sharpe sono stime sul passato (il rendimento "
                 "medio di ogni titolo è avvicinato a metà strada alla media di tutti), non "
                 "previsioni.")
    if len(rets) < 252:
        notes.append("Meno di un anno di dati: le stime sono molto incerte.")
    oos = _out_of_sample(px, method, rf=rf, max_weight=max_weight)
    if oos is None:
        notes.append("Storia troppo corta per una verifica fuori campione: usa il walk-forward "
                     "su un periodo più lungo prima di fidarti di questi pesi.")
    return to_jsonable({
        "method": method,
        "label": METHODS[method]["label"],
        "description": METHODS[method]["description"],
        "weights": {str(k): float(v) for k, v in w.items()},
        "expected_return": ret,
        "volatility": vol,
        "sharpe": sh,
        "rf": rf,
        "max_weight": max_weight,
        "risk_contributions": risk_contributions(w, cov),
        "diversification_ratio": diversification_ratio(w, cov),
        "effective_bets": effective_bets(w, cov),
        "shrinkage": cov.attrs.get("shrinkage"),
        "window": {"start": px.index[0].date().isoformat(), "end": px.index[-1].date().isoformat(),
                   "rows": int(len(px)), "limiting_asset": window["limiting_asset"]},
        "out_of_sample": oos,
        "is_estimate": True,
        "notes": notes,
    })


# --------------------------------------------------------------------------- fast evaluation


def _blocks(t: int, every: int | None) -> tuple[np.ndarray, np.ndarray]:
    if every is None or every <= 0 or every >= t:
        block = np.zeros(t, dtype=int)
    else:
        block = np.arange(t) // int(every)
    starts = np.r_[0, np.flatnonzero(np.diff(block)) + 1]
    ends = np.r_[starts[1:] - 1, t - 1]
    return block, ends


def _growth(r: np.ndarray, every: int | None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Growth of each asset since the start of its rebalancing block, plus the block layout."""
    t = r.shape[0]
    block, ends = _blocks(t, every)
    cum = np.cumsum(np.log1p(r), axis=0)
    starts = np.r_[0, ends[:-1] + 1]
    base = np.where((starts > 0)[:, None], cum[np.maximum(starts - 1, 0)], 0.0)
    return np.exp(cum - base[block]), block, ends


def _values(growth: np.ndarray, block: np.ndarray, ends: np.ndarray, w: np.ndarray) -> np.ndarray:
    """Values of mixes ``w`` (rows) from growth factors; cash makes up what weights leave."""
    w = np.atleast_2d(w)
    ratio = growth @ w.T + (1.0 - w.sum(axis=1))[None, :]
    end_ratio = ratio[ends]
    start_val = np.vstack([np.ones((1, w.shape[0])), np.cumprod(end_ratio, axis=0)[:-1]])
    return start_val[block] * ratio


def fast_mix_equity(returns: pd.DataFrame, weights: np.ndarray, *,
                    rebalance_every: int | None = 21) -> pd.Series:
    """Value of 1 invested in a fixed mix, back to target every ``rebalance_every`` periods; no costs.

    The value after each return, on the returns' index; ``None`` never rebalances.
    """
    if not isinstance(returns, pd.DataFrame) or returns.empty:
        raise ValueError("Rendimenti mancanti.")
    r = returns.to_numpy(dtype=float)
    if not np.isfinite(r).all() or (r <= -1.0).any():
        raise ValueError("I rendimenti contengono valori mancanti o non validi.")
    w = np.asarray(weights, dtype=float).ravel()
    if w.shape[0] != r.shape[1]:
        raise ValueError("Serve un peso per ogni colonna dei rendimenti.")
    growth, block, ends = _growth(r, rebalance_every)
    return pd.Series(_values(growth, block, ends, w)[:, 0], index=returns.index, name="equity")


def _fast_metrics(values: np.ndarray, dates: pd.DatetimeIndex, start: pd.Timestamp, ppy: float,
                  rf: float) -> dict[str, np.ndarray]:
    """The headline metrics of many value paths at once (columns), each starting from 1 at ``start``."""
    full = np.vstack([np.ones((1, values.shape[1])), values])
    r = full[1:] / full[:-1] - 1.0
    mean = r.mean(axis=0)
    sd = r.std(axis=0, ddof=1) if len(r) > 1 else np.full(values.shape[1], np.nan)
    rf_p = rf / ppy if rf else 0.0
    years = (dates[-1] - start).days / 365.25
    with np.errstate(divide="ignore", invalid="ignore"):
        ok = sd > 1e-12
        sharpe = np.where(ok, (mean - rf_p) / np.where(ok, sd, 1.0) * math.sqrt(ppy), np.nan)
        down = np.sqrt(np.mean(np.minimum(r - rf_p, 0.0) ** 2, axis=0)) * math.sqrt(ppy)
        sortino = np.where(down > 1e-12, (mean - rf_p) * ppy / np.where(down > 1e-12, down, 1.0),
                           np.nan)
        last = full[-1]
        cagr = np.where(last > 0, np.power(np.maximum(last, 1e-300), 1.0 / years) - 1.0, -1.0) \
            if years > 0 else np.full(values.shape[1], np.nan)
        mdd = np.min(full / np.maximum.accumulate(full, axis=0) - 1.0, axis=0)
        calmar = np.where(np.abs(mdd) > 1e-12, cagr / np.abs(np.where(mdd != 0, mdd, 1.0)), np.nan)
    return {"total_return": last - 1.0, "cagr": cagr, "volatility": sd * math.sqrt(ppy),
            "sharpe": sharpe, "sortino": sortino, "max_drawdown": mdd, "calmar": calmar}


def _unrank(index: int, n: int, k: int) -> list[int]:
    """The ``index``-th k-subset of ``range(n)`` in lexicographic order."""
    out: list[int] = []
    x = 0
    for i in range(k):
        while True:
            c = math.comb(n - x - 1, k - i - 1)
            if index < c:
                out.append(x)
                x += 1
                break
            index -= c
            x += 1
    return out


def _rank(values: np.ndarray, higher_is_better: bool) -> np.ndarray:
    s = pd.Series(values, dtype=float)
    return s.rank(ascending=not higher_is_better, method="min", na_option="bottom").to_numpy()


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 3:
        return float("nan")
    ra = pd.Series(a[ok]).rank().to_numpy()
    rb = pd.Series(b[ok]).rank().to_numpy()
    if ra.std() == 0 or rb.std() == 0:
        return float("nan")
    return float(np.corrcoef(ra, rb)[0, 1])


def search_combinations(prices: pd.DataFrame, k: int | tuple[int, int], *,
                        method: str = "equal_weight", metric: str = "sharpe", split: float = 0.6,
                        max_combos: int = 3000, seed: int = 0, max_weight: float = 1.0,
                        must_include: Sequence[str] = (), rf: float = 0.0,
                        progress: Callable[[int, int], None] | None = None) -> dict:
    """Rank k-asset subsets on a training window and check the same weights on the following test window.

    Weights come from the training window only; both windows are measured
    with a monthly-rebalanced mix without costs. The answer is JSON-safe and
    ends with an Italian verdict on how much of the ranking survived.
    """
    if method not in METHODS:
        raise ValueError(f"Metodo sconosciuto: {method!r} (ammessi: {', '.join(METHODS)}).")
    if metric not in METRICS:
        raise ValueError(f"Metrica sconosciuta: {metric!r} (ammesse: {', '.join(METRICS)}).")
    if not 0.1 <= float(split) <= 0.9:
        raise ValueError("La quota di addestramento deve essere tra 0,1 e 0,9.")
    if int(max_combos) < 1:
        raise ValueError("Il numero massimo di combinazioni deve essere almeno 1.")
    px, window = _common_window(prices)
    assets = [str(a) for a in px.columns]
    n = len(assets)
    must = list(dict.fromkeys(str(m) for m in must_include))
    unknown = [m for m in must if m not in assets]
    if unknown:
        raise ValueError(f"Titoli obbligatori non presenti nei prezzi: {', '.join(unknown)}.")
    if isinstance(k, (tuple, list)):
        k_lo, k_hi = int(k[0]), int(k[1])
    else:
        k_lo = k_hi = int(k)
    if k_lo > k_hi:
        k_lo, k_hi = k_hi, k_lo
    if k_lo < 1 or k_hi > n:
        raise ValueError(f"Il numero di titoli per combinazione deve essere tra 1 e {n}.")
    if k_lo < len(must):
        raise ValueError(f"Con {len(must)} titoli obbligatori ogni combinazione deve averne almeno "
                         f"{len(must)}.")
    ks = list(range(k_lo, k_hi + 1))
    for kk in ks:
        _bounds(kk, 0.0, max_weight)

    must_idx = [assets.index(m) for m in must]
    others = [i for i in range(n) if i not in must_idx]
    sizes = [math.comb(len(others), kk - len(must)) for kk in ks]
    total = int(sum(sizes))
    sampled = total > int(max_combos)
    combos: list[tuple[int, ...]] = []
    if not sampled:
        for kk in ks:
            for extra in itertools.combinations(others, kk - len(must)):
                combos.append(tuple(sorted(must_idx + list(extra))))
    else:
        rng = np.random.default_rng(seed)
        if total < 2 ** 62:
            picks = np.sort(rng.choice(total, size=int(max_combos), replace=False))
        else:
            chosen: set[int] = set()
            while len(chosen) < int(max_combos):
                chosen.add(int(rng.integers(0, 2 ** 62)) % total)
            picks = np.array(sorted(chosen), dtype=object)
        offsets = np.cumsum([0] + sizes)
        for p in picks:
            p = int(p)
            j = int(np.searchsorted(offsets, p, side="right") - 1)
            sub = _unrank(p - int(offsets[j]), len(others), ks[j] - len(must))
            combos.append(tuple(sorted(must_idx + [others[i] for i in sub])))

    rets = qm.simple_returns(px)
    s = int(round(len(rets) * float(split)))
    if s < 20 or len(rets) - s < 20:
        raise ValueError("Storia troppo corta: servono almeno 20 giorni sia per l'addestramento "
                         "sia per la verifica.")
    train, test = rets.iloc[:s], rets.iloc[s:]
    n_c = len(combos)
    needs_opt = method != "equal_weight"
    work = n_c * 2 if needs_opt else n_c
    done = 0

    weights = np.zeros((n_c, n))
    notes_seen: list[str] = []
    if needs_opt:
        cov_np = covariance(train).reindex(index=assets, columns=assets).to_numpy(dtype=float)
        cov_np = 0.5 * (cov_np + cov_np.T)
        mu_np = (expected_returns(train).reindex(assets).to_numpy(dtype=float)
                 if METHODS[method]["needs_expected_returns"] else None)
        hi = min(float(max_weight), 1.0)
        for i, combo in enumerate(combos):
            idx = list(combo)
            w, w_notes = _weights_np(method, cov_np[np.ix_(idx, idx)],
                                     mu_np[idx] if mu_np is not None else None, rf=float(rf), hi=hi)
            weights[i, idx] = w
            for note in w_notes:
                if note not in notes_seen:
                    notes_seen.append(note)
            done += 1
            if progress is not None and (done % 50 == 0 or done == n_c):
                progress(done, work)
    else:
        for i, combo in enumerate(combos):
            weights[i, list(combo)] = 1.0 / len(combo)
    baseline_w = np.full((1, n), 1.0 / n)

    ppy = _ppy_of(rets, None)
    results = {}
    for step, (name, part) in enumerate((("train", train), ("test", test))):
        growth, block, ends = _growth(part.to_numpy(dtype=float), 21)
        start = px.index[px.index.get_loc(part.index[0]) - 1]
        chunks = []
        for a in range(0, n_c, 500):
            vals = _values(growth, block, ends, weights[a:a + 500])
            chunks.append(_fast_metrics(vals, part.index, start, ppy, rf))
        results[name] = {key: np.concatenate([c[key] for c in chunks]) for key in chunks[0]}
        results[name + "_baseline"] = {
            key: float(v[0]) for key, v in
            _fast_metrics(_values(growth, block, ends, baseline_w), part.index, start, ppy,
                          rf).items()}
        if progress is not None:
            progress(done + (n_c // 2 if step == 0 else n_c), work)

    hib = METRICS[metric]["higher_is_better"]
    m_train, m_test = results["train"][metric], results["test"][metric]
    rank_train = _rank(m_train, hib)
    rank_test = _rank(m_test, hib)
    rank_corr = _spearman(m_train, m_test)
    order = np.lexsort((np.arange(n_c), rank_train))

    keys = list(METRICS)
    rows = []
    for i in order:
        combo = combos[i]
        rows.append({
            "assets": [assets[j] for j in combo],
            "weights": {assets[j]: float(weights[i, j]) for j in combo},
            "train": {key: float(results["train"][key][i]) for key in keys},
            "test": {key: float(results["test"][key][i]) for key in keys},
            "rank_train": int(rank_train[i]),
            "rank_test": int(rank_test[i]),
        })
    best_train = rows[0] if rows else None
    best_test = min(rows, key=lambda r: (r["rank_test"], r["rank_train"])) if rows else None

    top = [r for r in rows if r["rank_train"] <= 10][:10]
    quarter = max(1, math.ceil(n_c / 4))
    survivors = sum(1 for r in top if r["rank_test"] <= quarter)
    baseline = {"assets": assets, "weights": dict.fromkeys(assets, 1.0 / n),
                "train": results["train_baseline"], "test": results["test_baseline"]}
    verdict = _search_verdict(metric, top, survivors, quarter, n_c, rank_corr, best_train,
                              baseline, n)
    notes = [
        "Ogni combinazione è valutata senza costi con ribilanciamento mensile.",
        f"I pesi sono scelti solo sui dati di addestramento (dal {train.index[0].date().isoformat()} "
        f"al {train.index[-1].date().isoformat()}) e poi misurati, invariati, sul periodo di "
        f"verifica (dal {test.index[0].date().isoformat()} al {test.index[-1].date().isoformat()}).",
        "Provare molte combinazioni gonfia il risultato migliore: il primo della classifica in "
        "addestramento deve molto alla fortuna.",
    ]
    if sampled:
        notes.append(f"Le combinazioni possibili sono {total}: ne sono state valutate {n_c} scelte "
                     f"a caso (seme {seed}), sempre le stesse a parità di seme.")
    if needs_opt:
        notes.append("Per ogni combinazione la covarianza è la parte corrispondente della stima di "
                     "Ledoit-Wolf calcolata su tutti i titoli nel periodo di addestramento.")
    notes.extend(notes_seen)
    return to_jsonable({
        "method": method, "method_label": METHODS[method]["label"],
        "metric": metric, "metric_label": METRICS[metric]["label"],
        "k": ks[0] if len(ks) == 1 else [ks[0], ks[-1]],
        "must_include": must,
        "split": {"train_start": train.index[0].date().isoformat(),
                  "train_end": train.index[-1].date().isoformat(),
                  "test_start": test.index[0].date().isoformat(),
                  "test_end": test.index[-1].date().isoformat(),
                  "train_rows": int(len(train)), "test_rows": int(len(test)),
                  "share": float(split)},
        "window": window,
        "evaluated": n_c, "total_combinations": total, "sampled": sampled, "seed": seed,
        "rows": rows,
        "rank_correlation": rank_corr,
        "best_train": best_train, "best_test": best_test,
        "baseline": baseline,
        "top10_in_top_quarter": survivors, "top_quarter_size": quarter,
        "verdict": verdict,
        "notes": notes,
    })


def _search_verdict(metric: str, top: list[dict], survivors: int, quarter: int, n_c: int,
                    rank_corr: float, best: dict | None, baseline: dict, n: int) -> str:
    label = METRICS[metric]["label"]
    parts = []
    if top:
        expected = len(top) * quarter / n_c
        parts.append(f"Dei {len(top)} migliori in addestramento, {survivors} sono rimasti nel "
                     f"quarto migliore nel periodo di verifica (per puro caso ce ne aspetteremmo "
                     f"circa {_num(expected, 1)}).")
    if math.isfinite(rank_corr):
        if rank_corr > 0.5:
            how = "la classifica si è in buona parte mantenuta"
        elif rank_corr > 0.2:
            how = "la classifica si è mantenuta solo in parte"
        elif rank_corr > -0.2:
            how = ("la classifica del passato non ha detto quasi nulla su quella del periodo "
                   "successivo")
        else:
            how = "la classifica si è addirittura rovesciata"
        parts.append(f"La correlazione tra le due classifiche è {_num(rank_corr)}: {how}.")
    else:
        parts.append("Troppe poche combinazioni per misurare se la classifica si è mantenuta.")
    b_train, b_test = baseline["train"][metric], baseline["test"][metric]
    text = (f"Con tutti i {n} titoli a pesi uguali, {label}: {_fmt_metric(metric, b_train)} in "
            f"addestramento e {_fmt_metric(metric, b_test)} in verifica")
    if best is not None and math.isfinite(best["test"][metric]) and math.isfinite(b_test):
        bt = best["test"][metric]
        if metric == "sharpe":
            outcome = _sharpe_compare(bt, b_test)
        else:
            hib = METRICS[metric]["higher_is_better"]
            gap = (bt - b_test) if hib else (b_test - bt)
            outcome = "tie" if abs(bt - b_test) < 5e-4 else ("better" if gap > 0 else "worse")
        text += (f"; la combinazione migliore in addestramento ({', '.join(best['assets'])}) "
                 f"ha ottenuto {_fmt_metric(metric, bt)} in verifica, "
                 + {"better": "meglio dei pesi uguali su tutti i titoli.",
                    "worse": "peggio dei pesi uguali su tutti i titoli.",
                    "tie": "praticamente come i pesi uguali su tutti i titoli."}[outcome])
    else:
        text += "."
    parts.append(text)
    return " ".join(parts)


# --------------------------------------------------------------------------- walk-forward


def walk_forward(prices: pd.DataFrame, method: str, *, lookback: int = 756,
                 rebalance: str = "quarterly", max_weight: float = 1.0, rf: float = 0.0,
                 initial: float = 10_000.0, costs: TradingCosts | None = None,
                 kinds: Mapping[str, str] | None = None, max_points: int = 1500) -> dict:
    """Re-estimate the weights at each rebalance date from the previous ``lookback`` rows only.

    Decisions are executed at the next close (``lag=1``) through the engine,
    with fees on by default; the equal-weight mix rebalanced on the same dates
    is the comparison. JSON-safe, series thinned to ``max_points``.
    """
    if method not in METHODS:
        raise ValueError(f"Metodo sconosciuto: {method!r} (ammessi: {', '.join(METHODS)}).")
    if rebalance not in ("monthly", "quarterly", "yearly"):
        raise ValueError("Il walk-forward ribilancia ogni mese, trimestre o anno (monthly, "
                         "quarterly, yearly).")
    lookback = int(lookback)
    if lookback < 20:
        raise ValueError("Il periodo di stima deve essere di almeno 20 giorni.")
    px, window = _common_window(prices)
    names = list(px.columns)
    _bounds(len(names), 0.0, max_weight)
    rets = qm.simple_returns(px)
    rows: dict[pd.Timestamp, np.ndarray] = {}
    notes_seen: list[str] = []
    skipped = 0
    for d in rebalance_dates(px.index, rebalance):
        i = px.index.get_loc(d)
        if i < lookback:
            skipped += 1
            continue
        hist = rets.iloc[i - lookback:i]
        w = _weights_for(method, hist, rf=rf, max_weight=max_weight)
        rows[d] = w.reindex(names).to_numpy(dtype=float)
        for note in w.attrs.get("notes") or []:
            if note not in notes_seen:
                notes_seen.append(note)
    if not rows:
        raise ValueError(f"Storia troppo corta: servono più di {lookback} giorni di prezzi comuni "
                         "prima della prima data di ribilanciamento.")
    targets = pd.DataFrame.from_dict(rows, orient="index", columns=names)
    targets.index = pd.DatetimeIndex(targets.index)
    first = targets.index[0]
    sim_px = px.loc[first:]
    if len(sim_px) < 3:
        raise ValueError("Troppi pochi giorni dopo la prima decisione per simulare.")
    eq_targets = pd.DataFrame(1.0 / len(names), index=targets.index, columns=names)
    res = simulate(sim_px, targets, initial=initial, costs=costs, kinds=kinds, lag=1)
    base = simulate(sim_px, eq_targets, initial=initial, costs=costs, kinds=kinds, lag=1)
    m, b = res.metrics(rf=rf), base.metrics(rf=rf)
    label = METHODS[method]["label"]
    outcome = _sharpe_compare(m["sharpe"], b["sharpe"])
    better = outcome == "better"
    sharpes = f"(Sharpe {_num(m['sharpe'])} contro {_num(b['sharpe'])})"
    verdict = (f"Con il metodo '{label}', ricalcolato {REBALANCE_LABELS[rebalance]} usando solo i "
               f"{lookback} giorni di borsa precedenti ed eseguito il giorno di borsa "
               "successivo, il portafoglio ha reso "
               f"{_pct(m['cagr'])} l'anno con un calo massimo di {_pct(m['max_drawdown'])}; i pesi "
               f"uguali ribilanciati nelle stesse date hanno reso {_pct(b['cagr'])} con un calo "
               f"massimo di {_pct(b['max_drawdown'])}. "
               + {"better": f"Il metodo ha avuto un rapporto rendimento/rischio migliore {sharpes}.",
                  "worse": f"Il metodo ha avuto un rapporto rendimento/rischio peggiore {sharpes}.",
                  "tie": f"Il rapporto rendimento/rischio è stato praticamente uguale {sharpes}: "
                         "il metodo ha cambiato il profilo (meno o più oscillazioni), non il "
                         "risultato per unità di rischio.",
                  "unknown": "Il rapporto rendimento/rischio non è misurabile su questo periodo."
                  }[outcome])
    notes = [
        "Ogni decisione usa solo i prezzi fino al giorno della decisione e viene eseguita alla "
        "chiusura del giorno di borsa successivo: nessun dato futuro entra nei pesi.",
        "Commissioni incluse con il listino eToro predefinito." if costs is None else
        "Commissioni incluse con il listino indicato.",
        f"La simulazione parte dalla prima decisione ({first.date().isoformat()}): prima servono "
        f"{lookback} giorni di borsa di storia per la stima.",
    ]
    if skipped:
        notes.append(f"{skipped} date di ribilanciamento iniziali sono state saltate perché non "
                     "avevano abbastanza storia alle spalle.")
    notes.extend(notes_seen)
    return to_jsonable({
        "method": method, "label": label, "lookback": lookback, "rebalance": rebalance,
        "rebalance_label": REBALANCE_LABELS[rebalance],
        "start": sim_px.index[0].date().isoformat(), "end": sim_px.index[-1].date().isoformat(),
        "decisions": int(len(targets)), "skipped": skipped,
        "window": window,
        "metrics": m,
        "equity": downsample(res.twr, max_points),
        "weights_history": targets,
        "baseline": {"label": METHODS["equal_weight"]["label"], "metrics": b,
                     "equity": downsample(base.twr, max_points), "weights_history": eq_targets},
        "beats_baseline": bool(better),
        "verdict": verdict,
        "notes": notes,
    })
