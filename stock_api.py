import requests
import json
import logging
import math
import time
import re
import html
from io import BytesIO
from urllib.parse import urljoin, urlencode
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
from bs4 import BeautifulSoup
from urllib3.util.retry import Retry
from concurrent.futures import ThreadPoolExecutor, as_completed

# ✅ 매니저 모듈 임포트 (HistoryManager 추가됨)
from managers import (
    global_session as _session,
    kis_auth as _auth_manager,
    sheet_manager as _sheet_manager,
    telegram_bot as _telegram_bot,
    execution_manager as _exec_manager,
    HistoryManager,
    safe_float,   # managers 통합 버전 사용
    safe_int,     # managers 통합 버전 사용
)

# filelock, gspread: managers.py에서 처리 — stock_api는 위임만 하므로 여기서 불필요

try:
    from config import (
        KIS_APP_KEY, KIS_APP_SECRET, TELEGRAM_BOT_TOKEN,
        GOOGLE_JSON_FILE, GOOGLE_SHEET_URL, COMPANY_TO_INDUSTRY,
        COMPANY_CODES, INDUSTRY_HIERARCHY, INDUSTRY_CHAT_IDS, THEME_MAP, COMPANY_CHAT_IDS,
        CHAT_IDS_BY_CODE,
        DEFAULT_CHAT_ID # ✅ run_naver_report_job에서 사용
    )
except ImportError:
    logging.error("❌ [오류] config.py를 찾을 수 없거나 키 변수가 없습니다.")
    KIS_APP_KEY = None
    KIS_APP_SECRET = None
    TELEGRAM_BOT_TOKEN = None
    COMPANY_CODES = {}
    INDUSTRY_HIERARCHY = {}
    INDUSTRY_CHAT_IDS = {}
    COMPANY_CHAT_IDS = {}
    CHAT_IDS_BY_CODE = {}
    THEME_MAP = {}
    DEFAULT_CHAT_ID = None

# ==========================================
# ⚙️ [Infrastructure] 설정
# ==========================================
BATCH_WORKERS = 10 

# ==========================================
# 🛠️ [Util] 헬퍼 함수
# ==========================================
def format_volume(val) -> str:
    """거래량 포맷 — format_utils.fmt_volume() 위임 (인터페이스 유지)"""
    from format_utils import fmt_volume
    return fmt_volume(val)

def format_money(val_100m: int, short: bool = False) -> str:
    """억 단위 변환 — format_utils.fmt_money() 위임 (인터페이스 유지)"""
    from format_utils import fmt_money
    return fmt_money(val_100m, short=short)

def get_weather_icon(rate: float) -> str:
    if rate >= 1.0: return "🔥"
    if rate > 0: return "🌤"
    if rate > -1.0: return "☁️"
    return "☔️"

def get_arrow(val):
    return "🔴" if val > 0 else "🔵" if val < 0 else ""

def _get_industry_targets(industry_name: str) -> tuple[str, list, dict] | None:
    """
    산업 분석 함수 공통 전처리. 6개 함수(get_sector_*, get_industry_*) 에서 공유.

    Args:
        industry_name: 산업명 (INDUSTRY_HIERARCHY 키)

    Returns:
        (industry_name, target_names, codes_map) 또는
        실패 시 에러 메시지 문자열 반환 (함수가 바로 return 할 수 있도록)

    Usage:
        result = _get_industry_targets(industry_name)
        if isinstance(result, str):  # 에러 메시지
            return result
        _, names, codes_map = result
    """
    if industry_name not in INDUSTRY_HIERARCHY:
        return f"⚠️ <b>'{industry_name}'</b> 섹터 정보를 찾을 수 없습니다."
    names = _get_targets_by_group(industry_name)
    if not names:
        return f"⚠️ <b>[{industry_name}]</b> 섹터에 등록된 종목이 없습니다."
    codes_map = {n: COMPANY_CODES[n] for n in names if n in COMPANY_CODES}
    if not codes_map:
        return f"⚠️ <b>[{industry_name}]</b> 등록된 종목코드가 없습니다."
    return industry_name, names, codes_map


def _get_targets_by_group(group_name: str) -> List[str]:
    """섹터명 또는 테마명으로 속한 모든 종목명 리스트 반환 (중복 제거)"""
    targets = []
    if group_name in INDUSTRY_HIERARCHY:
        for names in INDUSTRY_HIERARCHY[group_name].values():
            targets.extend(names)
    elif group_name in THEME_MAP:
        targets = THEME_MAP[group_name]
    else:
        for k, v in THEME_MAP.items():
            if group_name in k:
                targets = v
                break
    return list(set(targets))

# KIS 호출·시세 캐시 — kis_client.py 로 물리 분할 (2026-07). 기존 참조 유지용 재수출.
from kis_client import _call_kis_api, get_raw_price   # noqa: E402
import market_close                                    # noqa: E402


def _message_price(code: str) -> Optional[Dict[str, Any]]:
    """글에 적는 시세 — 정규장 밖이면 공식 종가로 맞춘다(market_close).
    지금 값이 필요한 장중 감시(realtime_alert)는 get_raw_price를 그대로 쓴다."""
    return market_close.with_close(code, get_raw_price(code))


def _price_time(prices: dict, intraday: str = '') -> str:
    """시세 묶음 머리의 기준 문구 — '12/22 종가 기준' · 종가가 아니면 '12:00 기준'(장중이면 intraday를 덧붙임)."""
    from managers import market_timer
    if closed := market_close.basis(prices):
        return f"{closed} 기준"
    return f"{datetime.now():%H:%M}{intraday if market_timer.is_market_open() else ''} 기준"

# ==========================================
# ⚡ [Refactor] 배치 작업 공통 실행기 (중복 제거 핵심)
# ==========================================
def _run_batch_job(items: List[Any], worker_func) -> List[Any]:
    """
    [최적화] 반복되는 ThreadPoolExecutor 로직을 하나로 통합
    - items: 실행할 인자들의 리스트 (인자가 여러 개면 튜플로 전달)
    - worker_func: 실행할 함수
    """
    results = []
    futures = []
    
    for item in items:
        # 인자가 튜플이면 언패킹(*item), 아니면 단일 인자로 전달
        if isinstance(item, tuple):
            futures.append(_exec_manager.submit_task(worker_func, *item))
        else:
            futures.append(_exec_manager.submit_task(worker_func, item))
            
    for future in as_completed(futures):
        try:
            res = future.result()
            if res: results.append(res)
        except Exception as e:
            # 개별 작업 에러는 로그만 남기고 전체 프로세스는 유지
            logging.error(f"Batch Job Error: {e}")
            
    return results

# ==========================================
# 📊 [Data Fetching] 데이터 수집
# ==========================================
_FIN_Q_MONTH = {1: '03', 2: '06', 3: '09', 4: '12'}


def _load_db_financials(codes) -> Dict[str, Dict]:
    """
    자체 financials 테이블(DART 수집)에서 매출·영업이익 추이를 읽어
    {6자리코드: {"dates","sales","op","num_annual"}} 로 반환한다(금액 단위 억원).

    구: 네이버 finance.naver.com/item/main.nhn '기업실적분석' 표 크롤링. 네이버가 이 페이지를
    stock.naver.com(SPA)으로 리다이렉트하면서 표가 사라져 항상 None → 종목 재무·산업 재무
    랭킹의 실적 부분이 예외 없이 비어 나갔다(10월 확인).

    - 손익은 1~3분기 = 분기 단독, 연간 = 1~4분기 합(4개 다 있을 때만 — 부분 합을 연간처럼
      보이지 않게).
    - is_cumulative=true의 뜻은 분기마다 다르다(10-03 DART 원본 대조):
      · 1~3분기: 손익은 DART '당분기'(thstrm_amount) = 분기 단독 그대로다. 플래그는 직전 분기가
        없어 '현금흐름'을 순분기로 못 바꿨다는 표시일 뿐 → 매출·영업익은 그대로 쓴다.
      · 4분기: 사업보고서 연간 누적 → 그 값이 곧 연간. 1~3분기가 다 있으면 빼서 4분기 단독.
    - 연결(CFS) 우선, 없으면 별도(OFS). 한 해 안에서는 같은 기준만 쓴다(합산·차감 정합).
    - 추정치(E)는 없다 — 실적만. 연간 최근 4개년 + 분기 최근 6개 분기.
    """
    want = sorted({str(c).split('.')[0] for c in codes if c})
    if not want:
        return {}
    try:
        from db_client import get_supabase_client
        from db_utils import fetch_all_pages
        sb = get_supabase_client()
        if not sb:
            return {}
        since = str(datetime.now().year - 5)
        rows = []
        for i in range(0, len(want), 100):
            rows += fetch_all_pages(
                sb.table('financials')
                  .select('stock_code,bsns_year,quarter,fs_div,is_cumulative,revenue,operating_profit')
                  .in_('stock_code', want[i:i + 100])
                  .gte('bsns_year', since))
    except Exception as e:
        logging.warning(f"⚠️ [재무] financials 조회 실패: {e}")
        return {}

    # (코드, 연도) → {fs_div: {분기: (매출, 영업익, 누적여부)}}
    grp = {}
    for r in rows:
        try:
            y = int(r['bsns_year'])
            q = int(str(r['quarter']).upper().lstrip('Q'))
        except (TypeError, ValueError, KeyError):
            continue
        if q not in _FIN_Q_MONTH or r.get('revenue') is None or r.get('operating_profit') is None:
            continue
        grp.setdefault((r['stock_code'], y), {}).setdefault(r.get('fs_div') or '', {})[q] = (
            r['revenue'], r['operating_profit'], bool(r.get('is_cumulative')))

    per_code = {}   # 코드 → {(연도, 분기): (매출, 영업익)} 분기 단독
    annual = {}     # 코드 → {연도: (매출, 영업익)}
    for (code, y), by_fs in grp.items():
        fs = 'CFS' if 'CFS' in by_fs else ('OFS' if 'OFS' in by_fs else next(iter(by_fs)))
        qrows = by_fs[fs]
        m = per_code.setdefault(code, {})
        for q in (1, 2, 3):                   # 누적 플래그와 무관하게 분기 단독
            if q in qrows:
                m[(y, q)] = qrows[q][:2]
        q4 = qrows.get(4)
        if q4 is None:
            continue
        first3 = all((y, q) in m for q in (1, 2, 3))
        if q4[2]:                             # 4분기 누적 = 사업보고서 연간
            annual.setdefault(code, {})[y] = q4[:2]
            if first3:
                m[(y, 4)] = (q4[0] - sum(m[(y, q)][0] for q in (1, 2, 3)),
                             q4[1] - sum(m[(y, q)][1] for q in (1, 2, 3)))
        else:
            m[(y, 4)] = q4[:2]
            if first3:
                annual.setdefault(code, {})[y] = (sum(m[(y, q)][0] for q in (1, 2, 3, 4)),
                                                  sum(m[(y, q)][1] for q in (1, 2, 3, 4)))

    def eok(v):
        return int(round(v / 1e8))

    out = {}
    for code in set(per_code) | set(annual):
        qmap = per_code.get(code, {})
        amap = annual.get(code, {})
        years = sorted(amap)[-4:]
        qk = sorted(qmap)[-6:]
        if not years and not qk:
            continue
        out[code] = {
            "dates": [f"{y}.12" for y in years] + [f"{y}.{_FIN_Q_MONTH[q]}" for y, q in qk],
            "sales": [eok(amap[y][0]) for y in years] + [eok(qmap[k][0]) for k in qk],
            "op":    [eok(amap[y][1]) for y in years] + [eok(qmap[k][1]) for k in qk],
            "num_annual": len(years),
        }
    return out


def _fetch_db_financials(code: str) -> Optional[Dict]:
    """단일 종목 — _load_db_financials 래퍼. 데이터 없으면 None."""
    c = str(code or '').split('.')[0]
    return _load_db_financials([c]).get(c)

def _format_financial_msg(data: Dict) -> str:
    if not data: return "(재무 정보 없음)"

    dates, sales, op = data['dates'], data['sales'], data['op']
    num_annual = data['num_annual']

    def fmt_section(d_list, s_list, o_list):
        txt = ""
        for i in range(min(len(d_list), len(s_list))):
            d = d_list[i].replace("(E)", "").strip()
            suffix = "(E)" if "(E)" in d_list[i] else ""
            d_str = (d[2:7] + suffix) if len(d) >= 7 else d
            
            s_val, o_val = s_list[i], o_list[i]
            if s_val == 0: continue
            
            margin = (o_val / s_val) * 100
            s_str = format_money(s_val, short=True)
            o_str = format_money(o_val, short=True)
            txt += f"{d_str}: {s_str} / {o_str} ({margin:.1f}%)\n"
        return txt.strip()

    y_str = fmt_section(dates[:num_annual], sales[:num_annual], op[:num_annual])
    q_str = fmt_section(dates[num_annual:], sales[num_annual:], op[num_annual:])

    return (
        f"📋 <b>실적 추이 (매출 / 영업익 / 이익률)</b>\n"
        f"-------------------\n<b>[연간]</b>\n{y_str}\n"
        f"-------------------\n<b>[분기]</b>\n{q_str}"
    )

# ==========================================
# 🚀 [Public API] 외부 호출 함수
# ==========================================

