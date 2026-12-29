"""결산월이 12월이 아닌 회사의 분기 · 보험 매출 · 누적이 적힌 분기 칸 · 전년 비교 행 (2026-12-29)."""
import os
import sys
from datetime import date

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import collect_financials as cf
import fiscal_year as fy

M3, M6, M8, M9 = '00136721', '00138747', '00155373', '00122348'     # 신영증권 · 아세아텍 · 풍강 · 방림
SEC = '00126380'                                                    # 삼성전자(12월)


@pytest.fixture(autouse=True)
def _no_state(monkeypatch, tmp_path):
    monkeypatch.setattr(fy, '_learned', {})
    monkeypatch.setattr(fy, 'STATE_PATH', str(tmp_path / 'fiscal_months.json'))
    cf._PRIOR.clear()
    cf._Q4_ANNUAL.clear()


# ── 1. 달력 분기 → 보고서 ─────────────────────────────
def test_december_company_is_untouched():
    assert fy.period(SEC, '2026', 'Q3') is None
    assert [fy.report_code(SEC, 2026, q) for q in ('Q1', 'Q2', 'Q3', 'Q4')] == ['11013', '11012', '11014', '11011']


@pytest.mark.parametrize('cc, codes', [
    (M3, ['11011', '11013', '11012', '11014']),     # 3월 결산: 1분기 = 사업보고서
    (M6, ['11014', '11011', '11013', '11012']),     # 6월 결산: 2분기 = 사업보고서
    (M9, ['11012', '11014', '11011', '11013']),     # 9월 결산: 3분기 = 사업보고서
    (M8, ['11012', '11014', '11011', '11013']),     # 8월 결산도 달력으로는 3분기(6~8월)
])
def test_report_codes_by_fiscal_month(cc, codes):
    assert [fy.report_code(cc, 2026, q) for q in ('Q1', 'Q2', 'Q3', 'Q4')] == codes


def test_period_dates_and_previous_quarter():
    p = fy.period(M6, '2026', 'Q1')                 # 6월 결산의 3분기보고서 = 2025.07~2026.03
    assert (p.n, p.annual, p.prev) == (3, False, ('2025', 'Q4'))
    assert (p.start, p.q_start, p.end) == (date(2025, 7, 1), date(2026, 1, 1), date(2026, 3, 31))
    assert fy.period(M3, '2026', 'Q2').prev is None                 # 사업연도 첫 분기
    p = fy.period(M8, '2026', 'Q3')                 # 8월 결산 사업보고서
    assert p.annual and p.end == date(2026, 8, 31) and p.start == date(2025, 9, 1)


def test_changed_fiscal_month():
    cc = '00155586'                                 # HLB이노베이션: 3월 → 12월(2023.04~12 아홉 달)
    p = fy.period(cc, '2023', 'Q4')
    assert p.annual and p.n == 3 and p.start == date(2023, 4, 1)
    assert fy.period(cc, '2024', 'Q1') is None      # 그 뒤로는 보통 회사
    assert fy.period(cc, '2023', 'Q1').reachable is False           # 2023년 사업보고서가 두 번 — DART는 나중 것만 준다


def test_learned_fiscal_month_is_kept():
    fy.remember(SEC, 6, '202706')
    fy._learned = None                              # 다시 읽어도
    assert fy.fiscal_month(SEC) == 6
    assert fy.period(SEC, '2026', 'Q3') is None     # 바꾸기 전은 그대로
    assert fy.period(SEC, '2027', 'Q3').rc == '11013'


@pytest.mark.parametrize('nm, cc, want', [
    ('반기보고서 (2026.06)', SEC, None),
    ('사업보고서 (2026.06)', M6, None),
    ('분기보고서 (2026.09)', M6, None),
    ('분기보고서 (2026.08)', SEC, (0, '')),         # 이름만으로는 결산월을 모른다
    ('반기보고서 (2026.12)', SEC, (6, '202706')),
    ('사업보고서 (2026.06)', SEC, (6, '202606')),
])
def test_implied_month(nm, cc, want):
    assert fy.implied_month(nm, cc) == want


