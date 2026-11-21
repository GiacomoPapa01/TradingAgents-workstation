# Workstation architecture

This document is the contract for the model-free side of the project: a local
decision-support workstation for one private investor. It downloads market
data, models single instruments, simulates and optimises portfolios, studies
company health, backtests rule-based strategies, and turns all of that into
an advisor that explains its reasoning. The LLM agent pipeline that the
project started from is still there, optional and pay-per-use; nothing
described here calls a language model.

The honest baseline behind every design choice: in the 2026 backtests the LLM
agents did not beat buy-and-hold. The workstation therefore does not try to
predict prices. It measures risk, cost, quality and consistency, shows what
would have happened under explicit rules, and always compares with simply
holding a broad index fund.

## 1. Layers

```
L5  dashboard pages          tradingagents/dashboard/static/js/pages/*.js
L4  dashboard core           tradingagents/dashboard/{http,app,jobs,server,routes_*}.py, static shell, charts
L3  decision layer           tradingagents/advisor/*, tradingagents/quant/screener.py, tradingagents/workstation.py (CLI)
L2  quant features           tradingagents/market/fundamentals.py, tradingagents/quant/{health,valuation,models,
                             montecarlo,portfolio,optimize,strategies}.py, tradingagents/broker/*
L1  foundation               tradingagents/paths.py, tradingagents/market/{store,universe}.py,
                             tradingagents/quant/{costs,util,metrics,indicators,engine}.py
    (existing, untouched)    tradingagents/{agents,graph,dataflows,llm_clients}, tradingagents/backtest*.py, cli/
```

A module may import from its own layer and from the layers below it, never
from above. L1 imports nothing from the agent stack except
`tradingagents.dataflows.symbol_utils.normalize_symbol`,
`tradingagents.dataflows.utils.safe_ticker_component`,
`tradingagents.dataflows.stockstats_utils.yf_retry` and
`tradingagents.dataflows.errors.NoMarketDataError`.

## 2. Rules that apply to every module

**Environment.** Python 3.12, pandas 3.0, numpy 2.5, yfinance 1.7, the
standard library. There is no scipy, scikit-learn, statsmodels, matplotlib,
pyarrow or jinja2, and none may be added. The machine runs Windows 11; there
is no Node.js. Google Chrome is at
`C:/Program Files/Google/Chrome/Application/chrome.exe` for headless checks.

**pandas 3.** Copy-on-write is always on: never rely on chained assignment,
use `df.loc[rows, col] = ...` or build new frames. Removed or changed APIs
that must not be used: `fillna(method=...)` (use `ffill()` / `bfill()`),
`DataFrame.applymap` (use `map`), `Series.append`, `Index.is_monotonic`,
resample/offset aliases `M`, `Q`, `Y`, `A`, `BM`, `H`, `T`, `S` (use `ME`,
`QE`, `YE`, `BME`, `h`, `min`, `s`), `read_csv(date_parser=...)`,
`infer_datetime_format`, `groupby(...).apply` relying on the grouping column,
`pct_change()` implicit padding (pass `fill_method=None` and forward-fill
explicitly when wanted). String columns have the `str` dtype, not `object`.

**Style.** Ruff, line length 100, rules E, W, F, I, B, UP, C4, SIM with E501
ignored (`./.venv/Scripts/python.exe -m ruff check <paths>` must pass).
`from __future__ import annotations`, type hints on public functions, short
English docstrings that say what a function means, not how it is written.
Code, comments and docstrings are in English. Every string a user reads
(labels, explanations, warnings, report text) is in Italian.

**Numbers.** Returns and weights are fractions (`0.05` is 5%). Drawdowns and
losses are negative. Rates are annual unless a name says otherwise. Money is
a float in the base currency of the calculation. Daily data is the default
frequency; annualisation uses `quant.util.periods_per_year(index)`, never a
hard-coded 252 on data that may be crypto or weekly. Functions return `nan`
(not an exception) when a series is too short to measure.

**No look-ahead.** Anything decided from data up to the close of day `t` is
executed at the close of day `t+1` or later. Indicators are causal (no
centred windows, no future fill). A test that perturbs future prices and
checks that past outputs do not change is expected for every signal or
execution path.

**Honesty.** Parameters chosen by looking at history are always shown with an
out-of-sample check. A model output that could be mistaken for a forecast
carries its assumptions and is labelled as an estimate. Fees are on by
default.

**JSON.** Never emit `NaN` or `Infinity`. Everything that leaves the process
goes through `quant.util.to_jsonable`.

**Tests.** pytest, `@pytest.mark.unit`, no network (inject fakes), seeded
randomness, files named `tests/test_<area>_<topic>.py`. Run one file with
`./.venv/Scripts/python.exe -m pytest tests/<file> -q -p no:cacheprovider`.
`tests/conftest.py` already resets the dataflows config and sets placeholder
API keys for every test.

**Spending.** Nothing built here may spend money. Never call
`TradingAgentsGraph.propagate`, never run `scripts/backtest.py run`, never
POST to `/api/analyses`, never use an LLM key. Yahoo Finance through
yfinance is free and allowed for live smoke checks: keep them small (a few
dozen symbols) and point them at the development store, not at the user's
(`TRADINGAGENTS_MARKET_DIR=C:/Users/gaiak/.tradingagents/market-dev`).

## 3. L1 contracts

### 3.1 `tradingagents/paths.py`

`home()`, `market_dir()`, `advisor_dir()`, `dashboard_dir()`, `broker_dir()`
return `Path` objects (not created). Environment overrides:
`TRADINGAGENTS_HOME`, `TRADINGAGENTS_MARKET_DIR`, `TRADINGAGENTS_ADVISOR_DIR`,
`TRADINGAGENTS_DASHBOARD_DIR`, `TRADINGAGENTS_BROKER_DIR`.

### 3.2 `tradingagents/quant/costs.py`

`TradingCosts` (frozen dataclass: `stock_commission`, `etf_commission`,
`crypto_fee_pct`, `spread_pct`, `fx_fee_pct`, `withdrawal_fee`),
`TradingCosts.none()`, `per_side(kind) -> (fixed, pct)` with `kind` in
`ASSET_KINDS = ("stock", "etf", "crypto")`. Defaults model eToro for an EU
resident.

### 3.3 `tradingagents/market/store.py`

The single source of market data for the workstation. One folder per ticker
under the store root (default `paths.market_dir()`):

```
<root>/t_<TICKER>/prices.csv            date,open,high,low,close,adj_close,volume,dividend,split
<root>/t_<TICKER>/info.json             the Yahoo info dictionary, JSON-safe
<root>/t_<TICKER>/income_annual.csv     item,<period end ISO>,...   (also income_quarterly, balance_annual,
                                        balance_quarterly, cashflow_annual, cashflow_quarterly)
<root>/t_<TICKER>/calendar.json         next earnings, ex-dividend and dividend dates (ISO strings)
<root>/t_<TICKER>/earnings.csv          date,eps_estimate,eps_reported,surprise_pct   (past and scheduled)
<root>/t_<TICKER>/fund.json             ETF look-through: sector_weightings, asset_classes, top_holdings, expense_ratio
<root>/t_<TICKER>/meta.json             fetch timestamps per part, last error per part, name, currency, kind
<root>/watchlists.json                  written by market.universe
```

The folder prefix `t_` exists because `CON`, `PRN`, `AUX`, `NUL`, `COM1`...
are reserved names on Windows and `CON.DE` is a real ticker. All writes are
atomic (temporary file, then `os.replace`). A per-ticker lock prevents two
threads of one process from fetching the same part twice.

