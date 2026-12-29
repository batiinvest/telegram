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
