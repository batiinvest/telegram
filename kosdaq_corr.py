"""kosdaq_corr.py — 코스닥 업종끼리의 30일 상관관계 → market_snapshot(kind='kosdaq_corr')

[원본] 「특정업종 쏠림지수 국내」 '코스닥 30일' 시트 — 코스닥 업종지수 26개(FnGuide WI2100 … WI2800)의 하루 수익률을
  둘씩 짝지은 30거래일 상관계수의 평균. '코스피 30일'(sector_market_daily.corr30)과 같은 두 짝을 뺀다(323짝).
  보험 칸만 코스닥 지수가 아니라 전체 지수(WI520)다 — 원본 그대로.
[지수를 직접 만드는 까닭] 지수 회사 공개 화면은 코스닥 업종지수를 주지 않는다(빈 응답). 대신 업종지수 26개의 구성종목과
  유동시가총액은 준다 → 그중 코스닥 종목만 유동시가총액으로 가중해 하루 수익률을 만든다. 주식 수 = 목록 날의 유동시총 ÷ 그날 종가.
[검산] 원본과 겹치는 169일(2026-01~09): 평균 상관의 차이 중앙 0.0007 · 최대 0.003, 오르내린 방향 99.4% 같음.
  같은 식이지만 지수를 어림한 것이라 값이 똑같지는 않다. 원본이 저장한 지수를 넣으면 1,169일 모두 같다.
[자료] 종가 = data/close_1y.json.gz(18:50 collect_leading이 맞춘다), 마지막 날은 그날 공식 종가. KIS 호출 없음.
[저장] 하루 한 줄. payload = {dates, corr, ret: {날짜: [업종 26개 하루 수익률]}, base: 구성종목을 받은 날}. 앞 줄의 ret을 이어 쓴다.
[돌리는 때] 평일 19:55 · 21:30 업종 쏠림지수 잡 안에서.

실행: python3 kosdaq_corr.py [--dry] / 처음 한 번 · 다시 만들기 python3 kosdaq_corr.py --backfill (두 달마다 구성종목을 받아 1년치, 약 1분)
"""
import logging
import sys
import time
from bisect import bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import requests

from collect_sector_market import CORR_N, WI26, WISE_HDR, _pair_corr
from db_client import get_supabase_client

log = logging.getLogger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'kosdaq_corr', 5
URL = 'https://www.wiseindex.com/Index/GetIndexComponets'
ALL_MARKET = 'WI520'                     # 원본도 이 칸만 시장을 가르지 않는다
REDO = 3                                 # 매일 다시 셈하는 마지막 며칠 — 저녁에 받은 종가가 다음 날 바로잡힌다
MIN_SECTORS = 24


def components(day: str) -> dict:
    """{업종지수: [(종목코드, 유동시가총액)]} — day 'YYYYMMDD'. 아직 안 올라온 날 · 휴장일은 {}."""
    def one(code):
        err = None
        for wait in (0.5, 1.5, None):
            try:
                r = requests.get(URL, params={'ceil_yn': 0, 'dt': day, 'sec_cd': code}, headers=WISE_HDR, timeout=15)
                r.raise_for_status()
                return code, [(x['CMP_CD'].strip(), float(x['MKT_VAL'])) for x in (r.json() or {}).get('list') or []
                              if x.get('CMP_CD') and x.get('MKT_VAL')]
            except Exception as e:
                err = e
            if wait:
                time.sleep(wait)
        raise RuntimeError(f'{code} {day} 구성종목 조회 실패: {err}')

    first = one('WI100')
    if not first[1]:
        return {}
    with ThreadPoolExecutor(4) as ex:
        return dict([first, *ex.map(one, [c for c in WI26 if c != 'WI100'])])


# ── 계산 (순수 함수) ──────────────────────────────────────────────────────────

def sector_return(parts: list, snap_day: str, closes: dict, kosdaq, a: str, b: str) -> float | None:
    """구성종목 [(코드, 유동시총)]의 a일 → b일 수익률. kosdaq = 코스닥 종목 집합, None이면 시장을 가르지 않는다."""
    v0 = v1 = 0.0
    for code, mv in parts:
        h = closes.get(code)
        if not h or (kosdaq is not None and code not in kosdaq) or not h.get(a) or not h.get(b):
            continue
        base = h.get(snap_day) or next((p for d, p in h.items() if d >= snap_day and p), None)
        if base:
            v0 += mv / base * h[a]
            v1 += mv / base * h[b]
    return v1 / v0 - 1 if v0 else None


def returns(snaps: dict, closes: dict, kosdaq: set, days: list) -> dict:
    """snaps {목록 날: components} → {날짜: [업종 26개 수익률]} (days[1:]마다). 목록은 전날까지 나온 가장 가까운 것."""
    sd, out = sorted(snaps), {}
    for a, b in zip(days, days[1:]):
        s = sd[max(0, bisect_right(sd, a) - 1)]
        out[b] = [sector_return(snaps[s].get(c, []), s, closes, None if c == ALL_MARKET else kosdaq, a, b) for c in WI26]
    return out


