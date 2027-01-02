"""자산배분 · 시장 점검 · 경기(미국) — 원본 식 그대로인지"""
import numpy as np
import pandas as pd
import pytest

import alloc_backtest as B
import collect_alloc as A
import collect_cycle_us as Y
import collect_market_check as M


def days(n, end='2026-11-30'):
    return pd.bdate_range(end=end, periods=n)


def ramp(ix, r):
    """하루 r씩 오르는 값"""
    return pd.Series(100 * (1 + r) ** np.arange(len(ix)), index=ix)


def test_whole_puts_the_gap_on_the_biggest():
    assert A.whole({'a': 32.5, 'b': 32.5, 'c': 10, 'd': 10, 'e': 10, 'f': 5}) == {'a': 33, 'b': 32, 'c': 10, 'd': 10, 'e': 10, 'f': 5}
    # IRP: 고정 30 + 변동 65 = 95 → 남는 5가 가장 큰 종목으로
    got = A.whole(A.fixed(A.IRP_FIX, ['148070.KS', '302190.KS', A.SHORT], 65))
    assert sum(got.values()) == 100 and got['148070.KS'] == 26 and got['302190.KS'] == 22


def test_safe_pick_needs_to_beat_cash():
    row = pd.Series({'x': .03, 'y': .01, A.SHORT: .02})
    assert A.beat(row, ['x', 'y', A.SHORT], 3, .02, 'BIL') == ['x']
    assert A.beat(row, ['y', A.SHORT], 2, .02, 'BIL') == ['BIL']
    assert A.beat_kr(row, ['x', 'y', A.SHORT], 2, .02) == ['x', A.SHORT]        # 하나뿐이면 단기자금을 채운다
    assert A.beat_kr(row, ['x', 'y', A.SHORT], 1, .02) == ['x']


def test_accelerating_dual_goes_to_bonds_when_both_fall():
    ix = days(200)
    px = pd.DataFrame({'SPY': ramp(ix, -.001), 'SCZ': ramp(ix, -.002), 'TLT': ramp(ix, .0005), 'TIP': ramp(ix, .0002)})
    assert A._acc(px, ['SPY', 'SCZ'], ['TLT', 'TIP']) == (False, {'TLT': 100})
    px['SCZ'] = ramp(ix, .001)
    assert A._acc(px, ['SPY', 'SCZ'], ['TLT', 'TIP']) == (True, {'SCZ': 100})


def test_dual_replaces_weak_bonds_with_cash():
    ix = days(300)
    px = pd.DataFrame({t: ramp(ix, -.001) for t in ['SPY', 'EFA', *A.DUAL_SAFE]})
    px['BIL'], px['TLT'] = ramp(ix, .0001), ramp(ix, .001)
    on, w = A._dual(px, ['SPY', 'EFA'], A.DUAL_SAFE, 'BIL')
    assert on is False and w == pytest.approx({'TLT': 100 / 3, 'BIL': 200 / 3})


def test_srs_uses_the_ten_months_before_this_one():
    ix = days(320)
    px = pd.DataFrame({t: ramp(ix, .0001 * (i + 1)) for i, t in enumerate(A.SRS)})
    px['SPY'] = ramp(ix, .001)
    assert A.s_srs(px)[0] and set(A.s_srs(px)[1]) == {'XLF', 'XLK', 'XLU'}
    px['SPY'] = ramp(ix, -.001)
    assert A.s_srs(px) == (False, {A.CASH: 100})


def noisy(ix, names, seed=3):
    rng = np.random.default_rng(seed)
    return pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(.0002, .011, (len(ix), len(names))), axis=0)), index=ix, columns=list(names))


def ends(px):
    return px.groupby([px.index.year, px.index.month]).tail(1)


def test_stats_like_the_original():
    r = B.stats([['2025-01-31', [], -10.0], ['2025-02-28', [], 5.0], ['2025-03-31', [], None], ['2025-07-31', [], -20.0]])
    c = .9 * 1.05 * .8
    assert r['mdd'] == -20.0 and r['cagr'] == round((c ** (365.25 / 181) - 1) * 100, 2)     # 첫 달 −10%는 꼭대기 앞이라 낙폭이 아니다


