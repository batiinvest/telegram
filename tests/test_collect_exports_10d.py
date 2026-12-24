"""collect_exports_10d — 조업일수 규칙과 응답 풀기 (DB·네트워크 불요).

조업일수 기대값은 관세청·산업통상부 발표문과 보도에 적힌 숫자다(2026-12-25 확인)."""
from datetime import date, timedelta

import pytest

import collect_exports_10d as c

# 2026년 평일 휴장일 — 거래일 달력(fear_greed_daily) 대신
OFF26 = {'01-01', '02-16', '02-17', '02-18', '03-02', '05-01', '05-05', '05-25', '06-03', '07-17', '08-17',
         '09-24', '09-25', '10-05', '10-09', '12-25', '12-31'}
CAL = {d.isoformat() for d in (date(2026, 1, 1) + timedelta(i) for i in range(365))
       if d.weekday() < 5 and d.isoformat()[5:] not in OFF26}


@pytest.mark.parametrize('ym,per,want', [
    ('2024-05', '20', 12.5), ('2025-05', '20', 12.5), ('2026-05', '20', 13.5),    # 노동절·어린이날·부처님오신날
    ('2025-02', '20', 15.5), ('2026-02', '20', 13.0),                             # 설 연휴가 1월 / 2월
    ('2024-12', '20', 16.0), ('2025-12', '20', 16.5), ('2026-12', '20', 15.5),
    ('2025-11', '10', 7.0), ('2026-11', '10', 7.5), ('2025-11', '20', 15.5),
    ('2024-02', 'm', 20.5),                                                       # 토요일 설날은 0
    ('2025-12', 'm', 24.0),                                                       # 12월 31일은 증시만 쉰다
])
def test_customs_days(ym, per, want):
    end = c.period_end(ym, per)
    assert c.customs_days(end.replace(day=1), end, CAL) == want


def test_days_after_calendar_use_named_holidays():
    # 달력이 12-23까지만 있어도 성탄절은 쉬는 날, 나머지 평일은 일하는 날로 센다
    cal = {d for d in CAL if d <= '2026-12-23'}
    assert c.customs_days(date(2026, 12, 21), date(2026, 12, 31), cal) == 3 + 1 + 0 + .5 + 4


def _raw(mon, dt, base):
    return {'priodYear': mon[:4], 'priodMon': mon, 'priodDt': dt, **{f'itemUsdAmt{i:02d}': f' {base + i:,}' for i in range(11)}}


def test_rows_and_build():
    rows = c._rows_of([_raw('202611', '01~10', 1000), _raw('202611', '01~30', 5000), _raw('202611', '01~20', 3000)])
    assert rows[('2026-11', 'm')][:2] == [5000, 5001]
    p = c.build({k: rows for k in c.NAMES}, CAL)
    assert [r[1] for r in p['rows']] == ['10', '20', 'm']
    assert p['rows'][0][2] == 7.5


def test_rejects_odd_or_mismatched():
    with pytest.raises(RuntimeError):
        c._rows_of([_raw('202611', '01~25', 1)])
    with pytest.raises(RuntimeError):
        c._rows_of([{**_raw('202611', '01~10', 1), 'itemUsdAmt03': ''}])
    a, b = c._rows_of([_raw('202611', '01~10', 1)]), c._rows_of([_raw('202611', '01~10', 2)])
    with pytest.raises(RuntimeError):
        c.build({'ei': a, 'ec': b, 'ii': a, 'ic': a}, CAL)
    with pytest.raises(RuntimeError):
        c.build({'ei': a, 'ec': {}, 'ii': a, 'ic': a}, CAL)


def test_names_have_total_plus_ten():
    assert all(len(v) == 11 and v[0] == '전체' for v in c.NAMES.values())
