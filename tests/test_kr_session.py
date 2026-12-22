# -*- coding: utf-8 -*-
"""수능일(정규장 10:00~16:30) — 장중 값을 종가로 저장하거나 '종가'라고 적지 않는다 (2026-12-22).

2026-11-19에 평소처럼 15:45에 마감 수집을 돌려 2,568종목 중 2,192종목의 종가가 틀리게 저장됐다."""
import datetime as dt
import re
from pathlib import Path

import pytest

import kr_session as ks

CSAT, USUAL = dt.date(2027, 11, 18), dt.date(2027, 11, 17)


def test_confirmed_days_are_november_thursdays():
    for day in ks.LATE_DAYS:
        assert day.month == 11 and day.weekday() == 3 and 14 <= day.day <= 21


def test_only_that_day_is_shifted():
    at = lambda day, hh, mm: ks.regular_clock(dt.datetime(day.year, day.month, day.day, hh, mm))
    assert at(CSAT, 16, 45) == dt.time(15, 45) and at(USUAL, 16, 45) == dt.time(16, 45)
    assert at(CSAT, 0, 30) == dt.time(0, 0)          # 전날로 넘어가지 않는다
    assert ks.late_at('15:45') == '16:45'


@pytest.mark.parametrize('day, ran', [(USUAL, ['평소']), (CSAT, ['수능일'])])
def test_exactly_one_of_the_two_slots_runs(day, ran):
    got = []

    def job(tag):
        def job_collect_market_closing():
            got.append(tag)
        return job_collect_market_closing
    for late, tag in ((False, '평소'), (True, '수능일')):
        slot = ks.only_when(late, job(tag), today=lambda: day)
        assert slot.__name__ == 'job_collect_market_closing'      # 미실행 탐지가 이름으로 찾는다
        slot()
    assert got == ran


def test_missing_year_is_reported_from_september():
    assert ks.missing_year(dt.date(2027, 10, 1)) == 0
    assert ks.missing_year(dt.date(2035, 8, 31)) == 0
    assert ks.missing_year(dt.date(2035, 9, 1)) == 2035


def test_schedule_keeps_the_closing_run_first():
    """수능일엔 마감 수집과 수급이 둘 다 16:45 — 등록한 순서로 돌므로 마감 수집이 앞에 있어야 17:00 전에 끝난다."""
    src = (Path(__file__).parent.parent / 'run_all.py').read_text(encoding='utf-8')
    for at, job in (('15:45', 'job_collect_market_closing'), ('16:02', '_threaded(job_sio)'),
                    ('16:10', '_threaded(job_collect_macro)'), ('16:30', 'job_portfolio_nav')):
        assert src.count(f'_after_close("{at}", {job})') == 1
        assert not re.search(rf'\.at\("{at}"\)\.do\(', src)       # 옛 등록이 남으면 수능일에 두 번 돈다
    assert src.index('_after_close("15:45"') < src.index('.at("16:45")')
