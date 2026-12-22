"""
job_infra.py — 스케줄 잡 공통 인프라
────────────────────────────────────
run_all.py 물리 분할 (2026-07): 잡 데코레이터(_job)·실행 결과 기록·실패 알림·
브로드캐스트 헬퍼·Supabase 브릿지 접근을 jobs_collect / jobs_briefing /
watchdog_flags 가 공유한다.
"""
import os
import time
import logging
import datetime
import threading
import functools
import html

import stock_api
import job_state
import mem_release
import us_calendar
from managers import market_timer
from logger_config import mask_secrets
from telegram_utils import get_admin_chat_id as _get_admin_chat_id
from config import INDUSTRY_CHAT_IDS, COMPANY_CHAT_IDS, COMPANY_CODES

# ✅ Supabase 브릿지 (실패해도 스케줄러 동작에 영향 없음)
try:
    from supabase_bridge import bridge as _bridge
    _BRIDGE_OK = True
    logging.info("✅ [Bridge] Supabase 브릿지 연결 완료")
    # 봇 시작 시 현재 모니터링 목록 스냅샷 (reload 비교용)
    try:
        _sb_init = _bridge._get_client()
        _init_mon = _sb_init.table('companies').select('code').eq('is_monitored', True).execute()
        _bridge._prev_mon_codes = {r['code'].split('.')[0] for r in (_init_mon.data or [])}
        logging.info(f"📋 [Bridge] 모니터링 종목 {len(_bridge._prev_mon_codes)}개 초기화")
    except Exception:
        _bridge._prev_mon_codes = set()
except Exception as _be:
    _bridge = None
    _BRIDGE_OK = False
    logging.warning(f"⚠️ [Bridge] Supabase 브릿지 로드 실패 (스케줄 DB 제어 비활성화): {_be}")


def _start_daemon(target, name: str, args: tuple = ()):
    """daemon=True 스레드 생성 후 즉시 시작. threading.Thread 4줄 스폰 패턴 통일."""
    threading.Thread(target=target, name=name, args=args, daemon=True).start()


def _broadcast_to_industries(
    api_func,
    *args,
    sleep: float = 0.5,
    keyboard=None,
    skip: tuple = ("바티인베스트",),
    label: str = "산업",
):
    """
    INDUSTRY_CHAT_IDS 전체를 순회해서 api_func(ind_name, *args) 결과를 발송.

    Args:
        api_func : stock_api의 산업별 메시지 생성 함수
        *args    : api_func에 industry_name 뒤로 전달할 추가 인자
        sleep    : 채널 간 대기 시간 (초)
        keyboard : 텔레그램 키보드 버튼
        skip     : 제외할 채널명 튜플
        label    : 로그용 레이블

    Example:
        _broadcast_to_industries(stock_api.get_industry_theme_ranking,
                                  keyboard=COMMON_BUTTON, label="점심 브리핑")
    """
    for ind_name, chat_id in INDUSTRY_CHAT_IDS.items():
        if ind_name in skip:
            continue
        try:
            msg = api_func(ind_name, *args)
            if msg:
                stock_api.send_telegram(chat_id, msg, keyboard=keyboard)
            time.sleep(sleep)
        except Exception as e:
            logging.error(f"❌ [{label}] 산업 발송 오류 ({ind_name}): {e}")


def _broadcast_to_companies(
    api_func,
    *args,
    sleep: float = 0.5,
    keyboard=None,
    label: str = "종목",
):
    """
    COMPANY_CHAT_IDS 전체를 순회해서 api_func(stock_code, comp_name, *args) 결과를 발송.
    COMPANY_CODES에 없는 종목(코드 미등록)은 자동 스킵.

    Args:
        api_func  : stock_api의 종목별 메시지 생성 함수
                    시그니처: f(code, name, *args) → str | None
        sleep     : 채널 간 대기 시간 (초)
        keyboard  : 텔레그램 키보드 버튼
        label     : 로그용 레이블

    Example:
        _broadcast_to_companies(stock_api.get_stock_detail,
                                 keyboard=COMMON_BUTTON, label="마감 브리핑")
    """
    for comp_name, chat_id in COMPANY_CHAT_IDS.items():
        code = COMPANY_CODES.get(comp_name)
        if not code:
            continue
        try:
            msg = api_func(code, comp_name, *args)
            if msg:
                stock_api.send_telegram(chat_id, msg, keyboard=keyboard)
            time.sleep(sleep)
        except Exception as e:
            logging.error(f"❌ [{label}] 종목 발송 오류 ({comp_name}): {e}")