def get_company_chat_id(corp_name: str, stock_code: str = "") -> str | None:
    """
    corp_name → chat_id 조회. 전 파일 공통 사용 함수.

    종목명이 변경된 경우 stock_code 기반 fallback 사용.
    사용처: main.py, news_main.py, run_all.py 등 모든 발송 로직.

    Args:
        corp_name:  종목명 (DART/뉴스에서 받은 값)
        stock_code: 종목코드 (6자리 또는 .KS/.KQ suffix 포함 가능)

    Returns:
        chat_id 문자열 또는 None
    """
    # 1순위: 종목명 직접 매칭
    if corp_name in COMPANY_CHAT_IDS:
        return COMPANY_CHAT_IDS[corp_name]
    # 2순위: stock_code 기반 fallback (종목명 변경 시)
    if stock_code:
        code = stock_code.split(".")[0]
        chat_id = CHAT_IDS_BY_CODE.get(code)
        if chat_id:
            logging.info(
                f"ℹ️ [채팅방] '{corp_name}' 종목명 매칭 실패 "
                f"→ stock_code({code}) fallback"
            )
            return chat_id
    return None


def send_telegram(chat_id: str, text: str, preview: bool = False, keyboard: Dict = None) -> bool:
    """매니저의 send_message로 위임. 발송 성공 여부 반환."""
    return _telegram_bot.send_message(chat_id, text, preview, keyboard)


def get_investor_trend(code: str) -> Dict[str, str]:
    data = _call_kis_api(tr_id="FHKST01010900", path="quotations/inquire-investor", code=code)
    if not data or not data.get('output'): return {}
    
    output = data['output'][0]
    def fmt(val):
        v = safe_int(val)
        icon = get_arrow(v)
        if abs(v) >= 10000: return f"{icon} {v/10000:.1f}만"
        return f"{icon} {v}"

    return {
        "personal": fmt(output.get('prsn_ntby_qty')),
        "foreigner": fmt(output.get('frgn_ntby_qty')),
        "institution": fmt(output.get('orgn_ntby_qty'))
    }

def get_returns(code: str) -> Dict[str, Any]:
    try:
        end_dt = datetime.now().strftime("%Y%m%d")
        start_dt = (datetime.now() - timedelta(days=120)).strftime("%Y%m%d")
        
        data = _call_kis_api(
            tr_id="FHKST03010100", path="quotations/inquire-daily-itemchartprice",
            code=code, custtype="P",
            extra_params={
                "FID_INPUT_DATE_1": start_dt, "FID_INPUT_DATE_2": end_dt,
                "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "1"
            }
        )
        
        result = {"1w": "-", "1m": "-", "3m": "-", "prev_vol": 0}
        if not data: return result

        output = data.get('output2', [])
        if not output: return result
        
        if len(output) >= 2: result["prev_vol"] = int(output[1]['acml_vol'])
        prices = market_close.bar_closes(code, output)
        
        def calc_ret(days_idx):
            if len(prices) > days_idx:
                past = prices[days_idx]
                if past == 0: return "-"
                val = (prices[0] - past) / past * 100
                icon = "+" if val > 0 else ""
                return f"{icon}{val:.1f}%"
            return "-"

        result["1w"] = calc_ret(5)
        result["1m"] = calc_ret(20)
        result["3m"] = calc_ret(60)
        return result
    except Exception as e:
        logging.error(f"Returns Calc Error: {e}")
        return {}

def get_stock_price(code: str) -> Optional[str]:
    output = _message_price(code)
    if not output: return None
    try:
        price = safe_int(output.get('stck_prpr'))
        if not price:       # 비상장 · 상장폐지 회사 — KIS가 0으로 답해 '0원 (0.00%) | 시총 0억'이 나갔다(아이파크영창 · 코다코)
            return None
        rate = safe_float(output.get('prdy_ctrt'))
        cap_100m = safe_int(output.get('hts_avls'))
        cap_str = format_money(cap_100m)
        arrow = get_arrow(rate)
        tag = market_close.tag(output)     # 장이 끝난 뒤엔 '종가 178,900원', 다음 날 아침 · 주말엔 '12/22 종가 …'
        return f"{tag + ' ' if tag else ''}{price:,}원 ({arrow}{rate:.2f}%) | 시총 {cap_str}"
    except: return None

def get_investor_trend_cumulative(code: str, name: str) -> Optional[str]:
    try:
        data = _call_kis_api(tr_id="FHKST01010900", path="quotations/inquire-investor", code=code)
        if not data or not data.get('output'): return "❌ 데이터 조회 실패"
        
        daily_list = data['output']
        today = daily_list[0]
        
        p_today = safe_int(today['prsn_ntby_qty'])
        f_today = safe_int(today['frgn_ntby_qty'])
        i_today = safe_int(today['orgn_ntby_qty'])

        p_acc, f_acc, i_acc = 0, 0, 0
        for i in range(min(len(daily_list), 5)):
            item = daily_list[i]
            p_acc += safe_int(item['prsn_ntby_qty'])
            f_acc += safe_int(item['frgn_ntby_qty'])
            i_acc += safe_int(item['orgn_ntby_qty'])

        def analyze_supply(p, f, i):
            if f > 0 and i > 0: return "🔥 메이저 쌍끌이 (강세)", "👽외인 & 🏢기관 동시 매수!"
            elif f > 0 and i < 0: return ("👽 외국인 매수 우위", "외국인이 하락 방어 중") if f > abs(i) else ("📉 기관 매도세 출회", "외인이 사지만 기관 매도 강함")
            elif f < 0 and i > 0: return ("🏢 기관 매수 우위", "기관이 물량 받아내는 중") if i > abs(f) else ("📉 외국인 매도세", "기관이 사지만 외인 매도 강함")
            elif p > 0 and f < 0 and i < 0: return "🐜 개인만 매수 (불안)", "메이저 이탈"
            elif f < 0 and i < 0: return "📉 양매도 (수급 악화)", "모든 주체가 매도"
            else: return "⚖️ 혼조세", "뚜렷한 주포 없음"

        t_title, t_desc = analyze_supply(p_today, f_today, i_today)
        a_title, a_desc = analyze_supply(p_acc, f_acc, i_acc)

        def fmt(val):
            icon = get_arrow(val)
            if abs(val) >= 10000: return f"{icon} {val/10000:+.1f}만"
            return f"{icon} {val:+}"

        return (
            f"📊 <b>[{name}] 수급 진단</b>\n"
            f"════════════\n"
            f"📅 <b>[오늘]</b> {t_title}\n"
            f"└ {t_desc}\n"
            f"  • 👽 외인: {fmt(f_today)}\n"
            f"  • 🏢 기관: {fmt(i_today)}\n"
            f"  • 👤 개인: {fmt(p_today)}\n\n"
            f"📈 <b>[5일]</b> {a_title}\n"
            f"└ {a_desc}\n"
            f"  • 👽 외인: {fmt(f_acc)}\n"
            f"  • 🏢 기관: {fmt(i_acc)}\n"
            f"  • 👤 개인: {fmt(p_acc)}\n"
            f"════════════"
        )
    except Exception as e:
        logging.error(f"Investor Cumul Error: {e}")
        return None

def get_financial_summary(code: str) -> str:
    try:
        data = _fetch_db_financials(code)
        if not data: return "(재무 데이터 없음)"
        return _format_financial_msg(data)
    except Exception as e:
        logging.error(f"Financial Summary Error: {e}")
        return "(데이터 처리 오류)"

def get_stock_fundamental(code: str, name: str) -> Optional[str]:
    output = _message_price(code)
    if not output: return None
    try:
        per = safe_float(output.get('per'))
        pbr = safe_float(output.get('pbr'))
        eps = safe_int(output.get('eps'))
        roe = (pbr / per) * 100 if per > 0 else 0.0
        
        fin_trend = get_financial_summary(code)
        return (
            f"👑 <b>[{name}] 펀더멘털 및 실적 추이</b>\n"
            f"════════════\n"
            f"📊 <b>가치 지표</b>\n"
            f"• PER: {per:.2f}배 | EPS: {eps:,}원\n"
            f"• PBR: {pbr:.2f}배 | ROE: {roe:.1f}%\n"
            f"════════════\n"
            f"{fin_trend}\n" 
            f"════════════"
        )
    except Exception as e:
        logging.error(f"Fundamental Error: {e}")
        return None

def get_stock_detail(code: str, name: str = None, flow_map: dict = None) -> Optional[str]:
    output = _message_price(code)
    if not output: return None
    returns = get_returns(code)

    try:
        price = safe_int(output.get('stck_prpr'))
        rate = safe_float(output.get('prdy_ctrt'))
        val = safe_int(output.get('acml_tr_pbmn'))
        vol = safe_int(output.get('acml_vol'))
        prev_vol = returns.get('prev_vol', 0)
        vol_ratio = (vol / prev_vol) * 100 if prev_vol > 0 else 0
        total_shares = safe_int(output.get('lstn_stcn'))
        cap_100m = safe_int(output.get('hts_avls'))
        cap_str = format_money(cap_100m)
        high, low = safe_int(output.get('stck_hgpr')), safe_int(output.get('stck_lwpr'))
        w52_high, w52_low = safe_int(output.get('w52_hgpr')), safe_int(output.get('w52_lwpr'))
        arrow = get_arrow(rate)
        _sign = str(output.get('prdy_vrss_sign') or '')
        limit_tag = ' 상한가' if _sign == '1' else ' 하한가' if _sign == '4' else ""  # KIS 부호: 1상한·4하한·5하락(일반)
        w52_off = f" (고점比 {(price - w52_high) / w52_high * 100:.0f}%)" if (w52_high and price) else ""

        returns_msg = ""
        if returns:
            returns_msg = (
                f"\n📅 <b>기간별 수익률</b>\n"
                f"• 1주: {returns.get('1w')}\n"
                f"• 1달: {returns.get('1m')}\n"
                f"• 3달: {returns.get('3m')}"
            )

        header = f"<b>[{name}]</b>\n" if name else ""
        _fe = flow_map.get(code) if flow_map else None
        _flow = _fe.get("text") if _fe else None
        _frate = _fe.get("frate") if _fe else None
        frgn_rate = _frate if _frate is not None else safe_float(output.get('hts_frgn_ehrt'))
        flow_line = f"💰 <b>오늘 수급:</b> {_flow}\n" if _flow else ""

        return (
            f"{header}"
            f"════════════\n"
            f"<b>시총:</b> {cap_str}\n"
            f"<b>주식수:</b> {total_shares:,}주\n" 
            f"<b>{market_close.tag(output) or '현재가'}:</b> {price:,}<b>원</b> ({arrow}{rate:.2f}%){limit_tag}\n"
            f"<b>거래량:</b> {vol:,}주 (전일比 {vol_ratio:.0f}%)\n"
            f"<b>거래대금:</b> {val // 100000000:,}억\n"
            f"<b>당일 고가/저가:</b> {high:,} / {low:,}\n"
            f"<b>52주 최고/최저:</b> {w52_high:,} / {w52_low:,}{w52_off}\n"       
            f"<b>외인비중:</b> {frgn_rate:.2f}%\n"
            f"{flow_line}"
            f"════════════"
            f"{returns_msg}"
        )
    except Exception as e:
        logging.error(f"Stock Detail Error: {e}")
        return None

# ── 기술적 분석 헬퍼 (get_stock_chart 전용) ─────────────────────────────────

def _calc_ma(prices: list, n: int) -> int:
    """단순 이동평균. 데이터 부족 시 0 반환."""
    return sum(prices[:n]) // n if len(prices) >= n else 0


def _calc_rsi(prices: list, period: int = 14) -> tuple[float, str, str]:
    """RSI(14) 계산. 반환: (rsi_val, rsi_state, sentiment)"""
    if len(prices) <= period:
        return 0.0, "데이터 부족", "중립"
    delta = [prices[i] - prices[i + 1] for i in range(len(prices) - 1)][::-1]
    ups   = [x if x > 0 else 0 for x in delta]
    downs = [abs(x) if x < 0 else 0 for x in delta]
    au = sum(ups[:period]) / period
    ad = sum(downs[:period]) / period
    rs = au / ad if ad != 0 else 0
    rsi_val = 100 - (100 / (1 + rs)) if rs != 0 else 50.0
    if rsi_val >= 70:
        return rsi_val, "🔥 과열 구간", "차익실현 욕구↑"
    if rsi_val <= 30:
        return rsi_val, "🥶 침체 구간", "매도 우위 (과매도)"
    if rsi_val >= 50:
        return rsi_val, "✨ 매수 우위", "매수세 유입"
    return rsi_val, "☁️ 매도 우위", "관망세 우세"


def _calc_bollinger(prices: list, curr_price: int) -> tuple[str, str, bool]:
    """볼린저밴드(20, 2σ) 계산. 반환: (bb_desc, disparity, is_squeeze)"""
    if len(prices) < 20:
        return "산출 불가", "확인 불가", False
    avg_20  = sum(prices[:20]) / 20
    std_dev = math.sqrt(sum((x - avg_20) ** 2 for x in prices[:20]) / 20)
    upper, lower = avg_20 + 2 * std_dev, avg_20 - 2 * std_dev
    bw = ((upper - lower) / avg_20) * 100 if avg_20 > 0 else 0

    if curr_price > upper:
        bb_desc, is_squeeze = "🔥 상단 밴드 돌파", False
    elif curr_price < lower:
        bb_desc, is_squeeze = "💧 하단 밴드 이탈", False
    elif bw < 5:
        bb_desc, is_squeeze = "🎻 스퀴즈 (폭발 임박)", True
    else:
        bb_desc, is_squeeze = "밴드 내 등락", False

    diff_range = upper - lower
    if diff_range > 0:
        if (curr_price - lower) < diff_range * 0.1:
            disparity = "단기 과낙폭 상태"
        elif (upper - curr_price) < diff_range * 0.1:
            disparity = "단기 고점 부담"
        else:
            disparity = "적정 범위"
    else:
        disparity = "확인 불가"

    return bb_desc, disparity, is_squeeze


