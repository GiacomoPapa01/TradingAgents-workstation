# Graph Report - .  (2026-11-20)

## Corpus Check
- Large corpus: 285 files · ~545,465 words. Semantic extraction will be expensive (many Claude tokens). Consider running on a subfolder.

## Summary
- 5597 nodes · 14793 edges · 213 communities (194 shown, 19 thin omitted)
- Extraction: 95% EXTRACTED · 5% INFERRED · 0% AMBIGUOUS · INFERRED: 726 edges (avg confidence: 0.63)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- Metriche quantitative
- Salute aziendale
- Motore del consulente
- Ordini eToro (OrderDesk)
- Router HTTP e errori dati
- Ottimizzazione portafoglio
- Valutazione e DCF
- Simulatore e costi
- Test ordini eToro
- Pagine della dashboard (JS)
- Client LLM
- Monte Carlo
- Indicatori tecnici
- Test strategie
- Test client eToro
- Memoria e riflessione agenti
- Job in background
- Archivio dati di mercato
- Rotte e simboli
- Client eToro
- Componenti UI
- Provider DeepSeek
- Configurazione e vendor dati
- Test fondamentali
- Simulazione mix portafoglio
- Riflessione differita
- Strumenti dati degli agenti
- Test ottimizzazione
- Fondamentali e bilanci
- Posizioni e test consulente
- Test valutazione
- Demo grafici
- Test server dashboard
- Diario decisioni
- Profilo investitore
- Test posizioni
- Workspace e rotte core
- Registro strategie
- Schemi decisione agenti
- Strategie utente e ordini
- Community 40
- Community 41
- Community 42
- Community 43
- Community 44
- Community 45
- Community 46
- Community 47
- Community 48
- Community 49
- Community 50
- Community 51
- Community 52
- Community 53
- Community 54
- Community 55
- Community 56
- Community 57
- Community 58
- Community 59
- Community 60
- Community 61
- Community 62
- Community 63
- Community 64
- Community 65
- Community 66
- Community 67
- Community 68
- Community 69
- Community 70
- Community 71
- Community 72
- Community 73
- Community 74
- Community 75
- Community 76
- Community 77
- Community 78
- Community 79
- Community 80
- Community 81
- Community 82
- Community 83
- Community 84
- Community 85
- Community 86
- Community 87
- Community 88
- Community 89
- Community 90
- Community 91
- Community 92
- Community 93
- Community 94
- Community 95
- Community 96
- Community 97
- Community 98
- Community 99
- Community 100
- Community 101
- Community 102
- Community 103
- Community 104
- Community 105
- Community 106
- Community 107
- Community 108
- Community 109
- Community 110
- Community 111
- Community 112
- Community 113
- Community 114
- Community 115
- Community 116
- Community 117
- Community 118
- Community 119
- Community 120
- Community 121
- Community 122
- Community 123
- Community 124
- Community 125
- Community 126
- Community 127
- Community 128
- Community 129
- Community 130
- Community 131
- Community 132
- Community 133
- Community 134
- Community 135
- Community 136
- Community 137
- Community 138
- Community 139
- Community 140
- Community 141
- Community 142
- Community 143
- Community 144
- Community 145
- Community 146
- Community 147
- Community 148
- Community 149
- Community 150
- Community 151
- Community 152
- Community 153
- Community 154
- Community 155
- Community 156
- Community 157
- Community 158
- Community 159
- Community 160
- Community 161
- Community 162
- Community 163
- Community 164
- Community 165
- Community 166
- Community 167
- Community 168
- Community 169
- Community 170
- Community 171
- Community 172
- Community 173
- Community 174
- Community 175
- Community 176
- Community 177
- Community 178
- Community 179
- Community 180
- Community 181
- Community 182
- Community 183
- Community 184
- Community 185
- Community 186
- Community 187
- Community 188
- Community 189
- Community 190
- Community 191
- Community 192
- Community 193
- Community 194
- Community 195
- Community 196
- Community 197
- Community 198
- Community 199
- Community 200
- Community 201
- Community 202
- Community 204
- Community 205
- Community 206
- Community 207
- Community 208
- Community 209

## God Nodes (most connected - your core abstractions)
1. `MarketStore` - 149 edges
2. `to_jsonable()` - 79 edges
3. `simulate()` - 77 edges
4. `Workspace` - 66 edges
5. `NoMarketDataError` - 64 edges
6. `TradingCosts` - 60 edges
7. `Holdings` - 57 edges
8. `normalise_ticker()` - 57 edges
9. `call()` - 55 edges
10. `Fundamentals` - 53 edges

## Surprising Connections (you probably didn't know these)
- `Portafoglio page` --semantically_similar_to--> `Portafoglio page (Simula, Ottimizza, Combinazioni, Proiezione)`  [INFERRED] [semantically similar]
  README.md → docs/GUIDA.md
- `Strategie page` --semantically_similar_to--> `Strategie page (eleven rules)`  [INFERRED] [semantically similar]
  README.md → docs/GUIDA.md
- `Screener page` --semantically_similar_to--> `Screener page (26 factors)`  [INFERRED] [semantically similar]
  README.md → docs/GUIDA.md
- `Consulente page (rule-based advisor)` --semantically_similar_to--> `Consulente page (Revisione, Prima di comprare, Ribilancia, Diario)`  [INFERRED] [semantically similar]
  README.md → docs/GUIDA.md