def _is_enabled(job_key: str) -> bool:
    """DB에서 스케줄 활성화 여부 확인. 브릿지 없으면 항상 True."""
    if not _BRIDGE_OK:
        return True
    try:
        return _bridge.is_schedule_enabled(job_key)
    except Exception:
        return True


# ── 잡 실행 결과 기록 (일일 운영 요약·실패 알림용, 인메모리) ──────────────────
_JOB_RESULTS: dict = {}    # fn 이름 → {'date','time','ok','error','elapsed'}
_FAIL_ALERTED: set = set() # (date, fn 이름) — 동일 잡 실패 알림 하루 1회 제한

# 잡 본문이 예외를 자체 처리(로그만)하고 정상 반환해도 실패로 기록하기 위한 마커.
# 스레드 로컬 — _threaded 잡이 병렬 실행돼도 서로 섞이지 않는다.
_JOB_LOCAL = threading.local()

_JOB_GUARDS: dict = {}     # fn 이름 → {'key','holiday','weekday_only','us_holiday'} (데코레이션 시점 등록)
_EXPECTED_JOBS: dict = {}  # fn 이름 → {'at':'HH:MM','day':'every'|'saturday'|...}


def mark_failed(reason):
    """잡 본문이 예외를 삼키더라도 이 잡을 '실패'로 기록시킨다. 흐름은 그대로 진행.

    구: 대부분의 잡이 `except Exception as e: logging.error(...)`로 삼켜서
        수집이 통째로 실패해도 job_runs에 ok=true로 남고 운영요약이 "전 잡 정상"을 찍었다.
    """
    fails = getattr(_JOB_LOCAL, 'failures', None)
    if fails is not None:
        fails.append(mask_secrets(reason)[:200])   # 오류 문구의 요청 URL에 든 키는 가린 뒤 자른다


_DART_MAINT_MARKERS = ("'status': '800'", '"status": "800"', "<status>800</status>", "시스템 점검")


def is_dart_maintenance(err=None) -> bool:
    """DART OpenAPI가 시스템 점검(status 800) 중인지.

    오류 문자열에 800 표식이 있으면 바로 True. 없으면 corpCode.xml 첫 512바이트만 받아 본다 —
    dart_fss는 점검 응답을 'target does not exist'로 바꿔 던져 원인이 가려진다.
    정상이면 zip(PK…)이 오므로 본문 전체(수 MB)는 받지 않는다.
    """
    s = str(err or '')
    if any(m in s for m in _DART_MAINT_MARKERS):
        return True
    try:
        import requests
        with requests.get('https://opendart.fss.or.kr/api/corpCode.xml',
                          params={'crtfc_key': os.environ.get('DART_API_KEY', '')},
                          stream=True, timeout=10) as r:
            head = next(r.iter_content(512), b'')
        return b'<status>800</status>' in head
    except Exception:
        return False


