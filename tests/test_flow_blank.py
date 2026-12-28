# -*- coding: utf-8 -*-
"""그날 거래가 없던 종목의 수급 위치 — 원본처럼 빈칸으로 두고 앞 값을 이어 간다 (2026-12-28)"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import collect_flow_empty as fe      # noqa: E402

DATES = [f'2026-{m:02d}-{d:02d}' for m in (9, 10, 11, 12) for d in range(1, 29)][:90]


def _days(n=90, **over):
    """날마다 값이 다른 종목 하나. over = {날짜 번호: 고칠 칸}"""
    out = {d: {'f': (i * 37) % 101 - 50 or 1, 'i': (i * 53) % 89 - 44 or 1, 'p': 1000 + i, 'cap': 10 ** 9 + i * 10 ** 6, 'v': 100}
           for i, d in enumerate(DATES[:n])}
    for i, v in over.items():
        out[DATES[int(i[1:])]].update(v)
    return out


def _hist(days, dates=DATES):
    return fe._osc_window(fe._osc_series(days, dates), dates, carry=True)


def test_no_blank_is_the_same_as_before():
    days = _days()
    assert _hist(days) == fe._osc_window(fe._osc_series(days, DATES), DATES)


def test_ema_over_a_gap_is_pandas():
    pd = pytest.importorskip('pandas')
    x = [.3, -.1, None, .4, None, None, None, .2, -.5, None]
    s = pd.Series(x, dtype=float)
    ew = lambda v, n: v.ewm(span=n, adjust=False, ignore_na=False).mean()           # noqa: E731
    macd = ew(s, 12) - ew(s, 26)
    want = list(macd - ew(macd, 9))
    got = fe._macd_hist([(f'd{i}', v) for i, v in enumerate([None, None] + x)])
    assert [d for d, _ in got] == [f'd{i}' for i in range(2, 12)]                    # 첫 값이 나오기 전의 빈칸은 세지 않는다
    assert max(abs(a - b) for (_, a), b in zip(got, want)) < 1e-15


def test_last_day_blank_carries_macd_and_moves_only_the_signal():
    full, blank = _days(), _days(d89={'i': 0, 'b': 'i'})
    a, b = _hist(full), _hist(blank)
    assert a[:-1] == b[:-1] and len(a) == len(b)
    assert b[-1][1] == pytest.approx(b[-2][1] * .8)                                  # MACD는 그대로, 시그널만 2/10 따라붙는다


def test_zero_net_with_trades_is_not_blank():
    assert fe._net({'f': 100, 'i': 0}) == 100 and fe._net({'f': 100, 'i': 0, 'b': 'i'}) is None
    row = dict(frgn_shnu_vol='5', frgn_seln_vol='0', orgn_shnu_vol='205', orgn_seln_vol='205')
    assert fe._blank_tag(row) == ''                                                  # 산 만큼 판 날
    assert fe._blank_tag(dict(row, orgn_shnu_vol='0', orgn_seln_vol='0')) == 'i'
    assert fe._blank_tag(dict.fromkeys(row, '0')) == 'fi' and fe._blank_tag(dict.fromkeys(row, '')) == '' and fe._blank_tag({}) == ''


@pytest.mark.parametrize('today', [{'f': 0, 'i': 0, 'v': None}, {'f': None, 'i': None, 'v': None}])
def test_halted_stock_keeps_a_position(today):
    """오늘 멈춘 종목 — 저녁엔 수급이 비어 있고 다음 날 0/0으로 채워진다. 둘 다 같은 값이어야 한다"""
    s, why = fe._stat(_days(d87={'f': 0, 'i': 0, 'v': None}, d88={'f': 0, 'i': 0, 'v': None}, d89=today), DATES, DATES[-63])
    assert why is None and s['gauge']['b'] == 'fi' and s['gauge']['n'] == 60
    assert s['gauge']['p'] == fe._stat(_days(d87={'f': 0, 'i': 0}, d88={'f': 0, 'i': 0}, d89={'f': 0, 'i': 0}), DATES, DATES[-63])[0]['gauge']['p']


def test_who_gets_no_position():
    assert fe._stat(_days(89), DATES, DATES[-63]) == (None, 'stale')                 # 마지막 날 자료가 없다(수집이 빠진 종목)
    assert fe._stat(_days(d89={'cap': None}), DATES, DATES[-63]) == (None, 'stale')
    sbs = {d: dict(v, f=0) for d, v in _days().items()}
    assert fe._stat(sbs, DATES, DATES[-63]) == (None, 'oneside')
    dead = {d: dict(v, f=0, i=0, v=None) for d, v in _days().items()}
    assert fe._stat(dead, DATES, DATES[-63]) == (None, 'short')                      # 창 내내 멈춘 종목


def test_sector_window_is_untouched():
    base = [(d, i % 7 - 3.0) for i, d in enumerate(DATES) if i % 11]
    kf, ks, kg = 2 / 13, 2 / 27, 2 / 10
    ef = es = sg = None
    want = []
    for d, x in [o for o in base if o[0] >= DATES[90 - 77 + 4]]:
        ef = x if ef is None else ef + kf * (x - ef)
        es = x if es is None else es + ks * (x - es)
        sg = ef - es if sg is None else sg + kg * (ef - es - sg)
        want.append((d, ef - es - sg))
    assert fe._osc_window(base, DATES) == want


class _Snap:
    """market_snapshot 흉내 — 적은 것을 돌려준다"""
    def __init__(self):
        self.saved = {}

    def table(self, _n):
        self.eqs = {}
        return self

    def select(self, *_a, **_k):
        return self

    def eq(self, k, v):
        self.eqs[k] = v
        return self

    def limit(self, _n):
        return self

    def upsert(self, row, on_conflict=None):
        self.saved[(row['kind'], row['base_date'])] = row['payload']
        return self

    def execute(self):
        p = self.saved.get((self.eqs.get('kind'), self.eqs.get('base_date')))
        return type('R', (), {'data': [{'payload': p}] if p else []})()


def test_tags_are_asked_once_and_kept(monkeypatch):
    import collect_market
    day, asked = DATES[-1], []
    quiet = dict(frgn_shnu_vol='3', frgn_seln_vol='1', orgn_shnu_vol='0', orgn_seln_vol='0')

    def rows(code):
        asked.append(code)
        return {day: quiet if code == 'B' else dict(quiet, orgn_shnu_vol='4', orgn_seln_vol='4')}
    monkeypatch.setattr(collect_market, 'fetch_investor_rows', rows)
    monkeypatch.setattr(fe, 'prune_snapshot', lambda *a, **k: True)
    sb = _Snap()
    by = {'A': _days(), 'B': _days(d89={'i': 0}), 'C': _days(d89={'i': 0}), 'D': _days(d89={'f': 0, 'i': 0}), 'E': _days(80)}
    assert fe._blank_tags(sb, day, by) == {'B': 'i'} and sorted(asked) == ['B', 'C']  # 순매수가 0인 종목만 묻는다
    assert fe._blank_tags(sb, day, by) == {'B': 'i'} and len(asked) == 2              # 다음 날 아침엔 적어 둔 것을 쓴다


def test_sync_writes_the_tags_of_the_last_day(monkeypatch):
    import collect_market
    from datetime import date, timedelta
    d1, d0 = date.today().isoformat(), (date.today() - timedelta(days=1)).isoformat()
    r = dict(frgn_ntby_qty='2', orgn_ntby_qty='0', frgn_shnu_vol='3', frgn_seln_vol='1', orgn_shnu_vol='0', orgn_seln_vol='0')
    monkeypatch.setattr(collect_market, 'fetch_investor_rows',
                        lambda c: {} if c == 'X' else {d0: r, d1: r if c == 'B' else dict(r, orgn_shnu_vol='4', orgn_seln_vol='4')})
    monkeypatch.setattr(fe, 'prune_snapshot', lambda *a, **k: True)
    monkeypatch.setattr(fe, '_db_flow', lambda *_a: {('A', d1): (None, None), ('B', d1): (2, 0)})
    wrote = []
    monkeypatch.setattr(fe, '_write_flow', lambda _sb, rows: wrote.extend(rows) or len(rows))
    sb = _Snap()
    got = fe.sync_recent(sb, ['A', 'B', 'X'])
    assert sb.saved == {(fe.BLANK_KIND, d1): {'tags': {'B': 'i'}}}
    assert wrote == [{'stock_code': 'A', 'base_date': d1, 'foreign_net_buy': 2, 'institution_net_buy': 0}] and got['failed'] == 1
