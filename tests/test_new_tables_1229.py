"""12-29에 새로 옮긴 원본 표 — 미국 종목 순위 · 가속화모멘텀 · 지정예고 · 시설투자 · 경기선행지수 · 계절성.

미국 순위 넷은 원본에 저장된 숫자가 없어, 원본 코드의 식을 그대로 옮겨 적은 계산과 견준다."""
import math
import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import collect_accel as A
import collect_cycle as C
import collect_facility as F
import collect_us_rank as U
import collect_warn_notice as W
import kis_master


def prices(names, n=300, seed=3):
    rng = np.random.default_rng(seed)
    return pd.DataFrame({t: 100 * np.exp(np.cumsum(rng.normal(0.0004 * (i % 5), 0.02, n))) for i, t in enumerate(names)},
                        index=pd.bdate_range('2025-10-01', periods=n))


# ── 미국 종목 순위 ───────────────────────────────────────────────────────

def test_relative_strength_is_the_mansfield_formula():
    c = prices([f'S{i}' for i in range(12)] + ['SPY'])
    got = {r[0]: r for r in U.relative_strength(c.drop(columns='SPY'), c['SPY'])['items']}
    assert got
    for t, r in got.items():
        rel = c[t] / c['SPY']
        want = [round(float(((rel / rel.rolling(w, min_periods=w).mean()) - 1).mul(100).iloc[-1]), 2) for w in (60, 120, 250)]
        assert r[1:4] == want and r[4] == round(sum(want) / 3, 2) and r[5] == round(100 / (1 + math.exp(-r[4] / 12)), 2)


def test_strong_list_falls_back_to_ten():
    c = prices([f'S{i}' for i in range(15)] + ['SPY'])
    flat = pd.DataFrame({t: c['SPY'] * (1 + i / 1000) for i, t in enumerate(c.columns[:-1])})
    r = U.relative_strength(flat, c['SPY'])
    assert not r['strong'] and len(r['items']) == 10 and r['n'] == 15 and abs(r['items'][0][5] - 50) < .1


def test_adjusted_momentum_recomputes_returns_inside_each_window():
    c = prices([f'S{i}' for i in range(30)], n=262)
    c.iloc[40, 3] = np.nan                                   # 하루라도 비면 뺀다
    r = U.adjusted_momentum(c)
    assert r['n'] == 29 and len(r['days']) == 10 and all(len(x) == 20 and 'S3' not in x for x in r['top'])
    d = c.drop(columns='S3')
    end, s = len(d) - 1, 0
    for w in (63, 126, 252):
        q = d.iloc[end - w + 1:end + 1].pct_change()
        s = s + q.mean() / q.std()
    assert r['top'][-1] == (s / 3).nlargest(20).index.tolist()


def test_ndx_marks_days_when_spy_is_below_zero():
    c = prices([f'N{i}' for i in range(20)] + ['SPY'], n=260)
    c['SPY'] = np.linspace(200, 100, 260)
    r = U.ndx_strength(c)
    assert r['neg'] == r['days'] and all(len(x) == 15 and 'SPY' not in x for x in r['top'])
    c['SPY'] = np.linspace(100, 200, 260)
    assert U.ndx_strength(c)['neg'] == []


def test_ndx_keeps_the_list_written_in_the_original():
    assert len(U.NDX) == len(set(U.NDX)) == 101 and U.NDX == sorted(U.NDX) and 'SPY' not in U.NDX
    assert {'ANSS', 'SMCI', 'ZS'} <= set(U.NDX) and not {'PLTR', 'MSTR', 'WMT'} & set(U.NDX)      # 지금 구성종목으로 바꾸지 않는다


