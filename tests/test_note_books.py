"""투자노트 미국 주식 · IRP — 종목 목록과 IRP 현재가"""
import collect_note_books as N
import kis_master as K


def line(sym, name, kind='2', en='EN NAME'):
    return '\t'.join(['US', '22', 'NAS', '나스닥', sym, 'NAS' + sym, name, en, kind, 'USD', '4', '', '10.5', '1', '1', '930'])


def test_parse_us_keeps_stocks_and_etfs():
    text = '\n'.join([line('AAPL', '애플'), line('SOXX', '', '3'), line('NDX', '나스닥 지수', '1'), 'broken'])
    assert K.parse_us(text) == [['AAPL', '애플'], ['SOXX', 'EN NAME']]


class DB:
    """부른 표와 쓴 값만 적어 두는 가짜 DB."""
    def __init__(self, items):
        self.items, self.t, self.wrote = items, None, []

    def table(self, t):
        self.t = t
        return self

    def upsert(self, row, **_):
        self.wrote.append((self.t, row))
        return self

    def select(self, *_, **__):
        return self
    eq = order = limit = range = select

    def execute(self):
        return type('R', (), {'data': [{'base_date': '2026-12-29'}] if self.t == 'market_data' else self.items})


def test_irp_prices_writes_only_prices(monkeypatch):
    import collect_portfolio_nav as P
    monkeypatch.setattr(P, '_kis_close', lambda c: {'091160': 87950.0}.get(c))
    db = DB([{'code': '091160', 'quantity': '3'}, {'code': '000000', 'quantity': None}])
    assert N.irp_prices(db) == {'date': '2026-12-29', 'prices': 1}
    (t, row), = db.wrote
    row.pop('updated_at')
    assert t == 'note_nav' and row == {'book': 'irp', 'base_date': '2026-12-29', 'detail': {'091160': [3.0, 87950.0]}}


def test_no_items_no_write():
    db = DB([])
    assert N.irp_prices(db) == {} and db.wrote == []


class KrDB(DB):
    """국내 표 — market_data엔 005930만 있다."""
    in_ = DB.select

    def execute(self):
        return type('R', (), {'data': {'market_data': [{'base_date': '2026-12-29', 'stock_code': '005930', 'price': 90000}], 'watchlist': self.items}.get(self.t, [])})


def _kr_run(monkeypatch, prices, items):
    import collect_portfolio_nav as P
    db = KrDB(items)
    monkeypatch.setattr(P, 'get_supabase_client', lambda: db)
    monkeypatch.setattr(P, '_kis_close', prices.get)
    return P.run(), db.wrote


def test_kr_writes_only_prices_of_unlisted_codes(monkeypatch):
    # 순자산 · 현금 · 좌수 · 기준가는 사람이 적는다 — 어떤 칸도 만들어 적지 않는다
    r, wrote = _kr_run(monkeypatch, {'114800': 1268.0, '494310': 28785.0}, [{'stock_code': '005930', 'quantity': 3}, {'stock_code': '494310', 'quantity': 50}])
    assert r == {'date': '2026-12-29', 'prices': 2}
    (t, row), = wrote
    row.pop('updated_at')
    assert t == 'portfolio_nav' and row == {'base_date': '2026-12-29', 'detail': {'114800': [0, 1268.0], '494310': [50, 28785.0]}}


def test_kr_no_price_no_write(monkeypatch):
    r, wrote = _kr_run(monkeypatch, {}, [])
    assert r == {'date': '2026-12-29', 'prices': 0} and wrote == []


def test_us_never_writes_a_price(monkeypatch):
    db = DB([{'code': 'NVDA', 'quantity': 1}])
    monkeypatch.setattr(N, 'get_supabase_client', lambda: db)
    monkeypatch.setattr(K, 'load_us', lambda: [['NVDA', '엔비디아']])
    monkeypatch.setattr(N, 'prune_snapshot', lambda *a: None)
    assert N.run('us') == {'n': 1}
    assert [t for t, _ in db.wrote] == ['market_snapshot'] and db.wrote[0][1]['payload'] == {'n': 1, 'rows': [['NVDA', '엔비디아']]}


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
