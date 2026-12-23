"""
us_gap.py — 야후 일봉에서 통째로 빠진 미국 거래일의 종가를 채운다
──────────────────────────────────────────────────────────────────────────────
tests/test_us_gap.py. collect_us_52w(→ collect_cta 미장) · collect_us_monthly · collect_us_etf_rs · collect_us_inverse ·
collect_ai_hw · collect_us_index · collect_us_etf · collect_macro(미국 섹터)가 쓴다.

왜 필요한가 (2026-12-24 06:25 실측):
  · 야후 일봉이 12-21 다음 바로 12-23이었다(12-22 종가가 전 종목 · 지수에서 null). 전날 아침엔 12-22 값이 있었다.
    수집기는 매번 전체 기간을 새로 받아 계산하므로 그날을 건너뛴다 → 이동평균 · 채널 · 거래일 수가 하루 밀리고,
    '전일 대비'는 이틀치가 된다(예: SPY CTA 점수 10.4 → 9.8). 야후가 채우면 저절로 풀리지만 그때까지는 틀린 값이다.
  · 같은 때 야후 차트 API의 meta.chartPreviousClose(구간 시작 직전 거래일 종가)는 맞는 값을 준다 —
    12-23부터 물으면 SPY 728.70 · ^GSPC 7318.07(전날 저장한 값과 같음). 어느 날짜든 '다음 거래일부터' 물으면 된다.

규칙:
  · 채우는 대상 = 최근 LOOKBACK 거래일 안에서, 앞뒤 값은 있는데 그날만 빈 미국 종목. 마지막 날이 빈 것(야후가 늦은 날)은
    건드리지 않는다 — 예전처럼 전 거래일 기준으로 계산하고 두 번째 실행이 받는다.
  · 수정 종가 표(adjusted=True)에는 그날 뒤의 배당을 반영해 넣는다: 다음 거래일의 (수정 종가 ÷ 종가) × (1 − 그날 배당 ÷ 채운 종가).
    분할은 chartPreviousClose가 이미 반영한다(2026-11-05 ITA 3:1 앞 = 70.947).
  · 지어내지 않는다: 값이 앞뒤 모두와 크게 다르거나(단위 혼재), 절반 넘는 종목이 전 거래일과 똑같으면(야후가 그 전날 값을
    돌려준 것) 채우지 않고, 많이 못 채웠으면 그 잡을 실패로 기록해 알린다.
"""
import datetime as _dt
import logging
import sys
from urllib.parse import quote

import us_calendar

log = logging.getLogger(__name__)

LOOKBACK = 10              # 최근 몇 거래일까지 살피나
MAX_JUMP = 0.35            # 앞 · 뒤 종가 둘 다와 이만큼 넘게 다르면 버린다(분할 단위 혼재)
ALERT_SHARE = 0.2          # 그날 이 비율 넘게 못 채우면 알린다
GIVE_UP = 3                # 잇달아 이만큼 못 받으면 그만 묻는다(차단 · 끊김일 때 종목 수만큼 기다리지 않게)
CHART = 'https://query1.finance.yahoo.com/v8/finance/chart/'


def next_session(d: _dt.date) -> _dt.date:
    """d 다음 미국 거래일."""
    d += _dt.timedelta(days=1)
    while not us_calendar.is_trading_day(d):
        d += _dt.timedelta(days=1)
    return d


def find_holes(prices, tickers=None) -> dict:
    """{빠진 거래일: [티커]} 최신순. prices: 날짜(시간대 없음) × 티커. 미국 종목(이름에 '.'이 없는 것)만 본다."""
    import pandas as pd

    if len(prices) < 2:
        return {}
    cols = [c for c in (prices.columns if tickers is None else tickers) if c in prices.columns and '.' not in str(c)]
    has = prices[cols].notna()
    first, d = prices.index[0].date(), prices.index[-1].date()
    out, seen = {}, 0
    while seen < LOOKBACK:
        d -= _dt.timedelta(days=1)
        if d <= first:
            break
        if not us_calendar.is_trading_day(d):
            continue
        seen += 1
        ts = pd.Timestamp(d)
        gone = ~has.loc[ts] if ts in has.index else pd.Series(True, index=cols)
        gone &= has[has.index < ts].any() & has[has.index > ts].any()
        miss = [c for c in cols if gone[c]]
        if miss:
            out[d] = miss
    return out