def test_same_month_strategies_book_the_month_of_the_signal():
    ix = days(1300)
    px = noisy(ix, ['SPY', 'SCZ', 'TLT', 'TIP'])
    r, m = B.acc(px, 'acc', ['SPY', 'SCZ'], ['TLT', 'TIP']), ends(px)
    assert r['same'] and len(r['rows']) == 36 and r['rows'][-1][0] == '2026-11-30'
    for d, (t,), v in r['rows']:
        i = m.index.get_loc(pd.Timestamp(d))
        assert v == round((m[t].iloc[i] / m[t].iloc[i - 1] - 1) * 100, 2)                    # 고른 그달
        assert (t in ('SPY', 'SCZ'), {t: 100}) == A._acc(px.loc[:d], ['SPY', 'SCZ'], ['TLT', 'TIP'])
    px = noisy(ix, ['SPY', 'EFA', *A.DUAL_SAFE, 'BIL'], 5)
    r, m = B.dual(px, 'dual', ['SPY', 'EFA'], A.DUAL_SAFE, 'BIL'), ends(px)
    assert r['same'] and len(r['rows']) == 24
    for d, names, v in r['rows']:
        w = A._dual(px.loc[:d], ['SPY', 'EFA'], A.DUAL_SAFE, 'BIL')[1]
        i = m.index.get_loc(pd.Timestamp(d))
        assert set(names) == set(w) and v == pytest.approx(sum((m[t].iloc[i] / m[t].iloc[i - 1] - 1) * k for t, k in w.items()), abs=.006)


def test_next_month_strategies_and_the_last_day_floor():
    ix = days(2700)
    px = noisy(ix, A.HAA)
    r, m = B.haa(px, A.HAA, A.HAA_SAFE), px.resample('ME').last()
    M = A.mom(m, (1, 3, 6, 12))
    assert not r['same'] and len(r['rows']) == 107 and r['rows'][-1][0] == '2026-11-30'
    for d, names, v, tip in r['rows']:
        i = m.index.get_loc(pd.Timestamp(d)) - 1
        row = M.iloc[i]
        want = A.top(row, 4) if row['TIP'] > 0 else A.beat(row, A.HAA_SAFE, 3, M['BIL'].iloc[-1], 'BIL')
        assert names == want and tip == round(row['TIP'] * 100, 2)
        assert v == pytest.approx(sum(m[t].iloc[i + 1] / m[t].iloc[i] - 1 for t in names) / len(names) * 100, abs=.006)


def test_mix2_leaves_out_what_the_original_did_not_download():
    ix = days(2700)
    px = noisy(ix, sorted({*A.MIX2, *A.MIX2_FIX}), 7)
    r, m = B.mix2(px, A.MIX2, A.MIX2_SAFE, A.MIX2_FIX), px.resample('ME').last()
    assert r['same'] and len(r['rows']) == 108
    d, w, v = r['rows'][-1]
    i = m.index.get_loc(pd.Timestamp(d))
    assert sum(k for _, k in w) == pytest.approx(100, abs=.05) and {'SPY', 'GLD', 'PDBC'} <= {t for t, _ in w}
    assert v == pytest.approx(sum((m[t].iloc[i] / m[t].iloc[i - 1] - 1) * k for t, k in w if t in A.MIX2), abs=.02)


def test_kr_fixed_weights_are_whole():
    ix = days(1300)
    px = noisy(ix, sorted({*B.IRP, *A.IRP_SAFE, 'TIP', 'QQQ'}), 9)
    r = B.fixed_kr(px, 'irp', B.IRP, A.IRP_SAFE, B.IRP_FIX, A.SHORT, A.whole, ('TIP', 'QQQ'))
    assert len(r['rows']) == 23 and all(sum(k for _, k in w) == 100 and all(k == int(k) for _, k in w) for _, w, _ in r['rows'])
    assert {len(set(t for t, _ in w) - set(B.IRP_FIX)) for _, w, _ in r['rows']} <= {0, 1, 2, 3, 4}


def test_top2_past_lags_the_score_by_a_month():
    ix = days(2600)
    etf, st = noisy(ix, B.TOP2_ETF, 11), noisy(ix, ['A', 'B', 'C', 'D'], 13).resample('ME').last()
    r = B.top2(etf, st)
    assert len(r['rows']) == 12 and r['rows'][-1][0] == '2026-10' and r['line']['spy'][0] == 1 and len(r['line']['m']) == len(r['line']['v'])
    sc = ((st / st.shift(12) - 1) * 4 + (st / st.shift(6) - 1) * 3 + (st / st.shift(3) - 1) * 2)
    for m, names, _ in r['rows']:
        best = sc.loc[:m].iloc[-2].nlargest(2).index.tolist()                                # 그달이 아니라 앞달 점수
        assert names == [*best, 'SPY', 'IAU', 'BIL'] or names == ['PSQ', 'IAU', 'BIL', *best] or names == ['QQQ', 'SPY', 'IAU', 'BIL']


