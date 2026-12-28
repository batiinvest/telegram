# -*- coding: utf-8 -*-
"""DB 용량 자동 정리(db_trim) — 남길 것을 건드리지 않는지. DB는 가짜(외부 의존 없음)."""
from datetime import date, datetime, timedelta

import pytest

import db_trim as t

TODAY = date(2026, 12, 29)


def _val(v):
    """시각은 같은 기준으로 견준다(+09:00 · +00:00 섞임)."""
    return datetime.fromisoformat(v) if isinstance(v, str) and 'T' in v else v


class Query:
    def __init__(self, db, name):
        self.db, self.name, self.f, self.op, self.lim, self.ord = db, name, [], 'select', None, None

    def select(self, *a, **k): return self
    def eq(self, k, v): self.f.append(lambda r: r[k] == v); return self
    def lt(self, k, v): self.f.append(lambda r: _val(r[k]) < _val(v)); return self
    def gte(self, k, v): self.f.append(lambda r: _val(r[k]) >= _val(v)); return self
    def order(self, k, desc=False): self.ord = (k, desc); return self
    def limit(self, n): self.lim = n; return self

    def or_(self, s):
        assert s == 'lead_flags.not.is.null,flow_gauge.not.is.null'
        self.f.append(lambda r: r['lead_flags'] is not None or r['flow_gauge'] is not None); return self

    def update(self, vals, **k):
        assert k == {'count': 'exact', 'returning': 'minimal'}
        self.op, self.vals = 'update', vals; return self

    def delete(self, **k):
        assert k == {'count': 'exact', 'returning': 'minimal'}
        self.op = 'delete'; return self

    def execute(self):
        if self.name in self.db.broken:
            raise RuntimeError('끊김')
        rows = self.db.tables[self.name]
        hit = [r for r in rows if all(f(r) for f in self.f)]
        if self.ord:
            hit.sort(key=lambda r: _val(r[self.ord[0]]), reverse=self.ord[1])
        hit = hit[:self.lim]
        if self.op == 'update':
            for r in hit:
                r.update(self.vals)
        if self.op == 'delete':
            self.db.deletes.append((self.name, len(hit)))
            if not self.db.stuck:
                self.db.tables[self.name] = [r for r in rows if r not in hit]
        n = 0 if self.op == 'delete' and self.db.stuck else len(hit)
        return type('R', (), {'data': [dict(r) for r in hit], 'count': n})()


class DB:
    def __init__(self, n_days=30):
        self.broken, self.deletes, self.stuck = set(), [], False
        self.days, d = [], date(2026, 12, 28)
        while len(self.days) < n_days:
            if d.weekday() < 5 and d != date(2026, 12, 25):
                self.days.append(d.isoformat())
            d -= timedelta(days=1)
        self.tables = {
            'market_data': [{'stock_code': c, 'base_date': x, 'price': 100, 'flow_quad': 'fill',
                             'lead_flags': {'rs': 1}, 'flow_gauge': {'p': 2} if c != '000660' else None}
                            for x in self.days for c in ('005930', '000660', '999990')],
            'notice_history': [{'id': i, 'created_at': v} for i, v in enumerate((
                '2026-11-20T01:00:00.123+00:00', '2026-11-28T14:59:59.9+00:00',     # 한국 11-28 23:59까지 = 지울 것
                '2026-11-28T15:00:00+00:00', '2026-12-28T13:21:53.951625+00:00'))],  # 한국 11-29 00:00부터 = 남길 것
            'daily_news': [{'id': i, 'base_date': v} for i, v in enumerate((
                '2026-10-20', '2026-10-29', '2026-10-29', '2026-10-30', '2026-12-28'))],
        }

    def table(self, name): return Query(self, name)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(t.time, 'sleep', lambda s: None)


def _with_lead(db):
    return sorted({r['base_date'] for r in db.tables['market_data'] if r['lead_flags'] or r['flow_gauge']}, reverse=True)


def test_keeps_last_ten_trading_days_and_only_clears_two_columns():
    db = DB(n_days=20)
    out = t.run(db, TODAY)
    assert _with_lead(db) == db.days[:10]
    assert out['lead'] == 10 * 3 and out['errors'] == []
    assert len(db.tables['market_data']) == 60                                     # 줄은 그대로
    assert all(r['price'] == 100 and r['flow_quad'] == 'fill' for r in db.tables['market_data'])


def test_notice_and_news_cutoffs_are_korean_dates():
    db = DB()
    out = t.run(db, TODAY)
    assert [r['id'] for r in db.tables['notice_history']] == [2, 3] and out['notice'] == 2
    assert [r['base_date'] for r in db.tables['daily_news']] == ['2026-10-30', '2026-12-28'] and out['news'] == 3


def test_second_run_changes_nothing():
    db = DB(n_days=20)
    t.run(db, TODAY)
    assert t.run(db, TODAY) == {'errors': [], 'lead': 0, 'notice': 0, 'news': 0}


def test_few_trading_days_clears_nothing():
    db = DB(n_days=9)
    out = t.run(db, TODAY)
    assert out['lead'] is None and len(out['errors']) == 1 and len(_with_lead(db)) == 9
    assert out['news'] == 3                                                        # 나머지는 한다


def test_one_failure_does_not_stop_the_rest():
    db = DB()
    db.broken = {'notice_history'}
    out = t.run(db, TODAY)
    assert out['notice'] is None and out['errors'] == ['notice: 끊김'] and out['news'] == 3 and out['lead'] > 0


def test_rows_that_will_not_delete_stop_at_once():
    db = DB()
    db.stuck = True
    out = t.run(db, TODAY)
    assert len(out['errors']) == 2 and [n for n, _ in db.deletes] == ['notice_history', 'daily_news']


def test_a_stopped_calendar_stock_does_not_shift_the_cutoff():
    db = DB(n_days=20)
    db.tables['market_data'] = [r for r in db.tables['market_data']
                                if not (r['stock_code'] == '005930' and r['base_date'] in db.days[:5])]
    t.run(db, TODAY)
    assert _with_lead(db) == db.days[:10]
