"""
jobs_briefing.py — 브리핑·발송·운영 잡
──────────────────────────────────────
run_all.py 물리 분할 (2026-07): 점심/마감 브리핑, 리포트, KIND IR, 프로채널,
주말 랭킹, 일일 운영 요약. 공통 인프라는 job_infra.py.
"""
import functools
import html
import logging
import datetime

import stock_api
from telegram_utils import get_admin_chat_id as _get_admin_chat_id
from config import DEFAULT_CHAT_ID, COMMON_BUTTON
from job_infra import (_job, _log_notice, _send_logged, _bridge, _JOB_RESULTS,
                       _broadcast_to_industries, _broadcast_to_companies,
                       mark_failed, get_missing_jobs, get_active_jobs)
from managers import pop_send_failures

# ✅ 프로 채널 관리 모듈
try:
    import pro_channel as _pro
    _PRO_OK = True
    logging.info("✅ [Pro] 프로 채널 관리 모듈 로드 완료")
except ImportError as _pe:
    _pro = None
    _PRO_OK = False
    logging.warning(f"⚠️ [Pro] pro_channel 모듈 없음 (무시): {_pe}")

# ✅ KIND IR자료 수집 모듈
try:
    import kind_ir as _kind_ir
    _KIND_IR_OK = True
    logging.info("✅ [KIND IR] 모듈 로드 완료")
except ImportError as _kie:
    _kind_ir = None
    _KIND_IR_OK = False
    logging.warning(f"⚠️ [KIND IR] kind_ir 모듈 없음 (무시): {_kie}")


@_job("lunch", holiday=True)
def job_lunch_briefing():
    logging.info("🍱 [점심 브리핑] 시작")

    # 관리종목 시세 1회 배치 조회 → 전광판·유니버스·테마 공유 (KIS 중복 호출 제거)
    prices = stock_api.get_universe_price_map()

    # 인사 + 시장 전광판 + 유니버스 랭킹을 한 메시지로 통합 (알림 3건 → 1건)
    intro = "🍱 <b>[점심 시황]</b> 맛점하세요! 오전 장 요약입니다."
    msg = f"{intro}\n\n{stock_api.get_market_scoreboard(shared_prices=prices)}\n\n{stock_api.get_universe_ranking(shared_prices=prices)}"
    _send_logged(DEFAULT_CHAT_ID, "점심 브리핑", msg)   # 본문·성공 여부 기록(예전엔 '시작' 한 줄)

    _broadcast_to_industries(
        functools.partial(stock_api.get_industry_theme_ranking, brief=True), prices,
        keyboard=COMMON_BUTTON, label="점심 브리핑"
    )


@_job("report", holiday=True)
def job_naver_report():
    logging.info("📑 [네이버 리포트] 발송 시작")
    try:
        stock_api.run_naver_report_job()
        import naver_report   # 리포트는 메인방이 아니라 리포트 채널로 나간다 — 기록 대상도 그 방
        _log_notice(naver_report.NAVER_REPORT_CHAT_ID, "[네이버 리포트] 발송")
    except Exception as e:
        logging.error(f"네이버 리포트 발송 에러: {e}")
        mark_failed(e)


@_job(holiday=True)
def job_industry_summary():
    """평일 19:10 — 산업별 하루 마감 브리핑 → 산업 채팅방.
    18:55 daily_summary(종목요약·AI페이싱)·17:15 sector_summary 완료 후 실행."""
    try:
        logging.info("🌆 [산업브리핑] industry_summary 실행")
        from industry_summary import run as run_industry_summary
        sent = run_industry_summary()
        _log_notice(DEFAULT_CHAT_ID, f"[산업브리핑] {sent}개 산업 발송")
    except Exception as e:
        logging.error(f"❌ [산업브리핑] 오류: {e}")
        mark_failed(e)