def test_dollar_spike_uses_the_five_days_before():
    i = pd.bdate_range('2026-12-01', periods=8)
    c, v = pd.DataFrame({'A': [10.] * 8, 'B': [20.] * 8}, i), pd.DataFrame({'A': [1e6] * 7 + [3e6], 'B': [1e6] * 7 + [1.5e6]}, i)
    assert U.dollar_spike(c, v) == [['A', 30_000_000, 10_000_000, 20_000_000, 2.], ['B', 30_000_000, 20_000_000, 10_000_000, .5]]      # 원본처럼 달러 단위 그대로
    assert len(set(U.ETFS)) == 170


# ── 가속화모멘텀 ─────────────────────────────────────────────────────────

def test_accel_score_and_order():
    months = [A.back('202612', k) for k in range(13)]
    assert months[0] == '202612' and months[12] == '202512' and A.back('202601', 1) == '202512'
    px = {m: 100 + k * 3 for k, m in enumerate(months)}
    r = A.returns(px, '202612')
    assert r[0] == 100 / 103 - 1 and A.score(r) == pytest.approx(sum(w * x for w, x in zip(A.WEIGHTS, r)))
    assert sum(A.WEIGHTS) == pytest.approx(-1.51)
    del px['202605']
    assert A.returns(px, '202612') is None
    up = {m: 300 - k * 15 for k, m in enumerate(months)}                      # 한 해 내내 오른 종목이 앞
    assert [x[1] for x in A.top({'x': {m: 100 for m in months}, 'y': up}, ['x', 'y'], '202612')] == ['y', 'x']


def test_accel_leaves_out_months_without_trades_or_before_listing():
    bars = {'202501': [100, 5], '202502': [100, 0], '202503': [110, 9], '202504': [0, 3]}
    assert A.usable(bars, '20250301') == {'202503': 110} and A.usable(bars, '') == {'202501': 100, '202503': 110}


def test_accel_jump_mark():
    px = {A.back('202612', k): 100 for k in range(13)}
    assert not A.jumped(px, '202612')
    px['202612'] = 249
    assert not A.jumped(px, '202612')
    px['202612'] = 250
    assert A.jumped(px, '202612')


def test_accel_keeps_the_left_out_stocks_and_their_missing_months():
    months = [A.back('202612', k) for k in range(36)]
    full = {m: 100 + k for k, m in enumerate(months)}
    late = {m: 50 for m in months if m >= '202604'}                          # 2025-12 ~ 2026-03 네 달이 빈다
    p = A.compute({'1': full, '2': late}, {'kosdaq': ['1', '2', '3']}, {'1': '가', '2': '나', '3': '다'}, '202612', '2026-12-30', ['1', '3'])
    assert p['out'] == [['kosdaq', '2', ['202603', '202602', '202601', '202512']], ['kosdaq', '3', months[:13]]]
    assert p['groups']['kosdaq']['n'] == 3 and p['groups']['kosdaq']['ok'] == 1 and set(p['names']) == {'1', '2', '3'} and p['kq'] == ['1', '3']
    c, s, px, r, j = p['groups']['kosdaq']['top'][0]
    assert (c, px, j, len(r)) == ('1', 100, 0, 12) and r[0] == round(100 / 101 - 1, 6)


# ── 종목 마스터 · 지정예고 ───────────────────────────────────────────────

def line(code, name, tail, **p):
    info = list(('ST' + ' ' * tail)[:tail])
    for k, v in p.items():
        i = int(k[1:])
        info[i:i + len(v)] = v
    return code.ljust(9) + 'KR0'.ljust(12) + name + ''.join(info)


def test_master_reads_the_new_columns():
    k = kis_master.parse(line('047400', '유니온', 227, p63='01Y', p161='Y', p105='19960726'), 'KOSPI', 227)['047400']
    assert (k.warn, k.notice, k.krx300, k.listed) == ('01', True, True, '19960726')
    q = kis_master.parse(line('041460', '전자인증', 221, p58='02N', p156='N', p100='20020507'), 'KOSDAQ', 221)['041460']
    assert (q.warn, q.notice, q.krx300, q.listed) == ('02', False, False, '20020507')


