# Updating the platform

Two different things get updated, and only one of them happens in this repository.

| | Where it runs | What it does |
|---|---|---|
| **Refresh** | private research repo | re-prices the NAV, rebuilds the five payloads |
| **Deploy** | private research repo, one script | pushes pages + payloads + `src/` + docs here |
| **Verify** | **either repo** | the five contracts, and the render check |

This mirror is written by the deploy script. Editing a page or a payload here is overwritten on the
next deploy — change it in the private repo.

## Refresh (private repo)

Order matters: `pit_backtest.py` and `style_box.py` write JSON that `build_portfolio_books_data.py`
reads, and it degrades gracefully (prints a note) if either is absent.

```
/usr/bin/python3 Src/pc_fs6_build.py                    # books + backtest (only if the strategy changed)
/usr/bin/python3 Src/fund_nav.py                        # daily NAV from market closes
/usr/bin/python3 Src/vehicle_data.py                    # per-vehicle yield and category
/usr/bin/python3 Src/factor_attrib.py                   # factor attribution of the live NAV
/usr/bin/python3 Src/pit_backtest.py                    # walk-forward series (slow-ish, cacheable)
/usr/bin/python3 Src/style_box.py                       # 3x3 style box (fetches 9 ETFs, cached)
/usr/bin/python3 Src/fi_style_box.py                    # bond 3x3 from bond_vehicle_data.json (issuer-sourced)
/usr/bin/python3 Src/build_portfolios_dashboard_data.py # Portfolios page payload
/usr/bin/python3 Src/build_portfolio_books_data.py      # the five deep-page payloads
/usr/bin/python3 Src/pc_fund_live_page.py               # Live NAV page + feed
/usr/bin/python3 Src/build_equity_research_data.py      # Research page from the equity agent's v6 workbooks
python3 Src/verify_dashboard.py                         # must pass
bash Research/Portfolio_Construction/dashboard/deploy_dashboard_public.sh   # owner-run; gated on the above
```

`/usr/bin/python3` is the interpreter with pandas — the homebrew `python3` does not have it.
`verify_dashboard.py` is stdlib-only and runs on either.

### Scheduled refresh (Mon / Wed / Fri)

`scheduled_refresh.sh` runs the whole chain above except `pc_fs6_build.py` (strategy changes stay a
deliberate, hand-run step), verifies, commits its outputs, pushes and deploys. It runs
**Monday, Wednesday and Friday at 07:00 New York** — after the previous US close — on GitHub Actions. It
refuses to run over uncommitted work or unpushed commits. On any failure it discards the pipeline's
outputs, so the dashboard keeps the last good refresh.

**Every run is documented** in [REFRESH_LOG.md](REFRESH_LOG.md): when it ran, the close it priced to,
the previous close, each step's time, and whether it published or which step it failed at. The log is
committed with the refresh and ships with the public mirror. The full console output is in the Actions run log.

```
bash Research/Portfolio_Construction/dashboard/scheduled_refresh.sh                    # a refresh now
SUMMER_DRY_RUN=1 bash Research/Portfolio_Construction/dashboard/scheduled_refresh.sh   # chain + verify only, tree restored
```

**Where it runs.** GitHub Actions in this private repo — `.github/workflows/scheduled-refresh.yml`, cron
`0 11 * * 1,3,5` (07:00 New York in summer, 06:00 in winter), the same way MRS refreshes. Nothing runs on
the Mac. The run commits to main with its own token and publishes to `Asset-Allocation` with
`PUBLIC_DEPLOY_KEY`, a deploy key that can write to that one repo only. Run it now: Actions →
*Scheduled dashboard refresh* → Run workflow (or `gh workflow run scheduled-refresh.yml`). Failures show
in the Actions tab and as a failed row in REFRESH_LOG.md.

This replaced a Mac LaunchAgent (first Tue–Sat NAV-only, then Mon/Wed/Fri) on 2026-10-03: macOS blocks
background jobs from `~/Desktop`, so neither ever ran unattended.

### NAV refresh only

The common case. Two steps:

```
/usr/bin/python3 Src/fund_nav.py
/usr/bin/python3 Src/factor_attrib.py
/usr/bin/python3 Src/pc_fund_live_page.py
```

The Live NAV page's equity style box keeps its position from the last `style_box.py` run — it only
moves when the US equity vehicles change, so a NAV-only refresh by hand does not need it. Run `style_box.py`
before `pc_fund_live_page.py` after any change to the equity vehicles.

The fixed-income box reads `validation/fund_suite_v6/bond_vehicle_data.json`: each bond vehicle's
effective duration and credit mix, transcribed from the issuer's fact sheet with its source and date.
Update it when issuers publish new fact sheets (Vanguard quarterly), then run `Src/fi_style_box.py`.
`fi_style_box.py` exits if a held bond vehicle has no entry — adding a bond vehicle to a book means
sourcing its duration first.