def set_expected_jobs(jobs):
    """run_all이 스케줄 등록 직후 호출 — schedule.Job 목록에서 잡 이름·예정시각·요일 추출.
    같은 잡이 여러 번 등록되면 가장 이른 시각을 기준으로 삼는다(그 시각이 지났으면 실행됐어야 함)."""
    _EXPECTED_JOBS.clear()
    for j in jobs:
        jf = getattr(j, 'job_func', None)
        name = getattr(jf, '__name__', None) or getattr(getattr(jf, 'func', None), '__name__', None)
        if not name:
            continue
        at = j.at_time.strftime('%H:%M') if getattr(j, 'at_time', None) else ''
        day = getattr(j, 'start_day', None) or 'every'
        cur = _EXPECTED_JOBS.get(name)
        if cur is None or (at and cur['at'] and at < cur['at']):
            _EXPECTED_JOBS[name] = {'at': at, 'day': day}
    logging.info(f"🗓 [스케줄] 기대 잡 {len(_EXPECTED_JOBS)}개 등록 (미실행 탐지용)")


def get_active_jobs() -> tuple:
    """(도는 중, 선행 잡 완료 대기 중) 잡 이름 목록 — 아직 실행 기록(job_runs)이 없을 뿐 '미실행'이 아니다."""
    return job_state.active()


def wait_for_jobs(waiter: str, deps, timeout_min: float = 120.0) -> bool:
    """순서가 중요한 잡을 예약 시각이 아니라 선행 잡의 '완료'에 묶는다(run_all._after가 부른다).

    deps = [(선행 잡 이름, 'HH:MM' 그 잡의 예약 시각), ...]. 선행 잡이 끝나면(성공·실패·가드 스킵 무관) True.
    선행 잡이 시작한 흔적이 없거나 timeout_min을 넘기면 False — 그래도 호출부는 본 잡을 실행한다.
    시간 초과는 관리자 방에 알린다(순서가 어긋난 채 나갔을 수 있다는 뜻이므로)."""
    def _on_timeout(dep, waited):
        try:
            target = _get_admin_chat_id()
            if target:
                stock_api.send_telegram(
                    target,
                    f"⏳ <b>[순서 대기 초과] {waiter}</b>\n"
                    f"선행 {dep}이 {waited / 60:.0f}분째 끝나지 않아 먼저 실행합니다.")
        except Exception:
            pass
    return job_state.wait_for(waiter, deps, timeout_sec=timeout_min * 60, on_timeout=_on_timeout)


def get_missing_jobs(ran) -> tuple:
    """(미실행, 비활성) — 오늘 예정시각이 지났는데 실행 기록이 없는 잡.
    가드(주말/휴장일/DB토글)는 데코레이터 등록값으로 판정 — 재시작에 영향받지 않는다.
    지금 돌고 있거나 선행 잡을 기다리는 잡은 뺀다 — 실행 기록은 끝나야 남는데, 그걸 미실행으로 보면
    19:25 재처리가 아직 도는 잡을 한 번 더 겹쳐 돌린다(job_flow_empty, 11월에만 4번)."""
    if not _EXPECTED_JOBS:
        return [], []
    now = datetime.datetime.now()
    wd = now.strftime('%A').lower()
    now_hhmm = now.strftime('%H:%M')
    is_weekend = now.weekday() >= 5
    try:
        holiday = market_timer.is_kr_holiday()
    except Exception:
        holiday = False
    try:
        us_off = us_calendar.holiday_session() is not None   # 19:25 · 19:50도 '뉴욕 전날'을 본다 — 아침 가드와 같은 날
    except Exception:
        us_off = False
    _running, _waiting = job_state.active()
    in_progress = set(_running) | set(_waiting)
    missing, disabled = [], []
    for name, meta in sorted(_EXPECTED_JOBS.items()):
        if name in ran or name in in_progress:
            continue
        if meta['day'] != 'every' and meta['day'] != wd:
            continue
        if meta['at'] and meta['at'] > now_hhmm:
            continue
        g = _JOB_GUARDS.get(name, {})
        if g.get('weekday_only') and is_weekend:
            continue
        if g.get('holiday') and holiday:
            continue
        if g.get('us_holiday') and us_off:
            continue
        k = g.get('key')
        if k and not _is_enabled(k):
            disabled.append(name)
            continue
        missing.append((name, meta['at']))
    return missing, disabled