def get_stock_chart(code: str, name: str = None) -> Optional[str]:
    try:
        end_dt   = datetime.now().strftime("%Y%m%d")
        start_dt = (datetime.now() - timedelta(days=365)).strftime("%Y%m%d")

        data = _call_kis_api(
            tr_id="FHKST03010100", path="quotations/inquire-daily-itemchartprice",
            code=code, custtype="P",
            extra_params={
                "FID_INPUT_DATE_1": start_dt, "FID_INPUT_DATE_2": end_dt,
                "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "1"
            }
        )

        if not data:
            return None
        output = data.get('output2', [])

        if not output or len(output) < 2:
            return f"📉 <b>[{name or code}] 차트 데이터 부족</b>\n신규 상장 등으로 기술적 분석을 위한 데이터가 부족합니다."

        prices = market_close.bar_closes(code, output)
        vols   = [int(x['acml_vol'])  for x in output]

        curr_price = prices[0]
        change_val = curr_price - prices[1]
        curr_vol   = vols[0]
        prev_vol   = vols[1] if len(vols) > 1 and vols[1] > 0 else 1
        vol_ratio  = (curr_vol / prev_vol) * 100

        vol_desc = "거래 급감"
        if   vol_ratio > 200: vol_desc = "거래 폭발 🔥"
        elif vol_ratio > 120: vol_desc = "거래 증가"
        elif vol_ratio > 80:  vol_desc = "평소 수준"
        elif vol_ratio < 50:  vol_desc = "거래 감소"

        ma5, ma20, ma60 = _calc_ma(prices, 5), _calc_ma(prices, 20), _calc_ma(prices, 60)

        trend_main = "판단 불가 (데이터 부족)"
        if ma60 > 0:
            if ma5 > ma20 > ma60:                      trend_main = "🚀 정배열 (상승세)"
            elif ma5 < ma20 < ma60:                    trend_main = "📉 역배열 (하락세)"
            elif ma20 > ma60 and curr_price > ma20:    trend_main = "📈 눌림목/반등 시도"
            else:                                      trend_main = "➡️ 혼조세 (박스권)"
        elif ma20 > 0:
            trend_main = "📈 단기 상승세" if curr_price > ma20 else "📉 단기 약세"

        pos_desc = "위치 확인 불가"
        if ma20 > 0:
            if   curr_price > ma20: pos_desc = f"20일선({ma20:,}) 상회 ✨"
            elif curr_price < ma20: pos_desc = f"20일선({ma20:,}) 저항 ☁️"
            else:                   pos_desc = "20일선 공방 중"

        rsi_val, rsi_state, sentiment = _calc_rsi(prices)
        bb_desc, disparity, is_squeeze = _calc_bollinger(prices, curr_price)

        summary = "데이터 수집 중 (신규/거래부족)"
        if ma20 > 0:
            summary = "방향성 탐색 구간"
            if   "정배열" in trend_main and rsi_val > 50:   summary = "견조한 상승 추세"
            elif "역배열" in trend_main and rsi_val < 30:   summary = "과매도 구간 반등 기대"
            elif vol_ratio > 200 and curr_price > ma20:     summary = "거래량 동반 상승세"
            elif rsi_val >= 70:                             summary = "단기 과열 주의"
            elif is_squeeze:                                summary = "변동성 축소, 방향성 결정 임박"

        arrow = "🔴" if change_val > 0 else "🔵" if change_val < 0 else ""
        return (
            f"📈 <b>[{name or code}] 기술적 심층 진단</b>\n"
            f"════════════\n"
            f"💰 {curr_price:,}원 ({arrow}{change_val:,})\n"
            f"📊 <b>거래강도:</b> 전일대비 {vol_ratio:.0f}% ({vol_desc})\n\n"
            f"1️⃣ <b>추세 (Trend)</b>\n"
            f"• 이평선: {trend_main}\n"
            f"• 위치: {pos_desc}\n\n"
            f"2️⃣ <b>모멘텀 (Momentum)</b>\n"
            f"• RSI: {rsi_val:.1f} ({rsi_state})\n"
            f"• 심리: {sentiment}\n\n"
            f"3️⃣ <b>변동성 (Volatility)</b>\n"
            f"• 볼린저: {bb_desc}\n"
            f"• 이격도: {disparity}\n\n"
            f"🏁 <b>[요약]</b> {summary}"
        )
    except Exception as e:
        logging.error(f"Chart Analysis Error: {e}")
        return None

def get_stock_briefing(target_name: str) -> str:
    try:
        footer_date_str = "" 
        point_msg = ""
        try:
            records = _sheet_manager.get_worksheet_data("투자포인트")
            item = next((r for r in records if str(r.get('종목명', '')).strip() == target_name), None)
            
            if item:
                raw_content = str(item.get('핵심포인트', item.get('내용', ''))).strip()
                note_content = str(item.get('비고', '')).strip()
                
                if raw_content:
                    lines = raw_content.split('\n')
                    formatted_lines = []
                    for line in lines:
                        stripped = line.strip()
                        if not stripped: continue
                        if re.match(r'^\d+\.', stripped):
                            prefix = "\n" if formatted_lines else ""
                            formatted_lines.append(f"{prefix}<b>{stripped}</b>")
                        else:
                            clean_text = stripped.lstrip('-• ').strip()
                            if clean_text: formatted_lines.append(clean_text)
                    point_msg += f"💡 <b>[투자 포인트]</b>\n{chr(10).join(formatted_lines)}\n"

                if note_content:
                    clean_date = note_content.replace("(", "").replace(")", "").replace("업데이트", "").replace("수정등록", "").strip()
                    if clean_date: footer_date_str = clean_date
        except Exception as e:
            logging.error(f"Point Error: {e}")

        separator, schedule_msg = "", ""
        try:
            all_events = _sheet_manager.get_worksheet_data("일정")
            events = [r for r in all_events if str(r.get('종목명', '')).strip() == target_name]
            
            if events:
                events = [e for e in events if str(e.get('날짜', '')).strip()]
                events.sort(key=lambda x: str(x.get('날짜', '9999-12-31')))
                
                today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
                lines = []
                found_nearest = False
                
                for evt in events:
                    dt_str = str(evt.get('날짜', '')).strip()
                    note = str(evt.get('내용', '')).strip()
                    try:
                        target_date = datetime.strptime(dt_str, "%Y-%m-%d")
                        d_day = (target_date - today).days
                        if d_day < 0: lines.append(f"<s>• {dt_str} : {note}</s>")
                        else:
                            d_mark = "D-Day" if d_day == 0 else f"D-{d_day}"
                            if not found_nearest:
                                lines.append(f"• {dt_str} : <b>{note} ({d_mark})</b>")
                                found_nearest = True
                            else:
                                lines.append(f"• {dt_str} : {note} ({d_mark})")
                    except ValueError:
                        lines.append(f"• {dt_str} : {note}")
                if lines: schedule_msg = "🗓 <b>[주요 일정]</b>\n" + "\n".join(lines)
        except Exception as e:
            logging.error(f"Schedule Error: {e}")

        if point_msg and schedule_msg: separator = "════════════\n"
        elif not point_msg and not schedule_msg: return f"📋 <b>[{target_name}]</b>\n(등록된 정보가 없습니다)"

        final_msg = f"📋 <b>[{target_name}] 브리핑</b>\n════════════\n{point_msg}{separator}{schedule_msg}"
        if footer_date_str: final_msg += f"\n\n(Update: {footer_date_str})"
        return final_msg

    except Exception as e:
        logging.error(f"Briefing Critical Error: {e}")
        return f"❌ 브리핑 조회 실패: {e}"

def add_to_google_sheet(tab_name: str, data: list) -> bool:
    doc = _sheet_manager.get_doc()
    if not doc: return False
    try:
        doc.worksheet(tab_name).append_row(data)
        return True
    except Exception as e:
        logging.error(f"Sheet Write Error: {e}")
        return False
    
def update_investment_point(stock_name: str, new_content: str, note_date: str) -> bool:
    doc = _sheet_manager.get_doc()
    if not doc: return False
    
    try:
        sheet = doc.worksheet("투자포인트")
        try: cell = sheet.find(stock_name, in_column=1)
        except: cell = None

        if cell:
            row_idx = cell.row
            old_content = sheet.cell(row_idx, 2).value
            updated_content = f"{old_content}\n- {new_content}" if old_content else f"- {new_content}"
            sheet.update_cell(row_idx, 2, updated_content)
            sheet.update_cell(row_idx, 3, note_date)
            logging.info(f"✅ [{stock_name}] 투자포인트 업데이트 완료 (Row {row_idx})")
        else:
            sheet.append_row([stock_name, f"- {new_content}", note_date])
            logging.info(f"✅ [{stock_name}] 투자포인트 신규 추가 완료")
            
        _sheet_manager.clear_cache("투자포인트")
        return True
    except Exception as e:
        logging.error(f"Sheet Update Error: {e}")
        return False

def get_sector_status(industry_name: str) -> str:
    _t = _get_industry_targets(industry_name)
    if isinstance(_t, str): return _t
    _, target_names, _ = _t


    # ✅ [Refactor Step 2] 공통 배치 실행기 사용
    code_map = {name: COMPANY_CODES[name] for name in target_names if name in COMPANY_CODES}
    price_data = fetch_prices_batch(list(code_map.values()))
    
    if not price_data: return f"❌ <b>[{industry_name}]</b> 시세 데이터를 불러오지 못했습니다."

    results = [
        {"name": name, "rate": safe_float(data.get('prdy_ctrt'))}
        for name, code in code_map.items()
        if (data := price_data.get(code))
    ]
    
    if not results: return "❌ 데이터를 처리할 수 없습니다."
    
    avg_rate = sum(r['rate'] for r in results) / len(results)
    results.sort(key=lambda x: x['rate'], reverse=True)
    
    leaders = results[:3]
    laggards = sorted(results[-3:], key=lambda x: x['rate']) if len(results) >= 5 else []

    status_icon = get_weather_icon(avg_rate)
    status_text = "불장" if avg_rate >= 1.0 else "맑음" if avg_rate > 0 else "흐림" if avg_rate > -1.0 else "폭우"
    arrow = get_arrow(avg_rate)

    msg = (
        f"🏭 <b>[{industry_name} 섹터 현황]</b>\n"
        f"════════════\n"
        f"<b>📊 평균 등락:</b> {arrow} {avg_rate:.2f}% ({status_icon} {status_text})\n\n"
        f"🚀 <b>상승 주도</b>\n"
    )
    
    for i, item in enumerate(leaders):
        msg += f"{i+1}. <b>{item['name']}</b> ({get_arrow(item['rate'])}{item['rate']}%)\n"

    if laggards:
        msg += "\n💧 <b>하락 소외</b>\n"
        for i, item in enumerate(laggards):
            msg += f"{i+1}. {item['name']} ({get_arrow(item['rate'])}{item['rate']}%)\n"

    msg += f"════════════\n(총 {len(results)}개 종목 반영)"
    return msg

def get_sector_funds(industry_name: str) -> str:
    _t = _get_industry_targets(industry_name)
    if isinstance(_t, str): return _t
    _, target_names, _ = _t


    # 내부 워커 함수
    def _fetch_fund(name):
        if name not in COMPANY_CODES: return None
        code = COMPANY_CODES[name]
        
        # 1. 시세 조회
        p_data = _message_price(code)
        if not p_data: return None
        curr_price = safe_int(p_data.get('stck_prpr'))
        
        # 2. 수급 조회
        i_data = _call_kis_api(tr_id="FHKST01010900", path="quotations/inquire-investor", code=code, timeout=5)
        if not i_data or not i_data.get('output'): return None
        
        item = i_data['output'][0]
        f_amt = safe_int(item.get('frgn_ntby_qty')) * curr_price
        i_amt = safe_int(item.get('orgn_ntby_qty')) * curr_price
        p_amt = safe_int(item.get('prsn_ntby_qty')) * curr_price
        
        return {
            "name": name, "f_amt": f_amt, "i_amt": i_amt, "p_amt": p_amt, 
            "sum_major": f_amt + i_amt
        }

    # ✅ [Refactor Step 2] 공통 배치 실행기 사용
    stock_flows = _run_batch_job(target_names, _fetch_fund)

    if not stock_flows: return f"❌ <b>[{industry_name}]</b> 자금 데이터 집계 실패"

    total_f = sum(x['f_amt'] for x in stock_flows)
    total_i = sum(x['i_amt'] for x in stock_flows)
    total_p = sum(x['p_amt'] for x in stock_flows)

    def to_eok(val): 
        eok = val // 100000000
        icon = "🔴" if eok > 0 else "🔵" if eok < 0 else ""
        return f"{icon} {eok:+,}억"

    stock_flows.sort(key=lambda x: x['sum_major'], reverse=True)
    
    status_msg = ""
    if total_f > 0 and total_i > 0: status_msg = "(쌍끌이 🔥)"
    elif total_f > 0 and abs(total_f) > abs(total_i)*2: status_msg = "(외인 주도 👽)"
    elif total_i > 0 and abs(total_i) > abs(total_f)*2: status_msg = "(기관 주도 🏢)"
    elif (total_f + total_i) < 0 and total_p > 0: status_msg = "(개인만 매수 🐜)"

    from managers import market_timer
    footer_text = "(금일 마감 확정치)" if not market_timer.is_market_open() else "(장중 잠정치 합산)"

    msg = (
        f"💰 <b>[{industry_name} 섹터 자금 동향]</b>\n"
        f"════════════\n"
        f"👽 <b>외인:</b> {to_eok(total_f)}\n"
        f"🏢 <b>기관:</b> {to_eok(total_i)}\n"
        f"🐜 <b>개인:</b> {to_eok(total_p)} {status_msg}\n"
        f"════════════\n"
        f"🏆 <b>메이저 수급 주도 (Top 3)</b>\n"
    )

    for item in stock_flows[:3]:
        f_str = f"{item['f_amt'] // 100000000:+}억"
        i_str = f"{item['i_amt'] // 100000000:+}억"
        msg += f"• <b>{item['name']}:</b> 외인 {f_str} / 기관 {i_str}\n"

    msg += f"════════════\n{footer_text}"
    return msg

