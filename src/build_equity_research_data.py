#!/usr/bin/env python3
"""
build_equity_research_data.py — the Research page payload, from the Equity Research Agent's workbooks.

The agent (Research/Equity_Research, framework v6.1) ships one nine-sheet workbook per company:
DATA → WACC → ANALYSIS → SIGNALS → DRIVERS → DCF_10Y → PEER_COMPARISON → VALIDATION → ALIGNMENT, plus
a DECISION_LOG line. This script reads the latest v6 workbook per ticker, by sheet label rather than
by cell address (the layouts differ by sector engine), and refuses a name whose required outputs are
missing rather than publishing a partial card.

What it adds, and only this: today's completed close for each name and its sector ETF, where the price
now sits against the agent's valuation lanes, and whether the build is past its quarterly review. The
agent's numbers and words are carried as written; nothing here re-values a company or issues a rating.

A new build lands on the page by saving it as Research/Equity_Research/DCF/{TICKER}_Valuation_v6.xlsx
and adding its DECISION_LOG line; the next scheduled refresh picks it up.
"""
import datetime as dt
import glob
import json
import os
import re
import sys

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ER = os.path.join(ROOT, 'Research/Equity_Research')
DASH = os.path.join(ROOT, 'Research/Portfolio_Construction/dashboard/data')
UNIVERSE = os.path.join(ER, 'EQUITY RESEARCH UNIVERSE AND ANALYTICAL METHODOLOGY.MD')
LOG = os.path.join(ER, 'docs/DECISION_LOG.md')
REVIEW_DAYS = 91                      # Methodology v1.0: builds are reviewed quarterly against outcomes
SECTORS = [  # universe-doc heading → page key, display name, sector ETF
    ('DEFENSE & AEROSPACE', 'defense', 'Defense & Aerospace', 'ITA', 'iShares US Aerospace & Defense'),
    ('TECHNOLOGY', 'tech', 'Technology', 'XLK', 'Technology Select Sector SPDR'),
    ('ENERGY', 'energy', 'Energy', 'XLE', 'Energy Select Sector SPDR'),
]
BENCH = 'SPY'
STATUSES = ('PASS', 'FLAG', 'FAIL', 'NOTE')


# ---------------------------------------------------------------------------------------- universe
def universe():
    """{ticker: (sector key, sub-sector, company)} and the ordered sub-sector lists, from the universe doc."""
    names, subs, sec, sub = {}, {}, None, None
    for line in open(UNIVERSE, encoding='utf-8'):
        m = re.match(r'^## SECTOR \d+: (.+?)\s*$', line)
        if m:
            sec = next(k for h, k, *_ in SECTORS if h in m.group(1).upper())
            subs[sec] = []
            continue
        m = re.match(r'^### Sub-Sector \w+ — (.+?)\s*$', line)
        if m and sec:
            sub = m.group(1)
            subs[sec].append(dict(name=sub, tickers=[]))
            continue
        m = re.match(r'^\| \*\*([A-Z.]+)\*\* \| ([^|]+?) \|', line)
        if m and sec and sub:
            names[m.group(1)] = (sec, sub, m.group(2).strip())
            subs[sec][-1]['tickers'].append(dict(t=m.group(1), name=m.group(2).strip()))
    return names, subs