def test_top2_weights_by_state():
    ix = days(300)
    st = pd.DataFrame({t: ramp(ix, r) for t, r in (('X', .004), ('Y', .003), ('Z', .001))})
    up, dn = ramp(ix, .001), ramp(ix, -.001)
    r = A.top2(pd.DataFrame({'QQQ': up, 'SPMO': up}), st)
    assert r['on'] is True and dict(r['w']) == {'X': 35, 'Y': 35, 'SPY': 10, 'IAU': 10, 'BIL': 10}
    assert dict(A.top2(pd.DataFrame({'QQQ': up, 'SPMO': dn}), st)['w']) == {'QQQ': 70, 'SPY': 10, 'IAU': 10, 'BIL': 10}
    assert dict(A.top2(pd.DataFrame({'QQQ': dn, 'SPMO': up}), st)['w']) == {'PSQ': 50, 'X': 15, 'Y': 15, 'IAU': 10, 'BIL': 10}


def _heat_px(n=700):
    ix = days(n)
    px = pd.DataFrame({t: ramp(ix, r) for t, r in zip(M.HEAT, (.001, .0012, .0005, 0, .0002, .0001, .00015))})
    px['HYG'] *= 1 + .01 * np.sin(np.arange(n) / 9)
    return px


def test_heat_keeps_every_day_and_starts_at_100():
    px = _heat_px()
    h = M.heat(px)
    assert len(h['d']) == len(h['heat']) == len(h['spy']) == 700 and h['spy'][0] == h['qqq'][0] == 100
    assert h['heat'][0] == 0 and h['heat'][-1] >= 2.5 and h['trend'] and h['gap'] == []


def test_heat_breaks_like_the_original_on_a_vix_only_day():
    px = _heat_px()
    px.iloc[-30, [i for i, t in enumerate(M.HEAT) if t != '^VIX']] = np.nan
    h = M.heat(px)
    assert h['heat'][-31] >= 2.5 and set(h['heat'][-30:]) == {0} and not h['trend']
    assert h['gap'] == [px.index[-30].strftime('%Y-%m-%d')] and set(h['parts'].values()) == {None} and h['spy'][-30] is None


def test_heat_shock_fills_the_empty_day_with_the_day_before():
    px = _heat_px()
    px.iloc[-3, [i for i, t in enumerate(M.HEAT) if t != '^VIX']] = np.nan
    px.iloc[-1, M.HEAT.index('HYG')] *= .97
    h = M.heat(px)
    assert h['on'] and h['shock'][-1] == h['d'][-1] and h['cr5'] < -2


def test_heat_refuses_a_missing_ticker():
    px = _heat_px()
    px['LQD'] = np.nan
    with pytest.raises(RuntimeError):
        M.heat(px)


def test_semi_levels():
    f = M.level
    assert [f(75, 1, 1, 0, 0), f(75, -1, 1, 0, 0), f(65, -1, -1, 0, 0), f(55, -1, 0, 0, 0), f(55, 0, 0, 0, 0)] == ['strong', 'peak', 'normal', 'careful', 'neutral']
    assert [f(40, 0, -1, 0, 0), f(40, 0, 1, 0, 0), f(20, -1, 0, 0, 0), f(20, 0, 0, 0, 0)] == ['risk', 'weak_up', 'dump', 'dump_up']
    assert [f(80, 1, 1, 1, 0), f(80, 1, 1, 1, 1), f(float('nan'), 0, 0, 0, 0)] == ['fade1', 'fade2', 'none']
    nan = float('nan')
    assert [f(x, nan, nan, 0, 0) for x in (75, 65, 55, 40, 20)] == ['normal', 'normal', 'neutral', 'weak_up', 'neutral']   # 기울기가 아직 없는 첫 며칠도 원본처럼


def test_semi_carries_everything_the_original_shows():
    ix = pd.bdate_range('2024-01-01', periods=400)
    rng = np.random.default_rng(3)
    p = pd.DataFrame({f'T{i}': 100 * np.exp(np.cumsum(rng.normal(.0005, .02, 400))) for i in range(12)}, index=ix)
    p['FLAT'] = 50.
    r = M.semi(p)
    n = len(r['d'])
    assert n == 400 and all(len(x) == n for x in (r['idx'], r['day'], r['score'], r['sl5'], r['sl10'], *r['ma'].values())) and list(r['ma']) == ['20', '60', '200']
    assert [c[0] for c in r['cnt']] == ['1달', '2달', '3달', '6달'] and all(c[1] + c[2] + c[3] == c[4] == 13 and c[3] >= 1 for c in r['cnt'])        # 보합도 센다
    assert len(r['now']) == 12 and r['now'][:3] == [r['ma'][k][-1] for k in ('20', '60', '200')] and r['now'][4:6] == [r['day'][-1], r['score'][-1]] and r['now'][8:10] == [r['sl5'][-1], r['sl10'][-1]]
    assert len(r['recent']) == 30 and r['recent'][-1][0] == r['d'][-1] and len(r['recent'][0]) == 13 and r['recent'][-1][5] == r['score'][-1]
    assert r['recent'][-1][12] == r['lv'] and r['recent'][-1][10:12] == r['div'] and set(r['strong']) <= set(r['d'])


