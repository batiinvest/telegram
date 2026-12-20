# -*- coding: utf-8 -*-
"""현금 버티기 칸(_pick_cash) 테스트 — DB·DART 없이.

지키려는 것(2026-12-19):
1. 같은 이름의 금융자산이 유동·비유동 양쪽에 있어도 DART 표시 순서(ord)로 구역을 나눠 따로 더한다
   (지아이이노베이션 2026 3분기: '당기손익-공정가치 측정 금융자산' 유동 102억 · 비유동 307억).
2. 채권·파생상품·관계기업 투자·법인세자산은 현금으로 치지 않는다.
3. 지분법투자(…UsingEquityMethod)에서 비유동 구역이 끊기지 않는다.
4. 하위 계정까지 겹쳐 합이 유동자산을 넘으면 그 칸은 비운다.
"""
import pandas as pd

import collect_financials as cf

COLS = ['sj_div', 'ord', 'account_id', 'account_nm', 'thstrm_amount']


def _df(lines):
    return pd.DataFrame([dict(zip(COLS, ('BS',) + tuple(x))) for x in lines], columns=COLS)


E = 100_000_000   # 억


def _gi():
    """지아이이노베이션 2026 3분기(OFS) 재무상태표 앞부분 — DART 응답 그대로의 순서."""
    return _df([
        (7, 'ifrs-full_Assets', '자산총계', 915 * E),
        (8, 'ifrs-full_CurrentAssets', '유동 자산', 288 * E),
        (9, 'ifrs-full_CashAndCashEquivalents', '현금및현금성자산', 109 * E),
        (10, 'ifrs-full_CurrentFinancialAssetsAtFairValueThroughProfitOrLoss', '당기손익-공정가치 측정 금융자산', 102 * E),
        (11, 'ifrs-full_CurrentTaxAssets', '당기 법인세자산', 5 * E),
        (12, 'ifrs-full_OtherCurrentAssets', '기타 유동 자산', 33 * E),
        (13, 'ifrs-full_OtherCurrentFinancialAssets', '기타금융자산', 40 * E),
        (14, 'ifrs-full_NoncurrentAssets', '비유동 자산', 627 * E),
        (15, 'ifrs-full_IntangibleAssetsOtherThanGoodwill', '무형자산', 16 * E),
        (17, 'ifrs-full_InvestmentsInAssociates', '관계기업투자', 1 * E),
        (18, 'ifrs-full_NoncurrentFinancialAssetsAtFairValueThroughProfitOrLoss', '당기손익-공정가치 측정 금융자산', 307 * E),
        (20, 'ifrs-full_OtherNoncurrentFinancialAssets', '기타금융자산', 45 * E),
        (21, 'ifrs-full_PropertyPlantAndEquipment', '유형자산', 141 * E),
        (24, 'dart_CapitalSurplus', '자본잉여금', 3992 * E),
        (32, 'ifrs-full_CurrentLiabilities', '유동 부채', 82 * E),
        (33, 'dart_ShortTermBorrowings', '단기금융부채', 10 * E),
    ])


def test_sections_split_by_ord():
    v = cf._pick_cash(_gi())
    assert v['cash_equivalents'] == 109 * E
    assert v['liquid_funds'] == (109 + 102 + 40) * E
    assert v['lt_fin_assets'] == (307 + 45) * E     # 관계기업투자 · 자본 · 부채 구역은 안 더함


def test_excludes_receivables_and_derivatives():
    df = _df([
        (1, 'ifrs-full_CurrentAssets', '유동자산', 700 * E),
        (2, 'ifrs-full_CashAndCashEquivalents', '현금및현금성자산', 218 * E),
        (3, 'dart_CurrentDerivativeAsset', '유동파생상품자산', 113 * E),
        (4, 'ifrs-full_OtherCurrentFinancialAssets', '매출채권 및 기타금융자산', 3 * E),
        (5, '-표준계정코드 미사용-', '당기손익공정가치측정금융자산', 28 * E),
        (6, 'ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents', '단기금융상품', 300 * E),
        (7, 'ifrs-full_NoncurrentAssets', '비유동자산', 250 * E),
        (8, 'ifrs-full_InvestmentsAccountedForUsingEquityMethod', '지분법투자', 50 * E),
        (9, 'ifrs-full_OtherNoncurrentFinancialAssets', '기타 비유동 금융자산', 18 * E),
    ])
    v = cf._pick_cash(df)
    assert v['liquid_funds'] == (218 + 28 + 300) * E
    assert v['lt_fin_assets'] == 18 * E             # 지분법투자에서 끊기지 않고, 투자 자체는 안 더함


