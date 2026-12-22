"""
kr_session.py — 국내 증시 정규장이 한 시간 늦는 날(수능일) (표준 라이브러리만)
──────────────────────────────────────────────────────────────────────────────
수능일에는 정규장이 10:00~16:30이고 장후 거래도 한 시간씩 밀린다.
2026-11-19에는 평소처럼 15:45에 마감 수집을 돌려 장중 가격이 종가로 저장됐다
(2,568종목 중 2,192종목이 공식 종가와 다름, 매크로 지수도 16:10 장중 값).

  · market_close  : '종가'로 보는 시간대(15:40~16:00)를 그날만 16:40~17:00으로 옮긴다.
  · run_all       : 정규장 마감에 붙은 잡(_after_close)을 그날만 한 시간 뒤에 돌린다.

날짜는 규칙으로 계산하지 않는다 — 보통 11월 셋째 목요일이지만 2017년(지진)과 2020년(코로나)처럼 바뀐다.
교육부 발표로 확인한 날만 적고, 비어 있는 해는 9월부터 봇이 켜질 때 관리자 방에 알린다(missing_year).
시험이 미뤄지면 원래 날짜도 거래 시간은 그대로 늦을 수 있다(2017-11-16) — 거래소 공지를 보고 둘 다 적는다.
"""
import datetime as _dt
import functools

SHIFT = _dt.timedelta(hours=1)

LATE_DAYS = frozenset({
    _dt.date(2026, 11, 19),     # 2027학년도 — 거래소 10:00~16:30
    _dt.date(2027, 11, 18),     # 2028학년도 — 교육부 2025-06-01 발표
    _dt.date(2028, 11, 16),     # 2029학년도 — 교육부 2026-08-18 발표
})


def is_late(day: _dt.date) -> bool:
    """정규장이 한 시간 늦게 끝나는 날인지."""
    return day in LATE_DAYS


def regular_clock(now: _dt.datetime) -> _dt.time:
    """평소 시간표로 바꾼 시각 — 수능일 16:45는 평소 15:45와 같다. 다른 날은 그대로."""
    if is_late(now.date()):
        now = max(now - SHIFT, now.replace(hour=0, minute=0, second=0, microsecond=0))
    return now.time()


def late_at(at: str) -> str:
    """예약 시각 'HH:MM' → 수능일에 돌 시각(한 시간 뒤)."""
    return (_dt.datetime.strptime(at, '%H:%M') + SHIFT).strftime('%H:%M')


def only_when(late: bool, job_fn, today=_dt.date.today):
    """수능일(late=True) 또는 평소(False)에만 job_fn을 부르는 껍데기.

    맞지 않는 날은 조용히 지나간다 — 잡을 부르지 않으므로 job_runs에 '성공'이 하나 더 남지 않는다
    (15:45 실패가 16:45의 빈 성공으로 가려지지 않게). 잡 이름은 그대로라 미실행 탐지도 같다.
    """
    @functools.wraps(job_fn)
    def runner():
        if is_late(today()) == late:
            return job_fn()
    return runner


def missing_year(today: _dt.date) -> int:
    """9월이 됐는데 그해 날짜가 비어 있으면 그 해, 아니면 0."""
    if today.month < 9 or any(d.year == today.year for d in LATE_DAYS):
        return 0
    return today.year