```python
PRICE_COLUMNS = ["open", "high", "low", "close", "adj_close", "volume", "dividend", "split"]
STATEMENT_KEYS = ["income_annual", "income_quarterly", "balance_annual", "balance_quarterly",
                  "cashflow_annual", "cashflow_quarterly"]

from tradingagents.market.symbols import TICKER_RE, normalise_ticker    # re-exported by store
    # normalise_ticker(raw): strip, upper, dataflows.symbol_utils.normalize_symbol, then validate against
    # ^[A-Z0-9^][A-Z0-9.\-=^]{0,19}$ ; raises ValueError with an Italian message otherwise.
    # The module tradingagents/market/symbols.py already exists; do not rewrite it.

class DataNotCached(LookupError)          # offline read of something that was never downloaded

class Fetcher(Protocol):                  # the only code that talks to the network
    def history(self, symbol: str) -> pd.DataFrame
        # full daily history with Yahoo's columns: Open, High, Low, Close, Adj Close, Volume,
        # Dividends, Stock Splits (Capital Gains may be present and is ignored); any DatetimeIndex
    def history_many(self, symbols: Sequence[str]) -> dict[str, pd.DataFrame]
        # same, for several symbols in one batched request; symbols that fail are absent
    def info(self, symbol: str) -> dict
    def statements(self, symbol: str) -> dict[str, pd.DataFrame]
        # keys = STATEMENT_KEYS; index = Yahoo line items, columns = period-end timestamps; may be empty
    def calendar(self, symbol: str) -> dict
    def earnings(self, symbol: str) -> pd.DataFrame        # Yahoo earnings_dates, may be empty
    def fund(self, symbol: str) -> dict                    # ETF look-through, {} for non-funds

class YFinanceFetcher                     # default; yfinance 1.7 with yf_retry on rate limits;
                                          # history uses period="max", interval="1d", auto_adjust=False, actions=True

@dataclass
class Statements:
    income_annual: pd.DataFrame; income_quarterly: pd.DataFrame
    balance_annual: pd.DataFrame; balance_quarterly: pd.DataFrame
    cashflow_annual: pd.DataFrame; cashflow_quarterly: pd.DataFrame
    def is_empty(self) -> bool
    # every frame: index = Yahoo line-item label (str), columns = pd.Timestamp period ends sorted
    # most recent first, float values. ETFs, indices, currencies and crypto have empty frames.

@dataclass
class DownloadResult:
    ticker: str; ok: bool; parts: dict[str, str]   # part -> "fetched" | "fresh" | "empty" | "error: <text>"
    rows: int; first_date: str | None; last_date: str | None; seconds: float; error: str

class MarketStore:
    def __init__(self, root: str | os.PathLike | None = None, *, fetcher: Fetcher | None = None,
                 now: Callable[[], datetime] | None = None)

    # reading: fetches when the part is missing or older than max_age_hours, unless offline=True
    # (offline + missing -> DataNotCached). refresh=True forces a fetch. If a fetch fails and an older
    # copy exists, the older copy is returned and the error is recorded in meta.json. An unknown
    # symbol raises dataflows.errors.NoMarketDataError.
    def prices(self, ticker, *, start=None, end=None, max_age_hours: float | None = 18,
               refresh=False, offline=False) -> pd.DataFrame
        # index: naive daily DatetimeIndex named "date", ascending, unique; columns = PRICE_COLUMNS.
        # close is split-adjusted (as Yahoo serves it), adj_close also reinvests dividends,
        # dividend is the cash paid per unit on the ex-date (0.0 otherwise), split is the ratio (0.0 otherwise).
        # Rows with a missing or non-positive close are dropped; start/end are inclusive.
    def info(self, ticker, *, max_age_hours: float | None = 168, refresh=False, offline=False) -> dict
    def statements(self, ticker, *, max_age_hours: float | None = 168, refresh=False, offline=False) -> Statements
    def calendar(self, ticker, *, max_age_hours: float | None = 24, refresh=False, offline=False) -> dict
    def earnings(self, ticker, *, max_age_hours: float | None = 168, refresh=False, offline=False) -> pd.DataFrame
    def fund(self, ticker, *, max_age_hours: float | None = 168, refresh=False, offline=False) -> dict
    def meta(self, ticker) -> dict

    def name(self, ticker) -> str               # long name from info, the ticker itself when unknown
    def currency(self, ticker) -> str           # trading currency in ISO form; "GBp"/"GBX" -> "GBP",
                                                # "ZAc" -> "ZAR", "ILA" -> "ILS"; "USD" when unknown
    def price_scale(self, ticker) -> float      # 0.01 for instruments quoted in pence/cents/agorot, else 1.0
    def kind(self, ticker) -> str               # "stock" | "etf" | "crypto" | "index" | "fx" | "future" | "fund"

    def fx(self, base: str, quote: str, *, offline=False) -> pd.Series
        # units of `quote` per one unit of `base`, daily closes of the Yahoo symbol f"{base}{quote}=X",
        # falling back to the inverse pair, then to triangulation through USD. base == quote is a
        # ValueError: callers skip the conversion instead. FX pairs are stored like any other ticker.
    def matrix(self, tickers: Sequence[str], *, field: str = "adj_close", start=None, end=None,
               ffill_limit: int = 5, currency: str | None = None, dropna: str = "common",
               offline=False) -> pd.DataFrame
        # one column per ticker, outer-joined on dates and sorted. Price fields are forward-filled up to
        # ffill_limit days (exchange holidays differ); "volume", "dividend" and "split" are filled with 0.
        # currency="EUR" converts every price/dividend column into that currency with fx().
        # dropna: "common" = start at the first date where every column has a value and drop any later
        # row with a gap; "none" = keep everything.
    def coverage(self, tickers: Sequence[str]) -> dict[str, tuple[str, str, int]]   # first date, last date, rows

    def download(self, tickers: Sequence[str], *, what: Sequence[str] = ("prices", "info", "statements"),
                 max_age_hours: float | None = 18, workers: int = 4,
                 on_progress: Callable[[int, int, DownloadResult], None] | None = None) -> list[DownloadResult]
        # what may also contain "calendar", "earnings", "fund". Prices are fetched in batches with
        # history_many (chunks of 40), falling back to one request per ticker. Never raises for a bad ticker.
    def status(self, tickers: Sequence[str] | None = None) -> list[dict]
        # one row per ticker on disk (or per requested ticker): ticker, name, kind, currency, rows, first_date,
        # last_date, prices_fetched_at, info_fetched_at, statements_fetched_at, has_statements, error
    def tickers(self) -> list[str]
    def delete(self, ticker) -> None
```

### 3.4 `tradingagents/market/universe.py`

```python
def builtin_universes() -> list[dict]            # key, label (Italian), description (Italian), count, as_of, source
def load_universe(key: str) -> list[dict]        # ticker, name, and when known sector, country, currency
class Watchlists:                                # user lists in <market root>/watchlists.json
    def __init__(self, root: str | os.PathLike | None = None)
    def names(self) -> list[str]
    def get(self, name: str) -> list[str]
    def save(self, name: str, tickers: Sequence[str]) -> list[str]     # normalised, de-duplicated, order kept
    def add(self, name: str, ticker: str) -> list[str]
    def remove(self, name: str, ticker: str) -> list[str]
    def delete(self, name: str) -> None
def resolve(spec: str | Sequence[str], watchlists: Watchlists | None = None) -> list[str]
    # "NVDA, MSFT" | ["NVDA", "msft"] | "@ftse_mib" (built-in) | "#mia lista" (watchlist) | a path to a
    # text file with one ticker per line (# comments allowed) | any mix separated by commas
```

Built-in universes are CSV files under `tradingagents/market/universes/`
(header `ticker,name,sector`; `sector` may be blank) plus `index.json`
(`key`, `label`, `description`, `file`, `count`, `as_of`, `source`). Every
ticker in them was checked against Yahoo on the `as_of` date. Membership of
an index changes over time: the lists are a convenience for downloading and
screening, not a point-in-time record.

### 3.5 `tradingagents/quant/util.py`

```python
def periods_per_year(index: pd.Index) -> float
    # 252 for business-day data, 365 for data that trades every day, 52 weekly, 12 monthly, 4 quarterly,
    # 1 yearly; measured from the index itself. nan when fewer than 3 points.
def to_jsonable(obj: Any, *, digits: int | None = 6) -> Any
    # dict/list/tuple/set/dataclass recursively; numpy scalars to Python; float nan/inf to None;
    # Timestamp/datetime/date to ISO text (date only at midnight); Path to str;
    # Series with a DatetimeIndex to series_json, other Series to {label: value};
    # DataFrame with a DatetimeIndex to frame_json, other DataFrames to table_json.
def series_json(s: pd.Series, *, digits: int | None = 6) -> dict     # {"dates": [...], "values": [...]}
def frame_json(df: pd.DataFrame, *, digits: int | None = 6) -> dict  # {"dates": [...], "columns": [...], "data": {col: [...]}}
def table_json(df: pd.DataFrame, *, digits: int | None = 6) -> dict  # {"index": [...], "columns": [...], "rows": [[...], ...]}
def downsample(s_or_df, max_points: int = 1500)                       # keep first/last, thin evenly; for chart payloads
```

### 3.6 `tradingagents/quant/metrics.py`

Pure functions on prices, equity curves and return series (a `pd.Series`
with a `DatetimeIndex`; DataFrames where it says so). `rf` is an annual
rate. `ppy=None` means "measure it with `periods_per_year`".

```python
simple_returns(prices), log_returns(prices)                 # first row dropped, no implicit padding
equity_from_returns(returns, start=1.0)
total_return(equity) -> float
cagr(equity) -> float                                       # calendar time: (end/start) ** (365.25/days) - 1
ann_volatility(returns, ppy=None), downside_deviation(returns, mar=0.0, ppy=None)
sharpe(returns, rf=0.0, ppy=None), sortino(returns, rf=0.0, ppy=None), calmar(equity)
drawdown_series(equity) -> pd.Series                        # <= 0
max_drawdown(equity) -> float                               # negative
drawdown_table(equity, top=5) -> pd.DataFrame               # peak, trough, recovery (NaT if not recovered), depth,
                                                            # days_to_trough, days_to_recover
time_under_water(equity) -> float                           # share of days below the previous peak
ulcer_index(equity) -> float
var_historical(returns, level=0.95) -> float                # a negative return
cvar_historical(returns, level=0.95) -> float               # mean of the returns at or below the VaR
beta_alpha(returns, benchmark, rf=0.0, ppy=None) -> dict    # beta, alpha (annual), r2, correlation, n
tracking_error(returns, benchmark, ppy=None), information_ratio(returns, benchmark, ppy=None)
capture(returns, benchmark) -> dict                         # up, down
annual_returns(equity) -> pd.Series                         # index = year (int)
monthly_returns_table(equity) -> pd.DataFrame               # index = year, columns = 1..12
rolling_return(equity, window), rolling_volatility(returns, window, ppy=None),
rolling_sharpe(returns, window, rf=0.0, ppy=None), rolling_beta(returns, benchmark, window)
skewness(returns), excess_kurtosis(returns)
correlation_matrix(returns_df) -> pd.DataFrame
xirr(cashflows: pd.Series) -> float                         # money-weighted annual return; negative = paid in
summary(equity, benchmark=None, rf=0.0) -> dict
```

`summary` keys (all floats unless noted, `None` never appears, missing is
`nan`): `start`, `end` (ISO dates), `years`, `total_return`, `cagr`,
`volatility`, `sharpe`, `sortino`, `max_drawdown`, `max_drawdown_peak`,
`max_drawdown_trough`, `max_drawdown_recovery` (ISO dates or `None`),
`calmar`, `ulcer`, `time_under_water`, `var_95`, `cvar_95`, `best_day`,
`worst_day`, `best_month`, `worst_month`, `best_year`, `worst_year`,
`positive_months`, `skew`, `kurtosis`; with a benchmark also `beta`, `alpha`,
`r2`, `correlation`, `tracking_error`, `information_ratio`, `up_capture`,
`down_capture`, `excess_cagr`, `benchmark_cagr`, `benchmark_max_drawdown`.

### 3.7 `tradingagents/quant/indicators.py`

Causal, vectorised, NaN during warm-up.

```python
sma(s, n), ema(s, n), rsi(close, n=14)                      # Wilder smoothing
macd(close, fast=12, slow=26, signal=9) -> DataFrame[macd, signal, hist]
bollinger(close, n=20, k=2.0) -> DataFrame[mid, upper, lower, pct_b, bandwidth]
true_range(high, low, close), atr(high, low, close, n=14)
stochastic(high, low, close, n=14, d=3) -> DataFrame[k, d]
donchian(high, low, n=20) -> DataFrame[upper, lower, mid]
adx(high, low, close, n=14) -> DataFrame[adx, plus_di, minus_di]
roc(close, n), momentum(close, lookback=252, skip=21)       # return from t-lookback to t-skip
obv(close, volume), zscore(s, n), rolling_high(s, n), rolling_low(s, n)
crossover(a, b) -> Series[bool], crossunder(a, b) -> Series[bool]
realized_volatility(close, n=21, ppy=None)

INDICATORS: dict[str, IndicatorSpec]     # key -> label (Italian), description (Italian), params with defaults and
                                         # bounds, pane ("price" overlays the candles, "own" gets a separate pane),
                                         # outputs (column names)
def compute(key: str, ohlcv: pd.DataFrame, **params) -> pd.DataFrame   # columns named after the outputs
def describe() -> list[dict]             # the registry as JSON-safe data for the dashboard
```

### 3.8 `tradingagents/quant/engine.py`

The one place where target weights become trades, fees, taxes and an equity
curve. Portfolio simulations and strategies both run through it.

