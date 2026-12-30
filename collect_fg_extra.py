"""공포 · 탐욕 화면의 추가 그림 → market_snapshot(kind='fg_extra_us' · 'fg_extra_kr')

[원본] 태린이아빠 '미국 피어앤그리드 오실레이터(야후)' · '한국 피어앤그리드 오실레이터' 코랩 코드에서 지수 그림 뒤에 이어지는 것들.
  SuperMA      = 20 · 60 · 120 · 200일 평균의 평균, 거리% = (가격 − SuperMA) ÷ SuperMA × 100. 미국만 그린다(한국 코드는 계산만 하고 그리지 않음).
  Elder Impulse = 13일 지수평균과 MACD(12 · 26 · 9) 막대가 전날보다 함께 오름 1 · 함께 내림 −1 · 엇갈림 0. 보이는 구간의 첫날은 견줄 날이 없어 빈칸.
  TD Setup     = 파는 쪽: 4일 전보다 높게 끝난 날이 며칠째 / 사는 쪽: 2일 전보다 낮게 끝난 날이 며칠째(원저자가 고친 셈법 — 흔한 TD는 둘 다 4일).
  개인 항복     = 가로 코스피 하루 수익률(%), 세로 개인 순매수(조원). 둘 다 0 아래(3사분면)인 날이 2거래일 넘게 이어지면 '항복 후보'.
[자료] 미국 QQQ · SPY 야후 종가(배당 반영 안 함, 2024-01-01부터) 최근 6개월. 한국 코스피 · 코스닥 fear_greed_daily, 개인 순매수 market_investor_flow 최근 12개월.
[저장] 하루 한 줄, 지난 줄은 5일만.

실행: python3 collect_fg_extra.py us|kr [--dry]
"""
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

import us_calendar
import us_gap
from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KEEP_DAYS = 'market_snapshot', 5
KINDS = {'us': 'fg_extra_us', 'kr': 'fg_extra_kr'}
US_START, US_MONTHS, KR_MONTHS = '2024-01-01', 6, 12
SUPER = (20, 60, 120, 200)
CAP_DAYS = 2
NY_CLOSE = (16, 15)


def _list(s, nd=2):
    return [None if v != v else round(float(v), nd) for v in s]


def super_ma(p):
    """(SuperMA, 거리%) — 네 평균이 모두 있는 날부터."""
    s = sum(p.rolling(w, min_periods=w).mean() for w in SUPER) / len(SUPER)
    return s, (p - s) / s * 100


def impulse(p):
    """날마다 (EMA13, MACD 막대) — 색은 보이는 구간을 자른 뒤 colors()가 정한다."""
    ema = lambda s, n: s.ewm(span=n, adjust=False).mean()
    macd = ema(p, 12) - ema(p, 26)
    return ema(p, 13), macd - ema(macd, 9)


def colors(e, h):
    d1, d2 = e.diff(), h.diff()
    return [None] + [1 if a > 0 and b > 0 else -1 if a < 0 and b < 0 else 0 for a, b in zip(d1.iloc[1:], d2.iloc[1:])]


def td(p):
    """(파는 쪽 셈, 사는 쪽 셈)."""
    v, sell, buy = p.tolist(), [], []
    for i, x in enumerate(v):
        sell.append(sell[-1] + 1 if i >= 4 and x > v[i - 4] else 0)
        buy.append(buy[-1] + 1 if i >= 2 and x < v[i - 2] else 0)
    return sell, buy


def finished(close, now_utc=None):
    """미국 휴장일 줄과 아직 끝나지 않은 오늘 봉을 뺀다."""
    import pandas as pd

    ny = (now_utc or datetime.now(timezone.utc)).astimezone(ZoneInfo('America/New_York'))
    close = close.sort_index()
    close.index = pd.DatetimeIndex(close.index).tz_localize(None).normalize()
    return close[[us_calendar.is_trading_day(d.date()) and not (d.date() == ny.date() and (ny.hour, ny.minute) < NY_CLOSE) for d in close.index]]