def fetch_prices_batch(codes: List[str], max_workers=BATCH_WORKERS) -> Dict[str, Dict]:
    """
    [Refactored] 전역 실행 관리자를 사용하여 스레드 생성 오버헤드 제거
    정규장 밖이면 공식 종가로 맞춰 돌려준다 — 전광판 · 랭킹 · 테마가 모두 이 값을 쓴다.
    """
    results = {}
    unique_codes = list(set(filter(None, codes)))
    
    # 청크 처리는 그대로 유지 (KIS API 부하 분산)
    chunk_size = 50
    for i in range(0, len(unique_codes), chunk_size):
        chunk = unique_codes[i:i + chunk_size]
        
        # ✅ [Refactor Step 2] 내부적으로 _run_batch_job 패턴과 유사하게 전역 매니저 사용
        futures = []
        future_to_code = {}
        for code in chunk:
            future = _exec_manager.submit_task(get_raw_price, code)
            future_to_code[future] = code
            futures.append(future)
            
        for future in as_completed(futures):
            code = future_to_code[future]
            try:
                data = future.result()
                if data: results[code] = data
            except Exception as e:
                logging.error(f"Batch Fetch Error ({code}): {e}")
        
        time.sleep(0.1)
        
    return {code: market_close.with_close(code, out) for code, out in results.items()}

def get_universe_price_map() -> dict:
    """관리 종목 전체 시세 1회 배치 조회 — 브리핑에서 전광판·유니버스·테마가 공유 (KIS 중복 호출 제거)."""
    if not COMPANY_CODES:
        return {}
    return fetch_prices_batch(list(COMPANY_CODES.values()), max_workers=BATCH_WORKERS)


def get_market_investor_summary() -> str:
    """코스피·코스닥 시장 전체 투자자별(개인/외국인/기관) 순매수 대금 — 마감 브리핑용.
    KIS FHPTJ04040000 시장별 투자자매매동향(일별). *_ntby_tr_pbmn 단위=백만원,
    당일분은 장 마감 후 제공되며 휴장일엔 직전 거래일 행이 내려온다(표시 날짜로 구분)."""
    from format_utils import fmt_net
    today = datetime.now().strftime("%Y%m%d")
    lines, label_date = [], None
    for name, iscd, iscd1 in (("코스피", "0001", "KSP"), ("코스닥", "1001", "KSQ")):
        data = _call_kis_api(
            tr_id="FHPTJ04040000",
            path="quotations/inquire-investor-daily-by-market",
            code=iscd, custtype="P",
            extra_params={
                "FID_COND_MRKT_DIV_CODE": "U",
                "FID_INPUT_DATE_1": today,
                "FID_INPUT_ISCD_1": iscd1,
                "FID_INPUT_DATE_2": today,
                "FID_INPUT_ISCD_2": iscd,
            })
        out = (data or {}).get('output') or []
        if not out:
            return ""          # 한쪽이라도 실패하면 섹션 통째로 생략
        row = out[0]
        try:
            prsn, frgn, orgn = (int(row[k]) for k in
                                ('prsn_ntby_tr_pbmn', 'frgn_ntby_tr_pbmn', 'orgn_ntby_tr_pbmn'))
        except (KeyError, ValueError, TypeError):
            return ""
        label_date = row.get('stck_bsop_date') or label_date
        lines.append(f"<b>{name}</b> 개인 {fmt_net(prsn)} · 외국인 {fmt_net(frgn)} · 기관 {fmt_net(orgn)}")
    date_tag = f" ({label_date[4:6]}/{label_date[6:8]})" if label_date else ""
    return "💰 <b>[투자자별 순매수]</b>" + date_tag + "\n" + "\n".join(lines)


def get_market_scoreboard(shared_prices: dict = None, breadth: str = None,
                          section: str = "all") -> str:
    """section='all'(기본) 지수+시장폭+섹터 랭킹 / 'index' 지수+시장폭만 / 'sector' 섹터 랭킹만.
    마감 브리핑을 시황·관심종목 2개 메시지로 나누면서 추가 — 섹터 랭킹은 관심종목
    평균이라 관심종목 메시지로 간다. 점심 브리핑·명령어는 'all' 그대로.

    섹터 등락률 = 종목마다 같은 비중으로 평균(2026-12-22). 예전엔 시총가중이라 같은 날 '로봇'이
    여기선 +11.49%, 산업방 마감 브리핑에선 +2.9%로 나갔다 — 20종목 중 현대자동차(+16%) 하나가 만든
    숫자였다. 앱·오늘의 판단·산업 브리핑·주간 결산이 모두 같은 비중이라 그쪽에 맞춘다."""
    if not INDUSTRY_HIERARCHY: return "⚠️ 산업 분류 데이터가 없습니다."

    from format_utils import fmt_change_pct
    def fmt_idx(data, name):
        if not data: return f"{name} (데이터 없음)"
        p, r = data['price'], data['rate']
        icon = "🔴" if r > 0 else "🔵" if r < 0 else "➖"
        return f"<b>{name}</b> {p:,.2f} ({icon}{fmt_change_pct(r)})"

    # 1. 지수 조회 — 섹터 전용 호출은 지수를 쓰지 않으므로 KIS 2콜 생략
    if section == "sector":
        market_summary = ""
    else:
        kospi = get_index_status("0001")
        kosdaq = get_index_status("1001")
        market_summary = (
            f"📊 <b>[지수]</b>\n"
            f"{fmt_idx(kospi, '코스피')}\n"     # 둘뿐이라 번호(1. 2.)는 뺌
            f"{fmt_idx(kosdaq, '코스닥')}\n"
        )

    _breadth = f"{breadth}\n" if breadth else ""
    _title = "🔭 <b>[바티인베스트 시장 전광판]</b>\n"

    def _head(prices):
        return f"({_price_time(prices, ' 장중 추정')})\n════════════\n"

    if section == "index":
        return f"{_title}{_head(shared_prices)}{market_summary}{_breadth}".rstrip("\n")

    # 2. 섹터별 평균 수익률 계산
    all_target_codes = []
    sector_map = {} 

    for ind_name, sub_sectors in INDUSTRY_HIERARCHY.items():
        codes_in_sector = []
        for names in sub_sectors.values():
            for name in names:
                if name in COMPANY_CODES:
                    code = COMPANY_CODES[name]
                    codes_in_sector.append(code)
                    all_target_codes.append(code)
        sector_map[ind_name] = codes_in_sector

    # 병렬 시세 조회 (Batch Fetch)
    price_map = shared_prices if shared_prices is not None else fetch_prices_batch(all_target_codes, max_workers=BATCH_WORKERS)
    sector_data = []
    
    for ind_name, codes in sector_map.items():
        if not codes: continue
        rates = [safe_float(price_map[c].get('prdy_ctrt')) for c in dict.fromkeys(codes) if c in price_map]
        if rates:
            sector_data.append({"name": ind_name, "rate": sum(rates) / len(rates)})

    if not sector_data: return "❌ 전광판 데이터를 집계하지 못했습니다."

    sector_data.sort(key=lambda x: x['rate'], reverse=True)

    if section == "sector":
        msg = f"🏭 <b>[섹터 랭킹]</b>\n{_head(price_map)}"
    else:
        msg = (
            f"{_title}{_head(price_map)}"
            f"{market_summary}"
            f"{_breadth}"
            f"════════════\n"
            f"🏭 <b>[섹터 랭킹]</b>\n"
        )

    for i, sec in enumerate(sector_data):
        rank = i + 1
        r_icon = '🔴' if sec['rate'] > 0 else '🔵' if sec['rate'] < 0 else '➖'
        msg += f"{rank}. <b>{sec['name']}</b> {r_icon} {fmt_change_pct(sec['rate'])}\n"

    # 예전엔 끝에 'Tip: 상세 분석은 각 산업방에서 /업황 또는 /자금'이 점심·마감 매일 2회 붙었다 — 반복 문구라 뺌(10-28)
    msg += "════════════"
    return msg

def get_universe_ranking(shared_prices: dict = None, tag_map: dict = None) -> str:
    if not COMPANY_CODES: return "⚠️ 관리 중인 종목 데이터가 없습니다."

    all_codes = list(COMPANY_CODES.values())
    price_map = shared_prices if shared_prices is not None else fetch_prices_batch(all_codes, max_workers=BATCH_WORKERS)
    
    ranking_data = []
    code_to_name = {v: k for k, v in COMPANY_CODES.items()}
    
    for code, data in price_map.items():
        name = code_to_name.get(code, code)
        rate = safe_float(data.get('prdy_ctrt'))
        ranking_data.append({"name": name, "rate": rate, "code": code})
            
    if not ranking_data: return "❌ 랭킹 데이터를 집계하지 못했습니다."

    ranking_data.sort(key=lambda x: x['rate'], reverse=True)
    top_5 = ranking_data[:5]
    bottom_5 = ranking_data[-5:]
    bottom_5.sort(key=lambda x: x['rate']) 

    msg = (
        f"🏆 <b>[오늘의 유니버스 랭킹]</b>\n"
        f"({_price_time(price_map)})\n"
        f"════════════\n"
        f"🚀 <b>급등 Top 5</b>\n"
    )
    
    from format_utils import fmt_change_pct
    for i, item in enumerate(top_5):
        _tag = tag_map.get(item['code'], '') if tag_map else ''
        msg += f"{i+1}. <b>{item['name']}</b> (🔴{fmt_change_pct(item['rate'])})" + (f"  {_tag}" if _tag else "") + "\n"
        
    msg += "\n💧 <b>급락 Bottom 5</b>\n"
    for i, item in enumerate(bottom_5):
        _tag = tag_map.get(item['code'], '') if tag_map else ''
        msg += f"{i+1}. {item['name']} (🔵{fmt_change_pct(item['rate'])})" + (f"  {_tag}" if _tag else "") + "\n"

    msg += f"════════════\n(총 {len(ranking_data)}개 종목 분석)"
    return msg

def get_index_status(market_code: str):
    """
    코스피(0001)·코스닥(1001) 현재 지수와 등락률 — KIS 업종 일자별지수 API.

    구: 네이버 finance.naver.com/sise/sise_index 크롤링. 네이버가 이 페이지를
    stock.naver.com(SPA)으로 리다이렉트하면서 #now_value가 사라져, 예외 없이
    0.00(➖0.00%)이 점심·마감 브리핑과 /시황에 찍혔다(10월 확인).
    KIS 경로는 collect_macro와 동일한 단일 출처다(output1 = 장중 실시간 현재가).
    실패 시 None → 호출부가 '데이터 없음'으로 표시(0을 실제 값처럼 내보내지 않음).
    """
    target = "KOSPI" if market_code == "0001" else "KOSDAQ"
    try:
        from collect_macro import fetch_kr_index_kis   # 지연 import — 로드비용·순환 회피
        price, rate, data_date = fetch_kr_index_kis(market_code)
        if not price:
            logging.warning(f"⚠️ [{target}] 지수 조회 실패 — KIS 응답 없음")
            return None
        # 장중인데 기준일이 오늘이 아니면 전 거래일 종가가 온 것 — 감지용
        from managers import market_timer
        if (market_timer.is_market_open() and data_date
                and data_date != datetime.now().strftime('%Y%m%d')):
            logging.warning(f"⚠️ [{target}] 장중인데 지수 기준일 {data_date} — 실시간 아님")
        return {"price": price, "rate": rate or 0.0}
    except Exception as e:
        logging.error(f"❌ [{target}] 지수 조회 실패: {e}")
        return None


