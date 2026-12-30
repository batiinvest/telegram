"""전 종목 표 · Universe — 원본 식(이상해 보이는 것까지)이 바뀌지 않는지, 지난 손익을 고르는 차례가 그대로인지 지킨다.

숫자 전체는 PC에서 원본 파일의 재료를 넣어 535,350칸을 맞춰 봤다(회원용 파일이라 저장소에는 두지 않는다)."""
import datetime as dt
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import collect_all_stocks as S
import collect_fin_hist as H

REF, FY, DAYS = (2026, 2), 2025, ['20231229', '20241229', '20251229', '20260928']
COLS, QS = S.columns(REF, FY, DAYS), S.quarters(REF)
at = lambda g, n: next(i for i, c in enumerate(COLS) if c[0] == g and c[1] == n)


def stock(**k):
    n, ny = len(QS), FY - S.FIRST_YEAR + 1
    s = {'code': '000001', 'market': 'KS', 'ind': ('Aa', '반도체'), 'u': 'U', 'name': '가', 'prod': '나', 'price': 1000, 'shares': 2000, 'cap': 20,
         'foreign': 500, 'px': [500, 800, 0], 'fm': 12, 'par': 100, 'per': [1, 2, 3, 4, 5], 'pbr': [1, 2, 3, 4, 5], 'assets': 30, 'liab': 10, 'eq': 20,
         'a': {m: [float(i + 1) for i in range(ny)] for m in S.M3}, 'q': {m: [float(i * i + 1) for i in range(n)] for m in S.M3},
         'dps': 50, 'own': ['다 외 2인', 30, 600000], 'emp': 7}
    return {**s, **k}


def test_columns_are_the_original_215():
    assert len(COLS) == 215 and len(S.uni_columns(REF, FY)) == 81
    assert QS[0] == (2017, 2) and QS[-1] == (2027, 1) and {c[3] for c in COLS} == set(range(6))
    assert [len(S.stock_row(stock(), 100, REF, FY)), len(S.total_rows([S.stock_row(stock(), 100, REF, FY)], COLS, REF, FY, [[1] * 4] * 2)[0])] == [215, 215]


def test_ttm_is_the_four_quarters_a_year_earlier():
    r, i = S.stock_row(stock(), 100, REF, FY), QS.index(REF)
    assert r[at('PER', 'TTM')] == pytest.approx(20 / sum(j * j + 1 for j in range(i - 7, i - 3)))


def test_tail_differs_by_row_kind():
    v, i = [float(j * j + 1) for j in range(len(QS))], QS.index(REF)
    first, row, total = (S._tail(v, i, 'rev', k) for k in ('first', 'row', 'total'))
    assert first[0] == pytest.approx((v[i] - v[i - 4]) / v[i - 9]) and first[2] == sum(v[i - 7:i - 3]) and first[3] == sum(v[i - 3:i + 1])
    assert row[0] == pytest.approx((v[i + 1] - v[i - 3]) / v[i - 9]) and row[1] == pytest.approx((v[i + 1] - v[i]) / v[i - 6])
    assert row[2:4] == total[2:4] == [sum(v[i - 12:i - 8]), sum(v[i - 8:i - 4])]
    assert total[0] == pytest.approx((v[i - 5] - v[i - 9]) / v[i - 9]) and S._tail(v, i, 'ni', 'total')[0] == pytest.approx((v[i - 1] - v[i - 5]) / v[i - 5])


def test_total_waits_until_the_reports_are_read():
    s = stock()
    s['a'] = {m: [None] * (FY - S.FIRST_YEAR + 1) for m in S.M3}
    full, bare = S.stock_row(stock(), 100, REF, FY), S.stock_row(s, 100, REF, FY)
    i, n = at('년도별매출액', '2025AS'), at('매출액', '202609')
    one = lambda rows: S.total_rows(rows, COLS, REF, FY, [[1] * 4] * 2, 1)
    assert one([full, full])[0][i] == 2 * full[i] and one([full, bare])[0][i] is None and one([full, bare])[1][i] == full[i]
    bare[n] = None
    assert one([full, bare])[0][n] == full[n]                      # 전망은 있는 종목만 더한다


def test_missing_material_stays_empty():
    s = stock(dps=None, foreign=None, eq=None, own=[None] * 3, emp=None)
    s['q'] = {m: [None] * len(QS) for m in S.M3}
    r = S.stock_row(s, 100, REF, FY)
    assert r[at('PER', 'TTM')] is None and r[at('종업원수', '')] is None and r[at('매출액', '202606')] is None
    assert r[at('매출액 증감', '전년동기')] is None


