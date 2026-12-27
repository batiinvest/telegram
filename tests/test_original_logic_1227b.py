"""꾸준히 오른 종목(stock_momentum) · 코스닥 업종 상관관계(kosdaq_corr) — 식이 원본에서 벗어나지 않게. 자료 없이 돈다."""
import math
import random
import statistics

import close_history
import kosdaq_corr as kc
import stock_momentum as sm
from collect_sector_market import WI26


def _days(n):
    from datetime import date, timedelta
    d0 = date(2025, 1, 1)
    return [(d0 + timedelta(days=i)).strftime('%Y%m%d') for i in range(n)]


def _walk(days, seed, drift):
    r, p, out = random.Random(seed), 10000.0, {}
    for d in days:
        p *= 1 + drift + r.gauss(0, 0.02)
        out[d] = p
    return out


def test_momentum_matches_plain_formula():
    """창 63 · 126 · 252행의 하루 수익률 평균 ÷ 표본 표준편차, 셋의 평균"""
    days = _days(261)
    closes = {f'{i:06d}': _walk(days, i, (i - 15) / 10000) for i in range(30)}
    out_days, table, scores = sm.rank(closes, days)
    assert out_days == days[-10:] and all(len(t) == 20 for t in table)

    def plain(v, end):
        s = 0
        for w in (63, 126, 252):
            p = [v[d] for d in days[end - w:end]]
            r = [b / a - 1 for a, b in zip(p, p[1:])]
            s += statistics.mean(r) / statistics.stdev(r)
        return s / 3
    for i, end in enumerate(range(252, 262)):
        want = sorted(closes, key=lambda c: -plain(closes[c], end))[:20]
        assert table[i] == want
    assert scores[0] == round(plain(closes[table[-1][0]], 261), 4)


def test_momentum_drops_new_listing_and_frozen():
    days = _days(255)
    closes = {'old': _walk(days, 1, 0.001), 'new': {d: p for d, p in _walk(days, 2, 0.01).items() if d > days[10]},
              'flat': {d: 1000.0 for d in days}, 'gap': {d: p for d, p in _walk(days, 3, 0.002).items() if d not in days[100:120]}}
    _, table, _ = sm.rank(closes, days)
    assert all(set(t) == {'old', 'gap'} for t in table)         # 252거래일이 안 된 것과 움직이지 않은 것은 빠지고, 쉬었던 것은 남는다
    assert sm.rank(closes, days[:200]) == ([], [], [])          # 창이 모자라면 비운다


def test_close_history_keeps_enough_for_ten_days():
    assert close_history.KEEP >= max(sm.WINDOWS) + sm.LAST_DAYS - 1


def test_momentum_uses_latest_list_and_official_close(monkeypatch):
    days = _days(262)
    hist = close_history.CloseHistory()
    for i in range(25):
        hist.put(f'{i:06d}', _walk(days, i, 0.0005 * (i % 5)))
    codes, saved = hist.codes(), []
    monkeypatch.setattr(sm, 'save', lambda sb, p, d: saved.append((p, d)))
    lists = {'2025-09-17': {'f': codes[:3]}, '2025-09-18': {'c': codes, 'a': codes[:22], 'f': codes[5:]}}
    t = f'{days[-1][:4]}-{days[-1][4:6]}-{days[-1][6:]}'
    r = sm.run(None, lists, hist, {codes[0]: 1.0}, days, t)     # 공식 종가가 1원으로 무너지면 상위에서 사라진다
    assert saved[0][1] == '2025-09-18' and r['days'][-1] == t and len(r['days']) == 10
    assert codes[0] not in r['top']['c'][-1] and all(len(v[-1]) == 20 for v in r['top'].values())


def test_kosdaq_return_is_float_cap_weighted_and_kosdaq_only():
    closes = {'k1': {'20260101': 100, '20260102': 110}, 'k2': {'20260101': 50, '20260102': 45}, 'p1': {'20260101': 10, '20260102': 20}}
    parts = [('k1', 300.0), ('k2', 100.0), ('p1', 9999.0), ('none', 5.0)]
    got = kc.sector_return(parts, '20260101', closes, {'k1', 'k2'}, '20260101', '20260102')
    assert math.isclose(got, (300 * 0.10 + 100 * -0.10) / 400)
    assert math.isclose(kc.sector_return(parts[2:3], '20260101', closes, None, '20260101', '20260102'), 1.0)
    assert kc.sector_return(parts[2:3], '20260101', closes, {'k1'}, '20260101', '20260102') is None


def test_kosdaq_insurance_uses_whole_market():
    closes = {'p1': {'20260101': 10, '20260102': 11}}
    r = kc.returns({'20260101': {c: [('p1', 1.0)] for c in WI26}}, closes, set(), ['20260101', '20260102'])['20260102']
    assert [v is not None for v in r] == [c == 'WI520' for c in WI26]


def test_kosdaq_corr_window():
    days, rnd = _days(40), random.Random(7)
    base = [rnd.gauss(0, .01) for _ in days]
    ret = {d: [b] * 26 for d, b in zip(days, base)}
    d, c = kc.corr_series(ret)
    assert d == days[29:] and all(math.isclose(x, 1, abs_tol=1e-9) for x in c)
    ret[days[-1]] = [None] * 3 + ret[days[-1]][3:]              # 빈 업종이 셋이면 셈하지 않는다
    assert kc.corr_series(ret)[1][-1] is None