def row(name, warn='00', notice=False):
    return kis_master.Row('KOSDAQ', name, '', 'ST', '1', False, False, None, False, warn, notice, '')


def test_notice_list_keeps_until_the_last_judging_day():
    first = W.merge([], {'A': row('가', '01', True), 'B': row('나', '02', True), 'C': row('다')}, '2026-12-29', '2026-12-28', '2027-01-13')
    assert {x['c']: x['t'] for x in first} == {'A': '투자경고 지정예고', 'B': '투자위험 지정예고'}
    nxt = W.merge(first, {'A': row('가', '02'), 'B': row('나', '02'), 'C': row('다', '01', True)}, '2026-12-30', '2026-12-29', '2027-01-14')
    assert [(x['c'], x['d1'], x['w']) for x in nxt] == [('C', '2026-12-30', '01'), ('B', '2026-12-29', '02'), ('A', '2026-12-29', '02')]
    same = W.merge(first, {'A': row('가', '01', True)}, '2026-12-29', '2026-12-28', '2027-01-13')          # 같은 날 두 번째 회차
    assert sorted(x['c'] for x in same) == ['A', 'B']
    assert W.merge(first, {}, '2027-01-14', '2027-01-13', '2027-01-27') == []


# ── 시설투자 ─────────────────────────────────────────────────────────────

def doc(**k):
    return {'corp': 'c1', 'code': '000001', 'name': '가', 'day': '2026-06-01', 'kind': '시설증설', 'what': '공장', 'why': '증설', 'amt': 100,
            'pct': 1.0, 'a': '2026-06-01', 'b': '2027-06-01', 'd': '2026-06-01', 'fix': '', 'sub': '', **k}


def test_facility_joins_corrections_and_drops_offices():
    r = F.build({'1': doc(), '2': doc(day='2026-09-01', amt=150, fix='금액 변경'), '3': doc(corp='c2', what='신사옥'),
                 '4': doc(corp='c3', name='지주', sub='가', a='2026-07-01', d='2026-07-01'), '5': doc(corp='c4', a='2026-07-01', d='2026-07-01', amt=100),
                 '6': {'corp': 'c5', 'tries': 1}}, today='2026-12-30')
    assert r['skipped'] == 1 and r['done'] == [] and [x['no'] for x in r['going']] == ['2', '5']
    x = r['going'][0]
    assert (x['amt'], x['was'], x['last'], x['fix'], x['what']) == (150, '2026.06.01', '2026.09.01', '금액 변경', '공장')
    two = F.build({'1': doc(), '2': doc(what='창고', amt=70), '3': doc(day='2026-08-01', what='창고', amt=80, fix='금액 변경')}, today='2026-12-30')['going']
    assert [(x['what'], x['amt'], x['was']) for x in two] == [('공장', 100, ''), ('창고', 80, '2026.06.01')]      # 같은 날 정한 두 투자는 두 줄
    assert r['going'][1]['was'] == ''                                       # 정정이 없으면 '정정전'은 빈칸(원본과 같음)


def test_facility_keeps_the_parent_nearest_to_the_investor():
    r = F.build({'1': doc(corp='p', name='SK', sub='SK이노베이션(주)'), '2': doc(corp='q', name='SK이노베이션', sub='에스케이온㈜'),
                 '3': doc(corp='z', name='다른 회사', amt=999)}, today='2026-12-30')
    assert sorted(x['name'] for x in r['going']) == ['SK이노베이션(에스케이온)', '다른 회사']      # 원본의 'LS(LS전선)'처럼


def test_facility_first_day_when_only_a_correction_is_known():
    x = F.build({'9': doc(day='2026-12-29', d='2025-08-12', a='2025-08-12', fix='종료일 변경')}, today='2026-12-30')['going'][0]
    assert x['was'] == '2025.08.12' and x['last'] == '2026.12.29'


