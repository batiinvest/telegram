"""빈집 판정의 수급 조회 — 한 주씩 끊어 읽어도 한 번에 읽은 것과 같고, 뒤쪽 페이지로 넘어가지 않는다(2026-12-28 시간 초과)."""
import os
import sys
from datetime import date, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import collect_flow_empty as fe      # noqa: E402

DEEP = []


class Q:
    """market_data 흉내 — 거르기 · 차례 · range · limit만 안다. 1,000행 뒤를 달라고 하면 적어 둔다."""

    def __init__(self, rows):
        self.rows, self.keys, self.neg, self.span = rows, [], False, None

    @property
    def not_(self):
        self.neg = True
        return self

    def select(self, *_a, **_k):
        return self

    def _f(self, fn):
        neg, self.neg = self.neg, False
        self.rows = [r for r in self.rows if bool(fn(r)) != neg]
        return self

    def in_(self, k, v):
        v = set(v)
        return self._f(lambda r: r[k] in v)

    def gte(self, k, v):
        return self._f(lambda r: r[k] >= v)

    def lte(self, k, v):
        return self._f(lambda r: r[k] <= v)

    def is_(self, k, _null):
        return self._f(lambda r: r[k] is None)

    def order(self, k, desc=False):
        self.keys.append((k, desc))
        return self

    def limit(self, n):
        return self.range(0, n - 1)

    def range(self, a, b):
        self.span = (a, b)
        return self

    def execute(self):
        rows = list(self.rows)
        for k, desc in reversed(self.keys):
            rows.sort(key=lambda r: r[k], reverse=desc)
        if self.span[0]:
            DEEP.append(self.span)
        return type('R', (), {'data': rows[self.span[0]:self.span[1] + 1]})()


def _rows(n_codes, first='2026-08-31', last='2026-12-28', off=('2026-09-24', '2026-09-25', '2026-10-05', '2026-10-09', '2026-12-25')):
    out, d = [], date.fromisoformat(first)
    while d.isoformat() <= last:
        if d.weekday() < 5 and d.isoformat() not in off:
            for i in range(n_codes):
                flow = None if (i + d.toordinal()) % 37 == 0 else i * 10 + d.day       # 수급이 빈 행이 섞인다
                out.append({'stock_code': f'{i:06d}', 'base_date': d.isoformat(), 'price': 1000 + i, 'market_cap': 10 ** 9 + i,
                            'volume': i, 'foreign_net_buy': flow, 'institution_net_buy': flow})
        d += timedelta(days=1)
    return out


@pytest.fixture
def db(monkeypatch):
    DEEP.clear()
    rows = _rows(230)
    sb = type('Db', (), {'table': lambda self, _n: Q(rows)})()
    monkeypatch.setattr(fe, '_thread_client', lambda: sb)
    return sb, rows


def test_same_rows_as_one_query(db):
    sb, rows = db
    codes, cutoff = [f'{i:06d}' for i in range(225)], '2026-09-02'       # 명단 밖 다섯 종목과 기간 앞의 날은 안 들어온다
    got, dates = fe._load_flow(sb, codes, cutoff)
    want = {}
    for r in rows:
        if r['stock_code'] in codes and r['base_date'] >= cutoff and r['foreign_net_buy'] is not None:
            want.setdefault(r['stock_code'], {})[r['base_date']] = {
                'f': r['foreign_net_buy'], 'i': r['institution_net_buy'], 'p': r['price'], 'cap': r['market_cap'], 'v': r['volume']}
    assert dict(got) == want
    assert dates == sorted({d for v in want.values() for d in v})
    assert all(list(v) == sorted(v) for v in got.values())               # 종목 안에서는 날짜 차례
    assert DEEP == []                                                    # 1,000행 뒤를 달라고 한 적이 없다


def test_buy_rows_come_by_the_same_reader(monkeypatch):
    last = date.today()
    days = [(last - timedelta(days=i)).isoformat() for i in range(70)][::-1]
    rows = [{'stock_code': f'{i:06d}', 'base_date': d, 'market_cap': 10 ** 9, **{c: i for c in fe.BUY_COLS}}
            for d in days if date.fromisoformat(d).weekday() < 5 for i in range(200)]
    rows[-1]['foreign_buy_amt'] = None
    sb = type('Db', (), {'table': lambda self, _n: Q(rows)})()
    monkeypatch.setattr(fe, '_thread_client', lambda: sb)
    DEEP.clear()
    got = fe._load_buy_rows(sb, sorted({r['stock_code'] for r in rows}))
    since = (date.today() - timedelta(days=fe.CONCEPT_DAYS * 3)).isoformat()
    key = lambda r: (r['base_date'], r['stock_code'])                    # noqa: E731
    assert sorted(got, key=key) == sorted((r for r in rows if r['base_date'] >= since and r['foreign_buy_amt'] is not None), key=key)
    assert DEEP == []


def test_week_spans_cover_every_day_once():
    for since, until in (('2026-08-31', '2026-12-28'), ('2026-12-28', '2026-12-28'), ('2026-09-03', '2026-09-16')):
        seen = []
        for a, b in fe._week_spans(since, until):
            d = date.fromisoformat(a)
            while d.isoformat() <= b:
                seen.append(d.isoformat())
                d += timedelta(days=1)
        n = (date.fromisoformat(until) - date.fromisoformat(since)).days + 1
        assert seen == [(date.fromisoformat(since) + timedelta(days=i)).isoformat() for i in range(n)]


def test_empty_table(monkeypatch):
    sb = type('Db', (), {'table': lambda self, _n: Q([])})()
    monkeypatch.setattr(fe, '_thread_client', lambda: sb)
    got, dates = fe._load_flow(sb, ['000001'], '2026-09-01')
    assert not got and dates == []
