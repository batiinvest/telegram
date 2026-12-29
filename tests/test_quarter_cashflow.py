"""분기 현금흐름 = 그 분기만의 금액 (2026-12-29).

DART 현금흐름표는 1월부터의 누적이라 앞 분기 합을 빼서 저장한다. 2026년 2분기는 매일 수집 길이 빼지 않아 상반기 합계가 저장됐고
(1,555행), 3분기는 그 값을 다시 빼서 1분기만큼 모자랐다. 저장하는 길마다 1~3분기가 누적과 맞는지 본다.
"""
import pytest

import collect_financials as cf
import db_utils

YTD = {'Q1': 10, 'Q2': 35, 'Q3': 60}        # 영업활동 현금흐름 누적
CAPEX = {'Q1': -1, 'Q2': -3, 'Q3': -6}


class _Q:
    def __init__(self, sb, name):
        self.sb, self.name, self.want = sb, name, {}

    def eq(self, k, v):
        self.want[k] = v
        return self

    def __getattr__(self, _):               # select · in_ · order · limit · range …
        return lambda *a, **k: self

    def execute(self):
        if self.name == 'companies':
            rows = [{'corp_code': 'c1', 'code': '000001', 'name': '가나', 'id': 1}]
        else:
            rows = [r for r in self.sb.saved if all(r.get(k) == v for k, v in self.want.items())]
        return type('R', (), {'data': rows})()


class _SB:
    def __init__(self):
        self.saved = []

    def table(self, name):
        return _Q(self, name)


class _Dart:
    corp_codes = None

    def company(self, code):
        import pandas as pd
        return pd.DataFrame([{'corp_code': 'c1'}])


def _setup(monkeypatch, fail_first):
    sb, seen = _SB(), set()

    def collect(dart, corp_code, stock_code, corp_name, year, quarter):
        if fail_first and quarter not in seen:      # 첫 시도는 끊기고 재시도에서 받는다
            seen.add(quarter)
            raise RuntimeError('연결 끊김')
        return {'corp_code': 'c1', 'stock_code': '000001', 'corp_name': '가나', 'bsns_year': year, 'quarter': quarter,
                'fs_div': 'CFS', 'operating_cashflow': YTD[quarter], 'capex': CAPEX[quarter], 'operating_profit': 5}

    def cache(_sb):
        return {'000001': {(r['bsns_year'], r['quarter'], 'CFS'): cf._cache_entry(r) for r in sb.saved}} if sb.saved else {}

    monkeypatch.setattr(cf, 'collect_one', collect)
    monkeypatch.setattr(cf, '_get_sb', lambda: sb)
    monkeypatch.setattr(cf, 'OpenDartReader', lambda key: _Dart())
    monkeypatch.setattr(cf, 'build_fin_cache', cache)
    monkeypatch.setattr(cf, 'fill_prior_year', lambda *a, **k: None)
    monkeypatch.setattr(cf, 'batch_upsert', lambda _sb, table, rows, conflict, **kw: sb.saved.extend(rows) or len(rows))
    monkeypatch.setattr(cf.time, 'sleep', lambda s: None)
    monkeypatch.setattr(db_utils, 'fetch_all_pages', lambda q: q.execute().data)
    for k in ('DART_API_KEY', 'SB_URL', 'SB_SERVICE_KEY'):
        monkeypatch.setattr(cf, k, 'x')
    monkeypatch.setattr(cf, '_BRIDGE_OK', False)
    return sb


@pytest.mark.parametrize('path', ['매일 수집', '전체 수집', '전체 수집 재시도'])
def test_quarters_add_up_to_the_report(monkeypatch, path):
    sb = _setup(monkeypatch, path == '전체 수집 재시도')
    for q in ('Q1', 'Q2', 'Q3'):
        cf.run_by_corp_codes(['c1'], '2026', q) if path == '매일 수집' else cf.run('2026', q)
    got = {r['quarter']: r for r in sb.saved}
    assert [got[q]['operating_cashflow'] for q in YTD] == [10, 25, 25], path
    assert [got[q]['capex'] for q in YTD] == [-1, -2, -3]
    assert got['Q3']['fcf'] == 25 - 3 and got['Q3']['capex_total'] == 3      # 파생값도 그 분기 금액으로


