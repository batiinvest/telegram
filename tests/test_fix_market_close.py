# -*- coding: utf-8 -*-
"""지난 날 종가 바로잡기(scripts/fix_market_close.py)와 늦은 수집의 종가(market_close.late_close) — 2026-12-23.

숫자는 실제 값이다: 2026-11-19(수능일 15:45에 수집) 화인베스틸 872 → 1,038,
12-22 21시 삼성전자 현재가 177,600 · 15:30 분봉 178,900. DB · KIS는 가짜(외부 의존 없음).
"""
import datetime as dt
import types

import pytest

import market_close as mc
from scripts import fix_market_close as fx


def bar(close, change, sign, high, low, vol, value=1_000_000):
    return {'stck_clpr': str(close), 'prdy_vrss': str(change), 'prdy_vrss_sign': sign, 'stck_hgpr': str(high),
            'stck_lwpr': str(low), 'acml_vol': str(vol), 'acml_tr_pbmn': str(value)}


def row(**more):
    return {'stock_code': '000001', 'corp_name': '가', 'base_date': '2026-11-26', 'price': 1000, 'price_change': -50,
            'price_change_rate': -4.76, 'price_change_sign': '5', 'high_price': 1060, 'low_price': 990,
            'volume': 900, 'trading_value': 900_000, 'volume_change_rate': 90.0, 'listing_shares': 1_000_000,
            'market_cap': 1_000_000_000, 'vol_turnover': 0.09, 'eps': 100, 'bps': -500, 'per': 10.0, 'pbr': -2.0,
            'w52_high': 2000, 'w52_high_date': '2026-03-02', 'w52_low': 990, 'w52_low_date': '2026-11-26',
            'hgpr_cls': '신저가', 'hgpr_cls_code': '신저가', **more}


PREV = {'w52_high': 2000, 'w52_high_date': '2026-03-02', 'w52_low': 1005, 'w52_low_date': '2026-11-20'}


def test_every_price_column_follows_the_daily_bar():
    got = fx.patch_row(row(), bar(1100, 50, '2', 1110, 1010, 1000, 1_050_000), bar(1050, 0, '3', 1, 1, 2000), PREV)
    assert got == {'price': 1100, 'price_change': 50, 'price_change_rate': 4.76, 'price_change_sign': '2',
                   'high_price': 1110, 'low_price': 1010, 'volume': 1000, 'trading_value': 1_050_000,
                   'volume_change_rate': 50.0, 'market_cap': 1_100_000_000, 'vol_turnover': 0.1,
                   'per': 11.0, 'pbr': -2.2,
                   'w52_low': 1005, 'w52_low_date': '2026-11-20', 'hgpr_cls': None, 'hgpr_cls_code': None}


def test_a_correct_row_is_left_alone():
    right = row(volume_change_rate=45.0)
    assert fx.patch_row(right, bar(1000, -50, '5', 1060, 990, 900, 900_000), bar(1050, 0, '3', 1, 1, 2000), PREV) == {}


def test_a_day_without_trades_keeps_its_empty_columns():
    halted = row(volume=None, trading_value=None, high_price=None, low_price=None, vol_turnover=None,
                 volume_change_rate=None, price_change=0, price_change_rate=0.0, price_change_sign='3')
    assert fx.patch_row(halted, bar(1000, 0, '0', 0, 0, 0, 0), None, PREV) == {}


@pytest.mark.parametrize('high, low, expect', [
    (2100, 1010, {'w52_high': 2100, 'w52_high_date': '2026-11-26', 'w52_low': 1005, 'w52_low_date': '2026-11-20',
                  'hgpr_cls_code': '신고가'}),                           # 마지막 한 시간에 신고가 · 신저가는 장후 값이었다
    (1060, 1000, {'w52_low': 1000}),                                      # 그래도 신저가 — 값만 바뀐다
    (1060, 1005, {'w52_low': 1005, 'w52_low_date': '2026-11-20', 'hgpr_cls_code': None}),   # 옛 기록과 같으면 옛 날짜
    (1060, 980, {'w52_low': 980}),
])
def test_52_week_marks_are_rebuilt_from_the_corrected_range(high, low, expect):
    got = fx.patch_row(row(), bar(1000, -50, '5', high, low, 900, 900_000), None, PREV)
    marks = {k: v for k, v in got.items() if k.startswith('w52') or k == 'hgpr_cls_code'}
    assert marks == expect


def test_affected_days_are_those_that_looked_back_at_it():
    cal = [f'2026-01-{d:02d}' for d in range(1, 31)]                       # 날짜 30개를 거래일로 본다
    assert fx.affected_days(cal, '2026-01-01') == ['2026-01-01', '2026-01-06', '2026-01-07', '2026-01-08',
                                                   '2026-01-22', '2026-01-23', '2026-01-24']
    assert fx.affected_days(cal, '2026-01-30') == ['2026-01-30']


