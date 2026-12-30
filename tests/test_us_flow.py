"""collect_us_flow — 원본 「미장 자체개발 오실레이터」 식과 같은지(판다스 없이 한 줄씩 다시 계산해 견줌) · 빠진 날 · 주식수."""
import math
import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import collect_us_flow as F


def bars(n=400, seed=1, start='2025-05-01'):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, n)))
    hi, lo = c * (1 + rng.uniform(0, 0.03, n)), c * (1 - rng.uniform(0, 0.03, n))
    return pd.DataFrame({'High': hi, 'Low': lo, 'Close': c, 'Volume': rng.integers(1_000_000, 9_000_000, n).astype(float)},
                        index=pd.bdate_range(start, periods=n))


def by_hand(df, shares, prev=None):
    """원본 설명을 그대로 풀어 쓴 계산 — 반복문만 쓴다."""
    h, l, c, v = (df[k].tolist() for k in ('High', 'Low', 'Close', 'Volume'))
    n, flow = len(c), []
    prev = prev or [None] + c[:-1]
    for i in range(n):
        mfm = 0 if h[i] == l[i] else ((c[i] - l[i]) - (h[i] - c[i])) / (h[i] - l[i])
        if i == 0:
            flow.append(None)
            continue
        inter = max(-0.1, min(0.1, c[i] / prev[i] - 1)) / 0.1
        if shares:
            turn = v[i] / shares
        else:
            w = v[max(0, i - 59):i + 1]
            turn = v[i] / (sum(w) / len(w)) if len(w) >= 20 else None
        flow.append(None if turn is None else (0.6 * mfm + 0.4 * inter) * turn * 100)
    f5 = [sum(flow[i - 4:i + 1]) if i >= 4 and None not in flow[i - 4:i + 1] else None for i in range(n)]

    def ema(xs, span):
        a, y, out = 2 / (span + 1), None, []
        for x in xs:
            if x is not None:
                y = x if y is None else a * x + (1 - a) * y
            out.append(y)
        return out

    macd = [None if a is None else a - b for a, b in zip(ema(f5, 12), ema(f5, 26))]
    osc = [None if a is None else a - b for a, b in zip(macd, ema(macd, 10))]
    pct = []
    for i in range(n):
        w = osc[max(0, i - 251):i + 1]
        ok = [x for x in w if x is not None]
        pct.append(sum(x <= osc[i] for x in ok) / len(w) * 100 if len(ok) >= 60 else None)
    return osc, ema(osc, 3), pct


@pytest.mark.parametrize('shares', [5e8, None])
def test_same_as_original_formula(shares):
    df = bars()
    df.iloc[200, :2] = df['Close'].iloc[200]                   # 고가 = 저가인 날 → 하루 안의 압력 0
    df.iloc[300:, :3] *= 1.4                                   # 하루 40% 뛴 날 → ±10%로 자름
    got, want = F.build(df, shares), by_hand(df, shares)
    for col, w in zip(('Osc', 'OscEMA3', 'Pct'), want):
        g = got[col].tolist()
        assert all((x is None and math.isnan(y)) or (x is not None and abs(x - y) < 1e-9) for x, y in zip(w, g)), col


def test_shares_change_size_only():
    a, b = F.build(bars(), 1e8), F.build(bars(), 7e8)
    assert np.allclose(a['Osc'].dropna(), b['Osc'].dropna() * 7)
    assert np.allclose(a['Pct'].dropna(), b['Pct'].dropna())


def frames(dfs):
    px = {c: pd.DataFrame({t: d[c] for t, d in dfs.items()}) for c in ('High', 'Low', 'Close', 'Volume')}
    px['Prev'] = px['Close'].ffill().shift(1)
    return px


def test_new_high_uses_adjusted_close_only_for_nasdaq100():
    a = bars(seed=1)
    a.iloc[-30, 2] = a['Close'].max() * 1.02                   # 한 달 전이 최고 종가, 그 뒤 배당을 빼면 오늘이 최고
    a.iloc[-1, 2] = a['Close'].max() * .999
    a.iloc[:, 0], a.iloc[:, 1] = a.iloc[:, [0, 2]].max(axis=1), a.iloc[:, [1, 2]].min(axis=1)
    px = frames({t: a for t in ('S', 'N', 'SN')})
    px['Adj'] = px['Close'].copy()
    px['Adj'].iloc[:-20] *= .99
    p = F.compute(px, [[t, '', t, '금융', t] for t in ('S', 'N', 'SN')], {})
    assert [(x['nh'], x.get('hs'), x.get('hn')) for x in p['items']] == [(False, None, None), (True, None, 1), (True, None, 1)]