# ── 2. 값 읽기 ────────────────────────────────────────
def _df(rows, **extra):
    base = {'sj_div': 'IS', 'account_id': '', 'account_nm': '', 'thstrm_amount': '', 'thstrm_add_amount': '',
            'frmtrm_q_amount': '', 'ord': '1', 'currency': 'KRW'}
    return pd.DataFrame([{**base, **r, **extra} for r in rows])


def _acc(aid, nm, a, add='', prior='', sj='IS'):
    return {'sj_div': sj, 'account_id': aid, 'account_nm': nm, 'thstrm_amount': str(a), 'thstrm_add_amount': str(add),
            'frmtrm_q_amount': str(prior)}


REV, OP, NI = 'ifrs-full_Revenue', 'dart_OperatingIncomeLoss', 'ifrs-full_ProfitLoss'


def _pick(df):
    return {c: a for c, (a, _) in cf._pick_accounts(df, lambda r: cf.parse_amount(str(r['thstrm_amount']))).items()}


def test_insurance_revenue_is_insurance_plus_investment():
    ins = [_acc('dart_OperatingIncomeInsurance', '보험영업수익', 1000), _acc('ifrs-full_InvestmentIncome', '투자영업수익', 300),
           _acc(OP, '영업이익', 50)]
    assert _pick(_df(ins))['revenue'] == 1300
    assert _pick(_df(ins + [_acc(REV, '매출액', 1290)]))['revenue'] == 1290     # 합계 줄이 있으면 그것
    assert _pick(_df([_acc(REV, '영업수익', 0)] + ins))['revenue'] == 1300        # 합계 줄이 0이면 쓰지 않음
    assert _pick(_df(ins[1:])).get('revenue') is None                            # 투자영업수익만으로는 매출이 아니다


def test_quarter_column_holding_year_to_date():
    five = [_acc(REV, '매출액', 300, 300), _acc(OP, '영업이익', 30, 30), _acc(NI, '당기순이익', 20, 20),
            _acc('x', '매출원가', 200, 200), _acc('y', '판매비와관리비', 70, 70)]
    assert cf._ytd_in_quarter(_df(five))
    assert not cf._ytd_in_quarter(_df(five[:4] + [_acc('y', '판매비와관리비', 70, 130)]))   # 하나라도 다르면 분기 값
    assert not cf._ytd_in_quarter(_df(five[:4]))                                             # 줄이 너무 적으면 판단하지 않음


def test_single_from_ytd(monkeypatch):
    seen = []
    monkeypatch.setattr(cf, '_stored_income_sum', lambda cc, fs, qs, cols: seen.append(qs) or {'revenue': 100})
    row = {'corp_code': SEC, 'corp_name': 'x', 'bsns_year': '2026', 'quarter': 'Q3', 'fs_div': 'CFS',
           'revenue': 300, 'operating_profit': 30}
    cf._single_from_ytd(row, None)
    assert seen == [[('2026', 'Q2'), ('2026', 'Q1')]]
    assert row['revenue'] == 200 and row['operating_profit'] is None      # 앞 분기 합을 모르는 칸은 비운다
    monkeypatch.setattr(cf, '_stored_income_sum', lambda *a: None)
    row = {**row, 'revenue': 300}
    cf._single_from_ytd(row, None)
    assert row['revenue'] == 300                                          # 앞 분기가 없으면(분할 신설) 그대로


# ── 3. 분기 단독 만들기 ───────────────────────────────
class _Dart:
    def __init__(self, reports):
        self.r, self.calls = reports, []

    def finstate_all(self, corp_code, bsns_year, reprt_code='11011', fs_div='CFS'):
        self.calls.append((str(bsns_year), reprt_code, fs_div))
        return self.r.get((str(bsns_year), reprt_code), pd.DataFrame())


def _row(cc, y, q, **v):
    return {'corp_code': cc, 'corp_name': 'x', 'stock_code': '001720', 'bsns_year': y, 'quarter': q, 'fs_div': 'CFS', **v}