def _ask(http, ticker: str, day: _dt.date) -> dict:
    """day(뉴욕) 하루를 물어 {prev: 직전 거래일 종가, raw: 그날 종가, adj: 그날 수정 종가, div: 그날 배당}."""
    start = int(_dt.datetime(day.year, day.month, day.day, tzinfo=us_calendar.NY).timestamp())
    r = http.get(CHART + quote(ticker), params={'period1': start, 'period2': start + 86400, 'interval': '1d', 'events': 'div,split'},
                 timeout=(5, 10))
    r.raise_for_status()
    res = r.json()['chart']['result'][0]
    ind = res.get('indicators') or {}
    raw = ((ind.get('quote') or [{}])[0].get('close') or [None])[0]
    adj = ((ind.get('adjclose') or [{}])[0].get('adjclose') or [None])[0]
    div = sum(float(e.get('amount') or 0) for e in ((res.get('events') or {}).get('dividends') or {}).values())
    return {'prev': res['meta'].get('chartPreviousClose'), 'raw': raw, 'adj': adj, 'div': div}


def _session():
    import requests

    s = requests.Session()
    s.headers['User-Agent'] = 'Mozilla/5.0'
    return s


def _alert(msg: str):
    """봇에서 돌 때만 그 잡을 '실패'로 기록한다(운영 알림 · 19:25 재처리). 손으로 돌릴 때는 로그만 남는다."""
    ji = sys.modules.get('job_infra')
    if ji is not None:
        ji.mark_failed(msg)


def fill(prices, adjusted: bool = True, label: str = '미국', tickers=None, skip=(), alert: bool = True, http=None):
    """빠진 미국 거래일을 채운 새 표를 돌려준다. 빠진 날이 없으면 받은 표 그대로(요청 0번).

    adjusted: 표가 수정 종가(배당 반영)면 True, 그냥 종가면 False.  skip: 채우지 않을 날짜('YYYY-MM-DD') 모음."""
    import pandas as pd

    skip = set(skip)
    holes = {d: ts for d, ts in find_holes(prices, tickers).items() if d.isoformat() not in skip}
    if not holes:
        return prices
    http = http or _session()
    n_us = sum(1 for c in (prices.columns if tickers is None else tickers) if '.' not in str(c))
    out, ratio, errors = prices.copy(), {}, 0          # ratio: (티커, 날짜) → 수정 종가 ÷ 종가
    for d in sorted(holes, reverse=True):              # 최신 것부터 — 이틀 잇달아 비면 뒷날 비율이 앞날에 필요하다
        ts, after = pd.Timestamp(d), next_session(d)
        got, same = {}, []
        for t in holes[d]:
            if errors >= GIVE_UP:
                break
            try:
                a = _ask(http, t, after)
                errors = 0
            except Exception as e:
                errors += 1
                log.debug(f'[{label}] {t} {d} 직전 종가 조회 실패: {e}')
                continue
            raw = float(a['prev'] or 0)
            if raw <= 0:
                continue
            r = 1.0
            if adjusted:
                r = ratio.get((t, after))
                if r is None:
                    if not a['raw'] or not a['adj']:
                        continue                       # 다음 날 비율을 모르면 배당 반영을 할 수 없다
                    r = a['adj'] / a['raw']
                r *= 1 - a['div'] / raw
            v, col = raw * r, out[t].dropna()
            p, n = float(col[col.index < ts].iloc[-1]), float(col[col.index > ts].iloc[0])
            if min(abs(v / p - 1), abs(v / n - 1)) > MAX_JUMP:
                log.warning(f'[{label}] {t} {d} 채울 값 {v:.2f}이 앞 {p:.2f} · 뒤 {n:.2f}와 크게 달라 버림')
                continue
            if abs(v / p - 1) < 1e-6 + 0.0006 / raw:   # 야후는 소수 셋째 자리까지 준다
                same.append(t)
            got[t] = v
            ratio[(t, d)] = r
        # 전 거래일과 같은 값 = 야후가 그날을 몰라 그 전날 종가를 준 것일 수 있다. 여럿이면 다수결, 두 종목 이하면 같은 것만 버린다
        if len(got) >= 3:
            got = {} if len(same) * 2 > len(got) else got
        else:
            got = {t: v for t, v in got.items() if t not in same}
        for t in holes[d]:
            if t not in got:
                ratio.pop((t, d), None)
        if got:
            if ts not in out.index:
                out.loc[ts] = pd.Series(got, dtype=float).reindex(out.columns)
                out = out.sort_index()
            else:
                for t, v in got.items():
                    out.loc[ts, t] = v
            log.info(f'[{label}] 야후 일봉에 빠진 {d} 종가 {len(got)}/{len(holes[d])}개를 채웠습니다')
        left = [t for t in holes[d] if t not in got]
        if left:
            msg = (f'야후 일봉에 {d}이 비었고 {len(left)}/{n_us}종목은 채우지 못해 그날을 빼고 계산했습니다'
                   f' ({", ".join(map(str, left[:5]))}{" …" if len(left) > 5 else ""})')
            log.warning(f'[{label}] {msg}')
            if alert and len(left) > n_us * ALERT_SHARE:
                _alert(msg + ' — 임시 휴장이었다면 us_calendar.SPECIAL_CLOSURES에 추가')
    return out