def test_floor_needs_a_jump_from_below():
    ix = days(41)
    up = np.array([.3] * 25 + [.95] * 15)
    c = pd.DataFrame({i: 100 * np.cumprod(np.r_[1, np.where((i / 20) < up, 1.01, .99)]) for i in range(20)}, index=ix)
    r = M.floor_check(c, 15, ('2026-11-27', 3.4))
    assert r['n'] == 20 and r['z'] > .615 and r['vix_ok'] and r['hy_ok']
    assert r['zbt'] is (r['low'] < .4)
    assert len(r['d']) == len(r['s']) == 32 and r['s'][-1] == r['z'] and min(r['s'][-10:-1]) == r['low']      # 그림 = 열흘이 찬 날부터(41일 − 9)
    assert r['spx'] is None and M.floor_check(c, 15, ('2026-11-27', 3.4), 6800.126)['spx'] == 6800.13
    c.iloc[5, 0] = np.nan
    assert M.floor_check(c, 21, ('2026-11-27', 3.6))['n'] == 19


def test_coppock_counts_this_month_twice_like_the_original():
    ix = pd.bdate_range('2020-01-01', '2026-11-18')
    s = ramp(ix, .0005)
    r = M.coppock(s)
    m = s.resample('ME').last()
    m.loc[ix[-1]] = s.iloc[-1]
    m = m.sort_index()
    assert r['fast']['m'][-1] == '2026-11' and len(r['fast']['m']) == 83
    assert r['fast']['cop'][-1] == pytest.approx((m.pct_change(4) * 100 + m.pct_change(6) * 100).rolling(3).mean().iloc[-1], abs=.01)


def test_presidential_cycle():
    assert [Y.cycle_year(y) for y in (1961, 2021, 2024, 2025, 2026)] == [1, 1, 4, 1, 2]
    ix = pd.bdate_range('2023-01-02', '2026-06-30')
    r = Y.term(ramp(ix, .0003))
    assert r['year'] == 2026 and r['k'] == 2 and [x['n'] for x in r['cyc']] == [1, 0, 1, 1]      # 2026년은 아직 200일이 안 된다
    assert r['cyc'][0]['c'][0] == 0 and len(r['cyc'][0]['c']) == 252 and r['cyc'][1]['c'] == []


def test_semi_cycle_reweights_what_is_missing():
    ix = pd.date_range('2005-01-31', periods=120, freq='ME')
    rng = np.random.default_rng(1)
    walk = lambda: pd.Series(100 * np.exp(np.cumsum(rng.normal(0, .03, 120))), index=ix)
    f = pd.DataFrame({'orders': walk(), 'indpro': walk(), 'hy': np.nan})
    q = pd.DataFrame({k: walk() for k in ('sox', 'copper', 'krw', 'hynix')})
    f.loc[ix[-30:], 'hy'] = 3.5
    r = Y.semi(f, q)
    assert r['z'][2][2] is None and all(v is None or 20 <= v <= 80 for v in r['semi']) and r['m'][-1] == '2014-12'
    assert [len(r['last24']), len(r['last12'])] == [24, 12] and r['last24'][-1][:3] == ['2014-12', *(round(v, 2) for v in r['last12'][-1][1:3])] and len(r['last12'][0]) == 9       # 달 + 여덟 칸
    hyn = q['hynix']
    assert r['last12'][-1][3:] == [round(float(v), 6) for v in (hyn.iloc[-1], q['sox'].iloc[-1], q['copper'].iloc[-1], q['krw'].iloc[-1], hyn.iloc[-1] / hyn[r['m'][0]].iloc[0] * 100, (hyn.iloc[-1] / hyn.iloc[-13] - 1) * 100)]
    got = dict(r['parts']['got'])
    assert [len(got['fred']), len(got['px']), len(r['parts']['raw']), len(r['parts']['z'])] == [5] * 4 and [len(got['fred'][0]), len(got['px'][0])] == [4, 5]
    assert got['fred'][-1][3] == 3.5 and got['px'][-1][0] == '2014-12'


def test_ppi_change():
    s = pd.Series([100, 102.], index=pd.to_datetime(['2026-10-01', '2026-11-01']))
    r = Y.ppi({'WPU1176': s})
    assert r == [{'c': 'WPU1176', 'n': '1차 전지', 'm': '2026-11', 'p': '2026-10', 'v': 102.0, 'pv': 100.0, 'ch': 2.0, 'from': '2026-10', 's': [100.0, 102.0]}]