**What the ingestion guarantees.** It rebuilds all five books from the CMAs and the optimiser first, so
the NAV is never computed against stale weights. It pulls dividend-adjusted daily closes for every
vehicle held plus SPY / ACWI / AGG, and **refuses to run on partial data** — if any vehicle is missing
or has under 20 prints it exits rather than pricing a fund that is quietly under-invested, and it
re-checks that every day's target weights sum to 1. That is not theoretical: the first run silently
dropped SPLG, which left Alpha 17% in cash and understated both its return and its volatility. **SPLG
must not be reintroduced** — ITOT and SCHX are the substitutes in the US equity split. The whole series
is recomputed from inception every run, so a bad print cannot persist once the source is fixed. A 15bp
annual fee is charged daily and 10bp per side whenever a fund deals. It prices **completed sessions only**: before 17:00 New York (14:00 on NYSE half days) the day's in-progress bar is dropped, because GitHub often starts the scheduled run hours late, inside the session. Yahoo's adjusted close can miss an ex-distribution date (PDBC, 3 Dec 2026): a vehicle whose day differs from its sleeve twin's by more than 10 points takes the twin's return that day, and every such repair is written to `validation/fund_nav/price_repairs.json` and printed in the run log. Distributions too small for that guard, or on a sleeve with one vehicle, are credited from `validation/fund_nav/distributions.json` (issuer-confirmed ex-date and amount, with source); an entry applies only while the feed has not credited it, and applied entries go to `distribution_overrides.json`. `factor_attrib.py` and `style_box.py` re-download their cached prices whenever the cache stops short of the last NAV date.

**Dealing rules.** Certain / Endowment / SAA hold policy weights and deal only when a holding drifts
1pp from target. DAA / Alpha re-read the five engines at each month end, same 1pp band on execution.

### Research page

`research.html` publishes the Equity Research Agent's v6 workbooks (`Research/Equity_Research/DCF/{TICKER}_Valuation_v6.xlsx`)
as written: trend analysis, growth drivers, comps, the 10-year DCF, the three valuation lanes and the validation record.
`build_equity_research_data.py` reads each sheet by label, refuses a name whose lanes, scenarios, scorecard or validation
totals are missing, and adds only today's completed close, the price's position against Lane C and the quarterly-review
date. A new build appears on the next scheduled refresh once its workbook is saved in `DCF/` and its line is in
`docs/DECISION_LOG.md`. Section 04 of the page reads every pipeline's live feed when it opens and links to each workflow.

## Verify (either repo)

```
python3 src/verify_dashboard.py --dash .        # in this mirror
python3 Src/verify_dashboard.py                 # in the private repo
```

Five contracts, no browser, and it gates the deploy: **C1** module presence · **C2** stale page copy ·
**C3** parameter provenance · **C4** series provenance · **C5** sleeve narrative. Exit 0 is clean; every
breach is printed with its page, portfolio and payload path. See [HANDOFF.md](HANDOFF.md) for why the
older "no uncaught errors + count SVGs" standard reported clean on pages rendering nothing.

The second layer is a render check in a headless browser over the 45 page × portfolio combinations —
also in HANDOFF.md.

## Running the build chain from this mirror

Mostly you cannot, and that is deliberate.

`src/` is published to be **read and audited**. The chain resolves its inputs relative to the repo
root, and the inputs themselves are not redistributed here:

| Stage | Needs | Shipped? |
|---|---|---|
| `fs2_core`, `fs3_core` | daily price panel, World Bank commodity file, Fama-French factors | no — third-party |
| `fs5_signals`, `portfolio_dcs_signal` | MRS composite history | via [Macro-Regime-Score](https://github.com/ankitv25/Macro-Regime-Score) |
| `pc_fs6_build` | upstream solver output, peer landscape | no |
| `build_portfolio_books_data` | `validation/fund_suite_v6/`, `validation/fund_nav/` | no |
| `vehicle_data` | a public market-data feed, for per-vehicle yield | no |
| `factor_attrib` | the live NAV feed, plus long price history for the factor legs | no |
| `verify_dashboard` | this repo's pages, `module_contract.json`, `data/portfolio_books.json` | **yes** |

External data the chain reaches for at runtime: FRED CSV endpoints (keyless), Yahoo daily closes via
`yfinance`, and the MRS composite from the public Macro-Regime-Score repo. No credentials are used
anywhere in `src/`, and none are needed.

## Requirements

```
pip install -r requirements.txt
```

`numpy`, `pandas`, `scipy` for the solvers, `yfinance` for prices, `openpyxl` to read the commodity
workbook. `verify_dashboard.py` needs none of them.