def corr_series(ret: dict) -> tuple:
    """{날짜: [26개 수익률]} → (날짜들, 상관 평균들). 앞 30일은 계산만 하고, 값이 빈 업종은 그 창에서 뺀다."""
    days, out = sorted(ret), []
    for i in range(CORR_N - 1, len(days)):
        w = [ret[d] for d in days[i - CORR_N + 1:i + 1]]
        cols = {c: [r[j] for r in w] for j, c in enumerate(WI26)}
        cols = {c: v for c, v in cols.items() if None not in v}
        c = _pair_corr(cols) if len(cols) >= MIN_SECTORS else None
        out.append(None if c is None else round(c, 5))
    return days[CORR_N - 1:], out


# ── 실행 ──────────────────────────────────────────────────────────────────────

def _closes(sb) -> tuple:
    """(종가 {코드: {YYYYMMDD: 값}}, 코스닥 종목 집합, 거래일) — 마지막 날은 market_data의 공식 종가로 바꿔 넣는다."""
    import close_history
    from db_utils import fetch_all_pages

    hist = close_history.load()
    closes = {c: hist.get(c) for c in hist.codes()}
    if not closes:
        raise RuntimeError('종가 이력(data/close_1y.json.gz)이 비어 있음')
    comp = fetch_all_pages(sb.table('companies').select('code,market').eq('active', True).order('code'))
    kosdaq = {r['code'] for r in comp if r.get('market') == 'KOSDAQ'}
    count = Counter(d for v in closes.values() for d in v)
    days = sorted(d for d, n in count.items() if n > len(closes) * 0.5)
    last = days[-1]
    for r in fetch_all_pages(sb.table('market_data').select('stock_code,price')
                             .eq('base_date', f'{last[:4]}-{last[4:6]}-{last[6:]}').order('stock_code')):
        if r.get('price') and r['stock_code'] in closes:
            closes[r['stock_code']][last] = float(r['price'])
    return closes, kosdaq, days


def _iso(d: str) -> str:
    return f'{d[:4]}-{d[4:6]}-{d[6:]}'


def saved_day(sb) -> str:
    r = sb.table(TABLE).select('base_date').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    return r[0]['base_date'] if r else ''


def run(dry: bool = False, backfill: bool = False) -> dict:
    from db_utils import prune_snapshot

    sb = get_supabase_client()
    closes, kosdaq, days = _closes(sb)
    old = {}
    if not backfill:
        row = sb.table(TABLE).select('payload').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
        old = {d.replace('-', ''): v for d, v in (row[0]['payload']['ret'] if row else {}).items()}
        if not old:
            raise RuntimeError('이어 쓸 값이 없음 — python3 kosdaq_corr.py --backfill 먼저')
    snaps = {}
    for d in (days[-1:] + days[::-40][1:] if backfill else days[:-5:-1]):   # 매일 = 가장 최근에 올라온 목록 하나
        got = components(d)
        if got:
            snaps[d] = got
            if not backfill:
                break
    if not snaps:
        raise RuntimeError('업종지수 구성종목을 받지 못함')
    if backfill:
        ret = returns(snaps, closes, kosdaq, days)
    else:
        done = [d for d in sorted(old) if d <= days[-1]]
        start = days.index(done[-REDO - 1]) if done[-REDO - 1] in days else 0
        ret = {**old, **returns(snaps, closes, kosdaq, days[start:])}
        ret = {d: ret[d] for d in sorted(ret)[-300:]}
    dates, corr = corr_series(ret)
    p = {'date': _iso(dates[-1]), 'base': _iso(max(snaps)), 'dates': [_iso(d) for d in dates], 'corr': corr,
         'ret': {_iso(d): [None if x is None else round(x, 6) for x in v] for d, v in ret.items()}}
    if corr[-1] is None:
        raise RuntimeError(f"{p['date']} 상관을 셈하지 못함 — 업종 수익률이 빔")
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': p['date'], 'payload': p,
                                'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (date.fromisoformat(p['date']) - timedelta(days=KEEP_DAYS)).isoformat())
    log.info(f"[코스닥 상관] {'dry-run ' if dry else ''}{p['date']} {corr[-1]:.4f} · {len(dates)}일 · 구성종목 {p['base']}")
    return p


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    for _n in ('httpx', 'httpcore', 'hpack', 'urllib3'):
        logging.getLogger(_n).setLevel(logging.WARNING)
    r = run(dry='--dry' in sys.argv, backfill='--backfill' in sys.argv)
    print(r['date'], r['corr'][-5:])