- `eToro preview and explicit confirmation rule` --semantically_similar_to--> `eToro safeguards (preview, CONFERMO, order cap, demo env)`  [INFERRED] [semantically similar]
  README.md → docs/GUIDA.md

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Five-layer workstation architecture** — docs_architecture_layer_l1, docs_architecture_layer_l2, docs_architecture_layer_l3, docs_architecture_layer_l4, docs_architecture_layer_l5 [EXTRACTED 1.00]
- **Broker order safety chain** — docs_architecture_broker_orders, docs_architecture_guard_error, docs_architecture_confirm_token, docs_architecture_audit_log, docs_architecture_broker_safety [EXTRACTED 1.00]
- **eToro order lifecycle flow** — docs_etoro_api_order_lifecycle, docs_etoro_api_op_eligibility, docs_etoro_api_op_costs, docs_etoro_api_op_create_order, docs_etoro_api_op_order_lookup, docs_etoro_api_order_states [EXTRACTED 1.00]
- **Multi-agent decision pipeline (analysts to researchers to trader to risk to portfolio manager)** — readme_analyst_team, readme_researcher_team, readme_trader_agent, readme_risk_management_team, readme_portfolio_manager [EXTRACTED 0.95]
- **CI quality gate (tests, clean-install smoke, strict lint)** — github_workflows_ci_test_job, github_workflows_ci_smoke_install_job, github_workflows_ci_lint_job [EXTRACTED 0.95]
- **Strategy to eToro order flow (write rule, test and save, today's orders, safeguards)** — docs_guida_user_strategies, docs_guida_page_strategie, docs_guida_todays_orders, docs_guida_etoro_safeguards [EXTRACTED 0.90]

## Communities (213 total, 19 thin omitted)

### Community 0 - "Metriche quantitative"
Cohesion: 0.05
Nodes (127): _equity(), _hand_equity(), _mean(), unit, Quant metrics, each checked against an independent plain-loop or closed-form…, _rets(), _std(), test_annual_and_monthly_tables_on_tiny_series() (+119 more)

### Community 1 - "Salute aziendale"
Cohesion: 0.06
Nodes (99): _checks(), company(), empty(), FakeFetcher, DataFrame, parametrize, unit, Health scorecard: Piotroski, Altman, Beneish, pillars, grades, banks, ETFs and… (+91 more)

### Community 2 - "Motore del consulente"
Cohesion: 0.08
Nodes (79): LookupError, _action(), _art(), _avg_correlation(), _base_series(), _cap_for(), _category(), _caveats() (+71 more)

### Community 3 - "Ordini eToro (OrderDesk)"
Cohesion: 0.08
Nodes (44): EtoroError, Exception, A failed eToro request, explained in Italian. Never contains a key. ``kind`` is…, True when a write may or may not have reached eToro. Timeout, network failure,…, Broker integration (eToro Public API): read the account and place previewed,…, available_cash(), build_order_body(), _executions() (+36 more)

### Community 4 - "Router HTTP e errori dati"
Cohesion: 0.07
Nodes (50): _body(), _fake_exc(), unit, Router, request helpers, JSON answers and the mapping of exceptions to HTTP…, _req(), test_a_capture_that_is_not_utf8_is_an_italian_400(), test_arg_refuses_numbers_that_are_not_finite(), test_deeply_nested_json_is_a_400_not_a_crash() (+42 more)

### Community 5 - "Ottimizzazione portafoglio"
Cohesion: 0.09
Nodes (65): test_every_optimiser_respects_the_cap(), test_optimisers_are_deterministic(), _clean_key(), _dates(), parse_indicators(), Timestamp, ``"sma:50,bollinger:20:2,rsi"`` as (key, parameters by name), positional in…, _align_mu() (+57 more)

### Community 6 - "Valutazione e DCF"
Cohesion: 0.07
Nodes (65): inputs(), test_dcf_on_non_positive_cash_flow_is_flagged_not_raised(), test_dcf_rejects_invalid_assumptions_in_italian(), test_dcf_two_stage_matches_hand_computation(), test_dcf_zero_growth_perpetuity_is_cash_flow_over_rate(), test_optimistic_scenario_is_capped_and_floored(), test_reverse_dcf_is_nan_outside_the_search_range(), test_reverse_dcf_recovers_the_growth_that_made_the_price() (+57 more)

### Community 7 - "Simulatore e costi"
Cohesion: 0.10
Nodes (62): TargetFn, _assert_same_until(), _check_identity(), _independent(), _metrics_available(), _prices(), DataFrame, parametrize (+54 more)

### Community 8 - "Test ordini eToro"
Cohesion: 0.12
Nodes (59): FakeEtoro, An in-memory eToro answering the documented operations with documented shapes., aapl(), audit_lines(), make_desk(), parametrize, unit, OrderDesk: guards, confirm tokens, submission and follow-up, closing, positions… (+51 more)

### Community 9 - "Pagine della dashboard (JS)"
Cohesion: 0.06
Nodes (49): askTicker(), chart(), csvDownload(), formatMetric(), frameSeries(), jobError(), loadInto(), METRIC_ROWS (+41 more)

### Community 10 - "Client LLM"
Cohesion: 0.06
Nodes (38): ABC, AzureChatOpenAI, ChatGoogleGenerativeAI, AzureOpenAIClient, NormalizedAzureChatOpenAI, Any, AzureChatOpenAI with normalized content output., Client for Azure OpenAI deployments. Requires environment variables:… (+30 more)

### Community 11 - "Monte Carlo"
Cohesion: 0.09
Nodes (58): _bdays(), _const(), _monthly_const(), _noise(), _plan(), unit, Monte Carlo paths and projections, checked against closed forms and plain loops., Plain-loop reference: contribute at the start of the marked periods, then grow. (+50 more)

### Community 12 - "Indicatori tecnici"
Cohesion: 0.08
Nodes (58): test_direct_calls_reject_lengths_that_would_look_ahead_or_crash(), test_roc_momentum_obv_zscore_rolling_extremes(), adx(), atr(), bollinger(), crossover(), donchian(), ema() (+50 more)

### Community 13 - "Test strategie"
Cohesion: 0.09
Nodes (55): _all_cases(), _phases(), _px(), DataFrame, parametrize, Rule-based strategies: targets derived by hand, causality, sleeves, backtest…, Row positions (in the price index) of the target rows., Prices growing at one daily rate before ``switch`` and another from it on. (+47 more)

### Community 14 - "Test client eToro"
Cohesion: 0.09
Nodes (52): _check_object(), _check_query_value(), _check_value(), exercise_client(), _forbid_real_transport(), make_client(), _no_network(), fixture (+44 more)

### Community 15 - "Memoria e riflessione agenti"
Cohesion: 0.06
Nodes (24): make_log(), Calling store_decision twice with same (ticker, date) stores only one entry., batch_update_with_outcomes resolves multiple pending entries in one write., Rating: X' label wins even when an opposing rating word appears earlier in…, LLM decision containing '---' must not corrupt the entry., Only the n_same most recent same-ticker entries are included., Only the n_cross most recent cross-ticker entries are included., Without max_entries, all resolved entries are kept. (+16 more)

### Community 16 - "Job in background"
Cohesion: 0.08
Nodes (37): FakeClock, manager(), fixture, unit, Background jobs: progress, results, errors, cancellation, retention and the…, test_a_job_that_raises_base_exception_ends_in_error_and_the_worker_lives(), test_bad_arguments(), test_cancel_running_and_queued_jobs() (+29 more)

### Community 17 - "Archivio dati di mercato"
Cohesion: 0.14
Nodes (40): Clock, FakeFetcher, fx_history(), make_store(), unit, The market store: disk layout, freshness, fallbacks, FX, matrices and bulk…, Serves deterministic frames and counts every call., statement_frame() (+32 more)

### Community 18 - "Rotte e simboli"
Cohesion: 0.08
Nodes (44): new_id(), A short random identifier (8 hexadecimal characters)., company_report(), One JSON-safe dictionary with every block of the report for ``ticker``., A plain text answer (markdown downloads, CSV exports)., text_response(), Advisor routes: profile, holdings, dossier, pre-trade check, review,…, Add the advisor routes to ``router``. (+36 more)

### Community 19 - "Client eToro"
Cohesion: 0.07
Nodes (26): check_open_order(), _encode_query(), EtoroClient, _num(), _positive_int(), Any, Transport, Refuse any open-order body outside the narrow subset this integration allows… (+18 more)

### Community 20 - "Componenti UI"
Cohesion: 0.11
Nodes (47): testUi(), notFound(), placeholderChart(), lookup(), append(), button(), card(), chartPlaceholder() (+39 more)

### Community 21 - "Provider DeepSeek"
Cohesion: 0.07
Nodes (29): ChatOpenAI, integration, skipif, _bound_kwargs(), _Pick, BaseModel, unit, Tests for DeepSeekChatOpenAI thinking-mode behaviour. Two pieces verified: 1.… (+21 more)

### Community 22 - "Configurazione e vendor dati"
Cohesion: 0.07
Nodes (25): DataflowsConfigIsolationTests, unit, Config isolation: get/set must not leak nested-dict references., parametrize, unit, Every report-producing agent must apply the configured output language…, test_report_agent_applies_language_instruction(), TestLanguageInstruction (+17 more)

### Community 23 - "Test fondamentali"
Cohesion: 0.09
Nodes (42): acme(), empty(), FakeFetcher, frame(), price_frame(), DataFrame, unit, quarterly_payments() (+34 more)

### Community 24 - "Simulazione mix portafoglio"
Cohesion: 0.08
Nodes (42): _Fetcher, _hand_mix(), DataFrame, ndarray, parametrize, Series, Fixed-mix simulation, contributions, benchmark, risk split, exposures, stress…, Frictionless reference: the rules of simulate_mix written out day by day. (+34 more)

### Community 25 - "Riflessione differita"
Cohesion: 0.05
Nodes (27): parametrize, unit, test_european_suffixes_resolve_to_their_regional_index(), test_us_listed_european_names_still_default_to_spy(), Only the matching entry is modified; all other entries remain unchanged., A pre-existing .tmp file is overwritten; the log is correctly updated., All fields intact and blank line between tag and DECISION preserved after…, Return figures are present in the human message sent to the LLM. (+19 more)

### Community 26 - "Strumenti dati degli agenti"
Cohesion: 0.08
Nodes (40): unit, Guard the news analyst prompt against tool-signature drift (#1116). The prompt…, test_get_news_takes_ticker_not_query(), test_news_prompt_matches_get_news_signature(), get_stock_data(), tool, Retrieve stock price data (OHLCV) for a given ticker symbol. Uses the…, get_balance_sheet() (+32 more)

### Community 27 - "Test ottimizzazione"
Cohesion: 0.09
Nodes (48): _correlated_cov(), _cov_frame(), _grid_weights(), _lw_reference(), _near_singular_cov(), _prices(), DataFrame, ndarray (+40 more)

### Community 28 - "Fondamentali e bilanci"
Cohesion: 0.09
Nodes (49): _average(), build(), _canonical(), _currency_code(), _derive(), _div(), _empty_statements(), _empty_table() (+41 more)

### Community 29 - "Posizioni e test consulente"
Cohesion: 0.16
Nodes (46): action_keys(), check(), prof(), parametrize, unit, The advisor engine on a synthetic market where the numbers can be checked by…, Units of ``ticker`` worth ``eur`` euros at the last close., test_contribution_plan_buys_the_underweight_only() (+38 more)

### Community 30 - "Test valutazione"
Cohesion: 0.14
Nodes (46): company(), info_for(), unit, Valuation: multiples, own history, two-stage DCF, reverse DCF, scenarios and…, Daily closes that jump at each year end so that look-ahead would show., staircase_prices(), stock_store(), test_analyse_converts_when_statement_and_price_currencies_differ() (+38 more)

### Community 31 - "Demo grafici"
Cohesion: 0.08
Nodes (43): bb, bollinger(), corrChart(), demoMarkers(), euro(), fanChart(), fire(), frame() (+35 more)

### Community 32 - "Test server dashboard"
Cohesion: 0.10
Nodes (45): call(), One request to the server at ``base``: ``(status, JSON or text, headers)``., job_result(), Workstation routes through a real server on the fake market: chart, data,…, test_advisor_routes(), test_broker_without_keys_never_trades(), test_chart_routes(), test_company_routes() (+37 more)

### Community 33 - "Diario decisioni"
Cohesion: 0.09
Nodes (35): entry(), _journal_market(), unit, Decision journal: append, list, remove, tolerate damage, evaluate against a…, test_add_list_remove(), test_damaged_lines_are_skipped_and_appends_still_work(), test_evaluate_against_a_known_price_path(), test_validation_errors_are_italian() (+27 more)

### Community 34 - "Profilo investitore"
Cohesion: 0.08
Nodes (37): parametrize, unit, Investor profile: defaults, validation, tolerant reads and atomic writes., test_corrupt_and_partly_invalid_files_fall_back_to_defaults(), test_defaults_validate_and_serialise(), test_from_dict_ignores_unknown_keys_and_coerces_types(), test_risk_levels_have_italian_labels_and_ranges(), test_store_round_trip_and_missing_file() (+29 more)

### Community 35 - "Test posizioni"
Cohesion: 0.07
Nodes (34): market(), fixture, build_market(), business_days(), etf_info(), market(), path(), Any (+26 more)

### Community 36 - "Workspace e rotte core"
Cohesion: 0.07
Nodes (28): _flag(), _optional(), Any, Stop the background workers (tests and process exit)., Whether the agents can run: available, provider, key_env, reason (Italian)., The LLM analysis service, created on first use. ``HttpError`` 503…, The investor profile store (``advisor.profile.ProfileStore``), created on first…, The holdings store (``advisor.holdings.HoldingsStore``), created on first use. (+20 more)

### Community 37 - "Registro strategie"
Cohesion: 0.12
Nodes (44): _benchmark_sim(), _build_buy_hold(), _build_donchian(), _build_dual_momentum(), _build_fixed_mix(), _build_inverse_vol(), _build_min_variance(), _build_momentum() (+36 more)

### Community 38 - "Schemi decisione agenti"
Cohesion: 0.10
Nodes (31): field_validator, BaseModel, _Tiny, A weak LLM may write "None"/"N/A" into an optional float field (#1058); coerce…, TestNullishFloatCoercion, TestRenderResearchPlan, TestRenderTraderProposal, _coerce_optional_float() (+23 more)

### Community 39 - "Strategie utente e ordini"
Cohesion: 0.07
Nodes (36): FakeClient, FakeDesk, held(), prices(), fixture, Your own strategies end to end: files in a folder, saved with a budget, turned…, Strategy files register into a process-wide table: put it back after every test., An order desk whose account holds 600 $ of TLT (a ticker the rule will not… (+28 more)

### Community 40 - "Community 40"
Cohesion: 0.07
Nodes (5): BarsChart, HistogramChart, ScatterChart, SparkChart, withAlpha()

### Community 41 - "Community 41"
Cohesion: 0.12
Nodes (6): clamp(), dateShort(), isoParts(), PRESETS, TimeChart, toNumArray()

### Community 42 - "Community 42"
Cohesion: 0.12
Nodes (15): RLock, _kind_from_symbol(), MarketStore, Exception, Trading currency as an ISO code (pence, cents and agorot map to the major unit)., 0.01 for instruments quoted in minor units, else 1.0., stock, etf, fund, crypto, index, fx or future., First date, last date and row count of the prices on disk (absent tickers… (+7 more)

### Community 43 - "Community 43"
Cohesion: 0.10
Nodes (30): SqliteSaver, StateGraph, _build_graph(), _node_a(), _node_b(), TypedDict, Test checkpoint resume: crash mid-analysis, re-run resumes from last node., A different date must NOT resume from an existing checkpoint. (+22 more)

### Community 44 - "Community 44"
Cohesion: 0.08
Nodes (17): unit, Unit tests for the LLM capability table., deepseek-chat must NOT match the v\\d regex., Capability rows are immutable so they can be safely shared., Forward-compat regex patterns catch unknown DeepSeek and MiniMax variants., MiniMax M2.x models reject langchain's function-spec dict tool_choice (official…, Unknown / non-DeepSeek models get the permissive default., test_capabilities_dataclass_is_frozen() (+9 more)

### Community 45 - "Community 45"
Cohesion: 0.09
Nodes (34): _Colour, _Point, unit, Quant util: sampling frequency, JSON conversion and chart downsampling., test_downsample_keeps_first_and_last(), test_downsample_short_input_untouched(), test_periods_per_year_business_days(), test_periods_per_year_business_days_with_holidays() (+26 more)

### Community 46 - "Community 46"
Cohesion: 0.11
Nodes (18): BaseHTTPRequestHandler, error_payload(), error_response(), _is_instance_by_name(), BaseException, What a handler answers., The JSON error answer shared by the router and the server., ``isinstance`` without importing ``module`` (optional packages may be absent). (+10 more)

### Community 47 - "Community 47"
Cohesion: 0.08
Nodes (36): display_announcements(), fetch_announcements(), Fetch announcements from endpoint. Returns dict with announcements and settings., Display announcements panel. Prompts for Enter if require_attention is True., format_tokens(), format_tool_args(), get_analysis_date(), get_user_selections() (+28 more)

### Community 48 - "Community 48"
Cohesion: 0.14
Nodes (33): _carry_actions(), _csv_text(), _empty_earnings(), _empty_prices(), _empty_statement(), _expense_ratio(), _float(), _iso_date() (+25 more)

### Community 49 - "Community 49"
Cohesion: 0.08
Nodes (37): ModelOption, cli_utils(), fixture, Import cli.utils with a fresh environment so module-level state is consistent., _base_url(), fixture, Tests for OLLAMA_BASE_URL env-var override across CLI and client paths., Restore module state after this file's importlib.reload() calls. Several tests… (+29 more)

### Community 50 - "Community 50"
Cohesion: 0.11
Nodes (34): test_risk_contributions_sum_to_one_and_ratios(), _aligned(), analyse(), _by_asset(), _common_window(), compare_mixes(), correlation_clusters(), cost_kinds() (+26 more)

### Community 51 - "Community 51"
Cohesion: 0.09
Nodes (24): European exchange suffixes resolve to their regional index for the alpha calc.…, unit, The market analyst is bound (and prompt-instructed) to call…, test_market_toolnode_can_execute_verified_snapshot(), unit, Report parity: the shared writer produces the report tree for the CLI and the…, _state(), test_save_reports_defaults_under_results_dir() (+16 more)

### Community 52 - "Community 52"
Cohesion: 0.09
Nodes (25): _dedupe(), _finite(), fx_rate(), latest_price(), _merge(), Any, Timestamp, _quiet() (+17 more)

### Community 53 - "Community 53"
Cohesion: 0.10
Nodes (28): Resolve the backend URL with the correct precedence. An explicit env override…, resolve_backend_url(), _capture_kwargs(), unit, Amazon Bedrock — first-class native client via the optional langchain-aws…, Stub _bedrock_class so the constructor kwargs are testable without the optional…, test_bearer_token_passed_as_api_key(), test_bedrock_any_model_and_no_key_env() (+20 more)

### Community 54 - "Community 54"
Cohesion: 0.16
Nodes (34): _buy_sell(), _decisions(), _iso(), _prices(), parametrize, unit, Backtest harness: grid runner (resumable, error-tolerant) and the dollar scorer., test_api_cost_sums_every_row_including_failures() (+26 more)

### Community 55 - "Community 55"
Cohesion: 0.15
Nodes (34): test_fmt_helpers_use_italian_dates_and_signed_percentages(), _card(), _decisions_table(), equity_chart(), esc(), fmt_date(), fmt_date_short(), fmt_pct() (+26 more)

### Community 56 - "Community 56"
Cohesion: 0.11
Nodes (26): AnalystType, AssetType, Enum, str, detect_asset_type(), _fetch_openrouter_models(), filter_analysts_for_asset_type(), get_analysis_date() (+18 more)

### Community 57 - "Community 57"
Cohesion: 0.10
Nodes (24): MessagesState, _debate_state(), parametrize, unit, Shared-router / path_map completeness (#1088). Both…, _state(), test_debate_path_map_covers_full_router_range(), test_debate_router_return_always_routable() (+16 more)

### Community 58 - "Community 58"
Cohesion: 0.11
Nodes (31): unit, yfinance treats ``end`` as exclusive; we must request one extra day so the…, A backtest date older than 5 years must still get rows. The rolling 5y window…, test_get_yfin_requests_inclusive_end(), test_load_ohlcv_keeps_rolling_window_for_recent_dates(), test_load_ohlcv_requests_inclusive_end(), test_load_ohlcv_widens_window_for_dates_before_the_rolling_window(), unit (+23 more)

### Community 59 - "Community 59"
Cohesion: 0.14
Nodes (33): _bdays(), _jsonable(), _noise(), unit, Statistical models of one instrument, each checked against a hand-built or…, _regime_series(), _seasonal_equity(), test_distribution_histogram_counts_sum_to_observations_and_edges_are_symmetric() (+25 more)

### Community 60 - "Community 60"
Cohesion: 0.11
Nodes (32): test_describe_filters_uses_italian_numbers(), dividend_history(), Dividends per calendar year from the store's ``dividend`` column. Index = year…, _apply_filters(), _columns(), _describe_filters(), _dividend_factors(), _empty_table() (+24 more)

### Community 61 - "Community 61"
Cohesion: 0.10
Nodes (4): ChartBase, injectStyle(), prefersDark(), readTheme()

### Community 62 - "Community 62"
Cohesion: 0.14
Nodes (32): parametrize, unit, Built-in universes, watchlists and ticker resolution., test_corrupt_watchlist_file_reads_as_empty(), test_each_universe_is_clean_and_matches_its_count(), test_exchange_suffixes_match_the_index(), test_hand_edited_watchlist_file_is_normalised_on_read(), test_index_and_files_are_consistent() (+24 more)

### Community 63 - "Community 63"
Cohesion: 0.16
Nodes (31): _close_arr(), _ohlcv(), parametrize, unit, Quant indicators against plain-loop references, warm-up, registry and causality., Wilder's textbook average: mean of the first n finite values, then prev + (v -…, test_adx_matches_loop(), test_bollinger_matches_loop() (+23 more)

### Community 64 - "Community 64"
Cohesion: 0.12
Nodes (24): Broker cost schedule shared by the agents' backtest and the quantitative…, _as_dates(), _Book, _call(), _check_prices(), _check_weights(), _empty_trades(), _frame_schedule() (+16 more)

### Community 65 - "Community 65"
Cohesion: 0.18
Nodes (16): GetInstrumentContextFromStateTests, Tests for deterministic instrument-identity resolution (#814) and the context-…, create_fundamentals_analyst(), create_market_analyst(), create_news_analyst(), create_bear_researcher(), create_bull_researcher(), create_aggressive_debator() (+8 more)

### Community 66 - "Community 66"
Cohesion: 0.11
Nodes (29): _epoch(), unit, yfinance news must not leak future-dated (or undated, in a backtest) articles…, Epoch seconds for UTC midnight of ``date_str`` (host-timezone independent)., test_flat_article_publish_time_is_parsed(), test_global_news_empty_after_filter_is_informative(), test_global_news_future_flat_article_excluded(), test_offset_aware_timestamp_is_converted_not_truncated() (+21 more)

### Community 67 - "Community 67"
Cohesion: 0.11
Nodes (32): test_projection_is_identity_inside_and_handles_ties(), _blocks(), _cap_redistribute(), _corner(), _erc_capped(), _erc_sweeps(), _growth(), _max_ratio() (+24 more)

### Community 68 - "Community 68"
Cohesion: 0.10
Nodes (14): unit, Tests for the shared rating heuristic and the SignalProcessor adapter. The…, SignalProcessor must not invoke the LLM it was constructed with — the rating is…, TestParseRating, TestSignalProcessor, Append-only markdown decision log for TradingAgents., parse_rating(), Shared 5-tier rating vocabulary and a deterministic heuristic parser. The same… (+6 more)

### Community 69 - "Community 69"
Cohesion: 0.14
Nodes (31): applyTheme(), boot(), buildHash(), current, effectiveTheme(), GROUPS, loadMeta(), loadPage() (+23 more)

### Community 70 - "Community 70"
Cohesion: 0.12
Nodes (29): main(), _fake_run(), _prices(), unit, HTML report of a backtest directory: parsing helpers and an end-to-end render., test_collect_builds_the_trail_with_prices_memory_and_state(), test_md_to_html_covers_the_agents_markdown_and_escapes(), test_nice_ticks_cover_the_range_with_round_steps() (+21 more)

### Community 71 - "Community 71"
Cohesion: 0.11
Nodes (23): main(), _make_pm_state(), _make_rm_state(), _make_trader_state(), _print_section(), End-to-end smoke for structured-output agents against a real LLM provider. Runs…, T, _make_pm_state() (+15 more)

### Community 72 - "Community 72"
Cohesion: 0.12
Nodes (29): DateOffset, _as_date(), build_checks(), _calendar_value(), _date_it(), _earnings_dates(), _frame(), fundamentals() (+21 more)

### Community 73 - "Community 73"
Cohesion: 0.10
Nodes (17): Tests for TradingMemoryLog — storage, deferred reflection, PM injection, legacy…, store pending → resolve with outcome → past_context non-empty for PM., FinancialSituationMemory must not be importable from the memory module., rank_bm25 must not be present in the memory module namespace., TradingAgentsGraph must not expose reflect_and_remember., create_portfolio_manager accepts only llm; passing memory= raises TypeError., TestLegacyRemoval, TestPortfolioManagerInjection (+9 more)

### Community 74 - "Community 74"
Cohesion: 0.09
Nodes (20): analyze(), classify_message_type(), create_layout(), display_complete_report(), extract_content_string(), MessageBuffer, Path, Initialize agent status and report sections based on selected analysts. Args:… (+12 more)

### Community 75 - "Community 75"
Cohesion: 0.11
Nodes (26): describe(), main(), _overrides(), _parser(), ArgumentParser, Namespace, Italian lines describing the workspace and its optional features., ThreadingHTTPServer (+18 more)

### Community 76 - "Community 76"
Cohesion: 0.14
Nodes (16): currency_for(), FakeFetcher, no_spend_graph_factory(), NoNetworkFetcher, profile_for(), Any, DataFrame, Shared toolbox for the dashboard tests: a fake market, a workspace and a real… (+8 more)

### Community 77 - "Community 77"
Cohesion: 0.10
Nodes (19): _effort_on(), parametrize, OpenAI ``reasoning_effort`` is gated to reasoning models. Non-reasoning OpenAI…, test_non_reasoning_model_drops_effort(), test_reasoning_model_receives_effort(), test_supports_reasoning_effort(), NativeBaseUrlTests, unit (+11 more)

### Community 78 - "Community 78"
Cohesion: 0.10
Nodes (25): Everything a route needs: the stores, the background jobs and the optional…, Screener routes: rank a universe or a list by measurable characteristics., Add the screener routes to ``router``., register(), Any, Ticker routes: the free quantitative snapshot and the ticker search., (ticker, name, universe keys) for every ticker of the built-in universes., Lower is a better match; None when it does not match at all. (+17 more)

### Community 79 - "Community 79"
Cohesion: 0.18
Nodes (7): AnalysisRecord, Dashboard, Any, Path, The list-row view: everything but the full reports., The service behind the page: snapshots, a queue of analyses, the archive., Block until the analysis is done or failed (tests and scripts).

### Community 80 - "Community 80"
Cohesion: 0.12
Nodes (23): SavePathType, fake_yfinance(), fixture, parametrize, unit, Present-day-only vendor snapshots must not leak into a historical run. Some…, Drive the real node with every outbound edge stubbed. Returns…, _run_sentiment_node() (+15 more)

### Community 81 - "Community 81"
Cohesion: 0.11
Nodes (17): TestNormalizeSymbol, StockstatsUtils, normalize_symbol(), Map a user/broker symbol to its canonical Yahoo Finance symbol. Resolution…, get_balance_sheet(), get_cashflow(), get_income_statement(), get_insider_transactions() (+9 more)

### Community 82 - "Community 82"
Cohesion: 0.14
Nodes (26): make_workspace(), A Workspace on folders under ``tmp_path`` with the fake market and the fake…, fake_advisor(), no_advisor(), fixture, unit, The Workspace: creation, lazy members, features, provider choice and the router…, Even when a test forgets the fakes and the developer has real keys loaded. (+18 more)

### Community 83 - "Community 83"
Cohesion: 0.16
Nodes (25): _FakeGraph, unit, The dashboard service: queueing, progress, the archive, outcomes and settings., Streams four partial states like the real graph, then returns the final one., A double click sends two requests: the second must not pass while the first is…, Creating the workspace, the routes and /api/meta must not pull in the agents,…, The page polls while the worker closes the record: "done" must arrive together…, _service() (+17 more)

### Community 84 - "Community 84"
Cohesion: 0.09
Nodes (15): PolymarketFilterTests, PolymarketFormatTests, PolymarketResilienceTests, PolymarketRoutingTests, unit, Polymarket prediction-market vendor: forward-looking filtering, volume ranking,…, get_prediction_markets(), _is_forward_looking() (+7 more)

### Community 85 - "Community 85"
Cohesion: 0.15
Nodes (10): q, crisp(), dateLong(), drawHGrid(), drawVGrid(), fitText(), HeatmapChart, linScale() (+2 more)

### Community 86 - "Community 86"
Cohesion: 0.15
Nodes (26): box(), calls, chartsBox, cleanText(), eq(), go(), handlers, isoDays() (+18 more)

### Community 87 - "Community 87"
Cohesion: 0.13
Nodes (26): analysisForm(), CHECK_TERMS, drawChart(), expenseFraction(), factCards(), hero(), HINT_HELD, HINT_NONE (+18 more)

### Community 88 - "Community 88"
Cohesion: 0.12
Nodes (25): _evaluate(), main(), _parser(), ArgumentParser, Namespace, _run(), test_load_portfolio_strips_comments_and_blank_lines(), costs_from_overrides() (+17 more)

### Community 89 - "Community 89"
Cohesion: 0.14
Nodes (24): _AwareGraph, _decisions(), _flat(), _prices(), unit, Position-aware backtests: fractional target weights, the position told to the…, Fake graph that records the position context it was handed., test_binary_weights_reproduce_the_all_or_nothing_sleeve() (+16 more)

### Community 90 - "Community 90"
Cohesion: 0.10
Nodes (23): test_cross_environment_paths_are_refused(), builtin_yahoo_symbol(), check_environment(), instrument_field(), load_symbol_overrides(), Operation, path_for(), PathLike (+15 more)

### Community 91 - "Community 91"
Cohesion: 0.12
Nodes (23): Event, fake_graph_factory(), FakeGraph, Streams partial states like the real graph, then returns the final one; never…, A graph factory for ``Workspace.create`` that always hands out ``graph``., Poll ``/api/agents/analyses/{id}`` until the analysis is done or failed., wait_analysis(), fixture (+15 more)

### Community 92 - "Community 92"
Cohesion: 0.11
Nodes (14): patch, ResolveInstrumentIdentityTests, _price_df(), Only 1 data point available → returns (None, None, None), no crash., Empty DataFrame → returns (None, None, None), no crash., SPY having fewer rows than the stock must not raise IndexError., Minimal DataFrame matching yfinance .history() output shape., _clean_identity_value() (+6 more)

### Community 93 - "Community 93"
Cohesion: 0.10
Nodes (8): FredConfigTests, FredFormattingTests, FredResolutionTests, FredRoutingTests, unit, FRED macro vendor: alias resolution, configuration errors, output formatting,…, Build a _request replacement that dispatches on the endpoint path., _request_stub()

### Community 94 - "Community 94"
Cohesion: 0.12
Nodes (16): DataFrame, unit, Tests for the deterministic market-data verification snapshot (#830/#881)., _sample_ohlcv(), TestTool, TestVerifiedSnapshot, get_verified_market_snapshot(), tool (+8 more)

### Community 95 - "Community 95"
Cohesion: 0.15
Nodes (14): lists(), fixture, _dedupe(), _lenient(), PathLike, Names of the saved lists, sorted., Tickers of a list (names match ignoring case); ``ValueError`` when it does not…, Create or replace a list; tickers are normalised and de-duplicated, order kept. (+6 more)

### Community 96 - "Community 96"
Cohesion: 0.16
Nodes (24): test_drawdown_profile_known_path(), test_drawdown_profile_of_a_rising_curve_has_no_episodes(), test_trend_state_on_a_straight_uptrend_matches_hand_values(), test_trend_state_streak_counts_days_on_the_current_side(), drawdown_profile(), _finite(), _iso(), _levels() (+16 more)

### Community 97 - "Community 97"
Cohesion: 0.18
Nodes (14): _make_sentiment_state(), unit, Tests for structured-output agents (Trader, Research Manager, Sentiment…, MagicMock LLM whose structured binding captures the prompt and returns a real…, _structured_sentiment_llm(), test_invoke_structured_falls_back_when_result_is_none(), TestRenderSentimentReport, TestSentimentAnalystAgent (+6 more)

### Community 98 - "Community 98"
Cohesion: 0.19
Nodes (23): testFmt(), big(), date(), dateTime(), delta(), fmt, int(), money() (+15 more)

### Community 99 - "Community 99"
Cohesion: 0.11
Nodes (22): DAYS, FALLBACK, FORMATS, fromOklab(), inkOn(), lin(), lowerBound(), luminance() (+14 more)

### Community 100 - "Community 100"
Cohesion: 0.11
Nodes (13): _describe(), _iso_utc(), _parse_iso(), BaseException, datetime, Fetch what is missing or stale for many tickers; never raises for a bad ticker., Return ``(value, status)`` for one part, fetching it when needed., The Yahoo info dictionary (``{}`` when Yahoo has nothing but prices exist). (+5 more)

### Community 101 - "Community 101"
Cohesion: 0.22
Nodes (23): date, _ohlcv(), unit, The free snapshot: hand-checked figures, fundamentals scaling, checks and the…, Yahoo-style columns, as the old loader served them., Twenty business days in store layout; a dividend makes adj_close differ from…, _small(), test_checks_follow_the_rules() (+15 more)

### Community 102 - "Community 102"
Cohesion: 0.20
Nodes (24): EtoroClient (etoro.py), GET retry and Retry-After policy, POST and DELETE never retried, Official eToro OpenAPI docs v1.415.0, Operation cancel_order, Operation close_order, Operation close_position, Operation costs (+16 more)

### Community 103 - "Community 103"
Cohesion: 0.13
Nodes (22): Serve ``ws`` on a free port in a background thread; yields the base URL., Poll ``/api/jobs/{id}`` until the job is done, failed or cancelled., running_server(), wait_job(), fixture, unit, Core routes through a real server: meta, the route list and the background jobs., test_jobs_list_poll_and_cancel() (+14 more)

### Community 104 - "Community 104"
Cohesion: 0.16
Nodes (16): HierarchyTests, unit, The vendor data-error hierarchy: every "vendor couldn't return usable data"…, RouterHandlesBaseTypesTests, AlphaVantageNotConfiguredError, AlphaVantageRateLimitError, Raised when Alpha Vantage is selected but no API key is configured. A…, Raised when the Alpha Vantage API rate limit is exceeded. (+8 more)

### Community 105 - "Community 105"
Cohesion: 0.14
Nodes (22): _thin(), JSON-safe payload for the dashboard (curves are thinned to ``max_points``)., _as_dates(), _conv(), downsample(), frame_json(), _key(), Any (+14 more)

### Community 106 - "Community 106"
Cohesion: 0.14
Nodes (12): _Action, DevTools, find_browser(), main(), plain(), Namespace, Path, One page target driven over the DevTools protocol (standard library only). (+4 more)

### Community 107 - "Community 107"
Cohesion: 0.14
Nodes (21): _FakeGraph, test_evaluate_writes_summary_and_curves_and_charges_the_api_bill(), test_run_grid_records_an_error_and_retries_it_next_time(), test_run_grid_stops_after_consecutive_failures(), test_run_grid_stops_when_the_api_budget_is_reached(), test_run_grid_walks_dates_then_tickers_and_resumes(), api_cost_usd(), format_report() (+13 more)

### Community 108 - "Community 108"
Cohesion: 0.17
Nodes (18): _filter_csv_by_date_range(), format_datetime_for_api(), get_api_key(), _make_api_request(), Filter CSV data to include only rows within the specified date range. Args:…, Retrieve the API key for Alpha Vantage from environment variables., Convert various date formats to YYYYMMDDTHHMM format required by Alpha Vantage…, Helper function to make API requests and handle responses. Raises:… (+10 more)

### Community 109 - "Community 109"
Cohesion: 0.11
Nodes (16): ChatAnthropic, _capture_kwargs(), unit, The Anthropic client must leave room for thinking plus a full answer.…, test_default_output_budget_is_raised(), test_explicit_max_tokens_is_respected(), AnthropicClient, NormalizedChatAnthropic (+8 more)

### Community 110 - "Community 110"
Cohesion: 0.19
Nodes (8): AnalystExecutionPlanTests, AnalystWallTimeTrackerTests, AnalystExecutionPlan, AnalystNodeSpec, AnalystWallTimeTracker, build_analyst_execution_plan(), get_initial_analyst_node(), sync_analyst_tracker_from_chunk()

### Community 111 - "Community 111"
Cohesion: 0.11
Nodes (17): parametrize, Tests for the canonical provider->env-var mapping and the CLI key-prompt helper., When key is missing, user-pasted value must be written to .env AND os.environ., Empty prompt response (user cancelled) must not write to .env., An existing .env with other keys must be preserved on writeback., select_llm_provider() must not present a provider the mapping doesn't know…, test_case_insensitive_lookup(), test_ensure_api_key_prompts_and_writes_to_env() (+9 more)

### Community 112 - "Community 112"
Cohesion: 0.12
Nodes (9): Append-only markdown log of trading decisions and reflections., Replace pending tag and append REFLECTION section using atomic write. Finds the…, Apply multiple outcome updates in a single read + atomic write. Each element of…, Drop oldest resolved blocks when their count exceeds max_entries. Pending…, Append pending entry at end of propagate(). No LLM call., Parse all entries from log. Returns list of dicts., Return entries with outcome:pending (for Phase B)., Return formatted past context string for agent prompt injection. (+1 more)

### Community 113 - "Community 113"
Cohesion: 0.14
Nodes (20): parametrize, Tests for TRADINGAGENTS_* env-var overlay onto DEFAULT_CONFIG., Garbage int values should surface a ValueError at import, not silently…, A misspelled boolean must fail loudly (like ints) instead of silently False., Env vars outside _ENV_OVERRIDES must not bleed into DEFAULT_CONFIG., Set/clear env vars then reload default_config to re-evaluate DEFAULT_CONFIG., The provider reasoning/thinking knobs are env-configurable (non-interactive…, Unset reasoning/thinking knobs stay None so each provider uses its own default. (+12 more)

### Community 114 - "Community 114"
Cohesion: 0.13
Nodes (15): unit, Verify GoogleClient accepts unified api_key parameter., TestGoogleApiKeyStandardization, _captured_kwargs(), parametrize, Gemini thinking_level forwarding (Gemini 3.x). The catalog is Gemini 3.x only,…, test_flash_passes_thinking_level_through(), test_no_thinking_level_is_omitted() (+7 more)

### Community 115 - "Community 115"
Cohesion: 0.12
Nodes (13): acme_statements(), etf_info(), FakeFetcher, hand_screen(), market(), DataFrame, fixture, Series (+5 more)

### Community 116 - "Community 116"
Cohesion: 0.22
Nodes (20): unit, row_of(), test_a_failing_block_is_reported_in_the_note_and_the_table_survives(), test_a_failing_price_block_keeps_the_rest(), test_a_stock_without_statements_on_disk_is_noted(), test_beta_against_the_benchmark(), test_beta_is_skipped_without_a_benchmark_on_disk(), test_company_factors_have_the_hand_computed_values() (+12 more)

### Community 117 - "Community 117"
Cohesion: 0.15
Nodes (20): _sweep_prices(), test_sweep_ranking_uses_only_train_data(), test_sweep_respects_max_runs_and_reports_truncation(), test_sweep_single_trial_and_other_metrics(), test_sweep_skips_impossible_combinations(), test_sweep_structure_and_verdict(), test_sweep_validation(), _check_value() (+12 more)

### Community 118 - "Community 118"
Cohesion: 0.21
Nodes (18): hang(), testApi(), api, ApiError, buildUrl(), DEFAULT_TIMEOUT, del(), findRoute() (+10 more)

### Community 119 - "Community 119"
Cohesion: 0.14
Nodes (14): get_ticker(), is_valid_ticker_input(), normalize_ticker_symbol(), Whether a ticker entry is acceptable (charset + length). Allows the characters…, Prompt the user to enter a ticker symbol, preserving exchange suffixes. Uses…, Resolve user input to its canonical Yahoo symbol (single source of truth).…, parametrize, CLI symbol validation/classification must agree with the data path. Regressions… (+6 more)

### Community 120 - "Community 120"
Cohesion: 0.14
Nodes (12): _llm_provider_table(), provider_default_url(), (display_name, provider_key, base_url) for every supported provider. Shared by…, Return the default backend URL for a provider key, or None if unknown., Select the LLM provider and its API endpoint., select_llm_provider(), unit, Tests for env-driven CLI behavior (#897, #873). The config-layer override… (+4 more)

### Community 121 - "Community 121"
Cohesion: 0.15
Nodes (19): Il primo giorno (onboarding steps), Five-entry menu (Mercato, Strategie, Portafoglio, Agenti, Dati), Agents and active rules did not beat buy-and-hold, Out-of-sample walk-forward test, Agenti menu entry, Consulente page (Revisione, Prima di comprare, Ribilancia, Diario), Portafoglio page (Simula, Ottimizza, Combinazioni, Proiezione), Screener page (26 factors) (+11 more)

### Community 122 - "Community 122"
Cohesion: 0.16
Nodes (9): _asks(), parametrize, unit, OpenRouter model selection: prompts are labeled by mode (#1000); required…, TestCancelExitsCleanly, TestLanguageDefaultsToEnglish, TestMainstreamFilter, TestOpenRouterLatestFirst (+1 more)

### Community 123 - "Community 123"
Cohesion: 0.16
Nodes (12): FakeStore, Answers like MarketStore for a few symbols; ZZZ was never downloaded., _row(), test_exposure_breakdowns_add_up_to_the_invested_share(), test_exposures_look_through_etfs_and_never_guess(), test_exposures_merge_direct_position_by_company_name(), test_exposures_with_a_real_store_never_guess_an_uncached_ticker(), exposures() (+4 more)

### Community 124 - "Community 124"
Cohesion: 0.15
Nodes (11): unit, Tests for symbol normalization and the no-data routing sentinel., TestCryptoBase, TestIsYahooSafe, TestNoMarketDataError, crypto_base(), is_yahoo_safe(), _normalize_crypto() (+3 more)

### Community 125 - "Community 125"
Cohesion: 0.16
Nodes (18): Release v0.1.0 (initial public release), Release v0.2.4 (2026-04-25), Structured-output decision agents, Agent pipeline run from Titolo page, Checkpoint resume, TradingAgents paper (arXiv 2412.20138), Interactive CLI, Decision log (trading_memory.md) (+10 more)

### Community 126 - "Community 126"
Cohesion: 0.22
Nodes (18): advisor/engine.py (dossier, pretrade, review, rebalance), Advisor profile, holdings, journal, advisor/report.py, TradingCosts (quant/costs.py), Simulation engine (quant/engine.py), market/fundamentals.py, quant/health.py (Piotroski, Altman, Beneish), quant/indicators.py (+10 more)

### Community 127 - "Community 127"
Cohesion: 0.15
Nodes (15): test_settings_name_the_key_variable(), ``text`` with the value of every key-like environment variable replaced by…, redact_secrets(), api_key_env(), api_key_present(), config_for_profile(), _is_anthropic(), position_text() (+7 more)

### Community 128 - "Community 128"
Cohesion: 0.27
Nodes (17): _bare_graph(), parametrize, unit, Configurable LLM SDK retry budget (#1090/#1091). A single transient 429 burst…, _reload_with_env(), test_coerce_accepts_non_negative_ints_and_numeric_strings(), test_coerce_rejects_booleans(), test_coerce_rejects_negative() (+9 more)

### Community 129 - "Community 129"
Cohesion: 0.20
Nodes (11): _client(), _Pick, BaseModel, unit, Tests for MinimaxChatOpenAI quirks. Verifies the subclass injects…, Coding Plan / MiniMax-Text-01 / any non-M2-prefixed model must NOT receive…, M2.x models route through the capability table — tool_choice is suppressed but…, TestMinimaxReasoningSplit (+3 more)

### Community 130 - "Community 130"
Cohesion: 0.15
Nodes (10): Any, BaseCallbackHandler, Callback handler that tracks LLM calls, tool calls, and token usage., Increment LLM call counter when an LLM starts., Increment LLM call counter when a chat model starts., Extract token usage from LLM response., Increment tool call counter when a tool starts., Return current statistics. (+2 more)

### Community 131 - "Community 131"
Cohesion: 0.18
Nodes (17): Audit log (audit-AAAA-MM.jsonl), Available cash formula, Confirmation token (120 s, single use), OpenAPI conformance test and fixture, Integrazione eToro, .env variables (ETORO_*), OPERATIONS table and check_environment, Guard audit (no log, no order) (+9 more)

### Community 132 - "Community 132"
Cohesion: 0.17
Nodes (11): propagate() completes and stores the decision after the redesign., _graph(), unit, ``propagate(on_chunk=...)`` streams the graph and reports every state to the…, _state(), test_on_chunk_streams_every_state_and_merges_them(), test_without_on_chunk_the_graph_is_invoked_as_before(), Graph-shape inputs that must invalidate a checkpoint if changed. Keyed into the… (+3 more)

### Community 133 - "Community 133"
Cohesion: 0.28
Nodes (16): hand_table(), Tests for the factor screener: factor values, percentiles, coverage, presets…, test_a_missing_value_does_not_pass_a_limit(), test_bad_filters_and_weights_raise_italian_errors(), test_composite_score_renormalises_weights_over_what_exists(), test_filters_are_applied_before_ranking(), test_filters_by_kind_sector_min_and_max(), test_group_score_is_the_mean_of_the_available_factor_percentiles() (+8 more)

### Community 134 - "Community 134"
Cohesion: 0.18
Nodes (9): _ohlcv(), DataFrame, unit, Tests for tolerating a non-`Date` index column in stockstats_utils (#890).…, OHLCV frame whose date column is named `date_col`., A frame with `index` instead of `Date` must still clean to a usable, date-…, stockstats must compute indicators on a frame whose date column arrived as…, TestCleanDataframeAcrossVersions (+1 more)

### Community 135 - "Community 135"
Cohesion: 0.18
Nodes (8): _frame(), unit, Stale OHLCV guard (#1021): a vendor returning a year-old partial frame must be…, StaleGuardPropagationTests, StaleGuardRoutingTests, StaleGuardUnitTests, _assert_ohlcv_not_stale(), Reject OHLCV whose latest row is far older than curr_date. Raises…

### Community 136 - "Community 136"
Cohesion: 0.18
Nodes (16): fetch_reddit_posts(), _fetch_subreddit(), _fetch_subreddit_json(), _fetch_subreddit_rss(), _iso_to_timestamp(), Reddit search fetcher for ticker-specific discussion posts. Default path is…, Default path: parse the public Atom search feed for a subreddit. Carries no…, Richer JSON search path (carries score / comment counts). Reddit's WAF… (+8 more)

### Community 137 - "Community 137"
Cohesion: 0.21
Nodes (8): _capture_kwargs(), parametrize, unit, Tests for Anthropic effort-parameter gating (#831). Haiku (any version) and…, Forward-compat: new Opus/Sonnet versions don't need a code change., Default is conservative — unknown models don't get effort to avoid 400s., Skipping effort must not break other passthrough kwargs., TestEffortGate

### Community 138 - "Community 138"
Cohesion: 0.12
Nodes (16): parametrize, test_every_preset_runs_and_is_json_safe(), test_screen_flags_stale_prices(), test_screen_limits_rows_with_top_and_describes_columns(), test_screen_notes_warn_about_low_coverage_etfs_and_empty_results(), test_screen_on_the_fake_store_end_to_end(), test_screen_without_a_preset_uses_the_default_and_says_so(), test_unknown_preset_raises_an_italian_error() (+8 more)

### Community 139 - "Community 139"
Cohesion: 0.23
Nodes (15): advisor_dir(), _area(), broker_dir(), dashboard_dir(), home(), market_dir(), Path, Where the model-free workstation keeps its files. Everything lives under one… (+7 more)

### Community 140 - "Community 140"
Cohesion: 0.21
Nodes (6): unit, Tests for the ticker path-component validator that blocks directory traversal., Sanity: sanitized values stay within base when joined., TestSafeTickerComponent, Validate ``value`` is safe to interpolate into a filesystem path. Tickers come…, safe_ticker_component()

### Community 141 - "Community 141"
Cohesion: 0.22
Nodes (7): test_saved_strategies_roundtrip(), Any, Path, The folder of your own strategies: created with a readable example the first…, Your strategies with the parameters, tickers and budget you chose, in one JSON…, SavedStrategies, _slug()

### Community 142 - "Community 142"
Cohesion: 0.16
Nodes (11): _build_system_message(), create_social_media_analyst(), Sentiment analyst — multi-source sentiment analysis for a target ticker.…, Assemble the sentiment-analyst system message with structured data blocks., Deprecated alias for :func:`create_sentiment_analyst`. Kept so existing code…, Backwards-compatibility shim for the renamed module. The agent is now…, fetch_stocktwits_messages(), StockTwits public symbol-stream fetcher. StockTwits exposes a per-symbol… (+3 more)

### Community 143 - "Community 143"
Cohesion: 0.16
Nodes (8): AnalysisStore, _default_snapshot_loader(), PathLike, Snapshots read from the default market store, created on first use., One JSON file per analysis under ``root/t_<TICKER>/<id>.json``. The ``t_``…, The ticker as it appears at the end of an analysis id., The current folder of a ticker, then its legacy un-prefixed one., True when ``analysis_id`` has the shape this store writes (and cannot leave…

### Community 144 - "Community 144"
Cohesion: 0.24
Nodes (4): BarListChart, el(), numOrNaN(), toFormatter()

### Community 145 - "Community 145"
Cohesion: 0.31
Nodes (4): Yahoo Finance through yfinance, retried on rate limits., Full daily history, unadjusted closes plus Adj Close and actions., Full daily histories of several symbols in one request; failures are absent., YFinanceFetcher

### Community 146 - "Community 146"
Cohesion: 0.26
Nodes (10): _FakeResponse, _patched_get(), unit, Alpha Vantage request hardening. Regressions for #990 (no request timeout ->…, test_fundamentals_look_ahead_filter_runs_on_json_string(), test_fundamentals_no_curr_date_passes_through(), test_fundamentals_non_json_body_unchanged(), test_invalid_key_not_mislabeled_as_rate_limit() (+2 more)

### Community 147 - "Community 147"
Cohesion: 0.22
Nodes (6): BuildInstrumentContextTests, ContextAnchoredPlaceholderTests, unit, #888 — the message-clear placeholder must not be a bare 'Continue'., build_instrument_context(), Describe the exact instrument so agents preserve identity and ticker. When…

### Community 148 - "Community 148"
Cohesion: 0.29
Nodes (13): _best(), test_verdict_names_the_lost_edge_and_shows_returns_as_percentages(), test_verdict_says_the_best_stayed_first_when_it_did(), _finite(), _metric_text(), _money(), _notes(), _num() (+5 more)

### Community 149 - "Community 149"
Cohesion: 0.18
Nodes (5): empty(), FakeStore, DataFrame, Just enough of MarketStore for fundamentals.load and valuation.analyse., statements()

### Community 150 - "Community 150"
Cohesion: 0.15
Nodes (6): unit, The default per-subreddit fetch goes straight to RSS — it must not hit the WAF-…, TestFetchSubredditIsRssFirst, TestFormatterHandlesRssPosts, TestIsoToTimestamp, TestStripHtml

### Community 151 - "Community 151"
Cohesion: 0.32
Nodes (12): _capturing_llm(), _prompt_text(), unit, Agents on the schema-only structured-output path must not invite tool calls…, LLM whose structured binding records the prompt it was handed., Flatten a captured prompt (str, message list, or objects) to text., test_constraint_text_is_unambiguous(), test_portfolio_manager_prompt_states_constraint() (+4 more)

### Community 152 - "Community 152"
Cohesion: 0.19
Nodes (8): default_graph_factory(), Any, BaseCallbackHandler, Accumulate LLM calls and token usage per model id across a run., What was consumed between two :meth:`UsageByModel.snapshot` calls., Build a ``TradingAgentsGraph`` for one asset type (crypto skips fundamentals)., usage_delta(), UsageByModel

### Community 153 - "Community 153"
Cohesion: 0.22
Nodes (8): AuditLog, desk_from_env(), datetime, Path, PathLike, Transport, An OrderDesk configured from the environment; unconfigured (``client=None``)…, Append-only JSON lines under ``<dir>/audit-YYYY-MM.jsonl``, keys removed.

### Community 154 - "Community 154"
Cohesion: 0.26
Nodes (12): Existing LLM agent stack (untouched), Honest baseline: do not predict prices, Workstation architecture, Fetcher protocol and YFinanceFetcher, Honesty rule (out-of-sample, fees on), L1 foundation, Import direction rule (no imports from above), MarketStore (market/store.py) (+4 more)

### Community 155 - "Community 155"
Cohesion: 0.17
Nodes (4): Protocol, Fetcher, PathLike, The only code that talks to the network.

### Community 156 - "Community 156"
Cohesion: 0.21
Nodes (9): _bare_graph(), fake_yf(), _FakeTicker, fixture, unit, The memory log measures each decision over ``memory_holding_days`` trading days…, Stands in for ``yf.Ticker``: records the window asked for, serves one close per…, test_fetch_returns_uses_the_requested_horizon_and_caps_at_as_of() (+1 more)

### Community 157 - "Community 157"
Cohesion: 0.21
Nodes (12): _prices(), test_profile_aligns_a_seven_day_asset_with_a_business_day_benchmark_before_returns(), test_profile_falls_back_to_close_and_survives_tiny_input(), test_profile_is_json_safe_and_uses_adjusted_prices_for_returns_and_close_for_trend(), test_profile_with_benchmark_adds_the_market_model_and_downsamples_long_series(), test_seasonality_skips_an_unfinished_last_month(), test_seasonality_skips_the_first_partial_month(), profile() (+4 more)

### Community 158 - "Community 158"
Cohesion: 0.23
Nodes (7): _raise(), Tests for the RSS-first Reddit fetcher, its 429 backoff, the opt-in JSON path's…, IncompleteRead/RemoteDisconnected come from http.client and are NOT OSErrors,…, A minimal context-manager response whose read() runs ``read_fn``., _resp(), TestChunkedTransferErrorsHandled, TestRssParsing

### Community 159 - "Community 159"
Cohesion: 0.33
Nodes (8): autoDigits(), decimalsFor(), formatCompact(), formatNumber(), formatPercent(), isFiniteNum(), logTicks(), tickFormatter()

### Community 160 - "Community 160"
Cohesion: 0.23
Nodes (11): FredNotConfiguredError, get_api_key(), get_macro_data(), FRED (Federal Reserve Economic Data) macro vendor. Fetches macroeconomic time…, GET a FRED endpoint, surfacing FRED's JSON error body on a bad request., Fetch a FRED macroeconomic series as a formatted markdown report. Args:…, Raised when FRED is selected but no API key is configured. A…, Retrieve the FRED API key from the environment. (+3 more)

### Community 161 - "Community 161"
Cohesion: 0.23
Nodes (9): Outcome of one simulation; every series is indexed by the price dates.…, External flows from the investor's side (negative = paid in), final value…, Annual money-weighted return (XIRR) of the external flows and the final value., ``metrics.summary`` of the time-weighted index plus money, cost and activity…, SimResult, _equal_weight_hold(), A strategy run next to its baselines; every figure is after costs., _report() (+1 more)

### Community 162 - "Community 162"
Cohesion: 0.18
Nodes (11): FRED and Polymarket data vendors, Deterministic instrument identity resolution, Provider and data-vendor registry, Release v0.2.0 (2026-02-04), Release v0.3.0 (2026-06-22), CI workflow, CI job: ruff strict lint, CI job: clean-install smoke (+3 more)

### Community 163 - "Community 163"
Cohesion: 0.40
Nodes (10): _capturing_llm(), parametrize, unit, The managed-portfolio position reaches the three decision makers, and only when…, _risk(), test_initial_state_carries_the_position_context(), test_portfolio_manager_sees_the_position_only_when_known(), test_research_manager_sees_the_position_only_when_known() (+2 more)

### Community 164 - "Community 164"
Cohesion: 0.25
Nodes (10): _it(), _pct(), Any, BaseException, The company report: everything the lower layers know about one instrument, in…, Three to five Italian paragraphs written from the numbers; no forecast, no…, A readable Italian report for the terminal or a file., _reason() (+2 more)

### Community 165 - "Community 165"
Cohesion: 0.24
Nodes (10): _filter_reports_by_date(), get_balance_sheet(), get_cashflow(), get_fundamentals(), get_income_statement(), Retrieve comprehensive fundamental data for a given ticker symbol using Alpha…, Retrieve balance sheet data for a given ticker symbol using Alpha Vantage., Retrieve cash flow statement data for a given ticker symbol using Alpha Vantage. (+2 more)

### Community 166 - "Community 166"
Cohesion: 0.29
Nodes (9): _build_run_config(), Assemble the run config from interactive selections, honoring env precedence.…, parametrize, CLI config precedence (#976, #977). An explicit environment override for the…, test_checkpoint_flag_overrides_env(), test_checkpoint_none_preserves_env_default(), test_env_round_counts_win_over_selection(), test_partial_env_only_overrides_that_count() (+1 more)

### Community 167 - "Community 167"
Cohesion: 0.31
Nodes (10): charts.js canvas charts, CSS design tokens, Front end (plain ES modules, no build), JobManager (background jobs), L4 dashboard core, L5 dashboard pages, Dashboard pages (titolo, grafici, azienda, portafoglio, strategie, screener, dati, consulente, etoro), Request guard (Host, Origin, X-TA-Token) (+2 more)

### Community 168 - "Community 168"
Cohesion: 0.22
Nodes (4): unit, Tests that empty vendor results never become fabricated data. Covers two…, TestLoadOhlcvNoPoison, TestRouteToVendorSentinel

### Community 169 - "Community 169"
Cohesion: 0.27
Nodes (6): parametrize, unit, _raise(), StockTwits fetch: transport-error resilience (#1024) and crypto symbol mapping…, TestStockTwitsCryptoSymbols, TestStockTwitsResilience

### Community 171 - "Community 171"
Cohesion: 0.22
Nodes (9): Regional alpha benchmark, Grounded Sentiment Analyst, Release v0.2.5 (2026-05-11), Ticker path-traversal hardening, Analyst Team, Fundamentals Analyst, News Analyst, Sentiment Analyst (+1 more)

### Community 172 - "Community 172"
Cohesion: 0.25
Nodes (9): Look-ahead bias prevention, Release v0.3.1 (2026-07-05), Verified data-access contract, Known limits (Yahoo data, survivorship bias, fees, taxes), eToro-style fee model for backtests, Backtest HTML report (backtest_report.py), Backtesting (scripts/backtest.py), Position-aware backtest (initial-position, legacy mode) (+1 more)

### Community 173 - "Community 173"
Cohesion: 0.31
Nodes (5): HTTPError, _atom_resp(), The opt-in JSON path still degrades to RSS on a 403 (kept for #862)., TestJsonPathFallsBackToRss, TestRss429Backoff

### Community 174 - "Community 174"
Cohesion: 0.33
Nodes (3): DummyLLMClient, ModelValidationTests, unit

### Community 175 - "Community 175"
Cohesion: 0.31
Nodes (8): parametrize, unit, The OpenAI-compatible provider registry is the single source of truth for the…, test_key_optionality(), test_registry_membership(), test_registry_spec(), is_openai_compatible(), Whether ``provider`` is served by the OpenAI-compatible registry.

### Community 176 - "Community 176"
Cohesion: 0.32
Nodes (6): _dummy_api_keys(), _isolate_config(), mock_llm_client(), fixture, Shared pytest fixtures that prevent CI hangs when API keys are absent., Reset the global dataflows config before and after each test. ``set_config``…

### Community 177 - "Community 177"
Cohesion: 0.46
Nodes (7): parametrize, unit, Anthropic structured output must not rely on a forced tool call. langchain-…, _request_kwargs(), test_an_explicit_method_is_still_respected(), test_every_agent_schema_converts_to_the_output_format(), test_structured_output_uses_json_schema_not_a_forced_tool()

### Community 179 - "Community 179"
Cohesion: 0.43
Nodes (5): _make_rm_state(), The RM prompt must list all five tiers so the schema enum matches user…, _structured_rm_llm(), TestResearchManagerAgent, create_research_manager()

### Community 180 - "Community 180"
Cohesion: 0.43
Nodes (5): _make_trader_state(), Build a MagicMock LLM whose with_structured_output binding captures the prompt…, _structured_trader_llm(), TestTraderAgent, create_trader()

### Community 181 - "Community 181"
Cohesion: 0.29
Nodes (7): Data folders (market, advisor, dashboard, broker, strategies), eToro safeguards (preview, CONFERMO, order cap, demo env), eToro API key setup (.env), Ordini di oggi (strategy rebalance to eToro orders), User-written strategies (.py files, Le mie strategie), eToro preview and explicit confirmation rule, eToro page (broker connection)

### Community 183 - "Community 183"
Cohesion: 0.53
Nodes (6): Broker audit log (audit-YYYY-MM.jsonl), broker/etoro.py (EtoroClient), broker/orders.py (OrderDesk), Broker safety rules, Confirm token (120 s, single use), GuardError and order guards

### Community 184 - "Community 184"
Cohesion: 0.33
Nodes (6): Dashboard HTTP core (http.py, Router), JSON safety via to_jsonable, quant/metrics.py, quant/models.py and montecarlo.py, quant/util.py, SimResult

### Community 185 - "Community 185"
Cohesion: 0.47
Nodes (5): unit, Prediction markets only serve today's odds, so a historical run must skip them., test_curr_date_is_a_required_tool_argument(), test_historical_date_skips_the_vendor(), test_live_date_reaches_the_vendor()

### Community 186 - "Community 186"
Cohesion: 0.33
Nodes (6): max_drawdown(), position_series(), DatetimeIndex, Series, Worst peak-to-trough fall of an equity curve, as a negative fraction., Target weight held at each close of ``index``. A decision dated ``d`` takes…

### Community 188 - "Community 188"
Cohesion: 0.40
Nodes (5): test_reports_and_progress_follow_the_graph_stages(), progress(), (index of the stage in progress, Italian label); ``len(STAGES)`` when done., The agent reports present in a (partial) graph state, keyed for the page., reports_from_state()

### Community 191 - "Community 191"
Cohesion: 0.67
Nodes (4): Docker service: ollama (profile), Docker service: tradingagents-ollama, Docker service: tradingagents, Docker usage

### Community 195 - "Community 195"
Cohesion: 0.50
Nodes (4): _check_params(), IndicatorSpec, Any, Registry entry: what the indicator is, how to tune it and where to draw it.

### Community 196 - "Community 196"
Cohesion: 0.67
Nodes (3): test_unrank_walks_every_combination_in_order(), The ``index``-th k-subset of ``range(n)`` in lexicographic order., _unrank()

### Community 197 - "Community 197"
Cohesion: 0.67
Nodes (3): test_describe_is_json_safe_and_complete(), describe(), The registry as JSON-safe data for the dashboard.

### Community 198 - "Community 198"
Cohesion: 0.67
Nodes (3): _p(), ParamSpec, One tunable parameter of an indicator.

## Knowledge Gaps
- **104 isolated node(s):** `tradingagents`, `_Colour`, `S`, `sma50`, `sma200` (+99 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **19 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `MarketStore` connect `Community 42` to `Salute aziendale`, `Motore del consulente`, `Router HTTP e errori dati`, `Community 133`, `Valutazione e DCF`, `Community 138`, `Community 143`, `Archivio dati di mercato`, `Rotte e simboli`, `Test fondamentali`, `Simulazione mix portafoglio`, `Community 155`, `Fondamentali e bilanci`, `Posizioni e test consulente`, `Test valutazione`, `Diario decisioni`, `Test posizioni`, `Community 164`, `Workspace e rotte core`, `Community 48`, `Community 50`, `Community 52`, `Community 60`, `Community 190`, `Community 194`, `Community 78`, `Community 79`, `Community 82`, `Community 100`, `Community 101`, `Community 115`, `Community 116`, `Community 123`, `Community 127`?**
  _High betweenness centrality (0.084) - this node is a cross-community bridge._
- **Why does `create_llm_client()` connect `Community 53` to `Ottimizzazione portafoglio`, `Community 71`, `Client LLM`, `Community 109`, `Community 77`, `Community 175`, `Community 114`, `Community 51`?**
  _High betweenness centrality (0.081) - this node is a cross-community bridge._
- **Why does `normalize_symbol()` connect `Community 81` to `Community 66`, `Community 58`, `Community 92`, `Community 80`, `Rotte e simboli`, `Community 51`, `Community 54`, `Community 119`, `Community 56`, `Strumenti dati degli agenti`, `Community 88`, `Community 124`?**
  _High betweenness centrality (0.066) - this node is a cross-community bridge._
- **Are the 151 inferred relationships involving `ValueError` (e.g. with `test_every_exception_type_maps_to_its_status_and_code()` and `.test_falls_back_to_freetext_when_structured_call_fails()`) actually correct?**
  _`ValueError` has 151 INFERRED edges - model-reasoned connections that need verification._
- **Are the 26 inferred relationships involving `MarketStore` (e.g. with `SyntheticFetcher` and `FakeFetcher`) actually correct?**
  _`MarketStore` has 26 INFERRED edges - model-reasoned connections that need verification._
- **Are the 13 inferred relationships involving `Workspace` (e.g. with `FakeFetcher` and `FakeGraph`) actually correct?**
  _`Workspace` has 13 INFERRED edges - model-reasoned connections that need verification._
- **What connects `tradingagents`, `_Colour`, `S` to the rest of the system?**
  _104 weakly-connected nodes found - possible documentation gaps or missing edges._