@pytest.mark.parametrize('was,now,word', [(-1, 1, '흑전'), (1, -1, '적전'), (-1, -2, '적확'), (-2, -1, '적축')])
def test_turn_words(was, now, word):
    assert S.turn(was, now) == word


def test_quarter_prefers_the_next_years_report():
    v = {(2025, 2, 'Q', 0): (10, 1, 1), (2025, 2, 'Q', 1): (12, 2, 2)}
    assert S.quarter_of(v, 2025, 2, 0) == 12
    v = {(2024, 4, 'A', 1): (100, 9, 9), (2024, 3, 'C', 1): (70, 5, 5), (2024, 4, 'A', 0): (90, 9, 9), (2024, 3, 'C', 0): (60, 5, 5)}
    assert S.quarter_of(v, 2024, 4, 0) == 30                       # 연간 − 9달 누적, 같은 해 보고서끼리
    assert S.quarter_of({(2025, 2, 'C', 0): (25, 1, 1), (2025, 1, 'C', 0): (10, 1, 1)}, 2025, 2, 0) == 15
    assert S.quarter_of({}, 2025, 2, 0) is None


def test_unit_slip_takes_the_smaller():
    v = {(2024, 4, 'A', 1): (5e14, 1, 1), (2024, 4, 'A', 0): (5e11, 1, 1)}
    assert S.year_of(v, 2024, 12, 0) == 5e11


def test_year_label_follows_the_closing_month():
    assert S.year_end(2025, 3) == (2026, 1) and S.year_end(2025, 12) == (2025, 4) and S.year_end(2025, 6) == (2025, 2)


def test_owner_staff_dividend():
    rows = [{'nm': '홍길동', 'relate': '본인', 'stock_knd': '보통주', 'trmend_posesn_stock_co': '1,000', 'trmend_posesn_stock_qota_rt': '10.5'},
            {'nm': '홍길순', 'relate': '친인척', 'stock_knd': '보통주', 'trmend_posesn_stock_co': '500', 'trmend_posesn_stock_qota_rt': '5.0'},
            {'nm': '홍길순', 'relate': '친인척', 'stock_knd': '우선주', 'trmend_posesn_stock_co': '9', 'trmend_posesn_stock_qota_rt': '9'},
            {'nm': '계', 'relate': '-', 'stock_knd': '보통주', 'trmend_posesn_stock_co': '1,500', 'trmend_posesn_stock_qota_rt': '15.5'}]
    assert S.owner(rows) == ['홍길동 외 1인', 15.5, 1500] and S.owner([]) == [None] * 3
    blank = {'nm': '계', 'relate': None, 'stock_knd': '-', 'trmend_posesn_stock_co': '-', 'trmend_posesn_stock_qota_rt': '-'}
    assert S.owner(rows + [blank]) == ['홍길동 외 1인', 15.5, 1500]
    sold = [{**rows[0], 'nm': '국민연금공단', 'trmend_posesn_stock_co': '0'}, {**rows[1], 'nm': '이 재 용'}]
    assert S.owner(sold) == ['이재용', 5.0, 500]
    assert S.staff([{'fo_bbm': '가', 'sexdstn': '남', 'sm': '10'}, {'fo_bbm': '가', 'sexdstn': '여', 'sm': '5'}]) == 15
    assert S.staff([{'fo_bbm': '가', 'sexdstn': '남', 'sm': '10'}, {'fo_bbm': '성별합계', 'sexdstn': '남', 'sm': '10'}]) == 10
    div = [{'se': '주당 현금배당금(원)', 'stock_knd': '보통주', 'thstrm': '100'}, {'se': '주당 현금배당금(원)', 'stock_knd': '우선주', 'thstrm': '150'}]
    assert S.pref_dps(div) == 150 and S.pref_dps(div[:1]) == 0 and S.pref_dps(None) is None    # 우선주가 없으면 0, 못 읽었으면 빈칸