```python
@dataclass
class SimResult:
    equity: pd.Series         # cash + positions at each close, after that day's cash flows and trades
    twr: pd.Series            # time-weighted value index with external cash flows removed: twr[0] is
                              # equity[0] / initial (so a deposit fee or a first-day trading cost shows),
                              # then twr[t] = twr[t-1] * (equity[t] - flow[t]) / equity[t-1], where flow[t] is
                              # the gross external cash paid in at t. The series to feed metrics.summary.
    cash: pd.Series
    units: pd.DataFrame       # units held at each close
    weights: pd.DataFrame     # actual weights at each close (cash is 1 - row sum)
    trades: pd.DataFrame      # date, ticker, side ("buy" | "sell"), units, price, notional, fee, tax, reason
    invested: pd.Series       # cumulative external cash paid in (initial + contributions, gross of deposit fees)
    dividends: pd.Series      # net dividend cash received per day (zeros when dividends are not modelled)
    fees: float; taxes: float; deposit_fees: float
    turnover: float           # sum of |notional| traded / average equity / years
    def money_weighted_return(self) -> float        # xirr of the external flows and the final value
    def metrics(self, benchmark: pd.Series | None = None, rf: float = 0.0) -> dict
        # quant.metrics.summary(self.twr, benchmark, rf) plus final_value, invested, profit, fees, taxes,
        # deposit_fees, dividends_received, turnover, trades (count), money_weighted_return

def simulate(
    prices: pd.DataFrame,                 # DatetimeIndex ascending, no NaN, one column per asset
    targets: pd.DataFrame | Callable[[pd.Timestamp, pd.Series, pd.DataFrame], pd.Series | None],
    *, initial: float = 10_000.0,
    costs: TradingCosts | None = None,    # None = TradingCosts() (fees on); TradingCosts.none() for frictionless
    kinds: Mapping[str, str] | None = None,       # asset -> "stock" | "etf" | "crypto"; default "stock"
    lag: int = 1,
    contributions: pd.Series | None = None,
    deposit_fee_pct: float = 0.0,
    cash_rate: float = 0.0,
    tax_rate: float = 0.0,
    min_trade: float = 0.0,
    dividends: pd.DataFrame | None = None, dividend_tax: float = 0.0, reinvest_dividends: bool = False,
) -> SimResult
```

Semantics.

* `targets` as a DataFrame: the index holds decision dates, the columns a
  subset of the assets. A decision dated `d` (rolled forward to the next
  trading day when `d` is not one) is executed at the close of the trading
  day `lag` rows later; a decision that would execute after the last row is
  dropped. A row of all NaN is no decision. Inside a row a number is that
  asset's target weight (fraction of total value at execution, `>= 0`) and
  NaN means "do not trade this asset now". If the specified weights plus the
  current weights of the unspecified assets exceed 1, the specified weights
  are scaled down proportionally. There is no shorting and no leverage. What
  is left is cash.
* `targets` as a callable: called at every close `t` as
  `targets(t, weights_now, prices.loc[:t])` and returns a target row or
  `None`; whatever it returns is executed `lag` rows later. Use it for
  path-dependent rules such as threshold rebalancing.
* `lag=0` is allowed only for decisions that do not depend on that day's
  prices (the initial investment, calendar rebalancing). Signals must use
  `lag >= 1`.
* Execution at a close: sells first, then buys. Each order pays
  `costs.per_side(kind)`: a fixed amount plus a fraction of its notional.
  Orders smaller than `min_trade` and orders of zero size are skipped and pay
  nothing. Buys are scaled down when cash would not cover them and their
  fees, so cash never goes below zero.
* Taxes: every asset keeps an average cost. A sell realises
  `units * (price - average cost)`; a positive gain pays `tax_rate` from
  cash on the spot. Losses are not carried forward (a conservative
  simplification, stated wherever a number depends on it).
* Contributions: `contributions` maps dates to cash paid in (negative =
  withdrawn), applied at that close before trading; `deposit_fee_pct` is
  taken from every positive external payment, the initial capital included.
* Cash earns `cash_rate` a year, accrued per period.
* Dividends: when `dividends` (cash per unit on the ex-date, same shape as
  `prices`) is given, `prices` must be price-return closes, and each payment
  credits `units * dividend * (1 - dividend_tax)` to cash, or buys more of
  the same asset at that close when `reinvest_dividends` is true (fraction
  fee only, no fixed commission). Without `dividends`, pass total-return
  prices (`adj_close`): dividends are then reinvested implicitly, untaxed.
* Invariants (tested): `equity == cash + (units * prices).sum(axis=1)` at
  every close; with no costs, taxes or flows, a single initial decision
  reproduces the weighted buy-and-hold of the assets exactly; changing
  prices after day `t` never changes anything up to `t`.

### 3.9 What the reviewed code does beyond the text above

The foundation was built and independently reviewed; where the code and the
sections above differ, the code wins. The points a caller must know:

* **Store.** `name`, `currency`, `price_scale` and `kind` also take
  `offline=`. `matrix` always applies `price_scale`, so a pence-quoted share
  comes out in pounds even without a currency conversion; `ffill_limit`
  counts rows; `volume`, `dividend` and `split` are zero-filled only between
  a series' first and last date. `download` applies `max_age_hours` to
  prices and the larger of that and each part's own default to the other
  parts, and skips parts that cannot exist for a kind (statements and
  earnings for anything but stocks, fund data for anything but funds):
  those report `empty`. `calendar` returns `{earnings_dates: [ISO],
  ex_dividend_date, dividend_date, yahoo: {...}}`; `fund` returns
  `{sector_weightings, asset_classes, top_holdings: [{symbol, name,
  weight}], expense_ratio, overview}`; `earnings` has the columns
  `eps_estimate`, `eps_reported`, `surprise_pct` (a fraction) indexed by
  date. `Statements.get(key)` returns one frame. Statements, earnings,
  calendar and fund of a symbol Yahoo does not know come back empty rather
  than raising. A fetch during market hours stores today's unfinished bar
  as if it were a close until the next fetch. `currency` answers `USD` when
  nothing is known about a symbol.
* **Metrics.** Inputs are cleaned first (infinite values dropped, the last
  value kept for a duplicated date). `summary(equity, benchmark, rf)` takes
  the benchmark as a level series (prices or an equity curve) and compares
  on the dates both have; its date keys are `None` when they do not exist.
  `ulcer_index` and `roc` are fractions. `drawdown_table.days_to_recover`
  counts calendar days from the trough. `capture` divides arithmetic means.
  `time_under_water` is a share of observations.
* **Indicators.** Wilder smoothing is seeded with the n-bar mean; RSI of a
  flat series is 50. `donchian`, `rolling_high` and `rolling_low` include
  the current bar: a breakout rule compares today's close with yesterday's
  channel (`upper.shift(1)`). Non-positive lengths raise `ValueError`.
* **Engine.** `twr` splits each close at its external flows (it equals the
  formula in 3.8 whenever the flow day carries no cost and can never go
  negative). `invested` is net of withdrawals. A withdrawal takes at most
  the cash that is there: positions are never sold to fund it.
  `SimResult.taxes` includes tax withheld on dividends.
  `SimResult.cash_flows()` gives the dated external flows. An unknown asset
  kind raises `ValueError`. A callable target may return a mapping; with
  `lag >= 1` it is called after that close's executions. When `tax_rate` is
  positive, buys are sized before the tax on that close's sells is paid and
  are then scaled to the cash left, so a rebalance can end slightly under
  target.
* **Universes.** `load_universe` returns `ticker`, `name` and `sector`
  only. Watchlist names match without regard to case. In `resolve`, a token
  is a file only when it contains a path separator or ends in `.txt`,
  `.lst` or `.csv` (for a CSV the `ticker` column is read).

## 4. L2 contracts

Every public function that returns a dataclass gives it a `to_dict()` that is
already JSON-safe (it goes through `quant.util.to_jsonable`); every function
that takes a `store` accepts `offline: bool = False` and passes it down. Text
fields are Italian. Nothing here reads the clock except through the store.

### 4.1 `tradingagents/market/fundamentals.py`

Yahoo statements become tidy tables with canonical line items.

```python
@dataclass(frozen=True)
class LineItem:
    key: str; label: str              # Italian label
    statement: str                    # "income" | "balance" | "cashflow"
    aliases: tuple[str, ...]          # Yahoo row labels, first match wins
    kind: str                         # "flow" (summed over quarters for TTM) | "stock" (latest value) | "per_share" | "count"
    absolute: bool = False            # stored as a positive magnitude whatever Yahoo's sign

LINE_ITEMS: dict[str, LineItem]
```

Canonical keys (at least): income: `revenue`, `cost_of_revenue`,
`gross_profit`, `operating_income`, `ebit`, `ebitda`, `pretax_income`,
`tax_provision`, `net_income`, `interest_expense`*, `interest_income`,
`rd_expense`, `sga`, `depreciation`, `eps_diluted`, `shares_diluted`;
balance: `total_assets`, `current_assets`, `cash`, `cash_and_investments`,
`receivables`, `inventory`, `net_ppe`, `goodwill_intangibles`,
`total_liabilities`, `current_liabilities`, `total_debt`, `long_term_debt`,
`current_debt`, `equity`, `retained_earnings`, `working_capital`,
`shares_outstanding`, `minority_interest`; cash flow: `operating_cash_flow`,
`capex`*, `free_cash_flow`, `dividends_paid`*, `buybacks`*, `share_issuance`,
`debt_issuance`, `debt_repayment`*, `stock_comp`, `change_working_capital`.
Keys marked * are stored as positive magnitudes. Derived when Yahoo omits
them: `gross_profit` (revenue - cost), `free_cash_flow` (operating cash flow
- capex), `working_capital` (current assets - current liabilities), `ebitda`
(ebit + depreciation), `net_debt` (total debt - cash and investments).

```python
@dataclass
class Fundamentals:
    ticker: str; name: str
    currency: str                # currency of the statements (info["financialCurrency"], else the trading currency)
    price_currency: str          # trading currency in ISO form
    sector: str; industry: str
    is_financial: bool           # bank, insurer, broker, asset manager: industrial balance-sheet ratios do not apply
    is_reit: bool
    annual: pd.DataFrame         # index = fiscal period end, ascending; columns = canonical keys; float, NaN when absent
    quarterly: pd.DataFrame
    ttm: pd.Series               # flows: sum of the last 4 quarters when 4 exist, else the last fiscal year;
                                 # stocks: the latest balance sheet
    def latest(self, key: str) -> float            # ttm value, nan when absent
    def has(self, *keys: str) -> bool               # every key has a finite ttm value
    def is_empty(self) -> bool                      # no statements at all (ETF, crypto, index)
    def to_dict(self) -> dict

def build(statements: Statements, info: Mapping, *, ticker: str = "") -> Fundamentals
def load(store: MarketStore, ticker: str, *, offline: bool = False) -> Fundamentals
def ratios(f: Fundamentals, period: str = "annual") -> pd.DataFrame       # index = period end
def growth(f: Fundamentals) -> dict        # revenue, net_income, eps_diluted, free_cash_flow -> {cagr, years, positive_years, last_yoy}
def per_share(f: Fundamentals) -> pd.DataFrame   # eps, fcf_per_share, book_per_share, revenue_per_share, dividends_per_share
def dividend_history(prices: pd.DataFrame) -> pd.DataFrame   # index = calendar year: dps, payments, growth (from the store's dividend column)
def dividend_streak(history: pd.DataFrame) -> dict           # years_paid, years_without_cut, cagr_5y, last_dps
```

