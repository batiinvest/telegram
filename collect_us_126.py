"""미국 126일 보유 전략(MODEL C + 52주 신고가 / Rotation_B) → market_snapshot(kind='us_126')

[원본] 태린이아빠 코랩 코드 '미국 52주 신고가 전략 참고 할만한 전략(매매횟수가 적음)'. '미국 52주' 화면의 개선 전략(collect_us_52w.py)과는 다른 전략이다.
  · 종목 = SPY(기준) + 업종 ETF 54개(52주 전략의 57개에서 BUG · ARKG · GNOM을 뺀 것). 야후 수정 종가 6년, SPY 거래일에 맞추고 빈 칸은 사흘까지 앞 값.
    값이 257일 넘게 있는 것만.
  · 시장 판정(MODEL C) FULL_ON = AH52 ≥ 자기 지난 252거래일의 60% 자리 그리고 120일선 위 비율 ≥ 60%.
      AH52 = ETF마다 '종가 ÷ 최근 252거래일 최고 종가'를 구해 낸 평균.
  · 새로 사는 것: FULL_ON이면 6개월 SPY 대비 강도 상위 20 가운데 종가가 직전 252거래일 최고를 넘은 것(강도 순).
      아니면 Rotation_B = 5일 수익이 SPY보다 높고, 20일 강도 순위가 10거래일 전보다 10계단 넘게 오르고, 직전 20일 최고를 넘은 것
      (개선폭 → 5일 강도 → 지금 순위 순).
  · 산 것은 126거래일을 그대로 들고 간다(시장 판정이 바뀌어도). 최대 4종목, 종목당 min(25%, 남은 현금), 같은 묶음(광산 · 클린에너지)은 하나만.
      전날 종가 신호 → 다음 거래일부터 수익, 편도 0.1% × 회전율.
  · 성과는 시장 판정이 처음 나온 날부터 SPY와 견준다.
[저장] 하루 한 줄, 지난 줄은 5일만. 매일 07:30 · 08:40(collect_us_52w 다음).

실행: python3 collect_us_126.py [--dry]
"""
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

import us_gap
from collect_us_52w import ETFS as ETFS_57, GROUP_MAP, NY_CLOSE
from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'us_126', 5
ETFS = {t: n for t, n in ETFS_57.items() if t not in ('BUG', 'ARKG', 'GNOM')}
BENCH = 'SPY'
RS, HIGH, TOP, HOLD, MA = 126, 252, 20, 126, 120
BREADTH, Q_WIN, Q = .60, 252, .60
R5, R20, R_LOOK, R_UP, R_BRK = 5, 20, 10, 10, 20
MAX_N, MAX_W, COST, EPS = 4, .25, .001, 1e-10
FIRST = Q_WIN + HIGH - 1
RECENT_TRADES = 30


def _num(v, nd=2):
    return None if v is None or v != v or v in (float('inf'), float('-inf')) else round(float(v), nd)


def fetch_prices(now_utc=None):
    import pandas as pd
    import yfinance as yf

    raw = yf.download(list(ETFS), period='6y', interval='1d', auto_adjust=True, progress=False, threads=False, group_by='column')
    if raw is None or raw.empty:
        raise RuntimeError('야후 일봉을 받지 못했습니다')
    px = raw['Close'].sort_index().dropna(how='all')
    px.index = pd.DatetimeIndex(px.index).tz_localize(None).normalize()
    ny = (now_utc or datetime.now(timezone.utc)).astimezone(ZoneInfo('America/New_York'))
    if px.index[-1].date() == ny.date() and (ny.hour, ny.minute) < NY_CLOSE:
        px = px.iloc[:-1]
    return us_gap.fill(px, label='미국126일 시세')


def stats(c) -> dict:
    """원본 calc_stats — CAGR · 최대 낙폭 · Sharpe · Sortino · Calmar · 배수."""
    import numpy as np

    r = c.pct_change().dropna()
    cagr = (c.iloc[-1] / c.iloc[0]) ** (365.25 / (c.index[-1] - c.index[0]).days) - 1
    mdd, down = (c / c.cummax() - 1).min(), r[r < 0].std()
    return {'cagr': _num(cagr * 100), 'mdd': _num(mdd * 100), 'sharpe': _num(np.sqrt(252) * r.mean() / r.std()),
            'sortino': _num(np.sqrt(252) * r.mean() / down) if down > 0 else None, 'calmar': _num(cagr / abs(mdd)) if mdd < 0 else None,
            'mult': _num(c.iloc[-1] / c.iloc[0])}