def compare_sectors(sec1: str, sec2: str) -> str:
    if sec1 not in INDUSTRY_HIERARCHY: return f"⚠️ '{sec1}' 섹터 정보가 없습니다."
    if sec2 not in INDUSTRY_HIERARCHY: return f"⚠️ '{sec2}' 섹터 정보가 없습니다."

    def analyze_group(group_name):
        targets = _get_targets_by_group(group_name)
        if not targets: return None
        
        code_map = {n: COMPANY_CODES[n] for n in targets if n in COMPANY_CODES}
        # 시세 조회
        data_map = fetch_prices_batch(list(code_map.values()))
        
        valid_items = []
        for name, code in code_map.items():
            if d := data_map.get(code):
                valid_items.append({
                    "name": name,
                    "rate": safe_float(d.get('prdy_ctrt'))
                })
        
        if not valid_items: return None
        avg = sum(x['rate'] for x in valid_items) / len(valid_items)
        top_stock = max(valid_items, key=lambda x: x['rate'])
        return {"avg": avg, "top": top_stock}

    d1, d2 = analyze_group(sec1), analyze_group(sec2)
    if not d1 or not d2: return "❌ 데이터 집계 실패"

    winner = sec1 if d1['avg'] > d2['avg'] else sec2
    diff = abs(d1['avg'] - d2['avg'])
    
    def get_icon(avg): return get_weather_icon(avg)

    return (
        f"⚖️ <b>[섹터 라이벌 매치]</b>\n"
        f"🛡️ <b>{sec1}</b> vs ⚔️ <b>{sec2}</b>\n"
        f"════════════\n"
        f"📊 <b>승자: {winner} (격차 {diff:.2f}%)</b>\n\n"
        f"1️⃣ <b>{sec1}</b> {get_icon(d1['avg'])}\n"
        f"• 평균: {d1['avg']:.2f}%\n"
        f"• 대장: {d1['top']['name']} ({d1['top']['rate']:.2f}%)\n\n"
        f"2️⃣ <b>{sec2}</b> {get_icon(d2['avg'])}\n"
        f"• 평균: {d2['avg']:.2f}%\n"
        f"• 대장: {d2['top']['name']} ({d2['top']['rate']:.2f}%)"
    )

def get_theme_analysis(theme_name: str) -> str:
    target_list = _get_targets_by_group(theme_name)
    real_name = theme_name 
    
    if not target_list: return f"⚠️ <b>'{theme_name}'</b> 관련 테마를 찾을 수 없습니다."

    code_map = {name: COMPANY_CODES[name] for name in target_list if name in COMPANY_CODES}
    price_data = fetch_prices_batch(list(code_map.values()))
    
    if not price_data: return f"❌ <b>[{theme_name}]</b> 테마 데이터가 없습니다."

    results = [
        {
            "name": name, 
            "rate": safe_float(d.get('prdy_ctrt')), 
            "cap": safe_int(d.get('hts_avls'))
        }
        for name, code in code_map.items()
        if (d := price_data.get(code))
    ]
    
    if not results: return f"❌ <b>[{theme_name}]</b> 데이터 처리 실패"

    results.sort(key=lambda x: x['rate'], reverse=True)
    avg_rate = sum(r['rate'] for r in results) / len(results)
    
    status_icon = get_weather_icon(avg_rate)
    avg_str = f"+{avg_rate:.2f}" if avg_rate > 0 else f"{avg_rate:.2f}"

    msg = (
        f"🧩 <b>[테마: {real_name}]</b>\n"
        f"📊 <b>평균: {avg_str}%</b> {status_icon} (총 {len(results)}개)\n"
        f"════════════\n"
    )
    
    for i, item in enumerate(results):
        rank = i + 1
        rate_txt = f"+{item['rate']}%" if item['rate'] > 0 else f"{item['rate']}%"
        msg += f"{rank}. <b>{item['name']}</b> {get_arrow(item['rate'])} {rate_txt} ({format_money(item['cap'])})\n"
        
    msg += "════════════"
    return msg

BRIEF_OVER = 25        # 종목이 이보다 많은 방은 아침·점심·마감 글을 간추린다
BRIEF_STOCKS = 3       # 간추린 글에서 테마마다 싣는 종목 수
BRIEF_FLOWS = 5        # 〃 순매수·순매도 종목 수


def _limit_tag(stock: dict) -> str:
    """상한가/하한가 배지 — prdy_vrss_sign(1=상한, 4=하한)이 등락률 임계보다 정확
    (KIS 부호코드: 1상한·2상승·3보합·4하한·5하락 — 5는 일반 하락이라 배지 없음)"""
    return {"1": " 상한가", "4": " 하한가"}.get(str(stock.get("sign") or ""), "")


def _brief_theme_lines(theme_stats: List[dict], flow_map: dict) -> str:
    """종목이 많은 방의 테마 글 — 테마마다 두 줄(평균, 많이 움직인 종목)과 맨 아래 수급 한 묶음.
    종목마다 한두 줄씩 다 적던 때는 반도체방 글이 137줄이었다(2026-12-22 점검)."""
    from format_utils import fmt_change_pct
    msg = ""
    for rank, item in enumerate(theme_stats, 1):
        stocks, avg = item['stocks'], item['avg']
        moved = sorted(stocks, key=lambda x: -abs(x['rate']))
        # 상한가·하한가는 세 종목을 넘어도 다 싣는다
        picked = [s for i, s in enumerate(moved) if i < BRIEF_STOCKS or _limit_tag(s)]
        picked.sort(key=lambda x: -x['rate'])
        names = [f"{s['name']} {get_arrow(s['rate']) or '➖'}{fmt_change_pct(s['rate'])}{_limit_tag(s)}" for s in picked]
        rest = len(stocks) - len(picked)
        msg += (f"<b>{rank}. {item['theme']}</b> {get_arrow(avg) or '➖'} {fmt_change_pct(avg)}\n"
                f"  {' · '.join(names)}{f' · 외 {rest}' if rest else ''}\n\n")

    # 확정 수급 — flow_map은 마감 브리핑에서만 온다(장중엔 미확정). 합쳐서 ±10억이 안 되면 뺀다.
    flows = {}
    for item in theme_stats:
        for s in item['stocks']:
            fe = flow_map.get(s['code']) if flow_map else None
            if fe and abs(fe['f'] + fe['i']) >= 10:
                flows[s['name']] = fe['f'] + fe['i']      # 두 테마에 든 종목도 한 번만
    ranked = sorted(flows.items(), key=lambda x: -x[1])
    rows = [("순매수", [x for x in ranked if x[1] > 0][:BRIEF_FLOWS]),
            ("순매도", [x for x in reversed(ranked) if x[1] < 0][:BRIEF_FLOWS])]
    if any(r for _, r in rows):
        msg += "💰 <b>외국인·기관 합산 수급</b>\n"
        for label, r in rows:
            if r:
                msg += f"• {label}: " + " · ".join(f"{n} {v:+,}억" for n, v in r) + "\n"
        msg += "\n"
    return msg


def get_industry_theme_ranking(industry_name: str, shared_prices: dict = None,
                               flow_map: dict = None, brief: bool = False) -> str:
    """산업방 테마 글. brief=True(정해진 시각에 나가는 글)면 종목이 많은 방만 간추린다.
    '/테마' 명령은 물어본 사람이 있는 글이라 종목을 다 싣는다."""
    _t = _get_industry_targets(industry_name)
    if isinstance(_t, str): return _t
    _, _, _ = _t  # names, codes_map 사용 안 함 — 아래서 INDUSTRY_HIERARCHY 직접 순회

    sub_sectors = INDUSTRY_HIERARCHY[industry_name]
    if not sub_sectors: return f"⚠️ <b>[{industry_name}]</b> 섹터에는 등록된 테마가 없습니다."

    # 시세 일괄 조회 — 공유 맵 재사용, 없으면 병렬 배치 (순차 get_raw_price 제거)
    if shared_prices is not None:
        price_map = shared_prices
    else:
        _codes = [COMPANY_CODES[n] for subs in sub_sectors.values() for n in subs if n in COMPANY_CODES]
        price_map = fetch_prices_batch(_codes, max_workers=BATCH_WORKERS)

    theme_stats = []
    for sub_name, company_list in sub_sectors.items():
        total_rate = 0.0
        count = 0
        stocks_detail = []

        for name in company_list:
            if name not in COMPANY_CODES: continue
            code = COMPANY_CODES[name]
            data = price_map.get(code)
            if data:
                rate = safe_float(data.get('prdy_ctrt'))
                cap_100m = safe_int(data.get('hts_avls')) 
                total_rate += rate
                count += 1
                stocks_detail.append({"name": name, "rate": rate, "cap": cap_100m,
                                      "code": code, "sign": data.get('prdy_vrss_sign')})
        
        if count > 0:
            avg_rate = total_rate / count
            stocks_detail.sort(key=lambda x: x['rate'], reverse=True)
            theme_stats.append({"theme": sub_name, "avg": avg_rate, "stocks": stocks_detail})

    if not theme_stats: return f"❌ <b>[{industry_name}]</b> 테마 데이터를 집계하지 못했습니다."

    theme_stats.sort(key=lambda x: x['avg'], reverse=True)

    msg = (
        f"🏭 <b>[{industry_name} 테마 상세 현황]</b>\n"
        f"({_price_time(price_map)})\n"
        f"════════════\n"
    )

    if brief and len({s['code'] for t in theme_stats for s in t['stocks']}) > BRIEF_OVER:
        return (msg + _brief_theme_lines(theme_stats, flow_map)
                + "════════════\n💡 테마마다 많이 움직인 종목만 실었습니다. 전체는 /테마")

    from format_utils import fmt_change_pct
    for i, item in enumerate(theme_stats):
        rank = i + 1
        t_name = item['theme']
        avg = item['avg']
        
        icon = get_arrow(avg) or "➖"
        msg += f"<b>{rank}. {t_name}</b> {icon} {fmt_change_pct(avg)}\n"
        
        for stock in item['stocks']:
            s_name = stock['name']
            s_rate = stock['rate']
            cap_str = format_money(stock['cap'])
            s_icon = "🔴" if s_rate > 0 else "🔵" if s_rate < 0 else "➖"
            msg += f"  └ {s_name} {s_icon}{fmt_change_pct(s_rate)}{_limit_tag(stock)} ({cap_str})\n"
            # 확정 수급 — flow_map은 마감 브리핑에서만 전달(장중엔 미확정이라 생략).
            # 외국인·기관 중 한쪽이라도 ±10억 이상일 때만 표시(소액 노이즈 제거).
            _fe = flow_map.get(stock["code"]) if flow_map else None
            if _fe and (abs(_fe["f"]) >= 10 or abs(_fe["i"]) >= 10):
                msg += f"     💰 {_fe['text']}\n"
            
        msg += "\n"
    msg += "════════════"
    return msg

def _get_trend_raw(code: str) -> Dict[str, float]:
    res = {"5d": 0.0, "20d": 0.0, "60d": 0.0}
    try:
        end_dt = datetime.now().strftime("%Y%m%d")
        start_dt = (datetime.now() - timedelta(days=120)).strftime("%Y%m%d")
        
        data = _call_kis_api(
            tr_id="FHKST03010100", path="quotations/inquire-daily-itemchartprice",
            code=code, custtype="P",
            extra_params={
                "FID_INPUT_DATE_1": start_dt, "FID_INPUT_DATE_2": end_dt,
                "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "1"
            }, timeout=5
        )
        if not data: return res
        output = data.get('output2', [])
        prices = market_close.bar_closes(code, output)
        if not prices: return res

        def calc(idx):
            if len(prices) > idx and prices[idx] > 0:
                return ((prices[0] - prices[idx]) / prices[idx]) * 100
            return 0.0
        return {"5d": calc(5), "20d": calc(20), "60d": calc(60)}
    except Exception: return res
    
def _crawl_financial_raw(code: str) -> Dict[str, Any]:
    res_data = {"full_msg": "(데이터 없음)", "latest_opm": -999.0}
    
    data = _fetch_db_financials(code)
    if not data: return res_data
    
    res_data["full_msg"] = _format_financial_msg(data)
    q_sales = data['sales'][data['num_annual']:]
    q_ops = data['op'][data['num_annual']:]
    
    if q_sales and q_ops:
        last_s, last_o = q_sales[-1], q_ops[-1]
        if last_s != 0: res_data["latest_opm"] = (last_o / last_s) * 100

    return res_data

def get_sector_fundamental_comparison(target_name: str) -> str:
    targets = _get_targets_by_group(target_name)
    mode = f"그룹: {target_name}"
    
    if not targets: return f"⚠️ <b>'{target_name}'</b> 정보를 찾을 수 없습니다."
    targets = list(set(targets))[:10]
    
    def fetch_full_data(name):
        if name not in COMPANY_CODES: return None
        code = COMPANY_CODES[name]
        
        basic = _message_price(code)
        if not basic: return None
        
        cap_100m = safe_int(basic.get('hts_avls'))
        cap_str = format_money(cap_100m)

        fin = _crawl_financial_raw(code)
        trend = _get_trend_raw(code)

        per = safe_float(basic.get('per'))
        pbr = safe_float(basic.get('pbr'))
        eps = safe_int(basic.get('eps'))
        roe = (pbr / per * 100) if per > 0 else 0.0
        
        return {
            "name": name, "rate": safe_float(basic.get('prdy_ctrt')),
            "cap_str": cap_str, "per": per, "pbr": pbr, "eps": eps, "roe": roe,
            "t_5d": trend['5d'], "t_20d": trend['20d'], "t_60d": trend['60d'],
            "financial_msg": fin['full_msg'], "latest_opm": fin['latest_opm']
        }

    # ✅ [Refactor Step 2] 공통 배치 실행기 사용
    results = _run_batch_job(targets, fetch_full_data)
            
    if not results: return f"❌ <b>[{mode}]</b> 데이터 수집 실패."
    results.sort(key=lambda x: x['latest_opm'], reverse=True)

    msg = f"📑 <b>[{mode}] 심층 비교 분석</b>\n════════════\n"

    for i, d in enumerate(results):
        ti = {p: "🔴" if d[f't_{p}'] > 0 else "🔵" for p in ('5d', '20d', '60d')}

        msg += f"{i+1}️⃣ <b>{d['name']}</b> ({d['cap_str']})\n"
        msg += (
            f"<b>추세:</b> 5일 {ti['5d']}{d['t_5d']:.1f}% │ "
            f"20일 {ti['20d']}{d['t_20d']:.1f}% │ "
            f"60일 {ti['60d']}{d['t_60d']:.1f}%\n"
        )
        msg += "════════════\n" 
        msg += "📊 <b>가치 지표</b>\n"
        msg += f"• PER: {d['per']:.2f}배 | EPS: {d['eps']:,}원\n"
        msg += f"• PBR: {d['pbr']:.2f}배 | ROE: {d['roe']:.1f}%\n"
        msg += "════════════\n"
        msg += f"{d['financial_msg']}\n\n"

    msg += "════════════"
    return msg