`ratios` columns: `gross_margin`, `operating_margin`, `net_margin`,
`fcf_margin`, `roe`, `roa`, `roic`, `asset_turnover`, `current_ratio`,
`quick_ratio`, `cash_ratio`, `debt_to_equity`, `net_debt_to_ebitda`,
`interest_coverage`, `fcf_conversion`, `capex_to_revenue`, `payout_ratio`,
`fcf_payout`, `share_change`, `revenue_growth`, `net_income_growth`,
`eps_growth`, `fcf_growth`, `accruals_ratio`, `effective_tax_rate`,
`sbc_to_revenue`. Return ratios use the average of opening and closing
balances (closing only for the first period). A ratio whose denominator is
missing, zero or negative where that makes it meaningless is NaN.

### 4.2 `tradingagents/quant/health.py`

```python
@dataclass
class Check:
    key: str; label: str; value: float | None; display: str      # display = the value formatted for an Italian reader
    status: str                                                   # "ok" | "warn" | "bad" | "na"
    text: str                                                     # one plain Italian sentence: what it measures and what this value means

@dataclass
class HealthReport:
    ticker: str; name: str; as_of: str | None; currency: str
    applicable: bool; note: str                  # e.g. why a bank is scored on fewer pillars
    piotroski: dict      # score (int | None), available (int), components (list of Check dicts)
    altman: dict         # z, variant ("Z" manufacturers | "Z2" everyone else | None), zone ("safe" | "grey" | "distress" | None), terms, text
    beneish: dict        # m, flag (True = possible earnings manipulation), terms, text
    pillars: dict        # liquidity, leverage, profitability, cash_quality, stability, shareholders -> {label, score 0..100 | None, checks}
    score: float | None; grade: str | None       # A (>= 80), B (>= 65), C (>= 50), D (>= 35), E; None when coverage < 0.5
    coverage: float                              # share of checks that could be computed
    strengths: list[str]; red_flags: list[str]
    trend: dict                                  # improving, deteriorating: lists of Italian phrases (latest year vs the average of the previous ones)
    def to_dict(self) -> dict

def piotroski(f: Fundamentals) -> dict
def altman(f: Fundamentals, market_cap: float | None = None) -> dict
def beneish(f: Fundamentals) -> dict
def report(f: Fundamentals, *, market_cap: float | None = None) -> HealthReport
def analyse(store: MarketStore, ticker: str, *, offline: bool = False) -> HealthReport
```

Formulas. Piotroski F: nine binary signals (ROA > 0, operating cash flow >
0, ROA up, cash flow > net income, long-term debt to average assets down,
current ratio up, no new shares, gross margin up, asset turnover up); the
score counts the signals that could be evaluated and `available` says how
many. Altman: `Z = 1.2 WC/TA + 1.4 RE/TA + 3.3 EBIT/TA + 0.6 MVE/TL + 1.0
S/TA` (safe > 2.99, distress < 1.81) for manufacturers (sectors Industrials,
Basic Materials, Consumer Cyclical, Consumer Defensive, Energy, Technology
hardware); `Z'' = 6.56 WC/TA + 3.26 RE/TA + 6.72 EBIT/TA + 1.05 BVE/TL`
(safe > 2.6, distress < 1.1) for the rest; not computed for financials.
Beneish M with the eight-variable model (`-4.84 + 0.920 DSRI + 0.528 GMI +
0.404 AQI + 0.892 SGI + 0.115 DEPI - 0.172 SGAI + 4.679 TATA - 0.327 LVGI`),
flag when `M > -1.78`; needs two fiscal years; not computed for financials.
Market capitalisation is converted into the statement currency when the two
differ. Thresholds of the pillar checks are module constants with a comment
each.

### 4.3 `tradingagents/quant/valuation.py`

```python
def multiples(f: Fundamentals, *, price: float, market_cap: float | None = None, info: Mapping | None = None,
              fx_to_statement: float = 1.0) -> dict
    # pe_ttm, pe_forward, ev_ebitda, ev_sales, p_sales, p_book, p_fcf, fcf_yield, earnings_yield, dividend_yield, peg
    # fx_to_statement = statement-currency units per one unit of the price currency
def historical_multiples(f: Fundamentals, prices: pd.DataFrame, *, fx_to_statement: float = 1.0) -> dict
    # table (per fiscal year: price at period end, pe, ps, pb, p_fcf), current, median, low, high, percentile per multiple

@dataclass
class DcfInputs:
    base_fcf: float; growth_1: float; growth_2: float; terminal_growth: float; discount_rate: float
    net_debt: float; shares: float; years_1: int = 5; years_2: int = 5

def default_inputs(f: Fundamentals, info: Mapping | None = None, *, risk_free: float = 0.03,
                   equity_premium: float = 0.05) -> DcfInputs
    # base_fcf = mean of the last three fiscal years of free cash flow (TTM when fewer); growth_1 = historical revenue
    # CAGR clipped to [0, 0.15]; growth_2 = half of it; terminal 0.02; discount = risk_free + beta * premium clipped to [0.06, 0.12]
def dcf(inputs: DcfInputs) -> dict
    # value_per_share, equity_value, enterprise_value, pv_explicit, pv_terminal, terminal_share, table (year, fcf, discount_factor, pv)
def dcf_sensitivity(inputs: DcfInputs, *, growths: Sequence[float] | None = None,
                    discounts: Sequence[float] | None = None) -> pd.DataFrame        # index = growth_1, columns = discount rate
def reverse_dcf(price: float, inputs: DcfInputs) -> float     # growth_1 that makes value_per_share equal the price; nan outside [-0.5, 1.0]
def graham_number(eps: float, book_per_share: float) -> float
def justified_pb(roe: float, growth: float, discount: float) -> float
def scenarios(f: Fundamentals, info: Mapping | None, price: float, *, fx_to_statement: float = 1.0) -> dict
    # prudente, base, ottimista -> {inputs, value_per_share (in the price currency), margin_of_safety}
def analyse(store: MarketStore, ticker: str, *, overrides: Mapping | None = None, offline: bool = False) -> dict
    # one JSON-safe dictionary: applicable, notes, price, currency, multiples, history, dcf (inputs, result, sensitivity),
    # implied_growth, scenarios, graham, and for financials justified_pb instead of the DCF. `overrides` replaces DcfInputs fields.
```

Every per-share value is computed in the statement currency and converted to
the price currency for comparison with the price. Banks and insurers get no
DCF (free cash flow is not meaningful): multiples, own history and the
justified price-to-book only.

### 4.4 `tradingagents/quant/models.py` and `tradingagents/quant/montecarlo.py`

```python
# models.py: a statistical description of one instrument (no forecast)
def distribution(returns: pd.Series, bins: int = 41) -> dict     # mean, volatility, skew, kurtosis, percentiles, histogram
                                                                  # (edges, counts, normal_counts), tail_days (beyond 2 and 3 sigma vs a normal), best and worst days
def volatility_model(returns: pd.Series, lam: float = 0.94) -> dict   # ewma (series, annualised), current, percentile vs own history, regime ("calma" | "normale" | "agitata")
def trend_state(close: pd.Series) -> dict            # above_sma200, sma50_above_sma200, slope_200 (annualised), share_of_time_in_uptrend, current_streak_days
def drawdown_profile(equity: pd.Series) -> dict      # episodes (table), current, average_depth, average_recovery_days, longest_under_water_days
def seasonality(equity: pd.Series) -> pd.DataFrame   # index = month 1..12: mean, median, hit_rate, n, t_stat
def holding_period_returns(equity: pd.Series, years: Sequence[int] = (1, 3, 5, 10)) -> pd.DataFrame
    # per horizon: best, worst, median (annualised), share_positive, n_windows; rows only for horizons the history covers
def market_model(returns: pd.Series, benchmark: pd.Series, rf: float = 0.0) -> dict   # beta, alpha, r2, idiosyncratic_vol, up/down capture, rolling_beta (series)
def profile(prices: pd.DataFrame, *, benchmark: pd.Series | None = None, rf: float = 0.0) -> dict
    # prices = one ticker's frame from the store; assembles everything above plus metrics.summary, JSON-safe

# montecarlo.py
def bootstrap_paths(returns: pd.Series | pd.DataFrame, horizon: int, *, n_paths: int = 2000, block: int = 21,
                    seed: int = 0) -> np.ndarray
    # circular block bootstrap; shape (n_paths, horizon) for a Series, (n_paths, horizon, n_assets) for a DataFrame (rows resampled jointly)
def gbm_paths(mu: float, sigma: float, horizon: int, *, n_paths: int = 2000, ppy: float = 252, seed: int = 0) -> np.ndarray
def project(returns: pd.Series, *, years: float = 10, initial: float = 10_000.0, monthly_contribution: float = 0.0,
            n_paths: int = 2000, method: str = "bootstrap", block: int = 21, seed: int = 0,
            annual_mean: float | None = None, annual_fee: float = 0.0, target: float | None = None) -> dict
    # fan (dates, p5, p25, p50, p75, p95 sampled monthly), invested (same dates), terminal (mean, percentiles),
    # prob_loss (final value below what was paid in), prob_target, max_drawdown (median, p95), assumptions (Italian sentences).
    # annual_mean recentres the sampled returns on that expected return (use it for prudent scenarios);
    # None keeps the historical mean, which the output must flag when it exceeds 15% a year.
def project_portfolio(returns: pd.DataFrame, weights: Mapping[str, float], **kwargs) -> dict   # rebalanced-every-period mix, same output
```

### 4.5 `tradingagents/quant/portfolio.py`