def _record_job(fn_name: str, ok: bool, error=None, elapsed: float = 0.0):
    # requests 오류 문구엔 요청 URL(crtfc_key=…)이 들어 있다 — 메모리·DB·알림 어디든 가린 문구만 쓴다
    error = mask_secrets(error) if error else None
    _JOB_RESULTS[fn_name] = {
        'date':    datetime.date.today().isoformat(),
        'time':    datetime.datetime.now().strftime('%H:%M'),
        'ok':      ok,
        'error':   error[:200] if error else None,
        'elapsed': round(elapsed, 1),
    }
    _record_job_db(fn_name, ok, error, elapsed)


_JOB_RUNS_DB_OK = True   # job_runs 미생성/장애 시 False — 매 잡마다 실패 로그 스팸 방지


def _record_job_db(fn_name: str, ok: bool, error, elapsed: float):
    """잡 결과를 job_runs 테이블에 영속 기록 (best-effort).
    인메모리 _JOB_RESULTS는 재시작에 날아가므로 운영요약·freshness·재처리는 이쪽 기준."""
    global _JOB_RUNS_DB_OK
    if not (_BRIDGE_OK and _JOB_RUNS_DB_OK):
        return
    try:
        now = datetime.datetime.now().astimezone()
        _bridge._get_client().table('job_runs').insert({
            'run_date':    now.date().isoformat(),
            'job_name':    fn_name,
            'started_at':  (now - datetime.timedelta(seconds=elapsed)).isoformat(),
            'finished_at': now.isoformat(),
            'ok':          ok,
            'error':       mask_secrets(error)[:500] if error else None,
            'elapsed_sec': round(elapsed, 1),
        }).execute()
    except Exception as e:
        if 'PGRST205' in str(e):
            _JOB_RUNS_DB_OK = False
            logging.warning("⚠️ [job_runs] 테이블 미생성 — sql/job_runs.sql 실행 전까지 기록 생략")
        else:
            logging.debug(f"[job_runs] 기록 실패: {e}")


def _notify_job_failure(fn_name: str, error):
    """잡 실패를 관리자 방으로 즉시 알림 (잡·일자당 1회)."""
    key = (datetime.date.today().isoformat(), fn_name)
    if key in _FAIL_ALERTED:
        return
    _FAIL_ALERTED.add(key)
    try:
        target = _get_admin_chat_id()      # 못 찾으면 보내지 않는다 — 종합방으로 대신 보내지 않음(12-22)
        if not target:
            logging.error(f"❌ [잡 실패] {fn_name} — 관리자 방을 찾지 못해 알림 생략")
            return
        # 오류 문구의 '<ConnectionTerminated …>' 같은 꺾쇠가 HTML로 읽혀 글이 깨지지 않게 이스케이프
        reason = html.escape(mask_secrets(error)[:300], quote=False)
        stock_api.send_telegram(target, f"❌ <b>[잡 실패] {fn_name}</b>\n{reason}")
    except Exception:
        pass