def _fetch_weekly_stats_batch(target_codes: Dict[str, str]) -> List[Dict]:
    def _worker(name, code):
        ret = get_returns(code)
        if not ret or ret.get('1w') == '-': return None
        try:
            val = float(ret['1w'].replace('%', ''))
            return {
                "name": name, "rate": val, 
                "r_1w": ret['1w'], "r_1m": ret.get('1m', '-'), "r_3m": ret.get('3m', '-')
            }
        except: return None

    # ✅ [Refactor Step 2] 공통 배치 실행기 사용
    # target_codes.items()는 (name, code) 튜플을 반환하므로 _run_batch_job이 자동으로 언패킹하여 _worker 호출
    items = list(target_codes.items())
    return _run_batch_job(items, _worker)

def _calculate_group_stats(stock_data: List[Dict], group_map: Dict[str, List[str]]) -> List[Dict]:
    stats = []
    for group_name, members in group_map.items():
        rates = [d['rate'] for d in stock_data if d['name'] in members]
        if rates:
            avg_rate = sum(rates) / len(rates)
            stats.append({"name": group_name, "avg": avg_rate})
    stats.sort(key=lambda x: x['avg'], reverse=True)
    return stats

def _format_top_bottom_msg(stock_data: List[Dict]) -> str:
    stock_data.sort(key=lambda x: x['rate'], reverse=True)
    top_5 = stock_data[:5]
    bottom_5 = stock_data[-5:]
    bottom_5.sort(key=lambda x: x['rate']) 

    msg = "🚀 <b>주간 급등 Top 5</b>\n"
    for i, item in enumerate(top_5):
        msg += f"{i+1}. <b>{item['name']}</b> ({item['r_1w']} | {item['r_1m']} | {item['r_3m']})\n"

    msg += "\n📉 <b>주간 급락 Top 5</b>\n"
    for i, item in enumerate(bottom_5):
        msg += f"{i+1}. <b>{item['name']}</b> ({item['r_1w']} | {item['r_1m']} | {item['r_3m']})\n"
    return msg

def get_weekly_universe_ranking() -> str:
    if not COMPANY_CODES: return "⚠️ 관리 종목 데이터가 없습니다."
    stock_data = _fetch_weekly_stats_batch(COMPANY_CODES)
    if not stock_data: return "❌ 주간 데이터 집계 실패"

    sector_map_flat = {}
    for ind, subs in INDUSTRY_HIERARCHY.items():
        all_members = []
        for sub_members in subs.values():
            all_members.extend(sub_members)
        sector_map_flat[ind] = list(set(all_members))

    sector_stats = _calculate_group_stats(stock_data, sector_map_flat)
    today_str = datetime.now().strftime('%m월 %d일')
    msg = (
        f"🏆 <b>[주간 시장 결산]</b>\n"
        f"({today_str} 기준 1주간 수익률)\n"
        f"════════════\n"
        f"🏭 <b>섹터별 성적표 (전체)</b>\n"
    )

    for i, sec in enumerate(sector_stats):
        avg = sec['avg']
        icon = get_arrow(avg) or "➖"
        rate_str = f"+{avg:.2f}" if avg > 0 else f"{avg:.2f}"
        msg += f"{i+1}. <b>{sec['name']}</b> {icon} {rate_str}%\n"

    msg += "════════════\n"
    msg += _format_top_bottom_msg(stock_data) 
    msg += "════════════\n💡 괄호 안은 (1주 | 20일 | 60일) 수익률입니다."
    return msg

def get_industry_weekly_ranking(industry_name: str) -> str:
    _t = _get_industry_targets(industry_name)
    if isinstance(_t, str): return _t
    _, target_names, target_codes_map = _t

    sub_sectors = INDUSTRY_HIERARCHY.get(industry_name, {})

    stock_data = _fetch_weekly_stats_batch(target_codes_map)
    if not stock_data: return f"❌ [{industry_name}] 주간 데이터 집계 실패"

    theme_stats = _calculate_group_stats(stock_data, sub_sectors)
    today_str = datetime.now().strftime('%m월 %d일')
    msg = (
        f"🏭 <b>[{industry_name} 산업 주간 결산]</b>\n"
        f"({today_str} 기준 1주간 수익률)\n"
        f"════════════\n"
        f"🧩 <b>테마별 성적표 (전체)</b>\n\n"
    )

    for i, t in enumerate(theme_stats):
        avg = t['avg']
        icon = get_arrow(avg) or "➖"
        rate_str = f"+{avg:.2f}" if avg > 0 else f"{avg:.2f}"
        msg += f"{i+1}. <b>{t['name']}</b> {icon} {rate_str}%\n"

    msg += "════════════\n"
    msg += _format_top_bottom_msg(stock_data) 
    msg += "════════════\n💡 괄호 안은 (1주 | 20일 | 60일) 수익률입니다."
    return msg

def get_market_breadth(sb_client) -> str:
    """전체시장 상승/하락/보합 종목수 + 거래대금 한 줄 — 마감 브리핑용 (market_data 최신 거래일)."""
    from db_utils import fetch_all_pages
    try:
        dres = sb_client.table('market_data').select('base_date') \
            .not_.is_('price_change_rate', 'null').order('base_date', desc=True).limit(1).execute()
        if not dres.data:
            return ""
        latest = dres.data[0]['base_date']
        rows = fetch_all_pages(sb_client.table('market_data')
            .select('price_change_rate,trading_value')
            .eq('base_date', latest).not_.is_('price_change_rate', 'null'))
    except Exception as e:
        logging.error(f"[시장폭] 조회 실패: {e}")
        return ""
    if not rows:
        return ""
    up = sum(1 for r in rows if (r['price_change_rate'] or 0) > 0)
    dn = sum(1 for r in rows if (r['price_change_rate'] or 0) < 0)
    fl = sum(1 for r in rows if (r['price_change_rate'] or 0) == 0)
    tv = sum((r.get('trading_value') or 0) for r in rows)
    return f"📊 상승 {up:,} · 하락 {dn:,} · 보합 {fl:,} · 거래대금 {tv / 1e12:.1f}조"


def get_flow_map(sb_client) -> dict:
    """관리종목 당일(최신) 외국인·기관 순매수 {code: {"text": '외국인 +120억 · 기관 -80억',
    "f": 120, "i": -80}} — 종목상세·산업 테마용(단위=억원). text=표시용, f/i=임계 필터용."""
    from db_utils import fetch_all_pages
    try:
        dres = sb_client.table('market_data').select('base_date') \
            .not_.is_('foreign_net_buy', 'null').order('base_date', desc=True).limit(1).execute()
        if not dres.data:
            return {}
        latest = dres.data[0]['base_date']
        rows = fetch_all_pages(sb_client.table('market_data')
            .select('stock_code,price,foreign_net_buy,institution_net_buy,foreign_hold_qty,listing_shares')
            .eq('base_date', latest).not_.is_('foreign_net_buy', 'null'))
    except Exception as e:
        logging.error(f"[수급맵] 조회 실패: {e}")
        return {}
    out = {}
    for r in rows:
        price = r.get('price') or 0
        f = (r.get('foreign_net_buy') or 0) * price // 100_000_000
        i = (r.get('institution_net_buy') or 0) * price // 100_000_000
        text = f"외국인 {'+' if f >= 0 else ''}{f:,}억 · 기관 {'+' if i >= 0 else ''}{i:,}억"
        hq = r.get('foreign_hold_qty'); ls = r.get('listing_shares'); nb = r.get('foreign_net_buy')
        # 당일 외인비중 = (전일 확정 보유 + 당일 확정 순매수) / 상장주식수 (KIS ehrt는 18:30엔 T-1)
        frate = round((hq + nb) / ls * 100, 2) if (hq is not None and ls and nb is not None) else None
        out[r['stock_code']] = {"text": text, "f": f, "i": i, "frate": frate}
    return out


def get_catalyst_tags(sb_client) -> dict:
    """관리종목 촉매 태그 {code: '[공시 · 기관 +120억 · 거래량 3.2배]'} — 마감 유니버스용.
    공시(당일 DART, corp_code→code 매핑) · 외국인/기관 순매수대금(잠정, ±10억↑) · 거래량 급증(2×평균).
    """
    from db_utils import fetch_all_pages
    from collections import defaultdict
    from datetime import date, timedelta
    try:
        dres = sb_client.table('market_data').select('base_date') \
            .not_.is_('foreign_net_buy', 'null').order('base_date', desc=True).limit(1).execute()
        if not dres.data:
            return {}
        latest = dres.data[0]['base_date']
        rows = fetch_all_pages(sb_client.table('market_data')
            .select('stock_code,price,foreign_net_buy,institution_net_buy,volume')
            .eq('base_date', latest).not_.is_('foreign_net_buy', 'null'))
        # 공시: daily_disclosures.corp_code → companies.code
        disc = sb_client.table('daily_disclosures').select('corp_code').eq('base_date', latest).execute().data
        disc_corp = {d['corp_code'] for d in (disc or []) if d.get('corp_code')}
        comp = fetch_all_pages(sb_client.table('companies').select('code,corp_code').not_.is_('corp_code', 'null'))
        corp2code = {c['corp_code']: c['code'].split('.')[0] for c in comp if c.get('code') and c.get('corp_code')}
        disc_codes = {corp2code[cc] for cc in disc_corp if cc in corp2code}
        # 거래량 평균 (직전 ~20거래일)
        frm = (date.fromisoformat(latest) - timedelta(days=35)).isoformat()
        vrows = fetch_all_pages(sb_client.table('market_data').select('stock_code,volume')
            .lt('base_date', latest).gte('base_date', frm).not_.is_('volume', 'null'))
        vmap = defaultdict(list)
        for v in vrows:
            if v.get('volume'):
                vmap[v['stock_code']].append(v['volume'])
        avgvol = {c: sum(vs) / len(vs) for c, vs in vmap.items() if vs}
    except Exception as e:
        logging.error(f"[촉매태그] 조회 실패: {e}")
        return {}

    TH = 1_000_000_000  # 10억
    tags = {}
    for r in rows:
        code = r['stock_code']
        price = r.get('price') or 0
        parts = []
        if code in disc_codes:
            parts.append("공시")
        f = (r.get('foreign_net_buy') or 0) * price
        i = (r.get('institution_net_buy') or 0) * price
        if abs(f) >= TH:
            parts.append(f"외국인 {'+' if f >= 0 else ''}{f // 100_000_000:,}억")
        if abs(i) >= TH:
            parts.append(f"기관 {'+' if i >= 0 else ''}{i // 100_000_000:,}억")
        av = avgvol.get(code)
        if av and r.get('volume') and r['volume'] >= 2 * av:
            parts.append(f"거래량 {r['volume'] / av:.1f}배")
        if parts:
            tags[code] = "[" + " · ".join(parts) + "]"
    return tags


def _summary_list(v) -> list:
    """market_investment_summary 의 배열 컬럼은 JSON 문자열로 이중 저장돼 있다."""
    if isinstance(v, list):
        return v
    if isinstance(v, str) and v.strip():
        try:
            out = json.loads(v)
            return out if isinstance(out, list) else []
        except Exception:
            return []
    return []


def get_market_judgment_summary(sb_client, market_date: str = None) -> str:
    """market_summary_generator(18:30)가 만든 당일 시장 판단 — 마감 브리핑 ① 시황용.
    프론트 '오늘의 시황' 카드와 같은 출처(market_investment_summary, 단일 출처 유지).
    브리핑은 생성 직후(18:30:0x)에 시작하지만, 생성이 실패해 전일 행만 남은 경우
    낡은 판단이 나가지 않도록 당일 행이 없으면 섹션을 통째로 생략한다."""
    today = market_date or datetime.now().strftime('%Y-%m-%d')
    try:
        res = (sb_client.table('market_investment_summary')
               .select('market_date,one_line_summary,watch_events')
               .eq('market_type', 'KR').eq('market_date', today).limit(1).execute())
        row = (res.data or [None])[0]
    except Exception as e:
        logging.error(f"[시장판단] 조회 실패: {e}")
        return ""
    if not row:
        logging.info(f"[시장판단] {today} 행 없음 — 섹션 생략")
        return ""

    def _esc(t):
        return html.escape(str(t or ''), quote=False)

    summary = _esc(row.get('one_line_summary'))
    if not summary:
        return ""
    lines = ["🧭 <b>[오늘의 판단]</b>", summary]
    # 마감(18:30) 시점엔 '지금 팔아라'식 리스크 고지가 이미 늦다 — 밤사이~내일 아침에
    # 유효한 것만 체크포인트로. 리스크 배지는 상시 열람하는 웹 카드(risk_factors)가 담당.
    checks = _summary_list(row.get('watch_events'))[:3]
    if checks:
        lines.append("")
        lines.append("🔎 <b>내일 체크포인트</b>")
        lines += [_esc(c) for c in checks]
    return "\n".join(lines)