```python
REBALANCE = ("none", "monthly", "quarterly", "yearly", "threshold")
CRISES: dict[str, tuple[str, str, str]]     # key -> (Italian label, start ISO, end ISO): 2000 dot-com, 2008 crisi finanziaria,
                                            # 2011 debito europeo, 2018 ultimo trimestre, 2020 Covid, 2022 inflazione e tassi

def cost_kinds(store: MarketStore, tickers: Sequence[str]) -> dict[str, str]   # store.kind mapped onto costs.ASSET_KINDS
def rebalance_dates(index: pd.DatetimeIndex, freq: str) -> pd.DatetimeIndex      # last trading day of each period
def mix_targets(prices: pd.DataFrame, weights: Mapping[str, float], *, rebalance: str = "yearly",
                contribution_dates: Sequence | None = None) -> pd.DataFrame       # targets for engine.simulate (first row = index[0])

@dataclass
class PortfolioReport:
    weights: dict[str, float]; rebalance: str
    result: SimResult
    metrics: dict                      # SimResult.metrics(...)
    benchmark_metrics: dict | None     # the benchmark bought and held over the same window with the same costs and flows
    by_asset: pd.DataFrame             # per asset: weight_target, weight_final, return (own total return), contribution (to the portfolio return), volatility, max_drawdown
    annual: pd.DataFrame               # year: portfolio, benchmark
    window: dict                       # start, end, years, limiting_asset (the one whose history starts last)
    notes: list[str]                   # Italian
    def to_dict(self, *, max_points: int = 1500) -> dict

def simulate_mix(prices: pd.DataFrame, weights: Mapping[str, float], *, rebalance: str = "yearly",
                 threshold: float = 0.05, initial: float = 10_000.0, monthly_contribution: float = 0.0,
                 costs: TradingCosts | None = None, kinds: Mapping[str, str] | None = None,
                 tax_rate: float = 0.0, deposit_fee_pct: float = 0.0, cash_rate: float = 0.0,
                 benchmark: pd.Series | None = None, rf: float = 0.0, min_trade: float = 0.0) -> PortfolioReport
    # weights are normalised to sum to at most 1 (what is missing stays in cash); the first investment and the calendar
    # rebalances use lag=0, threshold rebalancing uses a callable with lag=1; contributions are invested at target weights
def compare_mixes(prices: pd.DataFrame, mixes: Mapping[str, Mapping[str, float]], **kwargs) -> dict[str, PortfolioReport]
def risk_contributions(weights: pd.Series, cov: pd.DataFrame) -> pd.Series           # sums to 1
def diversification_ratio(weights: pd.Series, cov: pd.DataFrame) -> float
def effective_bets(weights: pd.Series, cov: pd.DataFrame | None = None) -> float      # 1 / sum(w^2), or of the risk contributions when cov is given
def correlation_clusters(corr: pd.DataFrame, threshold: float = 0.8) -> list[list[str]]
def exposures(store: MarketStore, weights: Mapping[str, float], *, offline: bool = False) -> dict
    # by_kind, by_currency, by_country, by_sector (ETFs looked through with store.fund sector weightings), top_holdings
    # (ETF holdings merged with direct positions), unknown (weight that could not be classified)
def stress(prices: pd.DataFrame, weights: Mapping[str, float]) -> pd.DataFrame
    # one row per crisis window the data covers: label, start, end, return, max_drawdown, benchmark columns absent here
def analyse(store: MarketStore, weights: Mapping[str, float], *, currency: str | None = None, start=None, end=None,
            benchmark: str | None = None, offline: bool = False, **sim_kwargs) -> dict
    # loads the matrix, runs simulate_mix, exposures, stress, the correlation matrix and risk contributions: one JSON-safe dictionary
```

### 4.6 `tradingagents/quant/optimize.py`

Numpy only. Long-only, fully invested, each weight in `[min_weight,
max_weight]`.

```python
def covariance(returns: pd.DataFrame, *, method: str = "ledoit_wolf", ppy: float | None = None) -> pd.DataFrame   # annualised; "sample" | "ledoit_wolf"
def expected_returns(returns: pd.DataFrame, *, method: str = "shrunk", ppy: float | None = None) -> pd.Series      # annualised; "mean" | "shrunk" (towards the cross-sectional mean)
def equal_weight(assets: Sequence[str]) -> pd.Series
def inverse_volatility(cov: pd.DataFrame, *, max_weight: float = 1.0) -> pd.Series
def min_variance(cov: pd.DataFrame, *, max_weight: float = 1.0, min_weight: float = 0.0) -> pd.Series
def risk_parity(cov: pd.DataFrame, *, max_weight: float = 1.0) -> pd.Series
def max_diversification(cov: pd.DataFrame, *, max_weight: float = 1.0) -> pd.Series
def max_sharpe(mu: pd.Series, cov: pd.DataFrame, *, rf: float = 0.0, max_weight: float = 1.0) -> pd.Series
def efficient_frontier(mu: pd.Series, cov: pd.DataFrame, *, points: int = 30, max_weight: float = 1.0) -> pd.DataFrame
    # columns: expected_return, volatility, sharpe, then one column per asset with its weight
def random_portfolios(mu: pd.Series, cov: pd.DataFrame, *, n: int = 2000, seed: int = 0, max_weight: float = 1.0) -> pd.DataFrame

METHODS: dict[str, dict]      # key -> label, description (Italian), needs_expected_returns
def optimise(prices: pd.DataFrame, method: str, *, rf: float = 0.0, max_weight: float = 1.0,
             lookback: int | None = None) -> dict
    # weights, expected_return, volatility, sharpe, risk_contributions, diversification_ratio, notes (Italian; methods that
    # need expected returns say that the estimate is the weakest input)
def fast_mix_equity(returns: pd.DataFrame, weights: np.ndarray, *, rebalance_every: int | None = 21) -> pd.Series   # vectorised, no costs
def search_combinations(prices: pd.DataFrame, k: int | tuple[int, int], *, method: str = "equal_weight",
                        metric: str = "sharpe", split: float = 0.6, max_combos: int = 3000, seed: int = 0,
                        max_weight: float = 1.0, must_include: Sequence[str] = (), rf: float = 0.0,
                        progress: Callable[[int, int], None] | None = None) -> dict
    # every k-subset (a seeded random sample when there are more than max_combos); weights are chosen on the first `split`
    # of the window (train) and the SAME weights are measured on the rest (test). Returns rows (assets, weights, train and
    # test metrics, rank_train, rank_test), evaluated, total_combinations, rank_correlation (Spearman, train vs test),
    # best_train, best_test, baseline (all assets equal-weighted) and a verdict (Italian) on how much of the ranking survived.
def walk_forward(prices: pd.DataFrame, method: str, *, lookback: int = 756, rebalance: str = "quarterly",
                 max_weight: float = 1.0, rf: float = 0.0, initial: float = 10_000.0,
                 costs: TradingCosts | None = None, kinds: Mapping[str, str] | None = None) -> dict
    # at each rebalance date the weights come from the previous `lookback` rows only, executed with lag=1 through the engine.
    # Returns metrics, equity (twr), weights_history, and the same for an equal-weight baseline rebalanced on the same dates.
```

### 4.7 `tradingagents/quant/strategies.py`

```python
@dataclass(frozen=True)
class Param:
    name: str; label: str; default: float | int | str; min: float | None = None; max: float | None = None
    step: float | None = None; choices: tuple[str, ...] = ()
@dataclass(frozen=True)
class Strategy:
    key: str; label: str; description: str       # Italian, written for a beginner: the rule in one or two sentences
    scope: str                                    # "single" (applied to each asset on its own sleeve) | "multi" (allocates across assets)
    params: tuple[Param, ...]
    build: Callable[..., pd.DataFrame]            # (prices: DataFrame, **params) -> targets for engine.simulate

STRATEGIES: dict[str, Strategy]
```

Required strategies. Single: `buy_hold`; `sma_trend` (invested while the
close is above its `n`-day average, otherwise cash); `sma_cross` (`fast`
above `slow`); `rsi_reversion` (enter below `buy_below`, exit above
`sell_above`); `donchian` (enter on a new `entry`-day high, exit on a new
`exit`-day low); `vol_target` (exposure = `target` / realised volatility,
capped at 1). Multi: `fixed_mix` (equal weights, `rebalance`);
`momentum_rotation` (hold the `top_n` assets by return over `lookback`
skipping the last `skip` days, re-ranked every `rebalance`);
`dual_momentum` (the best asset by `lookback` return if that return beats
cash, otherwise the `safe_asset`); `inverse_vol` (weights proportional to
1/volatility, `rebalance`); `min_variance_roll` (minimum variance on the
last `lookback` days, `rebalance`). A single-asset strategy on several
assets gives each an equal sleeve. Targets are emitted only when they change
and are always executed with `lag=1`.

```python
def describe() -> list[dict]                                     # the registry for the dashboard
def build_targets(key: str, prices: pd.DataFrame, **params) -> pd.DataFrame
@dataclass
class StrategyReport:
    key: str; params: dict; result: SimResult; metrics: dict
    baseline_metrics: dict                 # the same assets bought and held in equal weights, same costs
    benchmark_metrics: dict | None
    exposure: float                        # average share of the portfolio invested
    signals: pd.DataFrame                  # the targets that were executed
    notes: list[str]
    def to_dict(self, *, max_points: int = 1500) -> dict
def backtest(key: str, prices: pd.DataFrame, *, params: Mapping | None = None, costs: TradingCosts | None = None,
             kinds: Mapping[str, str] | None = None, initial: float = 10_000.0, benchmark: pd.Series | None = None,
             rf: float = 0.0, tax_rate: float = 0.0) -> StrategyReport
def sweep(key: str, prices: pd.DataFrame, grid: Mapping[str, Sequence], *, split: float = 0.7, metric: str = "sharpe",
          costs: TradingCosts | None = None, kinds: Mapping[str, str] | None = None, max_runs: int = 200,
          progress: Callable[[int, int], None] | None = None) -> dict
    # every parameter combination (capped at max_runs) is backtested on the first `split` of the window and on the rest.
    # Returns rows (params, train, test), best_train (with its test result and test rank), rank_correlation,
    # baseline (buy and hold, train and test), n_trials, and a verdict (Italian) that says whether the best in-sample
    # choice kept its edge out of sample and reminds that trying many parameters inflates the best result.
```

### 4.8 `tradingagents/broker/etoro.py`, `tradingagents/broker/orders.py`, `docs/ETORO_API.md`

Built only from the official OpenAPI document and guides saved under
`C:/Users/gaiak/.tradingagents/dev/etoro_docs/` (version 1.415.0; run
`oas_ops.py` there to print any operation). No call is ever made to eToro
during development or tests.