def test_items_and_series():
    a, b, new = bars(seed=1), bars(seed=2), bars(seed=3)
    a.iloc[-1, 2] = a['Close'].max() * 1.01                    # 오늘이 1년 최고 종가
    a.iloc[-1, 0] = a.iloc[-1, 2]
    new.iloc[:-40] = np.nan                                    # 상장 40거래일 — 위치를 낼 수 없다
    uni = [['AAA', '가', 'A Co', '정보기술', 'S'], ['BRK-B', '', 'B Co', '금융', 'SN'], ['NEW', '', 'N Co', '금융', 'N'], ['GONE', '', 'G', '금융', 'S']]
    p = F.compute(frames({'AAA': a, 'BRK-B': b, 'NEW': new}), uni, {'AAA': [1e9, '2026-12-01']})
    assert [x['k'] for x in p['items']] == ['AAA', 'BRK_B'] and p['skipped'] == ['NEW', 'GONE']
    x, y = p['items']
    assert x['nh'] and x['h52'] == 0 and 'rel' not in x and x['n'] == '가'
    assert y['rel'] == 1 and y['n'] == 'B Co' and not y['nh']
    f, g = F.build(b), p['series']['BRK_B']
    assert len(p['dates']) == len(g['p']) == 175 and len(g['o']) == len(g['q']) == 126
    assert y['q'] == round(f['Pct'].iloc[-1], 1) and y['q5'] == round(f['Pct'].iloc[-6], 1)
    assert y['up'] == np.sign(f['Osc'].iloc[-1] - f['Osc'].iloc[-2]) and y['rev'] == (f['Pct'].iloc[-1] <= 25 and y['up'] > 0)
    e = g['e0']                                                # 화면은 첫 값과 오실레이터만으로 EMA3 선을 잇는다
    for o in g['o'][1:]:
        e = (o + e) / 2
    assert abs(e - f['OscEMA3'].iloc[-1]) < abs(f['Osc']).max() * 1e-4


def test_missing_day_uses_filled_close():
    """야후가 하루를 빠뜨리면 그날은 빠지고, 다음 날 '전일 대비'는 채운 종가와 견준다."""
    df = bars()
    day, true_prev = df.index[-3], df['Close'].shift(1)
    hole = df.drop(day)
    got = F.build(hole, 1e9, true_prev)
    osc, _, pct = by_hand(hole, 1e9, [None] + true_prev.reindex(hole.index).tolist()[1:])
    assert day not in got.index and abs(got['Osc'].iloc[-1] - osc[-1]) < 1e-9 and abs(got['Pct'].iloc[-1] - pct[-1]) < 1e-9
    assert abs(F.build(hole, 1e9)['Osc'].iloc[-1] - osc[-1]) > 1e-6      # 채우지 않으면 이틀치 등락이 되어 값이 달라진다


def test_shares_cache(monkeypatch):
    import types

    asked = []

    class T:
        def __init__(self, t):
            asked.append(t)
            self.info = {'A': {'quoteType': 'EQUITY', 'floatShares': 5, 'sharesOutstanding': 9}, 'B': {'quoteType': 'EQUITY', 'sharesOutstanding': 7},
                         'C': {}}.get(t, {'quoteType': 'EQUITY'})

    monkeypatch.setitem(sys.modules, 'yfinance', types.SimpleNamespace(Ticker=T))
    out = F.refresh_shares({'OLD': [3, '2020-01-01'], 'X': [1, '2999-01-01'], 'GONE': [1, '2999-01-01']}, ['OLD', 'X', 'A', 'B', 'C', 'D'], 5)
    assert asked == ['A', 'B', 'C', 'D', 'OLD']                # 모르는 것 먼저, 그다음 오래된 것
    assert out['A'][0] == 5 and out['B'][0] == 7 and 'C' not in out and out['D'][0] is None and out['X'][0] == 1 and 'GONE' not in out