def _job(key: str = None, *, holiday: bool = False, weekday_only: bool = False, us_holiday: bool = False):
    """Job 함수 데코레이터: 휴장일/평일 체크 + DB 활성화 체크 + 결과 기록/실패 알림.

    Args:
        key:          DB 활성화 체크 키 (None이면 체크 안 함)
        holiday:      True면 한국 휴장일(공휴일+주말) 스킵
        weekday_only: True면 주말만 스킵 — **공휴일은 통과한다**.
                      한국 거래일에만 의미가 있는 잡이라면 holiday를 써야 한다.
                      (2026-09-25 추석에 수급·신고가·투자의견 잡이 이 차이로 돌았다)
        us_holiday:   True면 방금 끝났어야 할 뉴욕 세션이 평일 NYSE 휴장일인 날 스킵(us_calendar) —
                      한국 아침 · 저녁 모두 '뉴욕 전날'을 본다(11-27 아침 · 저녁 → 11-26 추수감사절).
                      주말은 통과한다(지금처럼 금요일 값을 다시 계산 — 같은 기준일 덮어씀).
                      미국 장 값만 쓰고, 휴장일에 다시 돌아도 얻는 게 없는 잡에만 쓴다.
    """
    def decorator(fn):
        _JOB_GUARDS[fn.__name__] = {
            'key': key, 'holiday': holiday, 'weekday_only': weekday_only, 'us_holiday': us_holiday,
        }

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            # 가드로 건너뛴 것도 이 잡을 기다리는 후행 잡(wait_for_jobs)에겐 '끝난 것'이다
            if weekday_only and datetime.datetime.now().weekday() >= 5:
                job_state.skipped(fn.__name__)
                return
            if holiday and market_timer.is_kr_holiday():
                job_state.skipped(fn.__name__)
                return
            if us_holiday:
                off = us_calendar.holiday_session()
                if off:
                    logging.info(f"⏸ [{fn.__name__}] 미국 휴장({off.isoformat()}) — 건너뜀")
                    job_state.skipped(fn.__name__)
                    return
            if key is not None and not _is_enabled(key):
                logging.info(f"⏸ [{key}] 비활성화 (DB 설정)")
                job_state.skipped(fn.__name__)
                return
            start = time.time()
            began = job_state.enter(fn.__name__)   # 진행 중 표시 — finally에서 '끝남'으로 바꾼다
            # 잡 안에서 다른 잡을 부르는 중첩이 생길 수 있으므로
            # 바깥 잡의 실패 목록을 보존했다가 finally에서 되돌린다.
            prev = getattr(_JOB_LOCAL, 'failures', None)
            _JOB_LOCAL.failures = []
            try:
                result = fn(*args, **kwargs)
                fails = _JOB_LOCAL.failures
                if fails:
                    err = ' | '.join(fails)[:400]
                    logging.error(f"❌ [{fn.__name__}] 실패 감지 (본문 자체처리): {err}")
                    _record_job(fn.__name__, False, err, time.time() - start)
                    _notify_job_failure(fn.__name__, err)
                else:
                    _record_job(fn.__name__, True, elapsed=time.time() - start)
                return result
            except Exception as e:
                logging.error(f"❌ [{fn.__name__}] 잡 실행 실패: {e}", exc_info=True)
                _record_job(fn.__name__, False, e, time.time() - start)
                _notify_job_failure(fn.__name__, e)
            finally:
                _JOB_LOCAL.failures = prev
                job_state.leave(fn.__name__, began)
                # 잡이 쓰고 남은 메모리를 OS에 돌려준다 — 안 돌려주면 스왑에 쌓였다가 다음 잡이
                # 다시 쓸 때 디스크에서 읽혀 봇 전체가 몇 분씩 멈췄다(2026-11-17 실측, mem_release.py).
                # leave 뒤라 이 잡을 기다리는 후행 잡(wait_for_jobs)은 이것을 기다리지 않는다.
                mem_release.release(fn.__name__)
        return wrapper
    return decorator


def _log_notice(target: str, content: str):
    """발송 기록을 Supabase에 저장. 실패해도 무시."""
    if not _BRIDGE_OK:
        return
    try:
        _bridge.log_notice(target=target, content=content, sent_count=1, ok_count=1)
    except Exception:
        pass


def _send_logged(target: str, label: str, msg: str, **kw) -> bool:
    """발송 + 본문·성공 여부를 notice_history에 기록(사후 점검용).
    예전엔 '[마감 브리핑] 시작'처럼 한 줄만 남거나(신고가·공매도는 아예 없음) 발송 성공 여부도
    없어, 메인방에 실제로 무엇이 나갔는지 확인할 수 없었다(2026-10-28 점검)."""
    ok = stock_api.send_telegram(target, msg, **kw)
    if _BRIDGE_OK:
        try:
            _bridge.log_notice(target=target, content=f"[{label}] {'발송' if ok else '발송 실패'}\n{msg}",
                               sent_count=1, ok_count=int(bool(ok)), max_len=4000)
        except Exception:
            pass
    return ok
