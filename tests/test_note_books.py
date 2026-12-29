"""투자노트 미국 주식 · IRP — 종목 목록 읽기와 기준가"""
import pytest

import collect_note_books as N
import kis_master as K


def line(sym, name, kind='2', price='10.5000', en='EN NAME'):
    return '\t'.join(['US', '22', 'NAS', '나스닥', sym, 'NAS' + sym, name, en, kind, 'USD', '4', '', price, '1', '1', '930'])


def test_parse_us_keeps_stocks_and_etfs():
    text = '\n'.join([line('AAPL', '애플'), line('SOXX', '', '3'), line('NDX', '나스닥 지수', '1'), line('ZZZ', '거래 없음', price='0.0000'), 'broken'])
    assert K.parse_us(text) == [['AAPL', '애플', 10.5, 0], ['SOXX', 'EN NAME', 10.5, 1], ['ZZZ', '거래 없음', None, 0]]


def test_us_asof_needs_nine_of_ten():
    rows = [[f'T{i}', '', 100.0 + i, 0] for i in range(200)]
    flow = {'asof': '2026-12-28', 'items': [{'t': f'T{i}', 'c': 100.0 + i, 'd': '2026-12-28'} for i in range(200)]}
    assert N.us_asof(rows, flow) == '2026-12-28'
    for i in flow['items'][:19]:
        i['c'] += 1
    assert N.us_asof(rows, flow) == '2026-12-28'
    for i in flow['items'][:30]:
        i['c'] += 1
    assert N.us_asof(rows, flow) is None
    assert N.us_asof(rows, None) is None and N.us_asof(rows[:50], flow) is None


def test_compute_follows_the_sheet():
    items = [{'code': 'A', 'quantity': '1.5'}, {'code': 'B', 'quantity': None}, {'code': 'C', 'quantity': 3}]
    p = N.compute(items, {'A': 100.0, 'B': 20.0}, 850, 1000)
    assert p['stock_value'] == 150 and p['nav'] == 1000 and p['price'] == 1000
    assert p['detail'] == {'A': [1.5, 100.0], 'B': [0.0, 20.0], 'C': [3.0, None]}
    assert N.compute(items, {}, 0, 0)['price'] is None


def test_us_close_falls_back_to_the_list(monkeypatch):
    import collect_market_check as M
    import pandas as pd
    ix = pd.to_datetime(['2026-12-24', '2026-12-28'])
    monkeypatch.setattr(M, 'fetch', lambda t, start, adjusted: pd.DataFrame({'SPY': [1, 2.], 'BRK-B': [500, 510.]}, index=ix) if 'BRK-B' in t and not adjusted else None)
    assert N.us_close(['BRK/B', 'NEW', 'GONE'], {'NEW': 7.0}) == ('2026-12-28', {'BRK/B': 510.0, 'NEW': 7.0})


def test_ready_only_forgives_a_missing_table():
    class Q:
        def __init__(self, e): self.e = e
        def table(self, *_): return self
        select = limit = table
        def execute(self):
            if self.e:
                raise RuntimeError(self.e)
    assert N.ready(Q(None)) and not N.ready(Q("{'code': 'PGRST205'}"))
    with pytest.raises(RuntimeError):
        N.ready(Q('timeout'))


def test_yahoo_symbol():
    assert N.yahoo('BRK/B') == 'BRK-B' and N.yahoo('NVDA') == 'NVDA'


def test_fetch_short_range_does_not_warn(monkeypatch, caplog):
    import datetime as dt
    import sys
    import types
    import pandas as pd
    import collect_market_check as M
    ix = pd.bdate_range('2026-12-17', '2026-12-28')
    raw = pd.DataFrame({('Close', 'SPY'): range(len(ix)), ('Close', 'GONE'): [1.0] + [None] * (len(ix) - 1)}, index=ix, dtype=float)
    monkeypatch.setitem(sys.modules, 'yfinance', types.SimpleNamespace(download=lambda *a, **k: raw))
    warned = []
    monkeypatch.setattr(M.log, 'warning', lambda m, *a: warned.append(m))
    d = M.fetch(['SPY', 'GONE'], '2026-12-17', adjusted=False, now_utc=dt.datetime(2026, 12, 29, 12, tzinfo=dt.timezone.utc))
    assert len(d) == len(ix) and len(warned) == 1 and 'GONE' in warned[0] and 'SPY' not in warned[0]