def test_fix_script_tells_cumulative_rows():
    from scripts.fix_quarter_cashflow import fixed, kind
    m = 10 ** 9
    q1 = dict(zip(cf.CASHFLOW_COLS, (10 * m, -4 * m, 2 * m, -4 * m)))
    ytd = dict(zip(cf.CASHFLOW_COLS, (35 * m, -9 * m, 5 * m)))
    bad = {**dict(zip(cf.CASHFLOW_COLS, (35 * m, -9 * m, 5 * m, -5 * m))), 'operating_profit': m}
    assert kind(bad, ytd, q1) == '합계'
    new = {**bad, **fixed(bad, q1, -1)}
    assert kind(new, ytd, q1) == '맞음' and new['operating_cashflow'] == 25 * m
    assert (new['capex'], new['capex_total'], new['fcf']) == (-m, m, 24 * m)
    assert kind({**bad, 'investing_cashflow': 7 * m}, ytd, q1) is None         # 정정 등으로 어느 쪽도 아니면 손대지 않음
    # 설비투자가 1분기에 몰린 회사: 3분기가 +로 뒤집혀 절댓값 합이 틀리던 것(잉여현금흐름 827행)
    q3 = {'capex': -6 * m - (-4 * m) - (-5 * m), 'operating_cashflow': 15 * m}
    assert q3['capex'] > 0 and {**q3, **fixed(q3, q1, 1)}['capex_total'] == m


def _line(sj, name, amount, ytd=''):
    return {'sj_div': sj, 'account_id': '', 'account_nm': name, 'thstrm_amount': str(amount), 'thstrm_add_amount': str(ytd)}


def test_depreciation_comes_from_the_cash_flow_statement():
    import pandas as pd

    def pick(*rows):
        return {c: a for c, (a, _) in cf._pick_accounts(
            pd.DataFrame(rows), lambda r: cf.parse_amount(str(r['thstrm_amount']))).items()}
    both = _line('IS', '감가상각비와무형자산상각비', 690, 1377)            # LG유플러스 2026 반기 — 당기 칸은 2분기만의 금액
    dep, amo = _line('CF', '감가상각비', 1130), _line('CF', '무형자산상각비', 247)
    assert pick(both, dep, amo) == {'depreciation': 1130, 'amortization': 247}
    assert pick(both) == {'depreciation': 1377}                            # 현금흐름표에 없으면 손익계산서의 누적 칸
    assert pick(both, amo) == {'depreciation': 1377 - 247, 'amortization': 247}
    assert pick(_line('IS', '감가상각비', 80), _line('CF', '감가상각비', 0)) == {'depreciation': 0}
    # 현금흐름표에 일부 몫만 있으면 손익계산서 줄(푸른저축은행 — 유형 489 + 투자부동산 56), 그마저 없으면 그 몫
    part = _line('CF', '투자부동산감가상각비에 대한 조정', 56)
    assert pick(_line('CIS', '감가상각비 및 상각비', 335, 674), part, _line('CF', '무형자산상각비에 대한 조정', 129)) == {
        'depreciation': 545, 'amortization': 129}
    assert pick(part) == {'depreciation': 56}
    assert pick(_line('CIS', '감가상각비', 1, 2), _line('CF', '감가상각비(유형자산 및 투자부동산)', 63)) == {'depreciation': 63}