def view(p, months, with_super) -> dict:
    import pandas as pd

    p = p.dropna()
    keep = p.index >= p.index[-1] - pd.DateOffset(months=months)
    e, h = impulse(p)
    sell, buy = (pd.Series(x, index=p.index)[keep].tolist() for x in td(p))
    out = {'d': [x.date().isoformat() for x in p.index[keep]], 'p': _list(p[keep]), 'imp': colors(e[keep], h[keep]), 'sell': sell, 'buy': buy}
    if with_super:
        s, g = super_ma(p)
        out |= {'sma': _list(s[keep]), 'gap': _list(g[keep])}
    return out


def capitulation(close, indi, months=KR_MONTHS) -> dict:
    """close 코스피 종가, indi 개인 순매수(조원) — 원본 '개인 항복' 그림과 최신 상태."""
    import numpy as np
    import pandas as pd

    d = pd.concat({'c': close, 'y': indi}, axis=1).dropna()
    d['x'] = d['c'].pct_change() * 100
    d = d.dropna()
    d = d[d.index >= d.index[-1] - pd.DateOffset(months=months)]
    q3 = ((d['x'] < 0) & (d['y'] < 0)).tolist()
    last = None                                                 # 2거래일 넘게 이어진 3사분면 가운데 가장 최근 것
    i = 0
    while i < len(q3):
        j = i
        while j < len(q3) and q3[j]:
            j += 1
        if j - i >= CAP_DAYS:
            last = (i, j - 1)
        i = max(j, i + 1)
    streak = next((k for k, v in enumerate(reversed(q3)) if not v), len(q3))
    b, a = np.polyfit(d['x'], d['y'], 1)
    lim = lambda s, least, step: float(max(least, np.ceil(s.abs().max() / step) * step))
    return {'d': [x.date().isoformat() for x in d.index], 'x': _list(d['x'], 2), 'y': _list(d['y'], 3), 'run': last, 'streak': streak,
            'fit': [round(float(b), 5), round(float(a), 5)], 'corr': round(float(d['x'].corr(d['y'])), 4),
            'lim': [lim(d['x'], 5, 5), lim(d['y'], 2, 2)]}


def us(now_utc=None) -> dict:
    import yfinance as yf

    raw = yf.download(['QQQ', 'SPY'], start=US_START, auto_adjust=False, progress=False, threads=False)
    if raw is None or raw.empty:
        raise RuntimeError('야후 일봉을 받지 못했습니다')
    df = finished(raw['Close'], now_utc)
    df = us_gap.fill(df, adjusted=False, label='공포탐욕 추가')
    items = {k: view(df[k], US_MONTHS, True) for k in ('QQQ', 'SPY')}
    return {'asof': items['SPY']['d'][-1], 'items': items}


def kr(sb) -> dict:
    import pandas as pd

    ser = lambda rows, col, div=1: pd.Series({pd.Timestamp(r['base_date']): float(r[col]) / div for r in rows if r[col] is not None}).sort_index()
    fg = fetch_all_pages(sb.table('fear_greed_daily').select('base_date,kospi,kosdaq').order('base_date'))
    fl = fetch_all_pages(sb.table('market_investor_flow').select('base_date,kospi_indi').order('base_date'))
    items = {k: view(ser(fg, k), KR_MONTHS, False) for k in ('kospi', 'kosdaq')}
    return {'asof': items['kospi']['d'][-1], 'items': items, 'cap': capitulation(ser(fg, 'kospi'), ser(fl, 'kospi_indi', 1e6))}


def run(which: str, dry: bool = False) -> dict:
    sb = get_supabase_client()
    p = us() if which == 'us' else kr(sb)
    if not dry:
        sb.table(TABLE).upsert({'kind': KINDS[which], 'base_date': p['asof'], 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KINDS[which], (datetime.fromisoformat(p['asof']) - timedelta(days=KEEP_DAYS)).date().isoformat())
    log.info(f"[공포탐욕 추가] {which} {p['asof']} 저장{' 안 함(dry)' if dry else ''}")
    return {'date': p['asof'], 'payload': p}


if __name__ == '__main__':
    r = run(sys.argv[1], '--dry' in sys.argv)
    print(r['date'], {k: (len(v['d']), v['p'][-1], v['imp'][-1], v['sell'][-1], v['buy'][-1], v.get('sma', [None])[-1], v.get('gap', [None])[-1]) for k, v in r['payload']['items'].items()},
          {k: v for k, v in r['payload'].get('cap', {}).items() if k not in 'dxy'})