def test_annual_report_of_march_company_uses_its_own_fiscal_year(monkeypatch):
    # 3월 결산 사업보고서(2026.03) = 2025.04~2026.03 → 같은 사업연도의 3분기 누적(2025.12)을 뺀다
    dart = _Dart({('2025', '11014'): _df([_acc(REV, '매출액', 30, 90), _acc(OP, '영업이익', 4, 9)])})
    monkeypatch.setattr(cf, '_unit_divisor', lambda *a: 1)
    out = cf.to_single_fiscal(dart, _row(M3, '2026', 'Q1', revenue=130, operating_profit=15), fy.period(M3, '2026', 'Q1'))
    assert dart.calls == [('2025', '11014', 'CFS')]
    assert (out['revenue'], out['operating_profit'], out['is_cumulative']) == (40, 6, False)


def test_single_is_blank_when_previous_report_is_missing():
    out = cf.to_single_fiscal(_Dart({}), _row(M3, '2026', 'Q1', revenue=130, operating_cashflow=20),
                              fy.period(M3, '2026', 'Q1'))
    assert out['revenue'] is None and out['operating_cashflow'] is None and out['is_cumulative'] is False


def test_quarter_report_income_is_not_subtracted(monkeypatch):
    monkeypatch.setattr(cf, '_unit_divisor', lambda *a: 1)
    dart = _Dart({('2026', '11013'): _df([_acc('ifrs-full_CashFlowsFromUsedInOperatingActivities', '영업활동현금흐름', 7, sj='CF')])})
    out = cf.to_single_fiscal(dart, _row(M3, '2026', 'Q3', revenue=130, operating_cashflow=20), fy.period(M3, '2026', 'Q3'))
    assert out['revenue'] == 130 and out['operating_cashflow'] == 13      # 손익은 분기 값, 현금흐름만 누적


# ── 4. 전년 같은 분기 ─────────────────────────────────
def test_prior_year_row_from_comparison_column():
    df = _df([_acc(REV, '매출액', 300, 500, 250), _acc(OP, '영업이익', 30, 50, 20), _acc(NI, '당기순이익', 9, 12, 8)])
    cf._stash_prior_year(df, {**_row(SEC, '2026', 'Q2'), 'currency': 'KRW'}, 'KRW')
    p = cf._PRIOR[(SEC, '2026', 'Q2')]
    assert (p['bsns_year'], p['quarter'], p['report_type'], p['is_cumulative']) == ('2025', 'Q2', cf.PRIOR_TYPE, False)
    assert (p['revenue'], p['operating_profit'], p['net_income']) == (250, 20, 8)
    assert 'total_assets' not in p


def test_prior_year_row_only_when_nothing_else_has_it(monkeypatch):
    saved = []
    monkeypatch.setattr(cf, 'batch_upsert', lambda sb, t, rows, *a, **k: saved.extend(rows))

    class Q:
        def __init__(self, rows): self.rows = rows
        def __getattr__(self, _): return lambda *a, **k: self

    class SB:
        def table(self, _): return Q([{'corp_code': 'HAVE'}])
    import db_utils
    monkeypatch.setattr(db_utils, 'fetch_all_pages', lambda q: q.rows)
    monkeypatch.setattr(cf, '_dart_has', lambda d, cc, y, q: cc == 'ONDART')
    rows = []
    for cc in ('HAVE', 'ONDART', 'NEW'):
        rows.append(_row(cc, '2026', 'Q2'))
        cf._PRIOR[(cc, '2026', 'Q2')] = {**_row(cc, '2025', 'Q2'), 'revenue': 1}
    assert cf.fill_prior_year(SB(), None, rows) == 1
    assert [r['corp_code'] for r in saved] == ['NEW'] and not cf._PRIOR


# ── 5. 실적 국면: 분기마다 연결 우선 ───────────────────
def _q(y, q, fs, rev, op=1, cum=False):
    return {'bsns_year': y, 'quarter': q, 'fs_div': fs, 'revenue': rev, 'operating_profit': op, 'is_cumulative': cum}


