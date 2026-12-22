"""
market_close.py — 정규장 밖에 내보내는 시세를 공식 종가로 맞춘다
──────────────────────────────────────────────────────────────────
KIS 현재가(inquire-price)는 16시 뒤에도 장후 거래를 따라 계속 움직이고, 다음 날 07시쯤엔 새 장 기준으로
초기화돼 등락률이 0%가 된다. 일봉의 '오늘' 종가 · 당일 저가도 같이 바뀐다(지난 날짜 봉은 공식 종가와 같다).
그래서 '마감 확정 기준'이라고 적은 마감 브리핑이 장후 가격으로 나갔다
(2026-12-09 AP위성 +13.71% — 종가 기준 +0.21%).

공식 종가 = market_data 에서 전 종목이 저장된 날의 값. job_collect_market_closing이 15:45에 시작해 15:54에
끝낸다(수능일은 16:45 — kr_session). 09:30 · 12:00 수집은 관리종목 300여 개만 오늘 날짜로 먼저 저장하므로 행 수로 가른다(latest_full_day).

장중 감시처럼 지금 값이 필요한 곳(realtime_alert)은 kis_client.get_raw_price를 그대로 쓴다. collect_market은 그 값을
저장해 '공식 종가'를 만드는 쪽이라, 16시 뒤에 늦게 돌면 late_close로 종가 칸을 바로잡고 저장한다.
"""
import datetime
import logging
import threading

import kr_session
from managers import market_timer

log = logging.getLogger(__name__)

FULL_ROWS = 1000        # 이만큼 저장돼 있어야 '전 종목'으로 본다 (앱 js/config.js MARKET_FULL_MIN과 같은 값)
CLOSE_DAY = 'close_day'                 # 종가로 맞춘 시세에 붙이는 표시 — 'YYYY-MM-DD'

# 평소 시간표 기준 — 수능일은 한 시간씩 늦다(_phase가 kr_session으로 맞춘다)
_OPEN    = datetime.time(9, 0)
_SETTLED = datetime.time(15, 40)        # 이때부터 KIS 현재가 = 종가 (15:30 동시호가 체결이 반영된 뒤)
_AFTER   = datetime.time(16, 0)         # 이때부터 장후 거래가 섞인다 → 저장해 둔 종가를 쓴다
_TTL     = 600                          # 초 — 저장된 날짜를 다시 확인하는 간격

_FIELDS = (                             # KIS 칸 ← market_data 칸
    ('stck_prpr',      'price'),
    ('prdy_vrss',      'price_change'),
    ('prdy_ctrt',      'price_change_rate'),
    ('prdy_vrss_sign', 'price_change_sign'),
    ('hts_avls',       'market_cap'),   # 억원 ← 원
    ('stck_hgpr',      'high_price'),
    ('stck_lwpr',      'low_price'),
    ('w52_hgpr',       'w52_high'),
    ('w52_lwpr',       'w52_low'),
    ('per',            'per'),
    ('pbr',            'pbr'),
)
_VOLUME = (                             # 새 장 기준으로 초기화된 아침에만 채운다(저녁엔 KIS 누적이 더 맞다)
    ('acml_vol',       'volume'),
    ('acml_tr_pbmn',   'trading_value'),
)
_COLS = tuple(col for _, col in _FIELDS + _VOLUME)

_lock  = threading.Lock()
_cache = {'at': None, 'day': '', 'count': 0, 'rows': {}}


def latest_full_day(sb, today: datetime.date = None, lookback: int = 12) -> tuple:
    """전 종목 시세가 저장된 가장 최근 날 → ('YYYY-MM-DD', 행 수). 못 찾으면 ('', 0).

    '가장 최근 base_date'로 고르면 장중에는 300여 개뿐인 오늘이 잡힌다 — 공시봇의 시총 표가 그렇게 반쪽이
    되어 작은 회사의 긴급 공시가 종합방에 나갔다(2026-12-08~11).
    """
    day = today or market_timer.get_now().date()
    for _ in range(lookback):
        if day.weekday() < 5:
            n = (sb.table('market_data').select('stock_code', count='exact')
                 .eq('base_date', day.isoformat()).limit(1).execute().count) or 0
            if n >= FULL_ROWS:
                return day.isoformat(), n
        day -= datetime.timedelta(days=1)
    return '', 0