def get_leading_stocks_summary(sb_client, top_n: int = 5) -> str:
    """주도주 탐색기(17:30 leading_stocks_generator) 상위 종목 — 마감 브리핑 ② 관심종목용.
    total_score = 가격모멘텀25 + 거래대금15 + 수급30 + 업종강도20 + 신고가근접10 (100점 만점).
    당일 등락률 기준인 유니버스 랭킹과 달리 5~60일 추세를 본다."""
    try:
        dres = (sb_client.table('leading_stocks').select('base_date')
                .order('base_date', desc=True).limit(1).execute())
        if not dres.data:
            return ""
        latest = dres.data[0]['base_date']
        rows = (sb_client.table('leading_stocks')
                .select('rank,corp_name,industry,total_score,price_chg_5d')
                .eq('base_date', latest).order('rank').limit(top_n).execute().data or [])
    except Exception as e:
        logging.error(f"[주도주] 조회 실패: {e}")
        return ""
    if not rows:
        return ""

    from format_utils import fmt_change_pct

    def _esc(t):
        return html.escape(str(t or ''), quote=False)

    date_tag = f" ({latest[5:7]}/{latest[8:10]})" if len(latest) >= 10 else ""
    lines = [f"🔥 <b>[주도주 Top{len(rows)}]</b>{date_tag}"]
    for r in rows:
        chg = r.get('price_chg_5d')
        chg_s = f" · 5일 {fmt_change_pct(chg)}" if chg is not None else ""
        lines.append(f"{r.get('rank')}. <b>{_esc(r.get('corp_name'))}</b> "
                     f"({_esc(r.get('industry'))}) {r.get('total_score')}점{chg_s}")
    lines.append("<i>* 모멘텀·거래대금·수급·업종강도·신고가근접 100점 만점</i>")
    return "\n".join(lines)