@_job("closing", holiday=True)
def job_daily_closing():
    logging.info("🏁 [마감 브리핑] 시작")

    # 관리종목 시세 1회 배치 조회 → 전광판·유니버스·테마 공유 (KIS 중복 호출 제거)
    prices = stock_api.get_universe_price_map()

    # 마감 무버 촉매 태그 + 시장폭 계산 — 실패해도 브리핑은 진행
    # (_sbc 선초기화 — 클라이언트 획득 실패 시에도 아래 섹션들이 NameError 없이 스킵되도록)
    _sbc = None
    try:
        _sbc = _bridge._get_client()
        _tags = stock_api.get_catalyst_tags(_sbc)
        _breadth = stock_api.get_market_breadth(_sbc)
        _flow = stock_api.get_flow_map(_sbc)
        _dflow_codes = set()
        _daily_flow = stock_api.get_daily_flow_summary(_sbc, out_codes=_dflow_codes)
        _uni_flow = stock_api.get_daily_flow_summary(_sbc, monitored_only=True, exclude_codes=_dflow_codes)
    except Exception as _te:
        logging.error(f"[마감] 촉매태그/시장폭/수급 오류: {_te}")
        _tags = None
        _breadth = None
        _flow = None
        _daily_flow = None
        _uni_flow = None
        mark_failed(_te)

    # 마감 브리핑은 2개 메시지로 분리 — ①시장 전체 시황 ②관심종목.
    # 지수·시장폭·투자자별 순매수·수급 Top3는 시장 전체 데이터, 섹터 랭킹·유니버스
    # 랭킹은 관심종목 등락률(섹터는 종목마다 같은 비중)이라 출처 기준으로 갈랐다.
    try:
        _investor = stock_api.get_market_investor_summary()
    except Exception as _ie:
        logging.error(f"[마감] 투자자동향 오류: {_ie}")
        _investor = ""
        mark_failed(_ie)

    # ① 시장 전체 시황 — 판단(요약) 먼저, 근거 데이터 뒤
    intro = "🏁 <b>[마감 시황]</b> 오늘 하루 고생 많으셨습니다."
    msg = intro
    try:
        _judgment = stock_api.get_market_judgment_summary(_sbc)
    except Exception as _je:
        logging.error(f"[마감] 시장판단 오류: {_je}")
        _judgment = ""
        mark_failed(_je)
    if _judgment:
        msg += f"\n\n{_judgment}"
    msg += "\n\n" + stock_api.get_market_scoreboard(
        shared_prices=prices, breadth=_breadth, section="index")
    if _investor:
        msg += f"\n\n{_investor}"
    if _daily_flow:
        msg += f"\n\n{_daily_flow}"
    _send_logged(DEFAULT_CHAT_ID, "마감 브리핑 ①시황", msg)

    # ② 관심종목
    msg2 = "🎯 <b>[관심종목 마감]</b> 바티인베스트가 보는 종목들입니다.\n\n"
    msg2 += stock_api.get_market_scoreboard(shared_prices=prices, section="sector")
    msg2 += f"\n\n{stock_api.get_universe_ranking(shared_prices=prices, tag_map=_tags)}"
    try:
        _leaders = stock_api.get_leading_stocks_summary(_sbc)
    except Exception as _le:
        logging.error(f"[마감] 주도주 오류: {_le}")
        _leaders = ""
        mark_failed(_le)
    if _leaders:
        msg2 += f"\n\n{_leaders}"
    if _uni_flow:
        msg2 += f"\n\n{_uni_flow}"
    _send_logged(DEFAULT_CHAT_ID, "마감 브리핑 ②관심종목", msg2, keyboard=COMMON_BUTTON)

    _broadcast_to_industries(
        functools.partial(stock_api.get_industry_theme_ranking, brief=True), prices, _flow,
        keyboard=COMMON_BUTTON, label="마감 브리핑"
    )
    # 종목 시세 상세는 저녁요약(daily_summary.broadcast, 18:55)에 통합 발송 → 여기선 제거


@_job("kind_ir")
def job_kind_ir():
    """매일 2회 (09:05, 18:05) — KIND IR자료실 수집 → @batiarchive 전송"""
    if not _KIND_IR_OK:
        return
    try:
        logging.info("📋 [KIND IR] 수집 시작")
        _kind_ir.run_kind_ir_job()
    except Exception as e:
        logging.error(f"❌ [KIND IR] 오류: {e}")
        mark_failed(e)


@_job()
def job_pro_channel_check():
    """매일 09:00 — 프로 채널 구독 만료 멤버 퇴장 + D-3 예고 알림"""
    if not _PRO_OK:
        return
    try:
        logging.info("🔐 [프로채널] 구독 만료 체크 시작")
        result = _pro.check_expired()
        logging.info(
            f"🔐 [프로채널] 완료 — "
            f"퇴장 {len(result['kicked'])}명 / "
            f"예고 {len(result['notified'])}명 / "
            f"오류 {len(result['errors'])}건"
        )
    except Exception as e:
        logging.error(f"❌ [프로채널] 만료 체크 오류: {e}")
        mark_failed(e)