def _load_rows(sb, day: str) -> dict:
    from db_utils import iter_pages
    query = (sb.table('market_data').select('stock_code,' + ','.join(_COLS))
             .eq('base_date', day).order('stock_code'))
    return {r['stock_code']: tuple(r.get(c) for c in _COLS)
            for page in iter_pages(query) for r in page}


def _closes(now: datetime.datetime) -> tuple:
    """(날짜, {종목코드: 저장값 묶음}). DB가 안 되면 가진 것을 그대로 쓰고 _TTL 뒤에 다시 본다 —
    글 하나 보낼 때마다 끊긴 DB를 기다리지 않게."""
    with _lock:
        if _cache['at'] is None or (now - _cache['at']).total_seconds() >= _TTL:
            _cache['at'] = now
            try:
                from db_client import get_supabase_client
                sb = get_supabase_client()
                day, count = latest_full_day(sb, now.date())
                if day and (day, count) != (_cache['day'], _cache['count']):
                    _cache.update(rows=_load_rows(sb, day), day=day, count=count)
                    log.info(f"[종가] {day} 공식 종가 {len(_cache['rows'])}개 읽음")
            except Exception as e:
                log.warning(f"[종가] 읽기 실패 — KIS 현재가로 표시합니다: {e}")
        return _cache['day'], _cache['rows']


def _phase(now: datetime.datetime) -> str:
    """'live' 장중 · 'settled' 막 마감(KIS 값이 곧 종가) · 'after' 장후 · 'before' 개장 전이거나 휴장일"""
    t = kr_session.regular_clock(now)
    if t < _OPEN or market_timer.is_kr_holiday():
        return 'before'
    return 'live' if t < _SETTLED else 'settled' if t < _AFTER else 'after'


def _code(code) -> str:
    return str(code or '').split('.')[0].strip()