```python
# etoro.py
BASE_URL = "https://public-api.etoro.com"
class EtoroError(Exception)                 # status, code, message, request_id; never contains a key
class EtoroConfig:                          # api_key, user_key, environment ("demo" | "real"), base_url, timeout
    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> EtoroConfig | None
        # ETORO_API_KEY, ETORO_USER_KEY, ETORO_ENV (default "demo"); None when a key is missing
Transport = Callable[[str, str, dict, dict | None, dict | None, float], tuple[int, dict, str]]
    # (method, url, headers, query, json_body, timeout) -> (status, response headers, body text); the default uses requests
class EtoroClient:
    def __init__(self, config: EtoroConfig, *, transport: Transport | None = None)
    def me(self) -> dict                                    # GET /api/v1/me
    def portfolio(self) -> dict                             # GET /api/v1/trading/info/portfolio  (demo: /api/v1/trading/info/demo/portfolio)
    def pnl(self) -> dict                                   # GET /api/v1/trading/info/real/pnl   (demo: /api/v1/trading/info/demo/pnl)
    def instruments(self, *, symbols: Sequence[str] | None = None, ids: Sequence[int] | None = None) -> list[dict]
                                                            # GET /api/v2/market-data/instruments (paginated)
    def search(self, query: str, limit: int = 10) -> list[dict]        # GET /api/v2/market-data/instruments/search
    def rates(self, ids: Sequence[int]) -> dict[int, dict]             # GET /api/v2/market-data/rates
    def eligibility(self, *, symbols=None, ids=None) -> dict           # POST /api/v2/trading/info/eligibility (demo: .../demo/eligibility)
    def costs(self, order: Mapping) -> dict                            # POST /api/v2/trading/info/costs      (demo: .../demo/costs)
    def create_order(self, order: Mapping, *, request_id: str) -> dict # POST /api/v2/trading/execution/orders (demo: .../demo/orders)
    def order(self, *, order_id: int | None = None, reference_id: str | None = None) -> dict
                                                            # GET /api/v2/trading/info/orders:lookup (demo: .../demo/orders:lookup)
    def close_position(self, position_id: int, instrument_id: int, *, units: float | None = None, request_id: str) -> dict
                                                            # POST /api/v1/trading/execution/market-close-orders/positions/{positionId} (demo variant)
    def close_order(self, order_id: int) -> dict            # GET /api/v1/trading/info/real/close-orders/{orderId} (demo variant)
    def cancel_order(self, order_id: int, *, request_id: str) -> dict   # DELETE /api/v2/trading/execution/orders/{orderId} (demo variant)
```

Every request carries `x-api-key`, `x-user-key` and a fresh UUID
`x-request-id`. GETs are retried on 429 and 5xx with backoff (at most 3
tries); POST and DELETE are never retried. After a POST that timed out the
caller looks the order up by `reference_id` (the request id) before doing
anything else.

```python
# orders.py: everything between a click and an order
@dataclass
class OrderTicket:
    symbol: str; instrument_id: int; amount_usd: float | None = None; units: float | None = None; note: str = ""
    # always action "open", transaction "buy", orderType "mkt", leverage 1, no stop loss, no take profit
class GuardError(Exception)                  # Italian message explaining which rule stopped the order
class OrderDesk:
    def __init__(self, client: EtoroClient, *, max_order_usd: float = 500.0, allow_real: bool = False,
                 allow_cfd: bool = False, audit_dir: str | os.PathLike | None = None,
                 now: Callable[[], datetime] | None = None)
        # from the environment: ETORO_MAX_ORDER_USD, ETORO_ALLOW_REAL_TRADING=1, ETORO_ALLOW_CFD=1
    def status(self) -> dict                 # configured, environment, real_trading_allowed, max_order_usd, username, scopes (never the keys)
    def positions(self) -> dict              # positions joined with instrument names and live rates: value, profit, weight; cash (credit minus pending orders)
    def preview(self, ticket: OrderTicket) -> dict
        # resolves the instrument, reads eligibility, rate, costs and available cash; applies the guards; returns the
        # summary to show (name, symbol, settlement type that will be used, estimated units, costs, cash after, warnings)
        # and a confirm_token bound to the exact ticket, valid for 120 seconds, single use
    def submit(self, confirm_token: str) -> dict       # sends the order, then polls the lookup for up to 20 s; returns order id, status, positions opened
    def preview_close(self, position_id: int, *, units: float | None = None) -> dict
    def submit_close(self, confirm_token: str) -> dict
    def order_status(self, order_id: int) -> dict
```

Guards (each one a `GuardError` with an Italian explanation): real
environment without `allow_real`; amount above `max_order_usd`; amount above
the available cash; instrument not open for trading or below its minimum;
the only settlement available at leverage 1 is a CFD and `allow_cfd` is
off; token unknown, expired, already used or built for another ticket.
Short selling, leverage, stop orders and limit orders are deliberately not
offered. Every preview, submission, response and error is appended as one
JSON line to `<broker dir>/audit-YYYY-MM.jsonl` with the keys removed.

`docs/ETORO_API.md` records, for each operation used, the method, real and
demo path, request fields, response fields that the code reads, rate limit
and the page of the official documentation it comes from, plus the key
creation steps for the user. `tests/fixtures/etoro_openapi_subset.json`
holds those operations cut out of the official OpenAPI file, and a
conformance test checks every request the client builds against it.

## 5. L3 contracts: the decision layer

Same conventions as L2: dataclasses expose a JSON-safe `to_dict()`, text is
Italian, anything that reads market data takes `store` and `offline`. The
advisor never predicts a price. It measures, compares, explains and sizes,
and it always shows the plain alternative (a broad index fund).

### 5.1 `tradingagents/quant/screener.py`

```python
@dataclass(frozen=True)
class Factor:
    key: str; label: str; description: str; group: str      # "valore" | "qualita" | "crescita" | "momentum" | "rischio" | "dividendi"
    higher_is_better: bool; fmt: str                         # "pct" | "ratio" | "money" | "score" | "flag"
FACTORS: dict[str, Factor]
PRESETS: dict[str, dict]       # key -> label, description, weights (factor -> weight), filters

def factor_table(store: MarketStore, tickers: Sequence[str], *, offline: bool = True,
                 progress: Callable[[int, int], None] | None = None) -> tuple[pd.DataFrame, list[str]]
    # one row per ticker with data on disk: name, kind, sector, country, currency, price, market_cap and every factor;
    # the second value lists the tickers that had nothing cached (the screener never downloads on its own)
def rank(table: pd.DataFrame, *, weights: Mapping[str, float] | None = None, filters: Mapping | None = None) -> pd.DataFrame
    # adds <factor>_pct (0..100 percentile in the direction that is good), one score per group and `score`;
    # filters: {"kinds": [...], "sectors": [...], "min": {column: value}, "max": {column: value}}
def screen(store: MarketStore, tickers: Sequence[str], *, preset: str | None = None,
           weights: Mapping[str, float] | None = None, filters: Mapping | None = None, top: int = 50,
           offline: bool = True) -> dict        # JSON-safe: rows, columns (with labels and formats), missing, preset, notes
```

Factors (at least): valore `earnings_yield`, `fcf_yield`, `book_to_price`,
`ev_ebitda`; qualita `roe`, `roic`, `net_margin`, `health_score`,
`piotroski`, `debt_to_equity`, `interest_coverage`, `fcf_conversion`;
crescita `revenue_cagr`, `eps_cagr`, `revenue_growth`; momentum `mom_12_1`,
`mom_6m`, `mom_3m`, `above_sma200`, `from_high_52w`; rischio `volatility`,
`max_drawdown_3y`, `beta`; dividendi `dividend_yield`, `payout_ratio`,
`dividend_years`. ETFs and crypto simply have no fundamental factors: their
percentile for those is missing and the composite uses the factors that
exist, with the coverage shown. Presets: `qualita_prezzo`, `dividendi`,
`momentum`, `difensivo`, `valore`.

### 5.2 `tradingagents/advisor/profile.py`, `holdings.py`, `journal.py`

```python
@dataclass
class InvestorProfile:
    name: str = ""
    base_currency: str = "EUR"
    capital: float = 1400.0                 # what this tool manages, in the base currency
    monthly_contribution: float = 0.0
    horizon_years: int = 10
    risk_level: str = "prudente"            # "prudente" | "bilanciato" | "dinamico"
    max_drawdown_tolerance: float = 0.15    # the fall from a peak the investor says he can sit through
    max_position_weight: float = 0.10       # one company
    max_fund_weight: float = 0.60           # one diversified fund
    min_positions: int = 6
    benchmark: str = "SWDA.MI"
    risk_free: float = 0.02
    tax_rate: float = 0.26                  # Italian capital-gains rate; an estimate, not tax advice
    costs: dict = field(default_factory=dict)   # overrides of TradingCosts fields
    notes: str = ""
    def validate(self) -> None              # ValueError (Italian) on out-of-range fields
    def trading_costs(self) -> TradingCosts
    def to_dict(self) -> dict
    @classmethod
    def from_dict(cls, data: Mapping) -> InvestorProfile      # unknown keys ignored
RISK_LEVELS: dict[str, dict]                # per level: label, description, equity_share range, suggested max drawdown tolerance
class ProfileStore:                         # <advisor dir>/profile.json, atomic writes
    def __init__(self, root: str | os.PathLike | None = None)
    def load(self) -> InvestorProfile       # defaults when the file is missing
    def save(self, profile: InvestorProfile) -> InvestorProfile

@dataclass
class Holding:
    ticker: str; units: float; avg_price: float          # avg_price in the instrument's trading currency
    opened: str | None = None; note: str = ""; source: str = "manuale"     # "manuale" | "etoro"
@dataclass
class Holdings:
    positions: list[Holding]; cash: float = 0.0; updated_at: str = ""      # cash in the profile's base currency
class HoldingsStore:                        # <advisor dir>/holdings.json
    def load(self) -> Holdings
    def save(self, holdings: Holdings) -> Holdings
    def upsert(self, holding: Holding) -> Holdings       # same ticker: replaced
    def remove(self, ticker: str) -> Holdings
def value_holdings(store: MarketStore, holdings: Holdings, *, currency: str, offline: bool = False) -> dict
    # positions (ticker, name, kind, units, price, price_currency, value, cost, profit, profit_pct, weight), cash, total,
    # weights (ticker -> weight, cash excluded from the keys but included in the total), missing (tickers without a price)

@dataclass
class JournalEntry:
    id: str; created_at: str; ticker: str
    action: str                             # "compra" | "vendi" | "mantieni" | "non comprare" | "ribilancia"
    amount: float | None; price: float | None; currency: str
    thesis: str; risks: str; review_on: str | None; verdict: str = ""; tags: list[str] = field(default_factory=list)
class Journal:                              # <advisor dir>/journal.jsonl, append-only with rewrite on edit
    def add(self, entry: JournalEntry) -> JournalEntry
    def entries(self) -> list[JournalEntry]                 # newest first
    def remove(self, entry_id: str) -> None
    def evaluate(self, store: MarketStore, *, benchmark: str, offline: bool = False) -> list[dict]
        # each entry with price_now, return_since, benchmark_return_since, days, due (review date passed)
```

### 5.3 `tradingagents/advisor/engine.py`

```python
def dossier(store: MarketStore, ticker: str, *, profile: InvestorProfile | None = None, offline: bool = False) -> dict
def pretrade(store: MarketStore, ticker: str, amount: float, *, profile: InvestorProfile, holdings: Holdings,
             offline: bool = False) -> dict
def review(store: MarketStore, *, profile: InvestorProfile, holdings: Holdings, offline: bool = False) -> dict
def rebalance_plan(store: MarketStore, *, profile: InvestorProfile, holdings: Holdings,
                   targets: Mapping[str, float] | str = "equal_weight", offline: bool = False) -> dict
def contribution_plan(store: MarketStore, *, profile: InvestorProfile, holdings: Holdings, amount: float,
                      targets: Mapping[str, float] | str = "equal_weight", offline: bool = False) -> dict
```