@_job()
def job_rooms_member_sync():
    """매일 07:10 — 모든 채팅방 멤버 수 다시 세기(봇 getChatMemberCount, 약 20~40초).
    12-20 전엔 앱 '동기화' 버튼을 누를 때만 셌다(대시보드 멤버 수가 언제 숫자인지 몰랐음).
    끝나면 app_config 'rooms_synced_at'에 시각, 바뀐 방은 sync_logs에 남는다(bot_requests._handle_sync)."""
    try:
        import bot_requests as _br
        from db_client import get_supabase_client
        res = _br._handle_sync(get_supabase_client())
        logging.info(f"👥 [멤버 수 동기화] {res.get('total')}개 방 중 {res.get('updated')}개 바뀜")
    except Exception as e:
        logging.error(f"❌ [멤버 수 동기화] 오류: {e}")
        mark_failed(e)


@_job()
def job_telethon_session_check():
    """매일 09:02 — 관리자 계정(Telethon) 세션 점검. 로그아웃이면 관리자 DM으로 재로그인 안내.
    10-29~12-12 세션이 풀린 걸 모른 채 지내다 스팸 대응 중 이름 검색이 막혀서야 알았다."""
    try:
        import inactive_kick as _ik
        ok = _ik.session_ok()
    except Exception as e:
        logging.warning(f"⚠️ [관리자 세션] 점검 실패: {e}")
        return
    if ok is None:
        logging.warning("⚠️ [관리자 세션] 텔레그램 접속 실패 — 오늘은 판단 보류")
        return
    logging.info(f"🔐 [관리자 세션] {'정상' if ok else '로그아웃 — 관리자에게 알림'}")
    if not ok:
        admin = _get_admin_chat_id()
        if admin:
            _send_logged(admin, "관리자 세션 점검", _ik.RELOGIN_HINT + "\n\n(매일 09:02 점검 · 로그인할 때까지 매일 알립니다)")


def _hhmm(ts) -> str:
    """job_runs.finished_at(timestamptz)은 PostgREST가 UTC로 돌려준다 — KST로 변환.
    구: 문자열을 그대로 잘라 써서 요약 시각이 9시간 밀려 표시됐다."""
    try:
        return datetime.datetime.fromisoformat(ts).astimezone().strftime('%H:%M')
    except Exception:
        return (ts or '')[11:16]


@_job("disclosure_digest", holiday=True)
def job_disclosure_digest():
    """매일 19:00 — 오늘 발송한 주요·긴급 공시를 카테고리별로 요약해 메인 채널 발송.
    실적/계약/청약/상장폐지는 원문 재파싱으로 핵심 수치 enrich (disclosure_digest.py).
    주요·긴급 공시가 없는 날(휴장 등)은 발송 생략."""
    import disclosure_digest
    msg = disclosure_digest.generate(_bridge._get_client())
    if not msg:
        logging.info("📭 [공시 다이제스트] 오늘 주요·긴급 공시 없음 — 발송 생략")
        return
    if _send_logged(DEFAULT_CHAT_ID, "공시 다이제스트", msg):
        logging.info("🌆 [공시 다이제스트] 메인 채널 발송 완료")