def with_close(code: str, out: dict, now: datetime.datetime = None) -> dict:
    """정규장 밖이면 KIS 시세(inquire-price output)를 공식 종가로 바꾼 사본을 돌려준다.

    장중이거나 저장된 종가가 없으면 받은 그대로(CLOSE_DAY 표시 없음) — 호출부는 표시가 있을 때만 '종가'라고 쓴다.
    받은 dict는 kis_client가 캐시해 두고 다른 곳과 같이 쓰는 것이라 고치지 않는다.
    """
    if not out:
        return out
    now = now or market_timer.get_now()
    phase, today = _phase(now), now.date().isoformat()
    if phase == 'live':
        return out
    if phase == 'settled':
        return {**out, CLOSE_DAY: today}

    day, rows = _closes(now)
    row = dict(zip(_COLS, rows.get(_code(code)) or ()))
    price = row.get('price')
    if not price:
        return out
    if phase == 'after':
        if day != today:                # 오늘 마감 수집이 아직이거나 실패 — 어제 종가를 오늘 것처럼 쓰지 않는다
            return out
    else:
        # 저장된 날이 정말 직전 거래일인지 기준가로 확인한다. 07시쯤 초기화되기 전엔 그날의 기준가(종가-전일대비),
        # 뒤엔 그날 종가다. 권리락 · 액면분할로 기준가가 바뀐 날도 여기서 걸러진다.
        base = int(float(out.get('stck_sdpr') or 0))
        if base not in (price - (row.get('price_change') or 0), price):
            return out

    fixed = {**out, CLOSE_DAY: day}
    fields = _FIELDS if int(float(out.get('acml_vol') or 0)) else _FIELDS + _VOLUME
    for kis, col in fields:
        value = row.get(col)
        if value is not None:
            fixed[kis] = str(value // 100_000_000 if col == 'market_cap' else value)
    return fixed


def late_close(code: str, out: dict, now: datetime.datetime = None) -> dict:
    """장후(16시~)에 받은 KIS 시세의 종가 칸을 그날 마지막 분봉(15:30)의 값, 곧 공식 종가로 바꾼 사본.

    15:45 수집이 밀려 저녁에 돌면(2026-11-26 19:30) 장후 가격이 '종가'로 저장돼 그 뒤 글과 화면이 모두 틀린다.
    KIS 일봉의 '오늘' 봉도, 20시 전의 거래소 시세표도 같이 움직이지만 15:30 분봉은 그대로다
    (12-22 21시 30종목 대조: 현재가는 26종목이 종가와 달랐고 분봉은 전부 일치). 분봉을 못 받으면 받은 그대로.
    고가 · 저가 · 거래량에 섞인 장후 거래는 여기서 못 가른다 — 다음 날 scripts/fix_market_close.py로 맞춘다.
    """
    now = now or market_timer.get_now()
    if not out or _phase(now) != 'after':
        return out
    from managers import kis_auth
    at = '163000' if kr_session.is_late(now.date()) else '153000'
    try:
        body = kis_auth.kis_get('FHKST03010200', 'quotations/inquire-time-itemchartprice', {
            'FID_ETC_CLS_CODE': '', 'FID_COND_MRKT_DIV_CODE': 'J', 'FID_INPUT_ISCD': _code(code),
            'FID_INPUT_HOUR_1': at, 'FID_PW_DATA_INCU_YN': 'N'}, custtype='P') or {}
        bar = (body.get('output2') or [{}])[0]
        if (bar.get('stck_bsop_date'), bar.get('stck_cntg_hour')) != (now.strftime('%Y%m%d'), at):
            return out
        price, base = int(bar['stck_prpr']), int(float(out.get('stck_sdpr') or 0))
        if price <= 0 or base <= 0:
            return out
        num = lambda key: float(out.get(key) or 0)
        change = price - base
        sign = ('1' if price == num('stck_mxpr') else '2') if change > 0 else \
               ('4' if price == num('stck_llam') else '5') if change < 0 else '3'
        fixed = {**out, 'stck_prpr': str(price), 'prdy_vrss': str(change), 'prdy_vrss_sign': sign,
                 'prdy_ctrt': f'{change / base * 100:.2f}'}
        if num('lstn_stcn'):
            fixed['hts_avls'] = str(round(price * num('lstn_stcn') / 1e8))
        for ratio, per_share in (('per', 'eps'), ('pbr', 'bps')):
            if num(per_share):
                fixed[ratio] = f'{price / num(per_share):.2f}'
        return fixed
    except Exception as e:
        log.warning(f"[종가] {code} 마지막 분봉 확인 실패 — 받은 값 그대로 저장합니다: {e}")
        return out


def bar_closes(code: str, bars: list, now: datetime.datetime = None) -> list:
    """KIS 일봉(최근 날이 앞)의 종가 목록 — 맨 앞 봉이 저장된 종가의 날짜면 그 값을 쓴다."""
    prices = [int(b['stck_clpr']) for b in bars]
    now = now or market_timer.get_now()
    if prices and _phase(now) in ('after', 'before'):
        day, rows = _closes(now)
        row = rows.get(_code(code))
        if row and row[0] and str(bars[0].get('stck_bsop_date') or '') == day.replace('-', ''):
            prices[0] = row[0]
    return prices


def tag(out: dict, now: datetime.datetime = None) -> str:
    """시세 앞에 붙일 말 — 오늘 종가 '종가', 지난 거래일 '12/21 종가', 종가로 맞춘 값이 아니면 ''."""
    day = (out or {}).get(CLOSE_DAY)
    if not day:
        return ''
    today = (now or market_timer.get_now()).date().isoformat()
    return '종가' if day == today else f"{day[5:7]}/{day[8:]} 종가"


def basis(prices: dict) -> str:
    """시세 묶음의 기준 — 절반 넘게 같은 날 종가면 '12/22 종가', 아니면 ''(호출부가 시각을 적는다)."""
    days = [o.get(CLOSE_DAY) for o in (prices or {}).values() if o]
    day = max(set(days), key=days.count, default=None)
    if not day or days.count(day) * 2 <= len(days):
        return ''
    return f"{day[5:7]}/{day[8:]} 종가"