def test_depreciation_lines_add_up():
    import pandas as pd

    def pick(*rows):
        return {c: a for c, (a, _) in cf._pick_accounts(
            pd.DataFrame(rows), lambda r: cf.parse_amount(str(r['thstrm_amount']))).items()}
    # 하이트진로 2025 — 이 셋을 모두 더해야 보고서의 '당기순이익조정을 위한 가감' 3,280.1억이 된다
    ht = [_line('CF', '감가상각비(투자부동산)', 179), _line('CF', '감가상각비(사용권자산)', 1583), _line('CF', '무형자산상각비', 824),
          _line('CF', '대손상각비(대손충당금환입)', -349), _line('CF', '감가상각비(유형자산)', 12159)]
    assert pick(*ht) == pick(*ht[::-1]) == {'depreciation': 179 + 1583 + 12159, 'amortization': 824}
    # 소계나 같은 줄이 함께 있으면 한 번만
    assert pick(_line('CF', '감가상각비', 100), _line('CF', '유형자산감가상각비', 70), _line('CF', '사용권자산감가상각비', 30)) == {'depreciation': 100}
    # 일부 몫만 있고 손익계산서에 전체가 있으면 손익계산서(누적 칸)
    assert pick(_line('IS', '감가상각비', 20, 50), _line('CF', '사용권자산감가상각비 조정', 9)) == {'depreciation': 50}


def test_depreciation_line_names():
    for name, want in {'유형자산상각비에 대한 조정': 'depreciation', '사용권자산상각비': 'depreciation', '감가상각비 및 상각비': 'depreciation',
                       '유ㆍ무형자산상각비'.replace('ㆍ', '·'): 'depreciation', '감가상각비와무형자산상각비': 'depreciation',
                       '무형자산감가상각비': 'amortization', '개발비상각': 'amortization', '대손상각비': None, '계약자산 등의 상각': None,
                       '이연수익상각': None, '상각후원가측정금융자산의 취득': None, '사용권자산 손상차손': None}.items():
        assert cf._da_kind(name) == want, name
    assert cf._dep_whole('감가상각비및투자부동산상각비') and not cf._dep_whole('감가상각비,투자부동산')


def test_depreciation_blank_when_previous_report_has_no_line():
    row = {'quarter': 'Q2', 'depreciation': 60, 'amortization': 8, 'operating_cashflow': 50, 'operating_profit': 10}
    new = cf.convert_to_pure_quarter(row, {'depreciation': None, 'amortization': None, 'operating_cashflow': 20})
    assert new['depreciation'] is None and new['operating_cashflow'] == 30


def test_depreciation_subtotal_is_not_added_again():
    import pandas as pd

    def pick(*rows):
        return {c: a for c, (a, _) in cf._pick_accounts(
            pd.DataFrame(rows), lambda r: cf.parse_amount(str(r['thstrm_amount']))).items()}
    # 다올투자증권 2025 3분기(백만원) — '감가상각비와 상각비' 12,655 = 감가 9,436 + 무형 3,219
    tot, dep, amo = _line('CF', '감가상각비와 상각비', 12655 * 10**6), _line('CF', '감가상각비', 9436 * 10**6), _line('CF', '무형자산상각비', 3219 * 10**6)
    assert pick(tot, amo, dep) == pick(dep, amo, tot) == {'depreciation': 9436 * 10**6, 'amortization': 3219 * 10**6}
    # 다우기술 2022 — 합친 줄 말고 투자부동산 · 사용권자산 줄이 따로 있으면 소계가 아니다
    assert pick(_line('CF', '감가상각비 및 무형자산상각비', 38233), _line('CF', '투자부동산상각비', 8563),
                _line('CF', '사용권자산 감가상각비', 5388)) == {'depreciation': 38233 + 8563 + 5388}
    # BNK금융지주 2023 — 이름만 '감가상각비와 상각비'인 감가상각비
    assert pick(_line('CF', '무형자산상각비에 대한 조정', 90296), _line('CF', '감가상각비와 상각비의 조정', 115086)) == {
        'depreciation': 115086, 'amortization': 90296}


def test_depreciation_blank_when_cumulative_shrinks():
    row = {'quarter': 'Q4', 'depreciation': 44, 'amortization': 16, 'operating_cashflow': 50, 'operating_profit': 10, 'net_income': 7}
    new = cf.convert_to_pure_quarter(row, {'depreciation': 83, 'amortization': 12, 'operating_cashflow': 60, 'operating_profit': 4})
    assert new['depreciation'] is None and new['amortization'] == 4 and new['operating_cashflow'] == -10
    # 감가상각비를 모르면 무형 몫만으로 D&A · EBITDA를 만들지 않는다
    d = cf.calc_cashflow_derived({'operating_profit': 10, 'depreciation': None, 'amortization': 4})
    assert 'da' not in d and 'ebitda' not in d
    assert cf.calc_cashflow_derived({'operating_profit': 10, 'depreciation': 6, 'amortization': None})['ebitda'] == 16


