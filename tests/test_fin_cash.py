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