`dossier`: `header` (name, kind, sector, industry, country, price, currency,
market cap, as_of); five `pillars` (`qualita`, `valutazione`, `crescita`,
`tendenza`, `rischio`), each `{label, score 0..100 | None, summary, points}`
built from health, valuation, growth, the trend state and the risk model;
`health`, `valuation`, `model` (key numbers only); `fund` for ETFs (expense
ratio, top holdings, sector weights) in place of the company pillars;
`events` (earnings within 14 days, ex-dividend date); `verdict` (`class` in
`solido | da approfondire | fragile | non valutabile` and an Italian
paragraph that says what the class is based on and what it does not say);
`caveats`.

`pretrade`: `checks` (list of `health.Check` dicts) covering position size
against the profile cap, order size against fees (fees above 1% of the
order is a warning, above 3% a failure), cash, concentration after the
trade by position, sector and currency, correlation of the candidate with
the current portfolio, change in portfolio volatility and historical
maximum drawdown with and without the trade, red flags from health,
valuation extremes against the company's own history, trend state, earnings
within 14 days, liquidity (order below 1% of the average daily value
traded), horizon (companies need five years or more), and the fund
alternative; `sizing` (`suggested_amount`, `by_cap`, `by_risk`, `reason`:
the smaller of the profile cap and the size at which a fall of two average
true ranges costs 1% of capital); `effect` (`before`, `after`); `verdict`
(`procedi | riduci | aspetta | evita` with the reasons, strictest check
wins); `questions` (what to be able to answer before buying).

`review`: `value` (from `value_holdings`); `diagnosis` (concentration,
exposures, correlation clusters, volatility, historical maximum drawdown of
today's mix against the tolerance, stress windows, yearly cost drag,
comparison of today's mix with the benchmark over the longest common
window); `positions` (per holding: weight against its cap, health grade,
valuation flag, trend, note); `actions` (ordered: `priority`, `title`,
`reason`, `tickers`); `fine` (what needs no action).

`rebalance_plan`: current and target weights, `trades` (ticker, side,
amount, units, fee, estimated tax on the realised gain from the average
price), totals, the trades skipped because they are smaller than the
no-trade band (below 20 in the base currency or with a fee above 0.5% of
the trade), cash after, and `with_contributions` (how many months of the
monthly contribution would close the gap without selling anything).
`targets` may be explicit weights or an optimiser key from
`optimize.METHODS`.

### 5.4 `tradingagents/advisor/report.py`

```python
def company_report(store: MarketStore, ticker: str, *, profile: InvestorProfile | None = None,
                   offline: bool = False) -> dict
    # header, summary (Italian paragraphs), fundamentals (annual table, ratios, per share, growth), health, valuation,
    # dividends (history, streak), price (metrics summary, model profile, drawdowns), fund (ETFs), events, dossier pillars,
    # sources and caveats. JSON-safe. For ETFs and crypto the company sections are absent and `kind` says why.
def render_markdown(report: Mapping) -> str        # a readable Italian report for the terminal or a file
```

### 5.5 `tradingagents/workstation.py` (terminal)

`main(argv: Sequence[str] | None = None) -> int`, argparse, Italian help and
output, tables printed with `rich`, `--json` on every command for the raw
dictionary, `--offline` to forbid downloads. `scripts/workstation.py` is a
thin wrapper that loads `.env` first. Commands:

```
dati scarica <spec...> [--cosa prezzi,info,bilanci,calendario,utili,fondo] [--eta-max ORE]
dati stato [<spec...>]                 dati universi                dati lista {mostra|crea|aggiungi|togli|elimina} ...
titolo <ticker>                        # company report (markdown), --out FILE
salute <ticker>                        valuta <ticker> [--crescita X --sconto Y --terminale Z]
modello <ticker> [--benchmark T]
portafoglio simula --pesi "SPY=0.6,TLT=0.4" [--ribilancia yearly --iniziale N --mensile N --valuta EUR --benchmark T --dal DATA]
portafoglio ottimizza <spec...> --metodo M [--peso-max X]
portafoglio combina <spec...> -k N [--metodo M --metrica sharpe]
portafoglio walkforward <spec...> --metodo M
portafoglio montecarlo --pesi ... [--anni N --mensile N --rendimento X]
strategia elenco | prova <chiave> <spec...> [--param nome=valore ...] | sweep <chiave> <spec...> --griglia nome=v1,v2,...
screener <spec...> [--preset P --top N]
consulente profilo [--imposta chiave=valore ...] | posizioni {mostra|aggiungi|togli} ... | controlla <ticker> <importo>
           | revisione | ribilancia [--metodo M] | diario {mostra|aggiungi|valuta}
etoro stato | portafoglio | cerca <testo> | compra <simbolo> <importo USD> | chiudi <positionId> [--unita N] | ordine <id>
dashboard [--port N --no-browser]
```

`<spec>` is anything `market.universe.resolve` accepts. The eToro buy and
close commands print the preview and ask the user to type the confirmation
word shown; there is no flag that skips it.

## 6. L4 and L5: the dashboard

A standard-library HTTP server and a front end made of plain ES modules
(there is no Node.js and no build step). Everything is local: the server
binds to the loopback interface and serves one user.

### 6.1 Server core (`tradingagents/dashboard/`)

```python
# http.py
class HttpError(Exception):                      # status, message (Italian), code (short machine word), extra (dict)
@dataclass
class Request:
    method: str; path: str; query: dict[str, str]; params: dict[str, str]     # params = captures from the route pattern
    headers: Mapping[str, str]; body: bytes
    def json(self) -> dict                       # HttpError 400 when the body is not a JSON object
    def arg(self, name: str, default=None, *, cast: Callable = str)           # query parameter, HttpError 400 on a bad value
@dataclass
class Response:
    status: int = 200; body: bytes = b""; content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)
def json_response(payload: Any, status: int = 200) -> Response               # to_jsonable, then json.dumps(allow_nan=False)
class Router:
    def add(self, method: str, pattern: str, handler: Callable[[Request], Any], *, doc: str = "") -> None
        # pattern: "/api/company/{ticker}" ("{name}" matches one path segment, "{name:path}" the rest)
    def get(self, pattern, **kw), post(...), put(...), delete(...)             # decorators
    def dispatch(self, request: Request) -> Response
        # a handler may return a Response, a dict or list (200), or (payload, status)
    def routes(self) -> list[dict]                                             # method, pattern, doc, module
```

Errors become JSON `{"error": <Italian message>, "code": <word>}`:
`HttpError` its own status; `ValueError` 400 `bad_request`; `DataNotCached`
409 `not_cached`; `NoMarketDataError` 404 `no_data`; `broker.orders.GuardError`
422 `guard`; `broker.etoro.EtoroError` 502 `broker` (401 and 429 passed
through); anything else 500 `internal`, logged with the traceback and
answered without it.

```python
# jobs.py: long computations run in the background and are polled
class JobCancelled(Exception)
class JobManager:
    def __init__(self, max_workers: int = 2, keep_seconds: float = 1800.0)
    def submit(self, kind: str, fn: Callable[[Callable[[int, int, str], None]], Any], *, label: str = "") -> dict
        # fn(progress) runs on a worker thread; progress(done, total, message) raises JobCancelled after cancel()
    def get(self, job_id: str) -> dict | None
        # id, kind, label, status ("queued" | "running" | "done" | "error" | "cancelled"), done, total, message,
        # result (when done), error (Italian), created_at, started_at, finished_at
    def list(self) -> list[dict]                 # newest first, without results
    def cancel(self, job_id: str) -> bool

# app.py: everything a route needs
@dataclass
class Workspace:
    store: MarketStore; watchlists: Watchlists; jobs: JobManager
    token: str                                   # random per process, see the request guard
    config: dict                                 # the agents' configuration (provider, models, language)
    dirs: dict[str, Path]                        # market, advisor, dashboard, broker
    def profiles(self) / holdings(self) / journal(self)     # the advisor stores, created on first use
    def agents(self)                             # the LLM analysis service (dashboard.service.Dashboard), created on first use;
                                                 # HttpError 503 "agents_unavailable" with an Italian explanation when no key is configured
    def desk(self)                               # broker.orders.OrderDesk or None when the eToro keys are not in the environment
    def features(self) -> dict                   # agents: {available, provider, profiles}, etoro: {configured, environment, real_trading_allowed}
    @classmethod
    def create(cls, *, config: dict | None = None, fetcher=None, market_dir=None, advisor_dir=None,
               dashboard_dir=None, broker_dir=None, token: str | None = None) -> Workspace
ROUTE_MODULES = ["routes_core", "routes_agents", "routes_ticker", "routes_data", "routes_chart", "routes_company",
                 "routes_portfolio", "routes_strategies", "routes_screener", "routes_advisor", "routes_broker"]
def build_router(ws: Workspace) -> Router        # imports each module that exists and calls its register(router, ws)

# server.py
def make_server(ws: Workspace, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer
def serve(ws: Workspace, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None
```

**Request guard** (the page can spend money and place orders, so a web page
open in another tab must not be able to drive it). Applied to every request
before routing: (1) the `Host` header must name `127.0.0.1`, `localhost` or
`[::1]` with the server's port (plus the bound address when the user chose
another with `--host`), otherwise 403; (2) when an `Origin` header is
present it must be this server's own origin, otherwise 403; (3) every
method other than GET and HEAD must carry the header `X-TA-Token` equal to
`Workspace.token` and, when it has a body, `Content-Type: application/json`,
otherwise 403; (4) GET handlers never change state; (5) no CORS headers are
ever sent and OPTIONS answers 405. The token reaches the page inside
`index.html` (the server replaces `{{TA_TOKEN}}` when it serves the file).

**Static files.** `GET /` serves `static/index.html`; `GET /static/{path}`
serves files under `tradingagents/dashboard/static/` only (resolved path
must stay inside it; extensions html, css, js, mjs, json, svg, png, ico,
woff2; `Cache-Control: no-cache`).

**Routes owned by the core.** `routes_core`: `GET /api/meta` (version,
features, directories, base currency from the profile), `GET
/api/meta/routes`, `GET /api/jobs`, `GET /api/jobs/{id}`, `DELETE
/api/jobs/{id}`. `routes_agents` (the optional pay-per-use LLM analyses,
moved from the old server): `GET /api/agents/settings`, `POST
/api/agents/analyses`, `GET /api/agents/analyses/{id}`, `GET
/api/agents/analyses/{id}/report.md`, `GET /api/agents/history?ticker=`,
`GET /api/agents/recent`. `routes_ticker`: `GET /api/ticker/{ticker}/snapshot`
(the free quantitative snapshot, now read from the `MarketStore`), `GET
/api/ticker/search?q=` (tickers and names on disk and in the built-in
universes that match).