def test_stage_picks_basis_quarter_by_quarter():
    import earnings_stage as es
    v, fs = es.quarter_values([_q('2025', 'Q1', 'CFS', 10), _q('2025', 'Q1', 'OFS', 8), _q('2025', 'Q2', 'OFS', 9)])
    assert v == {(2025, 1): (10, 1), (2025, 2): (9, 1)} and fs == {(2025, 1): 'CFS', (2025, 2): 'OFS'}


def test_stage_first_consolidated_annual_report_falls_back_to_separate():
    import earnings_stage as es
    q = [_q('2025', f'Q{i}', 'OFS', 10) for i in (1, 2, 3)] + [_q('2025', 'Q4', 'CFS', 90, cum=True)]
    assert (2025, 4) not in es.quarter_values(q)[0]                       # 별도 4분기가 없으면 알 수 없다
    v, fs = es.quarter_values(q + [_q('2025', 'Q4', 'OFS', 12)])
    assert v[(2025, 4)][0] == 12 and fs[(2025, 4)] == 'OFS'
    v, _ = es.quarter_values(q + [_q('2025', f'Q{i}', 'CFS', 20) for i in (1, 2, 3)])
    assert v[(2025, 4)][0] == 30                                          # 연결 1~3분기가 있으면 빼서


def test_prior_year_row_is_skipped_when_fiscal_month_changed():
    cc = '00125576'                                 # 체시스: 2024 반기의 비교 칸은 2023.07~12
    df = _df([_acc(REV, '매출액', 300, 500, 250), _acc(OP, '영업이익', 30, 50, 20)])
    cf._stash_prior_year(df, {**_row(cc, '2024', 'Q2'), 'currency': 'KRW'}, 'KRW')
    assert not cf._PRIOR
    cf._stash_prior_year(df, {**_row(cc, '2025', 'Q2'), 'currency': 'KRW'}, 'KRW')
    assert len(cf._PRIOR) == 1


def test_separate_annual_uses_separate_basis(monkeypatch):
    monkeypatch.setattr(cf, '_unit_divisor', lambda *a: 1)
    monkeypatch.setattr(cf, 'collect_one', lambda d, cc, s, n, y, q, fs_order=None: _row(cc, y, q, revenue=100, operating_profit=9) | {'fs_div': fs_order[0]})
    monkeypatch.setattr(cf, 'get_q3_cumulative', lambda d, cc, y, fs='CFS': {'revenue': 70, 'operating_profit': 6} if fs == 'OFS' else None)
    out = cf.separate_annual(None, _row(SEC, '2025', 'Q4', revenue=130))
    assert (out['fs_div'], out['revenue'], out['operating_profit'], out['is_cumulative']) == ('OFS', 30, 3, False)
    ann = _row(SEC, '2025', 'Q4', revenue=130, is_cumulative=True)
    assert [(r['fs_div'], r['revenue']) for r in cf.with_separate_annual(None, ann)] == [('OFS', 30), ('CFS', 130)]
    assert cf.with_separate_annual(None, {**ann, 'is_cumulative': False}) == [{**ann, 'is_cumulative': False}]
    monkeypatch.setattr(cf, 'get_q3_cumulative', lambda *a, **k: None)
    assert cf.separate_annual(None, _row(SEC, '2025', 'Q4', revenue=130)) is None


def test_stage_history_marks_quarters_on_another_basis():
    import earnings_stage as es
    rows = [{**_q('2025', f'Q{i}', 'CFS' if i < 3 else 'OFS', 10 + i), 'stock_code': '000890'} for i in (1, 2, 3, 4)]
    rec = es.compute_all(rows)[0][0]
    assert rec['fs_div'] == 'OFS' and [h.get('fs') for h in rec['history']] == ['CFS', 'CFS', None, None]


