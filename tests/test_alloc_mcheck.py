"""자산배분 · 시장 점검 · 경기(미국) — 원본 식 그대로인지"""
import numpy as np
import pandas as pd
import pytest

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


def test_gain_is_after_the_signal():
    ix = days(3)
    px = pd.DataFrame({'a': [100, 110, 121.], 'b': [50, 50, 25.]}, index=ix)
    assert A.gain(px, {'a': 50, 'b': 50}, ix[0], ix[2]) == pytest.approx(-14.5)
    assert A.gain(px, {A.CASH: 100}, ix[0], ix[2]) == 0
    px.loc[ix[0], 'a'] = np.nan
    assert A.gain(px, {'a': 100}, ix[0], ix[2]) is None


def test_top2_weights_by_state():
    ix = days(300)
    st = pd.DataFrame({t: ramp(ix, r) for t, r in (('X', .004), ('Y', .003), ('Z', .001))})
    up, dn = ramp(ix, .001), ramp(ix, -.001)
    r = A.top2(pd.DataFrame({'QQQ': up, 'SPMO': up}), st)
    assert r['on'] is True and dict(r['w']) == {'X': 35, 'Y': 35, 'SPY': 10, 'IAU': 10, 'BIL': 10}
    assert dict(A.top2(pd.DataFrame({'QQQ': up, 'SPMO': dn}), st)['w']) == {'QQQ': 70, 'SPY': 10, 'IAU': 10, 'BIL': 10}
    assert dict(A.top2(pd.DataFrame({'QQQ': dn, 'SPMO': up}), st)['w']) == {'PSQ': 50, 'X': 15, 'Y': 15, 'IAU': 10, 'BIL': 10}


def test_semi_levels():
    f = M.level
    assert [f(75, 1, 1, 0, 0), f(75, -1, 1, 0, 0), f(65, -1, -1, 0, 0), f(55, -1, 0, 0, 0), f(55, 0, 0, 0, 0)] == ['strong', 'peak', 'normal', 'careful', 'neutral']
    assert [f(40, 0, -1, 0, 0), f(40, 0, 1, 0, 0), f(20, -1, 0, 0, 0), f(20, 0, 0, 0, 0)] == ['risk', 'weak_up', 'dump', 'dump_up']
    assert [f(80, 1, 1, 1, 0), f(80, 1, 1, 1, 1), f(float('nan'), 0, 0, 0, 0)] == ['fade1', 'fade2', 'none']


def test_floor_needs_a_jump_from_below():
    ix = days(41)
    up = np.array([.3] * 25 + [.95] * 15)
    c = pd.DataFrame({i: 100 * np.cumprod(np.r_[1, np.where((i / 20) < up, 1.01, .99)]) for i in range(20)}, index=ix)
    r = M.floor_check(c, 15, ('2026-11-27', 3.4))
    assert r['n'] == 20 and r['z'] > .615 and r['vix_ok'] and r['hy_ok']
    assert r['zbt'] is (r['low'] < .4)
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


def test_ppi_change():
    s = pd.Series([100, 102.], index=pd.to_datetime(['2026-10-01', '2026-11-01']))
    r = Y.ppi({'WPU1176': s})
    assert r == [{'c': 'WPU1176', 'n': '1차 전지', 'm': '2026-11', 'p': '2026-10', 'v': 102.0, 'ch': 2.0, 'from': '2026-10', 's': [100.0, 102.0]}]