Every other module belongs to one page (6.3) and follows the same shape:
`def register(router: Router, ws: Workspace) -> None`, handlers with a
one-line docstring (it is served by `/api/meta/routes`), inputs validated
with Italian `ValueError`s, long work submitted to `ws.jobs` (the handler
answers `{"job_id": ...}` with status 202), outputs passed through
`json_response`.

### 6.2 Front end (`tradingagents/dashboard/static/`)

```
index.html              shell: header (brand, ticker search, navigation), <main id="view">, footer with the disclaimer
css/app.css             design tokens for light and dark, layout, components, print rules
js/app.js               hash router, page lifecycle, shared state, error boundary
js/api.js               fetch wrapper (token on writes, Italian errors), job polling
js/fmt.js               Italian number, money, percent and date formatting
js/ui.js                DOM helpers and components
js/charts.js            canvas charts
js/glossary.js          plain-Italian explanations of every metric the pages show
js/pages/<page>.js      one module per page
dev/                    demo pages used to check components visually
```

Design tokens (CSS custom properties on `:root`, redefined for dark under
`@media (prefers-color-scheme: dark)` and under `:root[data-theme="dark"]`;
`app.css` owns the values, everything else only reads them): `--bg`,
`--surface`, `--surface-2`, `--border`, `--text`, `--text-2`, `--muted`,
`--accent`, `--accent-soft`; categorical series in fixed order `--s1` to
`--s8`; `--up` and `--down` for gains and losses; status `--ok`, `--warn`,
`--bad`, `--na` with `--ok-bg`, `--warn-bg`, `--bad-bg`, `--na-bg`; chart
furniture `--grid`, `--axis`, `--crosshair`; a sequential ramp `--seq-1` to
`--seq-5` and a diverging set `--div-neg`, `--div-mid`, `--div-pos`;
`--radius`, `--shadow`, `--font`, `--mono`. `charts.js` reads them with
`getComputedStyle` and carries built-in fallbacks for both themes.

Routing: `#/<page>[/<arg>][?query]`, pages `titolo`, `grafici`, `azienda`,
`portafoglio`, `strategie`, `screener`, `dati`, `consulente`, `etoro`. The
old form `#NVDA` redirects to `#/titolo/NVDA`. Every page keeps its inputs
in the hash query so a view can be bookmarked, and when the query contains
`auto=1` it runs its main action on load: this is also how pages are checked
headlessly.

```js
// a page module
export const meta = { key: "portafoglio", title: "Portafoglio" };
export async function mount(root, ctx) { /* render into root */ return () => { /* optional cleanup */ }; }
// ctx = { api, fmt, ui, charts, glossary, state, params, query, navigate(hash), setQuery(obj) }
//   state: { ticker, features, profile } shared across pages;  params: route arguments;  query: URLSearchParams

// api.js
api.get(path, params?) / api.post(path, body?) / api.put(path, body?) / api.del(path)     // reject with ApiError {status, code, message}
api.job(path, body, { onProgress }) -> result                                             // POST, then poll /api/jobs/{id}

// fmt.js
fmt.pct(x, {signed, digits}) fmt.num(x, digits) fmt.int(x) fmt.money(x, currency) fmt.big(x, currency) fmt.ratio(x)
fmt.date(iso) fmt.dateTime(iso) fmt.monthYear(iso) fmt.tone(x) -> "up" | "down" | ""        // missing values render as "n/d"

// ui.js (all return DOM nodes)
ui.h(tag, props, ...children)  ui.clear(el)  ui.card({title, subtitle, actions, body})  ui.grid(columns, ...children)
ui.stats([{label, value, tone, term}])  ui.table({columns, rows, sort, onRowClick, maxHeight, empty})
ui.checks(list)  ui.scoreBar(score)  ui.pill(text, tone)  ui.tabs([{key, label, render}], {active, onChange})
ui.field(label, control, hint)  ui.number(opts)  ui.select(options, value)  ui.tickerInput(opts)
ui.tickerList(opts)            // chips; accepts tickers, "@universe" and "#watchlist"
ui.weights(opts)               // rows of ticker and percentage, normalise button, running total
ui.button(label, {primary, danger, onClick})  ui.spinner(text)  ui.progress()  ui.notice(kind, text)
ui.modal({title, body, confirmLabel, danger, requireText})  ui.toast(text)  ui.empty(title, text, action)
ui.term(key)                   // a label with the glossary explanation on hover and focus
```

```js
// charts.js: canvas, crisp on high-density screens, themed from the CSS tokens, redrawn on resize and theme change
class TimeChart {
  constructor(container, { height, panes })      // panes: [{ id, weight }]
  setData({ dates, panes: { <id>: { series, guides, range, scale } }, markers })
      // series: { type: "candles", open, high, low, close } | { type: "line" | "area" | "step", values, name, color, width, dash }
      //       | { type: "bars", values, colors } | { type: "band", upper, lower, name, color }
      // markers: { date, pane, kind: "dividend" | "split" | "earnings" | "buy" | "sell" | "note", label, text }
  setRange(from, to)  setPreset("1M" | "3M" | "6M" | "YTD" | "1A" | "3A" | "5A" | "10A" | "MAX")
  setScale("linear" | "log")  setMode("price" | "percent")      // percent rebases every price-pane line at the left edge of the view
  on("range" | "hover", callback)  toPNG()  destroy()
  // wheel zooms around the cursor, drag pans, double click resets; crosshair with the date and one value per series
  // shown in a legend at the top of each pane; a legend is always present for two or more series
}
charts.line(container, { series: [{ name, dates, values, color }], yFormat, scale, area, baseline, markers, height })
charts.bars(container, { categories, series: [{ name, values, color }], stacked, horizontal, yFormat, height })
charts.scatter(container, { points: [{ x, y, label, group, size }], lines, highlight, xLabel, yLabel, xFormat, yFormat })
charts.heatmap(container, { rows, columns, values, format, scale: "diverging" | "sequential", min, max })
charts.fan(container, { dates, bands: [{ lower, upper }], median, lines, yFormat })
charts.histogram(container, { edges, counts, overlay, xFormat })
charts.barList(container, [{ label, value, tone }], { format, max })      // ranked horizontal bars, for allocations
charts.sparkline(element, values, { color })
```

Every chart has a hover read-out, an accessible name, and a "Tabella"
toggle that shows the same data as a table. Colours come from the series
tokens in `app.css` in a fixed order; gains and losses use the status
tokens together with a sign or an arrow, never colour alone. Text is never
drawn in a series colour.

### 6.3 Pages (L5): one route module and one page module each

| Page | Route module | What the user does there |
|---|---|---|
| `titolo/{ticker}` | `routes_ticker` (core) | The free snapshot: price, one-year chart, rule-of-thumb checks, key figures, position sizing, links to the other pages for this ticker; the optional LLM analysis with its cost stated, and its archive. |
| `grafici/{ticker}` | `routes_chart` | Full history: candles or line, volume, overlays (averages, Bollinger, Donchian), panes (RSI, MACD, stochastic, ATR, ADX, ROC, OBV, realised volatility, drawdown), comparison with other tickers in percent, log scale, range presets and custom dates, markers for dividends, splits, earnings and journal entries, statistics of the visible range, PNG export. |
| `azienda/{ticker}` | `routes_company` | The company report: health scorecard with every check explained, statements as charts and tables (annual and quarterly), valuation against the company's own history, DCF with editable assumptions, sensitivity grid, implied growth, scenarios, dividends, price behaviour (drawdowns, holding periods, seasonality, distribution); the fund variant for ETFs; print layout. |
| `portafoglio` | `routes_portfolio` | Simulate a mix (weights, rebalancing, accumulation plan, currency, benchmark, period): equity against the benchmark, metrics, drawdown, yearly returns, contribution by asset, costs, stress windows, exposures with ETF look-through, correlations. Optimise (methods side by side, efficient frontier with random portfolios, walk-forward). Search combinations (background job, train against test, verdict). Project (Monte Carlo fan with a prudent-mean option). |
| `backtest` | `routes_backtest` | Background jobs `POST /api/backtest/run` and `/api/backtest/sweep`: validate the request synchronously (400), download missing or older-than-24h prices, build the common price table, report with a `data` block (per-ticker coverage and status, common window, what limited it), then the same report and sweep as below. Saving goes through `routes_strategies`. |
| `strategie` | `routes_strategies` | Saved strategies with budget and eToro order proposals; the older synchronous `/api/strategies/backtest` and `/sweep` remain. Pick a rule, the assets and the parameters: equity against buy-and-hold and the benchmark, drawdown, trades on the price chart, metrics side by side, exposure, list of trades; parameter sweep as a background job with in-sample against out-of-sample and the verdict. |
| `screener` | `routes_screener` | Rank a universe or a watchlist by a preset or by custom factor weights, filter, sort, see factor percentiles as a heat table, open a row in the other pages, export CSV. |
| `dati` | `routes_data` | Built-in universes, personal lists (create, edit, delete), download manager with progress and per-ticker results, state of the store (coverage, freshness, errors), delete data. |
| `consulente` | `routes_advisor` | Profile; holdings (manual or imported from eToro) with their value and result; portfolio review with ordered actions; the pre-trade check (checklist, sizing, effect on the portfolio, verdict, questions) with "save to journal"; rebalancing plan with fees and estimated tax, and the contribution-only alternative; the decision journal with outcomes against the benchmark. |
| `etoro` | `routes_broker` | Connection state and environment (DEMO or REALE, always visible), how to create the keys when missing, positions and cash, order ticket with preview (costs, eligibility, warnings) and explicit confirmation, closing a position, order status, the audit log, copying positions into the advisor's holdings. |

Rules for every page: Italian text written for a careful beginner; every
metric label is a `ui.term`; every number that depends on assumptions shows
them next to it; empty, loading and error states are designed, not
accidental; nothing is fetched from the internet by the browser (no CDN, no
fonts, no images from other hosts); when data for a ticker is not on disk
the page says so and offers to download it. Each route module has a test
file `tests/test_dashboard_routes_<name>.py` that drives the handlers through
a real server on a free port with a fake fetcher.

## 7. Safety rules for the broker integration

Orders are real money. The integration defaults to eToro's demo
environment; real trading must be switched on explicitly in the environment
file; every order is previewed, confirmed by the user in the page or the
terminal, capped by a configurable maximum size, logged (request and
response, never the keys) under `paths.broker_dir()`, and never retried
automatically. Keys are read from the environment only and are never written
to disk, logged or sent to the page.