def compute(prices) -> dict:
    import numpy as np
    import pandas as pd

    dates = prices[BENCH].dropna().index
    prices = prices.reindex(dates).ffill(limit=3)
    cols = [t for t in ETFS if t != BENCH and t in prices.columns and prices[t].notna().sum() >= HIGH + 5]
    px, spy = prices[cols], prices[BENCH]
    ret = px.pct_change(fill_method=None)
    rel = px.div(spy, axis=0)
    rs = rel / rel.shift(RS) - 1
    high = px.shift(1).rolling(HIGH, min_periods=HIGH).max()
    brk = px > high
    ah = (px / px.rolling(HIGH, min_periods=HIGH).max()).mean(axis=1)
    cut = ah.rolling(Q_WIN, min_periods=Q_WIN).quantile(Q)
    wide = px.gt(px.rolling(MA, min_periods=MA).mean()).mean(axis=1)
    valid = ah.notna() & cut.notna() & wide.notna()
    full = valid & (ah >= cut) & (wide >= BREADTH)
    vs = lambda n: (px / px.shift(n) - 1).sub(spy / spy.shift(n) - 1, axis=0)
    rs5, rank20 = vs(R5), vs(R20).rank(axis=1, ascending=False, method='min')
    gain = rank20.shift(R_LOOK) - rank20
    high20 = px.shift(1).rolling(R_BRK, min_periods=R_BRK).max()
    brk20 = px > high20
    rot = (rs5 > 0) & (gain >= R_UP) & brk20

    P, RET, RS_, BRK, ROT, GAIN, RS5, RANK = (x.to_numpy() for x in (px, ret.fillna(0.), rs, brk, rot, gain, rs5, rank20))
    FULL, VALID = full.to_numpy(), valid.to_numpy()

    def ranks(s):                                             # {종목 자리: 6개월 강도 순위}
        x = pd.Series(RS_[s], index=range(len(cols))).dropna().sort_values(ascending=False)
        return {j: k for k, j in enumerate(x.index, 1)}

    def wanted(s, skip=()):                                   # 그날 종가로 살 후보(순서대로)와 어느 쪽 신호인지
        if FULL[s]:
            rk = ranks(s)
            return [j for j, k in rk.items() if k <= TOP and j not in skip and BRK[s, j]], '52W'
        nan = lambda v, d: d if v != v else v
        c = [j for j in range(len(cols)) if j not in skip and ROT[s, j]]
        return sorted(c, key=lambda j: (-nan(GAIN[s, j], -999), -nan(RS5[s, j], -999), nan(RANK[s, j], 999))), 'ROT'

    n = len(dates)
    eq, turn, w, pos = np.ones(n), np.zeros(n), np.zeros(len(cols)), {}
    trades, held_n, invested = [], np.zeros(n), np.zeros(n)
    day = lambda i: dates[i].date().isoformat()
    for i in range(1, n):
        s, base = i - 1, eq[i - 1]
        if s >= FIRST and VALID[s]:
            old = w.copy()
            sold = [j for j in np.flatnonzero(w > EPS) if s - pos[j]['i'] >= HOLD]
            for j in sold:
                m = pos.pop(j)
                g = P[s, j] / m['p'] - 1
                trades.append({'d': day(s), 't': cols[j], 'a': 'SELL', 'o': m['o'], 'p': _num(P[s, j]), 'net': _num((g - 2 * COST) * 100, 4), 'days': int(s - m['i'])})
                w[j] = 0.
            left = list(np.flatnonzero(w > EPS))
            cand, origin = wanted(s, {*left, *sold})
            groups, slots = {GROUP_MAP[cols[j]] for j in left}, MAX_N - len(left)
            for j in cand:
                if slots <= 0:
                    break
                if GROUP_MAP[cols[j]] in groups:
                    continue
                buy = min(MAX_W, max(0., 1. - float(w.sum())))
                if buy <= EPS:
                    break
                if P[s, j] != P[s, j]:
                    continue
                w[j], pos[j] = buy, {'o': origin, 'i': s, 'p': float(P[s, j])}
                groups.add(GROUP_MAP[cols[j]])
                slots -= 1
                trades.append({'d': day(s), 't': cols[j], 'a': 'BUY', 'o': origin, 'p': _num(P[s, j]), 'w': _num(buy * 100, 1)})
            turn[i] = np.abs(w - old).sum()
            base *= max(0., 1. - COST * turn[i])
        mult = max(0., 1. - float(w.sum())) + float((w * (1 + RET[i])).sum())
        eq[i] = base * mult
        w = w * (1 + RET[i]) / mult
        held_n[i], invested[i] = (w > EPS).sum(), w[w > EPS].sum()

    if not VALID.any():
        raise RuntimeError('시장 판정을 낼 만큼 자료가 길지 않습니다')
    st = int(np.argmax(VALID))
    live = lambda c: c.iloc[st:] / c.iloc[st]
    mine, ref = live(pd.Series(eq, index=dates)), live((1 + spy.pct_change(fill_method=None).fillna(0.)).cumprod())
    year = lambda c: (1 + c.pct_change().fillna(0.)).groupby(c.index.year).prod() - 1
    y1, y2 = year(mine), year(ref)

    z = n - 1
    rk = ranks(z)
    hold = [{'t': cols[j], 'n': ETFS[cols[j]], 'w': _num(w[j] * 100), 'o': pos[j]['o'], 'd': day(pos[j]['i']), 'p': _num(pos[j]['p']), 'c': _num(P[z, j]),
             'r': _num((P[z, j] / pos[j]['p'] - 1) * 100), 'days': int(z - pos[j]['i']), 'left': int(max(0, HOLD - (z - pos[j]['i'])))}
            for j in sorted(np.flatnonzero(w > EPS), key=lambda j: -w[j])]

    def fact(j):
        f = {'t': cols[j], 'n': ETFS[cols[j]], 'c': _num(P[z, j])}
        return f | ({'rs': _num(RS_[z, j] * 100), 'rk': rk.get(j), 'gap': _num((P[z, j] / high.iloc[z, j] - 1) * 100)} if FULL[z] else
                    {'rs5': _num(RS5[z, j] * 100), 'rk': _num(RANK[z, j], 0), 'up': _num(GAIN[z, j], 0), 'gap': _num((P[z, j] / high20.iloc[z, j] - 1) * 100)})

    cand, origin = wanted(z)
    fresh, groups = [], set()
    for j in cand:
        if len(fresh) < MAX_N and GROUP_MAP[cols[j]] not in groups:
            fresh.append(j)
            groups.add(GROUP_MAP[cols[j]])
    need = (lambda j: (P[z, j], high.iloc[z, j], RS_[z, j])) if FULL[z] else (lambda j: (P[z, j], high20.iloc[z, j], RS5[z, j], RANK[z, j], GAIN[z, j]))
    pool = []
    for j in range(len(cols)):
        if w[j] > EPS or any(v != v for v in need(j)):
            continue
        ok = [rk.get(j, 999) <= TOP, bool(BRK[z, j])] if FULL[z] else [bool(RS5[z, j] > 0), bool(GAIN[z, j] >= R_UP), bool(brk20.iloc[z, j])]
        gap = P[z, j] / (high if FULL[z] else high20).iloc[z, j] - 1
        order = (-all(ok), -sum(ok), rk.get(j, 999), -gap) if FULL[z] else (-all(ok), -sum(ok), -GAIN[z, j], -RS5[z, j], -gap, RANK[z, j])
        pool.append((order, {**fact(j), 'ok': [bool(x) for x in ok]}))
    pool = [x for _, x in sorted(pool, key=lambda t: t[0])[:10]]

    done = [t for t in trades if t['a'] == 'SELL' and t['o'] == 'ROT' and t['net'] is not None]
    r = pd.Series([t['net'] for t in done], dtype=float)
    loss = -r[r < 0].sum() if len(r) else 0
    reg = full.iloc[st:]
    return {
        'asof': day(z), 'start': day(st), 'n': len(cols),
        'now': {'full': bool(FULL[z]), 'ah': _num(ah.iloc[-1], 4), 'cut': _num(cut.iloc[-1], 4), 'wide': _num(wide.iloc[-1] * 100)},
        'perf': {'mine': {**stats(mine), 'inv': _num(invested[st:].mean() * 100), 'hold': _num(held_n[st:].mean()), 'turn': _num(turn[st:].sum())}, 'spy': stats(ref)},
        'rot': {'n': len(r), 'avg': _num(r.mean()), 'med': _num(r.median()), 'win': _num((r > 0).mean() * 100), 'pf': _num(r[r > 0].sum() / loss) if loss > 0 else None,
                'days': _num(np.mean([t['days'] for t in done]), 1), 'worst': _num(r.min()), 'best': _num(r.max())} if len(r) else {'n': 0},
        'years': [[int(y), _num(y1[y] * 100), _num(y2[y] * 100)] for y in y1.index],
        'regime': {'full': int(reg.sum()), 'rot': int((~reg).sum())},
        'hold': hold, 'fresh': {'o': origin, 'items': [{**fact(j), 'w': min(MAX_W, 1 / MAX_N) * 100} for j in fresh]}, 'pool': pool,
        'trades': trades[-RECENT_TRADES:],
        'curve': {'d': [d.date().isoformat() for d in mine.index], 'mine': [_num(v, 4) for v in mine], 'spy': [_num(v, 4) for v in ref],
                  'ah': [_num(v, 4) for v in ah.iloc[st:]], 'cut': [_num(v, 4) for v in cut.iloc[st:]], 'wide': [_num(v * 100, 1) for v in wide.iloc[st:]]},
    }


def run(dry: bool = False) -> dict:
    p = compute(fetch_prices())
    if p['n'] < 45:
        raise RuntimeError(f"야후 시세가 {p['n']}개 ETF만 왔습니다")
    if not dry:
        sb = get_supabase_client()
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': p['asof'], 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (datetime.fromisoformat(p['asof']) - timedelta(days=KEEP_DAYS)).date().isoformat())
    log.info(f"[미국126일] {p['asof']} {'FULL_ON' if p['now']['full'] else 'Rotation_B'} · {p['perf']['mine']['mult']}배(SPY {p['perf']['spy']['mult']}) · 보유 {len(p['hold'])}")
    return {'date': p['asof'], 'payload': p}


if __name__ == '__main__':
    r = run('--dry' in sys.argv)['payload']
    print({k: r[k] for k in ('asof', 'start', 'now', 'perf', 'rot', 'years', 'regime', 'hold', 'fresh')})
