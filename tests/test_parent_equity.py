# -*- coding: utf-8 -*-
"""지배지분(_pick_parent_equity) 테스트 — DB·DART 없이. 줄은 DART 2026 3분기 응답 그대로(12-29).

지키려는 것: 투자노트 목표PB가 원본처럼 지배기업 소유주 몫을 쓴다.
1. 총자본·비지배지분을 지배지분으로 잘못 읽지 않는다.
2. 비지배지분이 음수면 지배지분이 총자본보다 크다(에스티팜).
3. 별도 재무제표는 총자본 그대로.
4. 지배·비지배 줄이 모두 없는 연결은 총자본 그대로(원본의 에스엔시스·메디아나와 같음).
5. 외화·단위 오류는 저장된 총자본과 같은 단위로 옮기고, 다른 기간 보고서는 버린다.
"""
import pandas as pd
import pytest

import collect_financials as cf
from scripts.backfill_parent_equity import convert

COLS = ['sj_div', 'ord', 'account_id', 'account_nm', 'thstrm_amount']


def _df(*lines, sj='BS'):
    return pd.DataFrame([(sj,) + x for x in lines], columns=COLS)


DOOSAN = _df((25, 'ifrs-full_InvestmentAccountedForUsingEquityMethod', '관계기업및공동기업투자', '489610000000'),
             (35, 'ifrs-full_Equity', '자본총계', '12807021000000'),
             (36, 'ifrs-full_EquityAttributableToOwnersOfParent', '지배기업 소유주지분', '2465767000000'),
             (42, 'ifrs-full_NoncontrollingInterests', '비지배지분', '10341254000000'),
             (43, 'ifrs-full_EquityAndLiabilities', '부채와 자본총계', '35063381000000'))
STPHARM = _df((28, 'ifrs-full_Equity', '자본총계', '610723323037'),
              (29, 'ifrs-full_EquityAttributableToOwnersOfParent', '지배기업 소유주지분', '611219610468'),
              (35, 'ifrs-full_NoncontrollingInterests', '비지배지분', '-496287431'))


def pick(df, fs='CFS'):
    return cf._pick_parent_equity(df, fs)['parent_equity']


def test_standard_account():
    assert pick(DOOSAN) == 2465767000000
    assert pick(STPHARM) == 611219610468


def test_separate_statement_uses_total():
    assert pick(_df((27, 'ifrs-full_Equity', '자본총계', '329327646331')), 'OFS') == 329327646331


@pytest.mark.parametrize('nm', ['지배기업의 소유주에게 귀속되는 자본', '지배주주지분', 'Ⅰ. 지배기업 소유주지분', '지배기업소유주지분 합계'])
def test_name_only(nm):
    df = _df((1, '-표준계정코드 미사용-', nm, '70'), (2, '-표준계정코드 미사용-', '비지배지분', '30'),
             (3, 'ifrs-full_Equity', '자본총계', '100'))
    assert pick(df) == 70


def test_total_minus_nci():
    df = _df((1, 'ifrs-full_NoncontrollingInterests', '비지배지분', '30'), (2, 'ifrs-full_Equity', '자본총계', '100'))
    assert pick(df) == 70


def test_no_minority_line_means_total():
    assert pick(_df((28, 'ifrs-full_Equity', '자본총계', '174430048152'))) == 174430048152


def test_minority_liability_is_not_equity():
    """미래에셋벤처투자 2026 3분기 — '비지배지분부채'는 펀드를 연결하며 생긴 부채라 자본에서 빼지 않는다."""
    df = _df((1, 'ifrs-full_Equity', '자본총계', '379424170250'), (2, '-표준계정코드 미사용-', '비지배지분부채', '635179556767'))
    assert pick(df) == 379424170250


def test_blank_when_unknown():
    assert pick(None) is None
    # 손익계산서의 '지배기업 소유주지분'(순이익 몫)은 재무상태표 값이 아니다
    assert pick(_df((9, 'ifrs-full_ProfitLossAttributableToOwnersOfParent', '지배기업 소유주지분', '5'), sj='IS')) is None


def test_converted_like_total_equity():
    assert set(cf.PARENT_COLS) <= cf._FX_BS_COLS          # 외화 환산·단위 나누기를 총자본과 똑같이 받는다
    row = {'total_equity': 100_000, 'parent_equity': 70_000}
    cf._apply_divisor(row, 1000)
    assert row == {'total_equity': 100, 'parent_equity': 70}


def test_total_equity_by_standard_account():
    """이름이 '분기말자본'·'자본'이면 이름표에 없어 총자본이 비었다(코오롱글로벌·조광페인트 2026 3분기)."""
    df = _df((40, 'ifrs-full_Equity', '분기말자본', '709198867017'), (41, 'ifrs-full_EquityAndLiabilities', '부채및자본총계', '9'))
    # '부채및자본총계'(= 자산총계)를 총자본으로 읽으면 안 된다 — 리노공업이 그렇게 저장돼 있었다
    assert [cf.resolve_account(x) for x in ('부채및자본총계', '부채와 자본총계', '자본총계', '자본 총계')] == [None, None, 'total_equity', 'total_equity']
    assert 'total_equity' not in cf._pick_accounts(df, lambda r: cf.parse_amount(str(r['thstrm_amount'])))
    assert cf._std_total_equity(df) == 709198867017
    assert cf._std_total_equity(_df((1, 'ifrs-full_Assets', '자산총계', '9'))) is None


def test_backfill_convert():
    assert convert(70, 100, 100, 'KRW') == (70, '그대로')
    assert convert(358894777, 379594023, 512641728062, 'USD')[0] == round(512641728062 * 358894777 / 379594023)
    assert convert(70_000, 100_000, 100, 'KRW') == (70, '단위')
    assert convert(70, 100, 98, 'KRW')[0] is None          # 다른 기간 보고서
    assert convert(None, 100, 100, 'KRW')[0] is None
    assert convert(70, 100, None, 'KRW')[0] is None


def test_missing_column_is_skipped(monkeypatch):
    """SQL로 칸을 만들기 전에는 이 칸을 넣지 않아야 재무 저장이 통째로 실패하지 않는다."""
    class T:
        def table(self, *_): return self
        select = limit = table
        def execute(self): raise RuntimeError('{"code":"42703","message":"column does not exist"}')
    monkeypatch.setattr(cf, '_COLS_OK', {})
    monkeypatch.setattr(cf, '_get_sb', lambda: T())
    assert cf._parent_col_ok() is False
    assert cf._COLS_OK[cf.PARENT_COLS] > 0 and cf.CASH_COLS not in cf._COLS_OK