# ---------------------------------------------------------------------------------------- workbook
def sheets(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    out = {}
    for ws in wb.worksheets:
        rows = []
        for r in ws.iter_rows(values_only=True):
            r = list(r)
            while r and r[-1] is None:
                r.pop()
            if any(v is not None for v in r):
                rows.append(r)
        out[ws.title] = rows
    return out


def cells(r):
    return [v for v in r if v is not None]


def num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def text_after(rows, label):
    """The first non-empty cell after a row's label cell (or the next row's first cell)."""
    for i, r in enumerate(rows):
        c = cells(r)
        if c and isinstance(c[0], str) and c[0].upper().startswith(label.upper()):
            if len(c) > 1:
                return c[1] if not isinstance(c[1], str) else c[1].strip()
            nxt = cells(rows[i + 1]) if i + 1 < len(rows) else []
            return nxt[0].strip() if nxt and isinstance(nxt[0], str) else None
    return None


def between(rows, start, stop):
    out, on = [], False
    for r in rows:
        c = cells(r)
        first = str(c[0]).upper() if c else ''
        if on and any(first.startswith(s.upper()) for s in stop):
            break
        if on:
            out.append(r)
        if start.upper() in ' '.join(str(x) for x in c).upper() and not on:
            on = True
    return out


def history(rows):
    """Revenue and EBIT by fiscal year, last ten years, where the DATA sheet carries a panel."""
    yrs, rev, ebit = None, None, None
    for r in rows:
        c = cells(r)
        if not c or not isinstance(c[0], str):
            continue
        k = c[0].strip().lower()
        vals = [v for v in c[1:] if num(v)]
        if k in ('fy', 'fiscal year') and vals and yrs is None:
            yrs = [int(v) for v in vals]
        elif k in ('revenue', 'sales') and vals and rev is None:
            rev = vals
        elif k == 'ebit' and vals and ebit is None:
            ebit = vals
    if not (yrs and rev and len(rev) == len(yrs)):
        return None
    n = min(10, len(yrs))
    e = ebit[-n:] if ebit and len(ebit) == len(yrs) else None
    return dict(fy=yrs[-n:], revenue=[round(float(v), 1) for v in rev[-n:]],
                ebit=[round(float(v), 1) for v in e] if e else None)


def signals(rows):
    out = []
    for r in rows:
        c = cells(r)
        if (len(c) >= 3 and isinstance(c[0], str) and num(c[1]) and -2 <= c[1] <= 2
                and float(c[1]).is_integer() and not c[0].upper().startswith(('TOTAL', 'FY', 'FISCAL'))):
            out.append(dict(factor=c[0].strip(), score=int(c[1]), evidence=str(c[2]).strip()))
    return out[:6]


def ledger(rows):
    hdr_i = next((i for i, r in enumerate(rows) if cells(r) and cells(r)[0] == 'Driver'), None)
    if hdr_i is None:
        return []
    hdr = [str(h).strip().lower() if h is not None else '' for h in rows[hdr_i]]
    col = {name: hdr.index(name) for name in hdr if name}
    ev = next((col[k] for k in col if 'evidence' in k), 1)
    cap = next((col[k] for k in ('cap applied', 'cap') if k in col), None)
    out = []
    for r in rows[hdr_i + 1:]:
        c = cells(r)
        if not c or str(c[0]).upper().startswith('PART'):
            break
        get = lambda i: r[i] if i is not None and i < len(r) else None  # noqa: E731
        sc = get(col.get('score'))
        out.append(dict(driver=str(r[0]).strip(), evidence=str(get(ev) or '').strip(),
                        source=str(get(col.get('source')) or '').strip(),
                        type=str(get(col.get('type')) or '').strip(),
                        score=int(sc) if num(sc) else None,
                        cap=str(get(cap)).strip() if get(cap) not in (None, '') and not num(get(cap)) else None))
    return out


def paths(rows):
    out = {}
    for r in rows:
        c = cells(r)
        if c and isinstance(c[0], str):
            m = re.match(r'^(Growth|EBIT margin) (BASE|BULL|BEAR)$', c[0].strip())
            if m:
                out.setdefault('growth' if m.group(1) == 'Growth' else 'margin', {})[m.group(2).lower()] = \
                    [round(float(v), 5) for v in c[1:6] if num(v)]
    return out or None


def dcf(rows):
    scen = []
    for r in between(rows, 'SCENARIO', ('DRIVER TORNADO', 'STEP 10D', 'WACC sensitivity')):
        c = cells(r)
        if c and isinstance(c[0], str) and re.match(r'^(BEAR|BASE|BULL)\b', c[0]) and num(c[1]):
            scen.append(dict(case=c[0].split()[0].lower(), label=c[0].strip(), price=round(float(c[1]), 2),
                             upside_at_build=round(float(c[2]), 4) if len(c) > 2 and num(c[2]) else None))
    deck = []
    for r in between(rows, 'WTI flat deck', ('SCENARIOS',)):
        c = cells(r)
        if len(c) >= 3 and all(num(v) for v in c[:3]):
            deck.append(dict(wti=float(c[0]), price=float(c[1]), vs_market=float(c[2])))
    sens = None
    for i, r in enumerate(rows):
        c = cells(r)
        if c and isinstance(c[0], str) and c[0].lower().startswith('wacc sensitivity') and i + 1 < len(rows):
            w = [float(v) for v in c[1:] if num(v)]
            p = [float(v) for v in cells(rows[i + 1]) if num(v)]
            if w and len(w) == len(p):
                sens = dict(wacc=w, price=p)
    torn = []
    for r in between(rows, 'DRIVER TORNADO', ('MARKET-IMPLIED READ',)):
        c = cells(r)
        if len(c) >= 2 and isinstance(c[0], str) and num(c[1]):
            torn.append(dict(driver=c[0].strip(), value=float(c[1])))
    # v6 STEP 10D: each bar is the change in implied price ($/share) when one driver is zeroed or flexed
    return dict(scenarios=scen, deck=deck or None, wacc_sens=sens, tornado=torn,
                market_implied=text_after(rows, 'MARKET-IMPLIED READ'))


def peers(rows):
    body = rows[1:]
    hdr_i = next((i for i, r in enumerate(body) if cells(r) and cells(r)[0] == 'Name'), None)
    table, cols = [], None
    if hdr_i is not None:
        cols = [str(h) for h in cells(body[hdr_i])]
        for r in body[hdr_i + 1:]:
            c = cells(r)
            if len(c) < 2 or not isinstance(c[0], str) or len(c[0]) > 12:
                break
            table.append([c[0]] + [round(v, 4) if isinstance(v, float) else v for v in c[1:len(cols)]])
    else:  # a name + note list without a header row
        cols = ['Name', 'Positioning']
        for r in body:
            c = cells(r)
            if len(c) == 2 and isinstance(c[0], str) and len(c[0]) <= 8:
                table.append(c)
    notes = [str(v).strip() for r in body for v in cells(r) if isinstance(v, str) and len(v) > 140]
    return dict(columns=cols, rows=table, note=notes[-1] if notes else None)


def validation(rows):
    checks, totals = [], None
    for r in rows:
        c = cells(r)
        if len(c) >= 3 and str(c[2]).strip() in STATUSES:
            checks.append(dict(id=str(c[0]), check=str(c[1]), status=str(c[2]).strip(),
                               detail=str(c[3]).strip() if len(c) > 3 else ''))
        if c and str(c[0]).startswith('Totals'):
            s = ' '.join(str(x) for x in c)
            g = {k: int(m.group(1)) for k in ('checks',) + STATUSES
                 for m in [re.search(r'(\d+)\s+%s' % k, s)] if m}
            totals = dict(checks=g.get('checks'), **{k.lower(): g.get(k, 0) for k in STATUSES})
    return dict(checks=checks, totals=totals, narrative=text_after(rows, 'NARRATIVE'))


def money(s):
    m = re.findall(r'\$?(\d[\d,]*\.?\d*)', s or '')
    return [float(x.replace(',', '')) for x in m]


def alignment(rows):
    get = lambda lab: next((cells(r) for r in rows if cells(r) and str(cells(r)[0]).startswith(lab)), None)  # noqa: E731
    mk, a, b, c, st = (get(x) for x in ('Market price', 'Lane A', 'Lane B', 'Lane C', 'Street consensus'))
    lane_c = str(c[1]) if c else ''
    lo, hi = (money(lane_c) + [None, None])[:2]
    wacc = lambda cell: (re.search(r'WACC ([\d.]+)%', cell or '') or [None, None])[1]  # noqa: E731
    return dict(
        market_at_build=float(mk[1]),
        lane_a=dict(value=float(a[1]), wacc=wacc(a[2]), basis=a[2]),
        lane_b=dict(value=float(b[1]), wacc=wacc(b[2]), basis=b[2]),
        lane_c=dict(lo=lo, hi=hi if hi is not None else lo, basis=c[2]),
        street=dict(value=float(st[1]), basis=st[2]) if st else None,
        read=text_after(rows, 'READ'),
        date=(re.search(r'\((\d{4}-\d{2}-\d{2})\)', str(cells(rows[0])[0])) or [None, None])[1])


# ---------------------------------------------------------------------------------------- log
def decision_log():
    """{ticker: the build line} and {ticker: the v6.1 lane-restatement call}."""
    lines, calls = {}, {}
    for line in open(LOG, encoding='utf-8'):
        p = [x.strip() for x in line.strip().strip('|').split('|')]
        if len(p) < 7 or not re.match(r'\d{4}-\d{2}-\d{2}', p[0]):
            continue
        if p[1] == 'ALL':
            for m in re.finditer(r'([A-Z]{2,5}) A\$[^—]*— call: (.*?)(?=\s+[A-Z]{2,5} A\$|$)', p[2]):
                calls[m.group(1)] = m.group(2).rstrip('. ')
        else:
            lines[p[1]] = dict(date=p[0], base_vs_market=p[2], stance=p[3], driver=p[4], conviction=p[5],
                               would_change=p[6])
    return lines, calls


# ---------------------------------------------------------------------------------------- market
def settled_hour(d):
    """New York hour after which session d's close is final: 17:00, or 14:00 on NYSE half days
    (the day after Thanksgiving, and 3 Jul / 24 Dec when they fall Monday to Thursday)."""
    half = (d.month == 11 and d.weekday() == 4 and 22 <= d.day - 1 <= 28) or \
           ((d.month, d.day) in ((7, 3), (12, 24)) and d.weekday() < 4)
    return 14 if half else 17


def closes(tickers, start):
    """Completed daily closes. Until the session settles (17:00 New York, 14:00 on half days) the day's bar is dropped, as in fund_nav."""
    import yfinance as yf
    px = yf.download(sorted(set(tickers)), start=start, auto_adjust=True, progress=False)['Close']
    px = px.dropna(how='all').ffill()
    now = pd.Timestamp.now(tz='America/New_York')
    if len(px) and px.index[-1].date() >= now.date() and now.hour < settled_hour(now.date()):
        px = px.iloc[:-1]
    missing = [t for t in set(tickers) if t not in px.columns or px[t].notna().sum() < 20]
    if missing:
        raise SystemExit(f'build_equity_research_data: no usable prices for {missing}')
    return px


def ret(s, days=None, ytd=False):
    s = s.dropna()
    if ytd:
        base = s[s.index < pd.Timestamp(s.index[-1].year, 1, 1)]
        return float(s.iloc[-1] / base.iloc[-1] - 1) if len(base) else None
    d0 = s.index[-1] - pd.Timedelta(days=days)
    base = s[s.index <= d0]
    return float(s.iloc[-1] / base.iloc[-1] - 1) if len(base) else None


# ---------------------------------------------------------------------------------------- build
def main():
    names, subs = universe()
    lines, calls = decision_log()
    books = {}
    for f in sorted(glob.glob(os.path.join(ER, 'DCF', '*_Valuation_v6.xlsx'))):
        books[os.path.basename(f).split('_')[0]] = f
    if not books:
        raise SystemExit('build_equity_research_data: no v6 workbooks found')

    px = closes(list(books) + [e for *_, e, _ in SECTORS] + [BENCH], '2025-01-01')
    asof = px.index[-1]
    today = asof.date()

    cards = []
    for t, f in books.items():
        S = sheets(f)
        need = ['SIGNALS', 'DRIVERS', 'DCF_10Y', 'VALIDATION', 'ALIGNMENT']
        miss = [s for s in need if s not in S]
        if miss or t not in names:
            raise SystemExit(f'{t}: workbook lacks {miss or "a universe entry"} — not published')
        sec, sub, company = names[t]
        al = alignment(S['ALIGNMENT'])
        d = dcf(S['DCF_10Y'])
        v = validation(S['VALIDATION'])
        sg = signals(S['SIGNALS'])
        if len(d['scenarios']) != 3 or not v['totals'] or len(sg) != 6:
            raise SystemExit(f'{t}: scenarios/validation/scorecard incomplete — not published')
        log = lines.get(t, {})
        built = dt.date.fromisoformat(al['date'] or log.get('date'))
        now = float(px[t].dropna().iloc[-1])
        lo, hi = al['lane_c']['lo'], al['lane_c']['hi']
        pos = lambda p: 'below' if p < lo else ('above' if p > hi else 'inside')  # noqa: E731
        since = px[t].dropna()
        since = since[since.index >= pd.Timestamp(built) - pd.Timedelta(days=7)]
        cards.append(dict(
            ticker=t, company=company, sector=sec, sub_sector=sub, workbook=os.path.basename(f),
            built=str(built), age_days=(today - built).days,
            review_due=str(built + dt.timedelta(days=REVIEW_DAYS)),
            overdue=(today - built).days > REVIEW_DAYS,
            price_now=round(now, 2), since_build=round(now / al['market_at_build'] - 1, 4),
            lane_c_position_at_build=pos(al['market_at_build']), lane_c_position_now=pos(now),
            to_lane_c_mid=round(((lo + hi) / 2) / now - 1, 4),
            to_street=round(al['street']['value'] / now - 1, 4) if al['street'] else None,
            call=calls.get(t), log=log, alignment=al,
            narrative=text_after(S.get('ANALYSIS', []), 'REGIME NARRATIVE'),
            history=history(S.get('DATA', [])),
            signals=sg, signals_total=sum(x['score'] for x in sg),
            verdict=text_after(S['SIGNALS'], 'VERDICT'),
            drivers=ledger(S['DRIVERS']), paths=paths(S['DRIVERS']),
            dcf=d, peers=peers(S.get('PEER_COMPARISON', [[]])), validation=v,
            price_path=dict(dates=[str(x.date()) for x in since.index],
                            close=[round(float(x), 2) for x in since.values])))

    sectors = []
    spy = px[BENCH]
    win = px.index >= asof - pd.Timedelta(days=365)
    for _, key, name, etf, etf_name in SECTORS:
        s = px[etf]
        sectors.append(dict(
            key=key, name=name, etf=etf, etf_name=etf_name,
            perf={k: ret(s, n) for k, n in (('1M', 30), ('3M', 91), ('12M', 365))} | {'YTD': ret(s, ytd=True)},
            bench_perf={k: ret(spy, n) for k, n in (('1M', 30), ('3M', 91), ('12M', 365))} | {'YTD': ret(spy, ytd=True)},
            path=dict(dates=[str(x.date()) for x in px.index[win]],
                      etf=[round(float(x / s[win].iloc[0] * 100), 2) for x in s[win]],
                      bench=[round(float(x / spy[win].iloc[0] * 100), 2) for x in spy[win]]),
            subsectors=subs[key], n_universe=sum(len(x['tickers']) for x in subs[key]),
            covered=[c['ticker'] for c in cards if c['sector'] == key]))

    payload = dict(built=str(dt.date.today()), prices_asof=str(today), bench=BENCH,
                   framework='Equity Research Agent v6.1 · Methodology v1.0', review_days=REVIEW_DAYS,
                   n_universe=len(names), sectors=sectors, names=cards)
    js = json.dumps(payload, allow_nan=False, separators=(',', ':'))
    open(os.path.join(DASH, 'equity_research.json'), 'w').write(js)
    open(os.path.join(DASH, 'equity_research.js'), 'w').write('window.EQUITY_RESEARCH=' + js + ';\n')
    for c in cards:
        print(f"  {c['ticker']:5s} {c['sector']:8s} built {c['built']} ({c['age_days']}d{' · review due' if c['overdue'] else ''})"
              f"  ${c['price_now']:.2f} vs Lane C {c['alignment']['lane_c']['lo']:.0f}-{c['alignment']['lane_c']['hi']:.0f}"
              f" ({c['lane_c_position_now']})  validation {c['validation']['totals']}")
    print(f'  {len(cards)} of {len(names)} universe names built · prices through {today}')


if __name__ == '__main__':
    sys.exit(main())