def get_daily_flow_summary(sb_client, monitored_only: bool = False, exclude_codes=None, out_codes=None) -> str:
    """
    오늘(최신 거래일) 외국인·기관 순매수/순매도 Top3 — 마감 브리핑용.
    monitored_only=True 면 관심종목(is_monitored)으로 한정 — 마감 브리핑 2번째
    메시지(관심종목)용. 기본(False)은 시장 전체 기준으로 첫 메시지(시황)에 쓴다.
    market_data.foreign_net_buy/institution_net_buy(주식수) × price = 순매수대금(원).
    18:15 job_collect_investor_trend_ranked 가 확정 정산한 값을 사용하며, 모집단은
    모니터링 종목 + 당일 거래대금 RANK_TURNOVER_MIN 이상 종목.
    |순매수대금| ≤ 거래대금 이므로 그 임계 이상 종목은 랭킹에서 누락되지 않는다
    (Top3 최소 금액이 임계 미만이면 각주로 고지). 우선주·ETF 는 companies 밖이라 제외.
    """
    try:
        from db_utils import fetch_all_pages
    except Exception:
        fetch_all_pages = None
    try:
        dres = sb_client.table('market_data').select('base_date') \
            .not_.is_('foreign_net_buy', 'null') \
            .order('base_date', desc=True).limit(1).execute()
        if not dres.data:
            return ""
        latest = dres.data[0]['base_date']
        qb = sb_client.table('market_data') \
            .select('stock_code,corp_name,foreign_net_buy,institution_net_buy,price') \
            .eq('base_date', latest) \
            .not_.is_('foreign_net_buy', 'null')
        rows = fetch_all_pages(qb) if fetch_all_pages else (qb.execute().data or [])
        if monitored_only:
            mon_qb = sb_client.table('companies').select('code').eq('is_monitored', True)
            mon_rows = fetch_all_pages(mon_qb) if fetch_all_pages else (mon_qb.execute().data or [])
            monitored = {(r.get('code') or '').split('.')[0] for r in mon_rows}
            if monitored:
                rows = [r for r in rows if r.get('stock_code') in monitored]
    except Exception as e:
        logging.error(f"[오늘의수급] 조회 실패: {e}")
        return ""
    if not rows:
        return ""

    flows = []
    for r in rows:
        price = r.get('price') or 0
        flows.append({
            'code': (r.get('stock_code') or '').split('.')[0],
            'name': r.get('corp_name', ''),
            'f': (r.get('foreign_net_buy') or 0) * price,
            'i': (r.get('institution_net_buy') or 0) * price,
        })
    # ① 시장 전체에 이미 나온 종목은 ② 관심종목 수급에서 제외(중복 방지)
    if exclude_codes:
        flows = [x for x in flows if x['code'] not in exclude_codes]
    if not flows:
        return ""

    def _amt(n: int) -> str:
        eok = n // 100_000_000
        if abs(eok) >= 10000:            # 1조 이상은 조로 압축(가독성)
            sign = '+' if eok >= 0 else ''
            return f"{sign}{eok / 10000:,.2f}조"
        sign = '+' if n >= 0 else ''
        return f"{sign}{eok:,}억"

    # 양대 주체가 같이 산 종목 — 한쪽만 산 것보다 신호가 강하다.
    # 합계 10억 미만은 사실상 0(소수점 절사 시 "+0억")이라 제외.
    MIN_BOTH = 10 * 100_000_000
    both = [x for x in flows
            if x['f'] > 0 and x['i'] > 0 and x['name'] and (x['f'] + x['i']) >= MIN_BOTH]
    both.sort(key=lambda x: x['f'] + x['i'], reverse=True)
    # 동반 줄에 외국인·기관 금액이 이미 나온 종목은 순매수 목록에서 뺀다 — 한 메시지에 삼성전자가
    # 동반·외국인·기관 세 칸에 반복되던 것(2026-10-27). 순매도 목록엔 원래 못 들어온다.
    shown_both = {x['code'] for x in both[:3]}

    def _top(key, rev, n=3, skip=frozenset()):
        return [x for x in sorted(flows, key=lambda x: x[key], reverse=rev) if x['code'] not in skip][:n]

    def _block(label, items, key):
        lines = [label]
        for x in items:
            if x['name']:
                lines.append(f"  {x['name']} {_amt(x[key])}")
        return "\n".join(lines)

    _ex = ' <i>(동반 제외)</i>' if shown_both else ''
    blocks = [
        (f"🔴 <b>외국인 순매수</b>{_ex}", _top('f', True, skip=shown_both),  'f'),
        ("🔵 <b>외국인 순매도</b>",        _top('f', False), 'f'),
        (f"🔴 <b>기관 순매수</b>{_ex}",   _top('i', True, skip=shown_both),  'i'),
        ("🔵 <b>기관 순매도</b>",          _top('i', False), 'i'),
    ]

    date_tag = f" ({latest[5:7]}/{latest[8:10]})" if len(latest) >= 10 else ""
    title = "💰 <b>[관심종목 수급]</b>" if monitored_only else "💰 <b>[오늘의 수급]</b>"
    lines = [title + date_tag]
    if both:
        lines.append("🔥 <b>외국인·기관 동반 순매수</b>")
        for x in both[:3]:
            # 합계는 표시값(억 절사)끼리 더한다 — floor(a+b) != floor(a)+floor(b)라
            # 원 단위로 더하면 화면에서 1억 어긋나 보인다(776+62인데 839로 표기).
            _tot = (x['f'] // 100_000_000 + x['i'] // 100_000_000) * 100_000_000
            lines.append(f"  {x['name']} {_amt(_tot)} "
                         f"(외국인 {_amt(x['f'])} · 기관 {_amt(x['i'])})")
    lines += [_block(lb, items, k) for lb, items, k in blocks]

    # 랭킹 모집단은 거래대금 RANK_TURNOVER_MIN 이상 — Top3 최소 금액이 그 아래로 내려간
    # 한산한 날은 미수집 종목이 순위에 낄 수 있어 기준을 명시한다.
    try:
        from config import RANK_TURNOVER_MIN
    except Exception:
        RANK_TURNOVER_MIN = 0
    note = "* 순매매량 × 종가 기준"
    ranked = [abs(x[k]) for _, items, k in blocks for x in items if x['name']]
    if not monitored_only and RANK_TURNOVER_MIN and ranked and min(ranked) < RANK_TURNOVER_MIN:
        note += f" · 거래대금 {RANK_TURNOVER_MIN // 100_000_000:,}억 이상 종목 기준"
    lines.append(f"<i>{note}</i>")
    if out_codes is not None:
        out_codes.update(x['code'] for x in both[:3])
        for _lb, _items, _k in blocks:
            out_codes.update(x['code'] for x in _items if x['name'])
    return "\n".join(lines)


def get_weekly_flow_summary(sb_client) -> str:
    """
    주간 외국인·기관 순매수 누적 Top/Bottom 5 — 토요일 메인채널 발송.
    market_data 테이블에서 이번 주 거래일(월~금) 전 종목·전일 합산.
    순매수대금 = Σ(일별 순매수 수량 × 일별 종가).
    """
    from datetime import date, timedelta
    try:
        from db_utils import fetch_all_pages
    except Exception:
        fetch_all_pages = None

    # 이번 주 월요일 ~ 오늘 (토요일 발송 기준 월~금 거래일 포함)
    today = date.today()
    monday = today - timedelta(days=today.weekday())
    from_date = monday.isoformat()
    to_date = today.isoformat()

    try:
        qb = sb_client.table('market_data') \
            .select('stock_code,corp_name,foreign_net_buy,institution_net_buy,price,base_date') \
            .gte('base_date', from_date) \
            .lte('base_date', to_date) \
            .not_.is_('foreign_net_buy', 'null')
        # ⚠️ PostgREST 기본 1000행 한도 → 반드시 페이지네이션(312종목×5거래일≈1.5천행)
        rows = fetch_all_pages(qb) if fetch_all_pages else (qb.execute().data or [])
    except Exception as e:
        logging.error(f"[주간수급] 조회 실패: {e}")
        return "❌ 주간 수급 데이터 조회 실패"

    if not rows:
        return "⚠️ 주간 수급 데이터 없음"

    # 모니터링 종목으로 한정 — 18:15 랭킹 확장(거래대금 상위 비모니터링 종목)은 거래대금이
    # 임계를 넘은 날에만 수급이 채워져, 주간 합산에 섞이면 부분합으로 과소집계된다.
    try:
        mon_rows = fetch_all_pages(
            sb_client.table('companies').select('code').eq('is_monitored', True)
        ) if fetch_all_pages else []
        monitored = {(r.get('code') or '').split('.')[0] for r in mon_rows}
        if monitored:
            rows = [r for r in rows if r['stock_code'] in monitored]
    except Exception as e:
        logging.warning(f"[주간수급] 모니터링 목록 조회 실패 — 전체 행으로 집계: {e}")

    if not rows:
        return "⚠️ 주간 수급 데이터 없음"

    # 종목별 순매수대금 누적 (일별 수량×일별 종가 합산)
    agg: dict = {}  # code → {name, f_amt, i_amt}
    dates: set = set()
    for r in rows:
        code = r['stock_code']
        price = r.get('price') or 0
        if code not in agg:
            agg[code] = {'name': r.get('corp_name', code), 'f_amt': 0, 'i_amt': 0}
        agg[code]['f_amt'] += (r.get('foreign_net_buy')     or 0) * price
        agg[code]['i_amt'] += (r.get('institution_net_buy') or 0) * price
        if r.get('base_date'):
            dates.add(r['base_date'])

    flow_list = [
        {'name': v['name'], 'f_amt': v['f_amt'], 'i_amt': v['i_amt']}
        for v in agg.values()
    ]

    def _fmt_amt(n: int) -> str:
        """억 단위 변환"""
        sign = '+' if n >= 0 else ''
        return f"{sign}{n // 100_000_000:,}억"

    def _top5(data, key, reverse=True):
        return sorted(data, key=lambda x: x[key], reverse=reverse)[:5]

    f_buy  = _top5(flow_list, 'f_amt', reverse=True)
    f_sell = _top5(flow_list, 'f_amt', reverse=False)
    i_buy  = _top5(flow_list, 'i_amt', reverse=True)
    i_sell = _top5(flow_list, 'i_amt', reverse=False)

    # 기간 라벨 = 실제 거래일 최소~최대 (휴장 토/일 표기 방지)
    if dates:
        d0 = date.fromisoformat(min(dates)).strftime('%m/%d')
        d1 = date.fromisoformat(max(dates)).strftime('%m/%d')
        week_str = f"{d0} ~ {d1}"
    else:
        week_str = today.strftime('%m/%d')

    msg = (
        f"💰 <b>[주간 스마트머니 동향]</b>\n"
        f"({week_str} 누적 · 관심종목 기준)\n"
        f"════════════\n"
        f"🔴 <b>외국인 순매수 Top5</b>\n"
    )
    for i, r in enumerate(f_buy, 1):
        msg += f"{i}. <b>{r['name']}</b>  {_fmt_amt(r['f_amt'])}\n"

    msg += "\n🔵 <b>외국인 순매도 Top5</b>\n"
    for i, r in enumerate(f_sell, 1):
        msg += f"{i}. <b>{r['name']}</b>  {_fmt_amt(r['f_amt'])}\n"

    msg += "\n════════════\n🔴 <b>기관 순매수 Top5</b>\n"
    for i, r in enumerate(i_buy, 1):
        msg += f"{i}. <b>{r['name']}</b>  {_fmt_amt(r['i_amt'])}\n"

    msg += "\n🔵 <b>기관 순매도 Top5</b>\n"
    for i, r in enumerate(i_sell, 1):
        msg += f"{i}. <b>{r['name']}</b>  {_fmt_amt(r['i_amt'])}\n"

    return msg



def get_industry_cap_ranking(industry_name: str) -> str:
    _t = _get_industry_targets(industry_name)
    if isinstance(_t, str): return _t
    _, target_names, target_codes_map = _t

    
    price_data_map = fetch_prices_batch(list(target_codes_map.values()), max_workers=10)
    returns_list = _fetch_weekly_stats_batch(target_codes_map)
    returns_map = {item['name']: item for item in returns_list}

    combined_list = []
    for name, code in target_codes_map.items():
        raw_price = price_data_map.get(code, {})
        cap_100m = safe_int(raw_price.get('hts_avls', 0))
        
        ret_data = returns_map.get(name, {})
        r_1w = ret_data.get('r_1w', '-').replace('%', '')
        r_1m = ret_data.get('r_1m', '-').replace('%', '')
        r_3m = ret_data.get('r_3m', '-').replace('%', '')
        
        combined_list.append({
            "name": name, "cap": cap_100m,
            "r_1w": r_1w, "r_1m": r_1m, "r_3m": r_3m
        })

    combined_list.sort(key=lambda x: x['cap'], reverse=True)

    today_str = datetime.now().strftime('%m/%d')
    msg = (
        f"🏭 <b>[{industry_name} 전체]</b> ({today_str})\n"
        f"<pre>순위 종목(시총) 1주|1달|3달</pre>\n"
    )

    for i, item in enumerate(combined_list):
        rank = i + 1
        cap_str = format_money(item['cap'], short=True)
        
        msg += (
            f"{rank}.<b>{item['name']}</b>({cap_str}) "
            f"{item['r_1w']}|{item['r_1m']}|{item['r_3m']}\n"
        )

    msg += f"──────────────\n(총 {len(combined_list)}개)"
    return msg

def _fetch_financials_batch(target_codes_map: Dict[str, str]) -> Dict[str, Dict]:
    """
    산업 재무 랭킹용 — 종목별 '최근 연간 실적'(4분기 합). DB 1회 일괄 조회.
    기준연도(전 종목 중 최신 연도)보다 오래된 연도만 있는 종목은 is_fallback=True
    (예: 사업보고서가 아직 수집 안 된 종목).
    """
    data_map = _load_db_financials(target_codes_map.values())
    picked = {}
    for name, code in target_codes_map.items():
        data = data_map.get(str(code).split('.')[0])
        if not data or data['num_annual'] < 1:
            continue
        i = data['num_annual'] - 1
        sales, op, date = data['sales'][i], data['op'][i], data['dates'][i]
        picked[name] = {"name": name, "date": date, "sales": sales, "op": op,
                        "opm": (op / sales * 100) if sales else 0.0}
    if picked:
        top = max(int(v['date'][:4]) for v in picked.values())
        for v in picked.values():
            v['is_fallback'] = int(v['date'][:4]) < top
    return picked

def get_industry_financial_ranking(industry_name: str) -> str:
    _t = _get_industry_targets(industry_name)
    if isinstance(_t, str): return _t
    _, target_names, target_codes_map = _t

    price_data_map = fetch_prices_batch(list(target_codes_map.values()), max_workers=10)
    fin_map = _fetch_financials_batch(target_codes_map)
    
    combined_list = []
    
    year_counts = {}

    for name, code in target_codes_map.items():
        raw_price = price_data_map.get(code, {})
        cap_100m = safe_int(raw_price.get('hts_avls', 0))
        
        fin = fin_map.get(name, {})
        sales = fin.get('sales')      # 재무 없으면 None → '—'
        op = fin.get('op')
        opm = fin.get('opm')
        is_fallback = fin.get('is_fallback', False)
        
        if fin.get('date'):
            y = fin['date'].split('.')[0]
            year_counts[y] = year_counts.get(y, 0) + 1

        combined_list.append({
            "name": name, "cap": cap_100m,
            "sales": sales, "op": op, "opm": opm,
            "is_fallback": is_fallback
        })

    main_year = str(datetime.now().year) 
    
    if year_counts:
        max_year_val = max([int(y) for y in year_counts.keys()])
        main_year = str(max_year_val)

    combined_list.sort(key=lambda x: x['cap'], reverse=True)

    msg = (
        f"📊 <b>[{industry_name} 실적 현황]</b> ({main_year}년 실적 기준)\n"
        f"<pre>순위 종목(시총) 매출|영업익|이익률</pre>\n"
    )

    for i, item in enumerate(combined_list):
        rank = i + 1
        cap_str = format_money(item['cap'], short=True)
        s_str = format_money(item['sales'], short=True)
        o_str = format_money(item['op'], short=True)
        opm_str = f"{item['opm']:.1f}%" if item['opm'] is not None else "—"
        
        data_part = f"{s_str}|{o_str}|{opm_str}"
        
        if item['is_fallback']:
            data_part = f"<u>{data_part}</u>"
        
        msg += (
            f"{rank}.<b>{item['name']}</b>({cap_str}) "
            f"{data_part}\n"
        )

    msg += "──────────────\n"
    if any(x['is_fallback'] for x in combined_list):
        msg += f"ℹ️ <u>밑줄</u>: {main_year}년 실적 미수집 — 이전 연도 실적\n"
    msg += f"(총 {len(combined_list)}개 종목)"
    return msg

# =================================================================================
# 📑 [Naver Report] naver_report.py 로 물리 분할 (2026-07)
#     하위호환 재수출 — backfill_reports 등 기존 stock_api.* 참조 유지
# =================================================================================
from naver_report import (   # noqa: E402
    run_naver_report_job,
    NAVER_REPORT_CHAT_ID, REPORT_INDUSTRY_MAP,
    _sanitize_filename, _safe_caption, _make_hashtag, _extract_firm,
    _report_hashtags,
    _fetch_pdf_file, _send_telegram_doc, _build_report_caption,
    crawl_report_pages, ReportCrawlError,
)


def get_macro_briefing(data: dict, sectors: dict = None, sector_date: str = None) -> str | None:
    """
    글로벌 매크로 브리핑 메시지 생성 (06:30 KST 아침 발송용)

    data: collect_macro.collect_all() 반환 딕셔너리
      Keys: sp500/nasdaq/dow/vix/us10y,
            sp500_fut/nasdaq_fut,
            bitcoin,
            usd_krw/jpy_krw/eur_krw/cny_krw,
            wti/gold/gas/copper
            (+ 각 키 + '_chg' 로 전일 대비 등락률 %)
    """
    if not data:
        return None

    from format_utils import fmt_change_pct

    def _chg(chg):
        """등락률 포맷: (🔴/🔵/➖ +x.xx%). None이면 빈 문자열."""
        if chg is None:
            return ''
        icon = '🔴' if chg > 0 else '🔵' if chg < 0 else '➖'
        return f"  ({icon}{fmt_change_pct(chg)})"

    date_str = datetime.now().strftime('%m.%d')
    lines = [f"🌏 <b>글로벌 매크로</b>  {date_str}", ""]

    # ── 미국 마감 ────────────────────────────────────────────────
    sp = data.get('sp500');    sp_c = data.get('sp500_chg')
    nq = data.get('nasdaq');   nq_c = data.get('nasdaq_chg')
    dw = data.get('dow');      dw_c = data.get('dow_chg')
    vx = data.get('vix');      vx_c = data.get('vix_chg')

    if any(v is not None for v in [sp, nq, dw, vx]):
        lines.append("🇺🇸 <b>미국 마감</b>")
        if sp is not None: lines.append(f"S&amp;P500  {sp:,.0f}{_chg(sp_c)}")
        if nq is not None: lines.append(f"나스닥  {nq:,.0f}{_chg(nq_c)}")
        if dw is not None: lines.append(f"다우  {dw:,.0f}{_chg(dw_c)}")
        if vx is not None:
            # 문구는 등락률(급변)과 레벨(공포 여부)을 함께 본다 — 시장요약 임계(VIX 20=공포/25=위험)와 정합.
            # +2% 급등이라도 VIX<20이면 '변동성 확대', 20 이상일 때만 '공포 확산'.
            vix_note = ''
            if vx_c is not None:
                if vx_c >= 2.0:
                    vix_note = '  공포 확산' if vx >= 20 else '  변동성 확대'
                elif vx_c <= -2.0:
                    vix_note = '  공포 완화' if vx >= 20 else '  변동성 축소'
            lines.append(f"VIX  {vx:.2f}{_chg(vx_c)}{vix_note}")
        lines.append("")

    # ── 야간 선물 ────────────────────────────────────────────────
    sf = data.get('sp500_fut');  sf_c = data.get('sp500_fut_chg')
    nf = data.get('nasdaq_fut'); nf_c = data.get('nasdaq_fut_chg')

    if sf is not None or nf is not None:
        lines.append("📡 <b>선물</b>")
        if sf is not None: lines.append(f"S&amp;P500F  {sf:,.0f}{_chg(sf_c)}")
        if nf is not None: lines.append(f"나스닥100F  {nf:,.0f}{_chg(nf_c)}")
        lines.append("")

    # ── 간밤 미국 섹터 (우리 11개 산업 매핑, 상승/하락 상위 3) ──────
    if sectors:
        ups   = sorted([(k, v) for k, v in sectors.items() if v > 0], key=lambda x: x[1], reverse=True)[:3]
        downs = sorted([(k, v) for k, v in sectors.items() if v < 0], key=lambda x: x[1])[:3]
        if ups or downs:
            tag = ""
            if sector_date and len(sector_date) >= 10:
                tag = f"  (현지 {int(sector_date[5:7])}/{int(sector_date[8:10])})"
            lines.append(f"🏭 <b>간밤 미국 섹터</b>{tag}")
            if ups:
                lines.append("🔴 " + " · ".join(f"{k} {fmt_change_pct(v, 1)}" for k, v in ups))
            if downs:
                lines.append("🔵 " + " · ".join(f"{k} {fmt_change_pct(v, 1)}" for k, v in downs))
            lines.append("")

    # ── 미 10년물 + 달러/원 (자금흐름 핵심 지표) ─────────────────
    y10 = data.get('us10y');    y10_c = data.get('us10y_chg')
    usd = data.get('usd_krw');  usd_c = data.get('usd_krw_chg')

    if y10 is not None:
        # 금리는 bp(0.01%p)로 — us10y_chg는 금리 자체의 상대 변화율이라 '5.00% (+0.04%)'가
        # 실제로는 +0.2bp인데 +4bp처럼 읽혔다(10-28). 변화율로 전일 금리를 되돌려 차이를 bp로.
        y10_line = f"🏦 <b>미 10년물</b>  {y10:.2f}%"
        if y10_c is not None and y10_c != -100:
            bp = y10 * y10_c / (100 + y10_c) * 100
            icon = '🔴' if bp >= 0.05 else '🔵' if bp <= -0.05 else '➖'
            y10_line += f"  ({icon}{bp:+.1f}bp)" if icon != '➖' else "  (➖0.0bp)"
        lines.append(y10_line)
    if usd is not None:
        lines.append(f"💵 <b>달러/원</b>  {usd:,.0f}원{_chg(usd_c)}")
    if y10 is not None or usd is not None:
        lines.append("")

    # ── 기타 환율 ────────────────────────────────────────────────
    jpy = data.get('jpy_krw');  jpy_c = data.get('jpy_krw_chg')
    eur = data.get('eur_krw');  eur_c = data.get('eur_krw_chg')
    cny = data.get('cny_krw');  cny_c = data.get('cny_krw_chg')

    if any(v is not None for v in [jpy, eur, cny]):
        lines.append("💱 <b>기타 환율</b>")
        if jpy is not None: lines.append(f"엔화  {jpy:,.1f}원/100엔{_chg(jpy_c)}")
        if eur is not None: lines.append(f"유로  {eur:,.0f}원{_chg(eur_c)}")
        if cny is not None: lines.append(f"위안  {cny:.1f}원{_chg(cny_c)}")
        lines.append("")

    # ── 원자재 ──────────────────────────────────────────────────
    wti = data.get('wti');    wti_c = data.get('wti_chg')
    gld = data.get('gold');   gld_c = data.get('gold_chg')
    gas = data.get('gas');    gas_c = data.get('gas_chg')
    cop = data.get('copper'); cop_c = data.get('copper_chg')

    if any(v is not None for v in [wti, gld, gas, cop]):
        lines.append("🛢 <b>원자재</b>")
        if wti is not None: lines.append(f"WTI  {wti:.1f}${_chg(wti_c)}")
        if gld is not None: lines.append(f"금  {gld:,.0f}${_chg(gld_c)}")
        if gas is not None: lines.append(f"천연가스  {gas:.3f}${_chg(gas_c)}")
        if cop is not None: lines.append(f"구리  {cop:.3f}${_chg(cop_c)}")
        lines.append("")

    # ── 비트코인 ────────────────────────────────────────────────
    btc = data.get('bitcoin'); btc_c = data.get('bitcoin_chg')
    if btc is not None:
        lines.append(f"₿ <b>비트코인</b>  {btc:,.0f}${_chg(btc_c)}")

    # 마지막 빈줄 정리
    while lines and lines[-1] == '':
        lines.pop()

    return '\n'.join(lines)
