# -*- coding: utf-8 -*-
"""재무상태표 세 합계(_bs_totals)와 지난 행 바로잡기(scripts/fix_bs_totals.py) 테스트 — DB·DART 없이 (2026-12-29).

줄은 DART 응답 그대로. 지키려는 것:
1. 합계 줄 이름이 '자산계'·'총부채'·'분기말자본'·'자 본 총 계'여도 읽는다.
2. '부채와자본총계'(= 자산총계)나 자본금을 총자본·부채총계로 읽지 않는다.
3. 표준 계정이 엉뚱한 줄에 달려 있으면 자산 = 부채 + 자본이 맞는 짝을 고른다.
4. 보고서 자체가 안 맞으면 손대지 않는다.
"""
import pandas as pd
import pytest

import collect_financials as cf
from scripts import fix_bs_totals as fx

NO = '-표준계정코드 미사용-'
A, L, E, EL = 'ifrs-full_Assets', 'ifrs-full_Liabilities', 'ifrs-full_Equity', 'ifrs-full_EquityAndLiabilities'


def _df(*lines, sj='BS'):
    return pd.DataFrame([(sj, i) + x for i, x in enumerate(lines)], columns=['sj_div', 'ord', 'account_id', 'account_nm', 'thstrm_amount'])


def tot(*lines):
    return tuple(cf._bs_totals(_df(*lines)).values())


@pytest.mark.parametrize('a, l, e', [('자산계', '부채계', '자본총계'), ('총자산', '총부채', '분기말자본'), ('자산', '부채', '자본'),
                                     ('자산합계(A)', '부채합계(B)', '기말')])
def test_other_names_with_standard_account(a, l, e):
    assert tot((A, a, '650025520294'), (L, l, '244890722210'), (E, e, '405134798084')) == (650025520294, 244890722210, 405134798084)


def test_names_without_standard_account():
    """젬백스 2025 3분기 — 자본 줄에 표준 계정이 없다. 자본금(21,195,196,500)이 총자본으로 저장돼 있었다."""
    assert tot((NO, '자 본 총 계', '50300412657'), (A, '자산총계', '157666284549'), (NO, '자본금', '21195196500'),
               (EL, '부 채 및 자 본 총 계', '157666284549'), (L, '부채총계', '107365871892')) == (157666284549, 107365871892, 50300412657)


def test_standard_account_on_a_wrong_line():
    """제일엠앤에스 2024 — '자본총계(D)'가 아닌 줄(부채와 자본의 합)에도 자본총계 표준 계정이 달려 있다."""
    assert tot((A, '자산총계', '476205807798'), (E, '자본총계(E=C+D)', '476205807798'), (E, '자본총계(D)', '-19844926611'),
               (L, '부채총계(A)', '496050734409')) == (476205807798, 496050734409, -19844926611)


def test_blank_assets_uses_the_other_side():
    """서부T&D 2024 3분기 — 자산총계 칸이 비었다. 부채와자본총계가 같은 값이다."""
    assert tot((A, '자산총계', ''), (L, '부채총계', '1388291469149'), (E, '자본총계', '981953435003'),
               (EL, '자본과부채총계', '2370244904152')) == (2370244904152, 1388291469149, 981953435003)


def test_statement_that_does_not_add_up_is_left():
    """디와이파워 2026 3분기 — 자산총계와 부채와자본총계가 다르다. 어느 쪽이 틀렸는지 모르므로 고르지 않는다."""
    assert tot((A, '자산총계', '395568047566'), (L, '부채총계', '100265197689'), (E, '자본총계', '322078942157'),
               (EL, '자본과부채총계', '422344139846')) == ()
    assert cf._bs_totals(None) == {} and tot((A, '자산총계', '9')) == ()
    assert cf._bs_totals(_df((A, '자산총계', '3'), (L, '부채총계', '1'), (E, '자본총계', '2'), sj='CF')) == {}


def test_totals_ok():
    ok = lambda a, l, e: cf._totals_ok(dict(zip(cf._BS_TOTALS, (a, l, e))))
    assert ok(100, 40, 60) and ok(100, 130, -30) and ok(10**12, 4 * 10**11, 6 * 10**11 + 10**6)
    assert not ok(100, 40, 100) and not ok(100, None, 60) and not ok(0, 0, 0) and not ok(10**12, 4 * 10**11, 6 * 10**11 + 10**8)


ROW = dict(total_assets=856, total_liabilities=80, total_equity=856, net_income=66, parent_equity=None, near=800, latest=False,
           debt_ratio=9.35, roe=7.71, roa=7.71, fs_div='CFS')
BS = [[A, '자산총계', '856', 1], [L, '부채총계', '80', 2], [E, '자본', '776', 3]]
M = {'자산총계': '856', '부채총계': '80', '자본총계': '776'}


def plan(row=None, bs=BS, m=M, ccy='KRW'):
    return fx.decide({**ROW, **(row or {})}, {'bs': bs, 'ccy': ccy}, m)


def test_plan_fixes_only_what_differs():
    assert plan() == ({'total_equity': 776, 'debt_ratio': 10.31, 'roe': 8.51}, '두 자료 같음')
    assert plan({'total_equity': 776, 'debt_ratio': 10.31, 'roe': 8.51})[0] == {}
    new, _ = plan(dict.fromkeys(('total_assets', 'total_liabilities', 'total_equity', 'debt_ratio', 'roe', 'roa'), None))
    assert new == {'total_assets': 856, 'total_liabilities': 80, 'total_equity': 776, 'debt_ratio': 10.31, 'roe': 8.51, 'roa': 7.71}


def test_plan_refuses():
    assert plan(m={'자산총계': '900', '부채총계': '80', '자본총계': '820'}) == ({}, '두 자료 다름')
    assert plan({'near': 1}) == ({}, '이웃 분기와 단위가 다름')
    assert plan(bs=[], m={}) == ({}, 'DART에 값 없음')
    zero = [[A, '자산총계', '0', 1], [L, '부채총계', '0', 2], [E, '자본총계', '0', 3]]
    assert plan(bs=zero, m={}) == ({}, 'DART에 값 없음')


def test_plan_converts_with_the_stored_rate():
    r = dict(total_assets=8560, total_liabilities=800, total_equity=8560, near=8000)
    assert plan(r, ccy='USD')[0]['total_equity'] == 7760
    r = dict(total_assets=0, total_liabilities=0, total_equity=7760, near=8000)      # 엘브이엠씨 — 자산·부채가 0으로 저장
    new = plan(r, ccy='USD')[0]
    assert (new['total_assets'], new['total_liabilities'], 'total_equity' in new) == (8560, 800, False)


def test_plan_fills_parent_only_for_the_latest_quarter():
    assert plan({'latest': True})[0]['parent_equity'] == 776
    assert 'parent_equity' not in plan({'latest': True, 'parent_equity': 700})[0]