def test_returns_that_cannot_be_recomputed_are_moved_not_erased():
    saved = {'price': 1100, 'week_return': 1.0, 'month_return': 2.0, 'quarter_return': 10.0, 'year_return': None}
    computed = {'week_return': 11.1, 'month_return': 2.0, 'quarter_return': None, 'year_return': None}
    # 3달 전 종가는 지워졌다 — +10%였던 1,000원이 1,100원이 됐으니 +21%
    assert fx.merge_returns(saved, computed, old_price=1000) == {'week_return': 11.1, 'quarter_return': 21.0}
    assert fx.merge_returns(saved, computed) == {'week_return': 11.1}       # 그날 종가가 안 바뀐 날은 손대지 않는다


# ── 늦은 수집 ───────────────────────────────────────────────

EVENING = {'stck_prpr': '177600', 'prdy_vrss': '-8000', 'prdy_ctrt': '-4.31', 'prdy_vrss_sign': '5',
           'stck_sdpr': '185600', 'stck_mxpr': '241000', 'stck_llam': '130000', 'lstn_stcn': '5846278608',
           'hts_avls': '10382990', 'eps': '6564.00', 'bps': '63997.00', 'per': '27.06', 'pbr': '2.78',
           'stck_hgpr': '185600', 'acml_vol': '14124846'}


@pytest.fixture
def kis(monkeypatch):
    """분봉 API 흉내 — kis.bar를 돌려주고 물어본 시각을 kis.asked에 남긴다."""
    k = types.SimpleNamespace(bar={'stck_bsop_date': '20261222', 'stck_cntg_hour': '153000', 'stck_prpr': '178900'},
                              asked=[])

    def kis_get(tr_id, path, params, custtype=None):
        k.asked.append(params['FID_INPUT_HOUR_1'])
        if isinstance(k.bar, Exception):
            raise k.bar
        return {'rt_cd': '0', 'output2': [k.bar] if k.bar else []}
    import managers
    monkeypatch.setattr(managers, 'kis_auth', types.SimpleNamespace(kis_get=kis_get))
    monkeypatch.setattr(mc.market_timer, 'is_kr_holiday', lambda *a: False)
    return k


def at(text):
    return dt.datetime.strptime(text, '%Y-%m-%d %H:%M')


def test_late_collection_stores_the_official_close(kis):
    got = mc.late_close('005930', EVENING, at('2026-12-22 19:30'))
    assert (got['stck_prpr'], got['prdy_vrss'], got['prdy_ctrt'], got['prdy_vrss_sign']) == ('178900', '-6700', '-3.61', '5')
    assert (got['per'], got['pbr'], got['hts_avls']) == ('27.25', '2.80', '10458992')
    assert got['stck_hgpr'] == '185600' and EVENING['stck_prpr'] == '177600'      # 나머지 칸과 원본은 그대로


@pytest.mark.parametrize('now', ['2026-12-22 12:00', '2026-12-22 15:50', '2026-12-23 07:30'])
def test_on_time_collection_does_not_ask_again(kis, now):
    assert mc.late_close('005930', EVENING, at(now)) is EVENING and kis.asked == []


def test_csat_day_uses_the_later_last_bar(kis):
    kis.bar = {'stck_bsop_date': '20271118', 'stck_cntg_hour': '163000', 'stck_prpr': '178900'}
    assert mc.late_close('005930', EVENING, at('2027-11-18 16:50')) is EVENING     # 아직 막 마감 — 현재가가 종가
    assert mc.late_close('005930', EVENING, at('2027-11-18 18:00'))['stck_prpr'] == '178900'
    assert kis.asked == ['163000']


@pytest.mark.parametrize('answer', [
    None, RuntimeError('끊김'),
    {'stck_bsop_date': '20261221', 'stck_cntg_hour': '153000', 'stck_prpr': '185600'},   # 어제 봉
    {'stck_bsop_date': '20261222', 'stck_cntg_hour': '151900', 'stck_prpr': '178000'},   # 마지막 봉이 아니다
])
def test_without_the_last_bar_the_received_price_stays(kis, answer):
    kis.bar = answer
    assert mc.late_close('005930', EVENING, at('2026-12-22 19:30')) is EVENING


@pytest.mark.parametrize('price, sign', [('241000', '1'), ('130000', '4'), ('185600', '3'), ('190000', '2')])
def test_sign_marks_the_daily_limits(kis, price, sign):
    kis.bar = {**kis.bar, 'stck_prpr': price}
    assert mc.late_close('005930', EVENING, at('2026-12-22 19:30'))['prdy_vrss_sign'] == sign