def test_double_count_guard():
    df = _df([
        (1, 'ifrs-full_CurrentAssets', '유동자산', 100 * E),
        (2, 'ifrs-full_CashAndCashEquivalents', '현금및현금성자산', 80 * E),
        (3, 'ifrs-full_OtherCurrentFinancialAssets', '기타유동금융자산', 60 * E),
    ])
    v = cf._pick_cash(df)
    assert v['cash_equivalents'] == 80 * E
    assert v['liquid_funds'] is None                # 140 > 유동자산 100 → 겹침 의심, 비움


def test_no_ord_column():
    df = pd.DataFrame([{'sj_div': 'BS', 'account_id': 'x', 'account_nm': '현금및현금성자산', 'thstrm_amount': '1'}])
    assert cf._pick_cash(df) == dict.fromkeys(cf.CASH_COLS)


# ── 원문 재무상태표로 바로잡기(scripts/fix_cash_period.py, 2026-12-20) ──
# 결산 6개월 리츠는 한 사업연도에 반기보고서가 두 번이라 DART API가 늦은 것만 준다 → 저장된 행과 기간이 같은
# 보고서 원문(뷰어 HTML) 표에서 다시 계산한다. NH올원리츠 '반기보고서 (2026.03)' 연결 재무상태표 앞부분 그대로.
import importlib.util as _ilu
import pathlib as _pl

_spec = _ilu.spec_from_file_location(
    "fix_cash_period", _pl.Path(__file__).resolve().parent.parent / "scripts" / "fix_cash_period.py")
fcp = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(fcp)

_NH_HTML = """<html><body>
<table><tr><td>연결 재무상태표</td></tr><tr><td>제 13 기 반기말 2026.03.31 현재</td></tr>
<tr><td>제 12 기말 2025.12.31 현재</td></tr><tr><td>(단위 : 원)</td></tr></table>
<table><thead><tr><th></th><th>제 13 기 반기말</th><th>제 12 기말</th></tr></thead><tbody>
<tr><td>자산</td><td></td><td></td></tr>
<tr><td>유동자산</td><td>33,629,949,919</td><td>43,097,421,447</td></tr>
<tr><td>현금및현금성자산 (주5)</td><td>9,030,084,175</td><td>11,061,657,894</td></tr>
<tr><td>단기금융자산</td><td>15,735,541,427</td><td>23,569,938,752</td></tr>
<tr><td>당기손익-공정가치측정금융자산</td><td>1,425,188,105</td><td>1,183,337,388</td></tr>
<tr><td>매출채권및기타채권</td><td>6,276,004,886</td><td>6,119,828,116</td></tr>
<tr><td>기타유동자산</td><td>1,163,131,326</td><td>1,162,659,297</td></tr>
<tr><td>비유동자산</td><td>883,894,391,493</td><td>885,669,175,876</td></tr>
<tr><td>투자부동산</td><td>846,091,558,794</td><td>847,939,564,260</td></tr>
<tr><td>투자자산</td><td>36,073,961,600</td><td>36,106,361,600</td></tr>
<tr><td>자산총계</td><td>917,524,341,412</td><td>928,766,597,323</td></tr>
<tr><td>부채</td><td></td><td></td></tr>
<tr><td>유동부채</td><td>154,998,670,197</td><td>158,716,743,026</td></tr>
</tbody></table>
<table><tr><td>연결 포괄손익계산서</td></tr><tr><td>(단위 : 원)</td></tr></table>
</body></html>"""


def test_parse_bs_html_matches_stored_period():
    bs, ta = fcp.parse_bs_html(_NH_HTML)
    assert ta == 917_524_341_412                       # 저장된 2026 Q2 행의 자산총계(9,175억)와 같은 기간
    got = cf._pick_cash(bs)
    assert got["cash_equivalents"] == 9_030_084_175   # 주석 번호 '(주5)'를 떼고 현금으로 읽음
    assert got["liquid_funds"] == 9_030_084_175 + 15_735_541_427 + 1_425_188_105
    assert got["lt_fin_assets"] == 0                   # 투자자산은 금융자산 이름이 아님(API 판정과 같음)


def test_parse_bs_html_unit_thousand():
    html = _NH_HTML.replace("(단위 : 원)", "(단위 : 천원)", 1)
    bs, ta = fcp.parse_bs_html(html)
    assert ta == 917_524_341_412 * 1_000


def test_close_and_doc_pick():
    assert fcp.close(917_524_341_412, 917_524_341_412) and not fcp.close(8355, 9175) and not fcp.close(None, 9175)
    assert not fcp.close(659_113_903_261, 661_800_000_000)   # 이리츠코크렙 2026.09 대 2026.03 — 0.4% 차이도 다른 기간
    subs = pd.DataFrame({"title": ["1. 요약재무정보", "2. 연결재무제표", "3. 연결재무제표 주석", "4. 재무제표"],
                         "url": ["a", "b", "c", "d"]})
    assert fcp._bs_doc_url(subs, True) == "b" and fcp._bs_doc_url(subs, False) == "d"
