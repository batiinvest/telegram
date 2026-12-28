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


# ── 눌림 뒤 반등 · 정배열 · 한 주 변동 폭 · 짝 종목 괴리 (stock_tables) ──────────────
import stock_tables as st


def test_week_range_is_this_week_only_and_own_close():
    row = lambda c, d, p, h, l: dict(stock_code=c, base_date=d, price=p, high_price=h, low_price=l)
    rows = [row('A', '2026-12-18', 100, 900, 10),                                    # 지난주
            row('A', '2026-12-21', 100, 110, 95), row('A', '2026-12-23', 104, 120, 100), row('A', '2026-12-24', 100, 105, 98),
            row('B', '2026-12-24', 50, None, None),                                  # 거래 정지
            row('S', '2026-12-22', 1000, 1100, 900), row('S', '2026-12-24', 200, 210, 190)]    # 5대 1 분할
    adj = {'S': {'20261222': 200.0, '20261224': 200.0}}
    v = st.week_range(rows, '2026-12-24', adj.get)
    assert v == {'A': 25.0, 'S': 20.0}                                               # (120 − 95) ÷ 100 · (220 − 180) ÷ 200
    assert st.top_range(['A', 'S', 'B'], v) == [['A', 25.0], ['S', 20.0]]


def test_alignment_counts_days_in_a_row():
    days = _days(300)
    up = {d: 1000.0 * 1.004 ** i for i, d in enumerate(days)}
    dip = {**up, days[-3]: up[days[-3]] * .8}                                        # 사흘 전 하루만 20일선 아래
    px = st.frame({'up': up, 'dip': dip, 'down': {d: 1000.0 * .996 ** i for i, d in enumerate(days)},
                   'new': {d: up[d] for d in days[60:]}}, days)
    got = {r[0]: r[1:3] for r in st.alignment(px)}
    assert got['up'] == [41, 41] and got['dip'][0] == 2 and got['dip'][1] == 41      # 260일선은 41일 전부터 있다
    assert 'down' not in got and got['new'] == [41, 41]                              # 240일 전 상장 — 상장 전을 0으로 보고 잰다(원본)
    assert [r[0] for r in st.alignment(px)] == ['new', 'up', 'dip']                  # 이어진 날이 같으면 간격 합이 큰 차례


def test_newly_listed_stock_is_aligned_from_its_first_day():
    days = _days(300)
    flat = {d: 1000.0 for d in days}
    px = st.frame({'old': flat, 'day1': {days[-1]: 500.0}, 'day7': {d: 500.0 for d in days[-7:]}}, days)
    assert {r[0]: r[1:3] for r in st.alignment(px)} == {'day1': [1, 1], 'day7': [7, 7]}    # 원본 종가표는 상장 전이 0이다
    assert px['day1'].iloc[0] == 0 and st.pairs(px) == []


def test_pause_keeps_the_last_close():
    days = _days(300)
    up = {d: 1000.0 * 1.004 ** i for i, d in enumerate(days)}
    stop = {d: p for d, p in up.items() if d not in days[100:110]}                   # 열흘 멈춘 종목은 0이 아니라 앞 종가
    assert (st.frame({'stop': stop}, days)['stop'].iloc[100:110] == up[days[99]]).all()


def test_pullback_gate_and_volatility_cut():
    days = _days(120)
    base = _walk(days, 5, 0.002)
    px = st.frame({f'{i:02d}': _walk(days, i, 0.002) for i in range(40)} | {'short': {d: base[d] for d in days[60:]}}, days)
    rs = {c: 60 + i for i, c in enumerate(px.columns)}
    vol = {c: float(i) for i, c in enumerate(px.columns)}
    got = [r[0] for r in st.pullback(px, rs, vol)]
    assert got and all(rs[c] >= 65 for c in got)                                     # 65 미만은 빠진다
    assert not {'short', '39'} & set(got) and '38' in got                            # 한 주 변동 폭 상위 5%는 뺀다(60일 전 상장한 종목도 센다)
    assert st.pullback(px, {}, vol) == []


def test_pairs_need_close_twins_and_a_wide_gap():
    days = _days(257)
    a = _walk(days, 1, 0)
    twin = {d: p * 3 * (1 + .001 * (i % 3)) for i, (d, p) in enumerate(a.items())}
    twin[days[-1]] *= 1.05                                                           # 마지막 날 짝만 5% 뛰었다
    px = st.frame({'a': a, 'twin': twin, 'far': _walk(days, 9, 0)}, days)
    got = {r[0]: r for r in st.pairs(px)}
    assert set(got) == {'a', 'twin'} and got['a'][1] == 'twin' and got['a'][3] < -2 and got['twin'][3] > 2


def test_close_history_covers_the_longest_average():
    assert close_history.KEEP > close_history.NEED > max(st.MAS)