def base_row(**k):
    return {'corp': 'c1', 'code': '000001', 'name': '가', 'was': '', 'last': '2023.05.10', 'fix': '', 'what': '신규시설투자', 'why': '증설', 'amt': 100,
            'pct': 1.5, 'a': '2023-05-10', 'b': '2024-10-31', 'no': '20230510000001', **k}


def test_facility_base_rows_stay_as_written_and_split_by_end_day():
    base = [base_row(), base_row(name='나', corp='c2', b='2024-12-31', a=''), base_row(name='다', corp='c3', b='')]
    r = F.build({}, base, '2024-11-29')
    assert [x['name'] for x in r['done']] == ['가'] and [x['name'] for x in r['going']] == ['나', '다']      # 종료일이 없으면 맨 뒤
    assert r['done'][0] == {k: v for k, v in base[0].items() if k != 'corp'}
    assert [x['name'] for x in F.build({}, base, '2025-01-01')['done']] == ['가', '나']                     # 종료일이 지나면 옮긴다


def test_facility_correction_updates_the_base_row():
    fix = doc(day='2025-03-02', d='2023-05-10', a='2023-05-10', b='2026-12-31', amt=130, kind='신규시설투자', what='', fix='기간 연장')
    r = F.build({'20250302000001': fix}, [base_row(hl='r'), base_row(a='2022-01-01', last='2022.01.01')], '2025-06-01')
    x = r['going'][0]
    assert len(r['done']) == 1 and len(r['going']) == 1 and r['done'][0]['a'] == '2022-01-01'
    assert (x['was'], x['last'], x['fix'], x['amt'], x['b'], x['hl'], x['no']) == ('2023.05.10', '2025.03.02', '기간 연장', 130, '2026-12-31', 'r', '20250302000001')
    old = F.build({'20240101000001': doc(day='2024-01-01')}, [base_row()], '2025-06-01')                    # 원본이 끝나기 전의 공시는 원본에 맡긴다
    assert len(old['done']) == 1 and not old['going']
    gone = F.build({'20250302000003': doc(day='2025-03-02', d='2025-03-02', a='', b='', amt=None, fix='투자 중단', prev='2023-05-10')}, [base_row(b='2026-12-31')], '2025-06-01')
    assert not gone['going'] and (gone['done'][0]['amt'], gone['done'][0]['b'], gone['done'][0]['fix']) == (None, '', '투자 중단')      # 거둬들인 투자
    new = F.build({'20250302000002': doc(day='2025-03-02', d='2025-03-02', a='2023-05-10')}, [base_row()], '2025-06-01')
    assert len(new['done']) == 1 and len(new['going']) == 1                                                  # 정정이 아니면 새 줄


def test_cli_change_and_missing_area():
    rows = [(a, f'{y}-{m:02d}', 100 + (y - 2024) * 12 + m) for a in ('G7', 'G20', 'USA', 'KOR') for y in (2024, 2025) for m in range(1, 13)]
    p = C.build_cli(rows)
    assert p['months'][0] == '2024-01' and p['months'][-1] == '2025-12' and p['yoy']['KOR'][11] is None
    assert p['yoy']['KOR'][12] == round(113 / 101 - 1, 6) and p['mom']['USA'][1] == round(102 / 101 - 1, 6)
    with pytest.raises(RuntimeError):
        C.build_cli([r for r in rows if r[0] != 'KOR'])


def test_season_counts_only_finished_months():
    px = {f'{y}-{m:02d}': 100 * 1.01 ** ((y - 1999) * 12 + m) for y in range(1999, 2027) for m in range(1, 13)}
    s = C.season(px, '2026-11')
    assert s['m']['n'] == [27] * 11 + [26] and s['m']['up'] == s['m']['n'] and s['m']['avg'][0] == .01
    assert s['q']['n'] == [27, 27, 27, 26] and s['q']['avg'][0] == round(1.01 ** 3 - 1, 6)