@pytest.mark.parametrize('name,col', [
    ('영업이익(손실)', 'operating_profit'), ('Ⅴ. 영업이익(손실)', 'operating_profit'), ('영업순손익', 'operating_profit'),
    ('계속영업이익(손실)', None), ('비지배지분에 귀속될 계속영업이익(손실)', None), ('기타영업손익', None), ('기타 영업이익(비용)', None),
    ('계속영업기본주당이익(손실) - 보통주', None), ('순영업이익', None), ('총영업이익', None), ('기타의영업손익', None), ('신용손실충당금 반영전 영업이익', None),
    ('지분법 적용대상인 관계기업의 반기순손실에 대한 지분', None), ('후속적으로 당기순이익으로 재분류되는 항목', None),
    ('중단영업 연결반기순이익(손실)', None), ('재화의 판매로 인한 수익(매출액)에 대한 매출원가', 'cogs'),
    ('지배기업의 소유주에게 귀속되는 계속영업포괄손익', None), ('비지배지분에 귀속되는 계속영업포괄손익', None),
    ('지배기업의 소유주에게 귀속될 계속영업손익', 'net_income'), ('계속영업당기순이익', 'net_income'), ('당기순이익(손실)', 'net_income')])
def test_lines_that_only_look_like_operating_profit(name, col):
    assert cf.resolve_account(name) == col


def test_financial_company_takes_the_real_operating_profit_line():
    # 삼성생명 2024 1분기 줄 차례 — 귀속 · 계속영업 줄이 영업이익 · 당기순이익보다 먼저 나온다
    v = _pick(_df([_acc('ifrs-full_InvestmentIncome', '투자서비스수익', 7060), _acc('ifrs-full_RevenueFromInterest', '이자수익(매출액)', 2112),
               _acc('x1', '비지배지분에 귀속되는 계속영업포괄손익', 47), _acc('dart_OperatingIncomeInsurance', '보험영업수익', 2259),
               _acc('x2', '비지배지분에 귀속될 계속영업이익(손실)', 41), _acc('ifrs-full_ProfitLoss', '당기순이익(손실)', 663),
               _acc('ifrs-full_ProfitLossFromOperatingActivities', '영업이익(손실)', 746)]))
    assert (v['revenue'], v['operating_profit'], v['net_income']) == (7060 + 2259, 746, 663)


def test_net_income_is_the_total_line():
    part = _acc('x', '지배기업의 소유주에게 귀속되는 당기순이익(손실)', 90)
    assert _pick(_df([part, _acc(NI, '반기의 순이익', 100)]))['net_income'] == 100      # 지배주주 몫보다 합계
    assert _pick(_df([_acc('y', '당기순이익', 80), part, _acc(NI, '합계', 100)]))['net_income'] == 80   # 이름이 분명하면 그대로
    assert _pick(_df([part]))['net_income'] == 90                                       # 합계 줄이 없으면 있는 것
    assert _pick(_df([_acc('z', '계속기업당기순이익', 95), _acc(NI, '당기순이익(손실)', 100)]))['net_income'] == 100   # 세중 2024 1분기
    # 뉴인텍 2024 1분기: 손익계산서 이름이 '분기분손실'(오타)이라 현금흐름표의 조정 줄을 읽던 것
    assert _pick(_df([_acc(NI, '분기분손실', -8), _acc('w', '분기순이익조정을 위한 가감', 19, sj='CF')]))['net_income'] == -8
    assert _pick(_df([_acc(NI, '순이익', 100, sj='CF')])).get('net_income') is None     # 현금흐름표의 순이익은 쓰지 않음


def test_part_of_revenue_gives_way_to_the_total():
    goods = _acc('x', '상품매출액', 21)
    assert _pick(_df([goods, _acc(REV, '수익 합계', 117)]))['revenue'] == 117
    assert _pick(_df([goods, _acc(REV, '매출액', 117)]))['revenue'] == 117
    assert _pick(_df([goods]))['revenue'] == 21
    other = _acc('y', '기타수익(매출액)', 2)
    assert _pick(_df([_acc(REV, '수익 합계', 117), other, _acc('z', '재화의 판매로 인한 수익(매출액)', 115), goods]))['revenue'] == 117