def test_third_quarter_blank_when_second_is_unknown():
    prior = {'Q1': {'depreciation': 10, 'operating_cashflow': 5}, 'Q2': {'depreciation': None, 'operating_cashflow': 6}}
    prev = cf.cumulative_prev_cf(None, '000000', '2027', 'Q3', 'CFS', prior)
    assert prev == {'operating_cashflow': 11}
    new = cf.convert_to_pure_quarter({'quarter': 'Q3', 'depreciation': 31, 'operating_cashflow': 20}, prev)
    assert new['depreciation'] is None and new['operating_cashflow'] == 9
    prior['Q2']['depreciation'] = 11
    assert cf.cumulative_prev_cf(None, '000000', '2027', 'Q3', 'CFS', prior)['depreciation'] == 21


def test_fix_depreciation_units_and_sources():
    from scripts import fix_depreciation as fd
    m = 10 ** 6
    def rec(code, sj, a):
        k = ('c', 'CFS', '2022', code)
        return k, dict(k=k, st='000', c='KRW', L=[dict(sj=sj, nm='감가상각비', id='', cur=str(a), add='', frm='', bfe='')])
    # 3S 2022 3분기 — 100만 배로 적힌 보고서
    got = fd.rescale(dict([rec('11013', 'CF', 600 * m), rec('11012', 'CF', 1100 * m), rec('11014', 'CF', 1600 * m * m), rec('11011', 'CF', 2150 * m)]))
    assert [fd.total(got['c', 'CFS', '2022', c])['depreciation'] for c in ('11013', '11012', '11014', '11011')] == [600 * m, 1100 * m, 1600 * m, 2150 * m]
    row = dict(corp_code='c', fs_div='CFS', bsns_year='2022', quarter='Q4', is_cumulative=False)
    assert fd.values(got, row) == {'depreciation': 550 * m, 'amortization': None}
    # 연간 보고서에 손익계산서 줄(판관비 몫)뿐이면 현금흐름표 누적과 빼지 않는다
    got = dict([rec('11014', 'CF', 1969 * m), rec('11011', 'CIS', 2100 * m)])
    assert fd.values(got, row) == {'depreciation': None, 'amortization': None}


def test_fix_depreciation_recomputes_from_reports(monkeypatch):
    from scripts import fix_depreciation as fd
    m = 10 ** 9
    def rec(k, dep, rou):
        L = [dict(sj='CF', nm=n, id='', cur=str(a), add='', frm=str(a // 2), bfe='') for n, a in (('사용권자산감가상각비', rou), ('감가상각비', dep))]
        return dict(k=k, st='000', c='KRW', L=L)
    rc = {'Q1': '11013', 'Q2': '11012', 'Q3': '11014', 'Q4': '11011'}
    got = {('c', 'CFS', '2024', rc[q]): rec(None, 100 * i * m, 10 * i * m) for i, q in enumerate(rc, 1)}
    base = dict.fromkeys(fd.COLS.split(','))
    rows = {q: {**base, 'corp_code': 'c', 'corp_name': 'x', 'fs_div': 'CFS', 'bsns_year': '2024', 'quarter': q, 'is_cumulative': False,
                'operating_profit': 5 * m, 'operating_cashflow': m, 'depreciation': 10 * m} for q in rc}     # 사용권자산 몫만 저장됨
    data = {('c', 'CFS', 2024): rows}
    where = {('c', 'CFS', 2024): (('c', 'CFS', '2024', '11011'), 'cur')}
    todo = fd.second(data, got, where)
    up, n, odd = fd.plan(data, got, todo)
    assert len(up) == 4 and not odd and all(u['depreciation'] == 110 * m and u['ebitda'] == 115 * m for _, u, _ in up)
    for r, u, _ in up:
        r.update(u)
    assert fd.second(data, got, where) == [] and not fd.plan(data, got, todo)[0]