@_job()
def job_daily_ops_summary():
    """매일 19:50 — 오늘 잡 실행 결과 요약을 관리자 방으로 발송 (운영 가시성).
    job_runs(DB)가 1순위 — 재시작해도 하루치가 보존됨. 미생성이면 인메모리 폴백.
    실행분뿐 아니라 **아예 안 돈 잡**(스케줄 누락·스케줄러 정지)과 텔레그램 발송
    영구실패 채널도 함께 보고한다."""
    today = datetime.date.today().isoformat()
    runs = {}   # job_name → 마지막 실행 {'time','ok','error','elapsed','recovered'}
    try:
        db_rows = (_bridge._get_client().table('job_runs')
                   .select('job_name,ok,error,elapsed_sec,finished_at')
                   .eq('run_date', today).order('finished_at').execute().data or [])
        for r in db_rows:
            prev = runs.get(r['job_name'])
            runs[r['job_name']] = {
                'time':      _hhmm(r.get('finished_at')),
                'ok':        r['ok'],
                'error':     r.get('error'),
                'elapsed':   r.get('elapsed_sec') or 0,
                'recovered': bool(prev and not prev['ok'] and r['ok']),
            }
    except Exception:
        pass
    if not runs:
        runs = {k: dict(v, recovered=False)
                for k, v in _JOB_RESULTS.items() if v.get('date') == today}

    # 자기 자신(ops_summary)은 이 시점에 아직 job_runs 기록 전이라 항상 미실행으로
    # 잡히는 오탐 → ran 집합에 미리 넣어 제외한다.
    missing, disabled = get_missing_jobs(set(runs) | {'job_daily_ops_summary'})
    send_fails = pop_send_failures()
    if not runs and not missing:
        return

    items = sorted(runs.items())
    fails = [(k, v) for k, v in items if not v['ok']]
    slows = [(k, v) for k, v in items if v['ok'] and v['elapsed'] >= 300]
    recov = [k for k, v in items if v.get('recovered')]
    head = f"🗒 <b>[운영 요약] {today}</b> — 실행 {len(runs)}개 / 실패 {len(fails)}개"
    if missing:
        head += f" / 미실행 {len(missing)}개"
    lines = [head]
    for k, v in fails:
        lines.append(f"❌ {v['time']} {k}: {html.escape(str(v['error'] or ''), quote=False)}")
    for k, at in missing:
        lines.append(f"🕳 미실행 {k}" + (f" (예정 {at})" if at else ""))
    for k in recov:
        lines.append(f"♻️ {k}: 실패 후 재처리 성공")
    for k, v in slows:
        lines.append(f"🐢 {v['time']} {k}: {v['elapsed']:.0f}초 소요")
    for cid, rec in sorted(send_fails.items(), key=lambda x: -x[1]['count']):
        lines.append(f"📵 발송실패 {cid} ×{rec['count']} — {rec['reason']}")
    # 아직 도는 잡·선행 잡을 기다리는 잡 — 실행 기록이 없을 뿐 미실행이 아니다.
    # 이 요약 뒤에 실패하면 [잡 실패] 알림이 따로 간다.
    running, waiting = get_active_jobs()
    in_progress = ([k for k in running if k != 'job_daily_ops_summary']
                   + [f"{k}(선행 잡 대기)" for k in waiting])
    if in_progress:
        lines.append("⏳ 진행 중: " + ", ".join(in_progress))
    if disabled:
        lines.append("⏸ 비활성: " + ", ".join(disabled))
    if not fails and not slows and not recov and not missing and not send_fails:
        lines.append("✅ 전 잡 정상")
    target = _get_admin_chat_id()          # 관리자 방만 — 종합방으로 대신 보내지 않는다(12-22)
    if target:
        stock_api.send_telegram(target, "\n".join(lines))
    else:
        logging.error("❌ [운영 요약] 관리자 방을 찾지 못해 보내지 않음\n" + "\n".join(lines))


@_job("saturday")
def job_saturday_main_ranking():
    logging.info("🏆 [주간 랭킹] 메인방 발송 시작")
    try:
        msg = stock_api.get_weekly_universe_ranking()
        _send_logged(DEFAULT_CHAT_ID, "토요일 주간 랭킹", msg, keyboard=COMMON_BUTTON)
    except Exception as e:
        logging.error(f"주간 메인 랭킹 에러: {e}")
        mark_failed(e)


@_job("saturday")
def job_saturday_flow_summary():
    """토요일 — 주간 외국인·기관 순매수 누적 Top/Bottom 5 메인채널 발송"""
    logging.info("💰 [주간수급] 발송 시작")
    try:
        sb = _bridge._get_client()
        msg = stock_api.get_weekly_flow_summary(sb)
        _send_logged(DEFAULT_CHAT_ID, "토요일 주간 수급 요약", msg, keyboard=COMMON_BUTTON)
    except Exception as e:
        logging.error(f"❌ [주간수급] 오류: {e}")
        mark_failed(e)


@_job("saturday")
def job_saturday_industry_report():
    logging.info("🏭 [주간 산업 리포트] 각 산업방 발송 시작")
    _broadcast_to_industries(
        stock_api.get_industry_weekly_ranking,
        sleep=1.0, keyboard=COMMON_BUTTON, label="주간 산업 리포트"
    )


@_job("sunday")
def job_sunday_industry_recap():
    logging.info("🗓 일요일 산업별 시총 리포트 발송 시작")
    _broadcast_to_industries(
        stock_api.get_industry_cap_ranking,
        sleep=2.0, label="일요일 시총 리포트"
    )


@_job("sunday")
def job_sunday_company_diagnosis():
    logging.info("🗓 일요일 종목별 기술적 진단 발송 시작")
    _broadcast_to_companies(
        stock_api.get_stock_chart,
        sleep=2.0, label="일요일 기술적 진단"
    )
