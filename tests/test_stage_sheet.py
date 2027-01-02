"""실적 국면 한 종목 화면의 재료 — 주가가 집는 날짜는 원본 시트의 어긋남 그대로다."""
import json
import sqlite3
from datetime import date

import stage_sheet as ss

TODAY = date(2027, 1, 2)
# 원본 '주가' · '수정주가' 시트의 SK하이닉스 값 일부
EOM = {'202411': 159900, '202502': 190200, '202505': 204500, '202508': 269000, '202511': 530000, '202602': 1061000, '202605': 2333000, '202608': 2000000, '202611': 2500000}
APR = {'2025': 182200, '2026': 876000}


def _on(y, q, table):
    return ss.price_on(y, q, table, EOM, APR, 111, TODAY)


def test_graph_price_follows_the_shifted_columns_of_the_original():
    # 확정실적그래프 7행: 202409 → 182,200(4월 5일) · 202412 → 204,500 · 202503 → 269,000 · 202506 → 530,000 · 202509 → 876,000 · 202512 → 2,333,000
    got = [_on(y, q, ss.DAYS) for y, q in ((2024, 3), (2024, 4), (2025, 1), (2025, 2), (2025, 3), (2025, 4))]
    assert got == [182200, 204500, 269000, 530000, 876000, 2333000]
    assert _on(2026, 3, ss.DAYS) == 111 and _on(2026, 4, ss.DAYS) == 111          # 아직 안 온 날짜 = 최근 종가


def test_check_price_follows_the_shifted_columns_of_the_original():
    # 실적확인 18행: 202503 → 앞 해 11월 말 · 202506 → 2월 말 · 202509 → 5월 말 · 202512 → 8월 말
    assert [_on(y, q, ss.DAYS2) for y, q in ((2025, 1), (2025, 2), (2025, 3), (2025, 4), (2026, 1))] == [159900, 190200, 204500, 269000, 530000]


def test_april_price_waits_until_the_sixth():
    f = lambda d: ss.price_on(2026, 3, ss.DAYS, {}, {'2027': 5}, 9, d)
    assert [f(date(2027, 3, 31)), f(date(2027, 4, 5)), f(date(2027, 4, 6)), f(date(2027, 5, 2))] == [9, 9, 5, 5]


def test_month_end_price_waits_until_the_month_is_over():
    f = lambda d: ss.price_on(2026, 4, ss.DAYS, {'202705': 5}, {}, 9, d)
    assert [f(date(2027, 5, 31)), f(date(2027, 6, 1))] == [9, 5]


def test_extend_adds_old_quarters_rates_net_income_and_estimate():
    hist = [{'p': '2021Q1', 'rev': 150.0, 'op': -5.0, 'sg': None, 'og': None, 'sp': None, 'hi': True, 'st': None},
            {'p': '2021Q2', 'rev': 100.0, 'op': 1.0, 'sg': None, 'og': None, 'sp': None, 'hi': False, 'st': None}]
    val = {(2020, 1, 'Q', 0): (100e8, 10e8, 7e8, None, None), (2021, 1, 'Q', 0): (999e8, 999e8, 8e8, None, None)}
    out = ss.extend(hist, val, {'nq': {'key': '202109', 'v': [120, 3, None]}}, 50, TODAY)
    assert [h['p'] for h in out] == ['2020Q1', '2021Q1', '2021Q2', '2021Q3']
    a, b, _, e = out
    assert (a['rev'], a['op'], a['np'], 'st' in a) == (100.0, 10.0, 7.0, False)
    assert (b['rev'], b['np'], b['sg'], b['og'], b['sp']) == (150.0, 8.0, 50.0, -150.0, 200.0)      # 우리 재무 값은 그대로, 증가율만 채운다
    assert e['est'] == 1 and e['px'] is None and e['rev'] == 120
    assert hist[0]['sg'] is None                                                                  # 받은 목록은 바꾸지 않는다


def test_estimate_of_another_quarter_is_not_used():
    out = ss.extend([{'p': '2021Q2', 'rev': 1, 'op': 1, 'sg': 1, 'og': 1, 'sp': 0}], {}, {'nq': {'key': '202112', 'v': [1, 1, 1]}}, 5, TODAY)
    assert [h['p'] for h in out] == ['2021Q2']


class _Bars:
    def __init__(self, scale=1.0, listed=2020):
        self.scale, self.listed, self.calls = scale, listed, []

    def __call__(self, code, a, b, period, adjusted):
        self.calls.append((period, a))
        assert adjusted
        y0, y1 = int(a[:4]), int(b[:4])
        if period == 'M':
            return [(f'{y}{m:02d}28', (y * 100 + m) * self.scale) for y in range(max(y0, self.listed), y1 + 1) for m in range(1, 13) if f'{y}{m:02d}28' <= b]
        return [(f'{y0}0404', y0 * self.scale), (f'{y0}0403', 1.0)] if y0 >= self.listed else []


def _db():
    return sqlite3.connect(':memory:')


def _kept(db, kind):
    return json.loads(db.execute('select body from px where kind = ?', (kind,)).fetchone()[0])


def test_refresh_fetches_once_then_only_when_something_changed():
    db, bars = _db(), _Bars()
    assert ss.refresh(db, {'000001': 100}, TODAY, bars=bars) == (1, 0)
    se, sa = _kept(db, 'se'), _kept(db, 'sa')
    assert min(se) == '202002' and max(se) == '202611' and {m[4:] for m in se} == {'02', '05', '08', '11'}
    assert sa == {str(y): float(y) for y in range(2020, 2027)}                       # 그날 종가 = 4월 5일 앞 마지막 거래일
    n = len(bars.calls)
    assert ss.refresh(db, {'000001': 100}, date(2027, 1, 20), bars=bars) == (0, 0) and len(bars.calls) == n
    ss.refresh(db, {'000001': 100}, date(2027, 4, 6), bars=bars)                    # 4월 6일 — 새 해 값만 더
    assert [c for c in bars.calls[n:] if c[0] == 'D'] == [('D', '20270320')] and '2027' in _kept(db, 'sa')


def test_refresh_takes_everything_again_after_a_split():
    db = _db()
    ss.refresh(db, {'000001': 100}, TODAY, bars=_Bars())
    assert ss.refresh(db, {'000001': 200}, date(2027, 1, 3), bars=_Bars(.5)) == (1, 0)
    assert _kept(db, 'sa')['2024'] == 1012.0 and _kept(db, 'se')['202405'] == 202405 * .5


def test_refresh_keeps_old_values_when_the_call_fails():
    db = _db()
    ss.refresh(db, {'000001': 100}, TODAY, bars=_Bars())

    def broken(*a):
        raise RuntimeError('KIS 응답 없음')
    assert ss.refresh(db, {'000001': 200}, TODAY, bars=broken) == (0, 1)
    assert _kept(db, 'sa')['2024'] == 2024.0