def test_before_listing_is_zero_only_when_the_lists_are_complete():
    db, day = sqlite3.connect(':memory:'), dt.date(2026, 12, 30)
    db.executescript('create table idx(by int, rc text, corp text); create table idx_at(by int, rc text)')
    db.executemany('insert into idx values(?,?,?)', [(2020, H.RC[3], 'c'), (2020, H.RC[4], 'c')])
    db.executemany('insert into idx_at values(?,?)', [(y, r) for y in range(H.FIRST, 2026) for r in H.RC.values()])
    assert S.first_quarters(db, ['c', 'x'], day) == {'c': (2019, 3)}
    db.execute('delete from idx_at where by = 2018')
    assert S.first_quarters(db, ['c'], day) == {}
    assert S.old_ratio({}, 2021, 12, {'202206': 5.0}) == (0, 0) and S.old_ratio({}, 2021, 12, {}) == (None, None)


def test_refresh_asks_only_for_what_is_old(monkeypatch):
    asked = []
    monkeypatch.setattr(S, 'year_px', lambda c, ys: asked.append(('y', c)) or {'2025': 1.0})
    monkeypatch.setattr(S, 'naver_annual', lambda c: asked.append(('nv', c)) or {})
    monkeypatch.setattr(S, 'naver_next', lambda c: asked.append(('nq', c)) or ({'key': '202612', 'v': [1, 1, 1]} if c == 'a' else {}))
    monkeypatch.setattr(S, '_bars', lambda *a: asked.append(('m', a[0])) or [('20211230', 5.0)])
    db, day = sqlite3.connect(':memory:', check_same_thread=False), dt.date(2026, 12, 30)
    S.refresh(db, {'a': 100, 'b': 100}, 2025, day)
    assert len(asked) == 8
    asked.clear()
    S.refresh(db, {'a': 100, 'b': 100}, 2025, day)
    assert asked == []
    S.refresh(db, {'a': 300, 'b': 100}, 2025, day)                   # 주식 수가 바뀌면 수정주가도 바뀐다
    assert asked == [('y', 'a')]
    asked.clear()
    S.refresh(db, {'a': 300, 'b': 100}, 2025, day + dt.timedelta(days=1))
    assert asked == [('nq', 'a')]                                    # 전망이 있는 종목만 날마다


def test_next_quarter_net_income_is_the_parents_share(monkeypatch):
    t = {'지배주주순이익': {'202606': '6,848', '202609': '2,415', '202612': '-'}, 'EPS': {'202606': '8,641', '202609': '3,047', '202612': '3,490'},
         '매출액': {'202612': '182,247'}, '영업이익': {'202612': '6,230'}, '당기순이익': {'202612': '3,259'}}
    j = {'financeInfo': {'trTitleList': [{'key': k, 'isConsensus': 'Y' if k == '202612' else 'N'} for k in ('202606', '202609', '202612')],
                         'rowList': [{'title': k, 'columns': {q: {'value': v} for q, v in c.items()}} for k, c in t.items()]}}
    monkeypatch.setattr(S, '_session', lambda: type('X', (), {'get': lambda *a, **k: type('R', (), {'json': lambda s: j})()})())
    assert S.naver_next('005490') == {'key': '202612', 'v': [182247, 6230, 2765.8]}
    j['financeInfo']['trTitleList'].pop()
    assert S.naver_next('005490') == {}


def test_budget_stops_before_the_daily_limit():
    b = H.Budget(2)
    b.take(), b.take()
    with pytest.raises(H.Stop):
        b.take()


def test_reading_order_fills_the_yearly_columns_first():
    assert [H.phase(2026, False), H.phase(2025, True), H.phase(2022, True), H.phase(2024, False), H.phase(2024, True), H.phase(2025, False)] == [0, 1, 1, 3, 4, 4]
    db = sqlite3.connect(':memory:')
    db.executescript("""create table idx(by int, rc text, corp text, fs text); create table rep(code text, y int, q int, fs text); create table ext(code text, kind text, by int, rc text)""")
    db.executemany('insert into idx values(?,?,?,?)', [(2026, H.RC[1], 'c', 'CFS'), (2025, H.RC[4], 'c', 'CFS'), (2024, H.RC[2], 'c', 'CFS')])
    jobs = H.plan(db, [('000001', 'c')], dt.date(2026, 12, 30))
    assert [(j[0], j[3]) for j in jobs] == [(0, 'fin'), (1, 'fin'), (2, 'own'), (2, 'emp'), (2, 'div'), (3, 'fin')]
    assert {j[3]: j[6:8] for j in jobs if j[0] == 2} == {'own': (2025, H.RC[4]), 'emp': (2025, H.RC[4]), 'div': (2025, H.RC[4])}   # 1분기 보고서엔 직원 · 지분이 비어 있다
