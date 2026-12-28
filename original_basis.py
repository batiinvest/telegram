"""원본 기준 장부 — 업종 계산이 원본과 같은 재료를 쓰게 한다 (2026-12-27).

[왜] 원본과 업종 숫자가 달랐던 까닭은 식이 아니라 재료 셋이었다(docs/original_logic.md 6).
  ① 지난 날 거래대금이 장 마감 때 값에 멈춰 있었다        → collect_flow_empty.sync_buy가 밤마다 확정값으로 고친다
  ② 화면용 종목 명단으로 계산해 스팩 · 리츠가 빠졌다        → 여기 '명단 밖 종목'
  ③ 지금 업종 · 지수 소속을 지난 날에도 썼다               → 여기 '그날 소속'

[저장] market_snapshot 두 종류. 하루에 한 줄, KEEP_DAYS일 보관(market_data와 같음).
  basis_lists — 그날 소속 {from, mid: {WICS 중분류: '코드 코드 …'}, wi: {지수: '…'}, etf: {ETF: '…'}}
                from = 그 목록이 실제로 나온 날. 당일 목록은 저녁 늦게 올라와서 그날 밤은 앞날 목록을 쓰고 다음 회차에 바꾼다.
  basis_rows  — 명단 밖 종목(스팩 · 리츠 · 테마 지수에 든 우선주) {rows: {코드: [종가, 시총, 거래대금, 외국인 순매수(주), 기관 순매수(주), 사모, 투신, 연기금, 외국인 매수대금(백만원)]},
                names: {코드: [이름, 종류]}}

[쓰는 곳] collect_leading(업종 거래대금) · sector_tv(업종별 거래대금 변화) · collect_sector_flow(업종지수 수급).
  종목을 고르는 조건(lead_flags)과 화면의 종목 목록에는 넣지 않는다 — 원본 종목 목록에도 스팩 · 리츠가 없다.
"""
import logging
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from db_utils import fetch_all_pages, prune_snapshot

log = logging.getLogger(__name__)

TABLE, LISTS, ROWS = 'market_snapshot', 'basis_lists', 'basis_rows'
KEEP_DAYS = 120            # 달력일 — market_data 보존과 같게
SYNC_DAYS = 45             # 매일 다시 맞추는 범위(달력일) — KIS 투자자 일별 30거래일을 덮는다
REFETCH = 8                # 한 회차에 다시 받는 '당일 목록이 아닌 날'의 수(거래일)
WORKERS = 4

URL = 'https://www.wiseindex.com/Index/GetIndexComponets'
HDR = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://www.wiseindex.com/Index/Index'}
MIDS = ('G1010', 'G1510', 'G2010', 'G2020', 'G2030', 'G2510', 'G2520', 'G2530', 'G2550', 'G2560', 'G3010', 'G3020', 'G3030', 'G3510',
        'G3520', 'G4010', 'G4020', 'G4030', 'G4040', 'G4050', 'G4510', 'G4520', 'G4530', 'G4535', 'G4540', 'G5010', 'G5020', 'G5510')
WI26 = ('WI100', 'WI110', 'WI200', 'WI210', 'WI220', 'WI230', 'WI240', 'WI250', 'WI260', 'WI300', 'WI310', 'WI320', 'WI330', 'WI340',
        'WI400', 'WI410', 'WI500', 'WI510', 'WI520', 'WI600', 'WI610', 'WI620', 'WI630', 'WI640')
WI28 = WI26 + ('WI700', 'WI800')                                                  # 통신서비스 · 유틸리티 — 쏠림지수의 26개에는 없고 '업종비중' 표에는 있다
WTHEME = ('WSI0103', 'WTI0501', 'WTI0103', 'WTI0101', 'WTI0102', 'WTI0401', 'WTI0502')   # 테마 지수 — 비중 상한 목록(ceil_yn=1)으로만 준다
MID_OF_KIND = {'spac': 'G4030', 'reit': 'G4050'}                                  # 공식 목록에 아직 없는 새 종목의 업종
COLS = ('price', 'market_cap', 'trading_value', 'foreign_net_buy', 'institution_net_buy',
        'pef_buy_amt', 'trust_buy_amt', 'pension_buy_amt', 'foreign_buy_amt')

# 세부 업종지수 = 부모 지수를 WICS 소분류로 나눈 것 {세부: (부모, 소분류 …)}. 소분류가 없으면 부모와 같은 지수.
# 목록이 공개되지 않아 2026-09-28 원본 '관심도db'의 21칸(거래대금 셋 + 투신 · 사모 · 연기금 매수대금 6일)으로 풀었다. 세부를 더하면 부모와
# 0.01억까지 같아서 짝이 하나로 정해진다. 12-27에 시가총액만 보고 고른 짝 가운데 생명과학 · 복합기업 · KSQ 자동차부품이 틀려 있었다.
WI_PARTS = {
    'WI10010': ('WI100',), 'WI11010': ('WI110',), 'WI21010': ('WI210',), 'WI24010': ('WI240',), 'WI26010': ('WI260',), 'WI32010': ('WI320',),
    'WI51010': ('WI510',), 'WI52010': ('WI520',), 'WI62010': ('WI620',), 'WI70010': ('WI700',), 'WI80010': ('WI800',),
    'WI20010': ('WI200', 'G151030', 'G151060'), 'WI20020': ('WI200', 'G151040'),
    'WI22010': ('WI220', 'G201020', 'G201025', 'G201030'), 'WI22020': ('WI220', 'G201035'),
    'WI23010': ('WI230', 'G201060'), 'WI23020': ('WI230', 'G201040'),
    'WI25010': ('WI250', 'G201050'), 'WI25020': ('WI250', 'G201070'), 'WI25030': ('WI250', 'G201010', 'G202010'),
    'WI30010': ('WI300', 'G251020'), 'WI30020': ('WI300', 'G251010'),
    'WI31010': ('WI310', 'G252065'), 'WI31020': ('WI310', 'G252060'), 'WI31030': ('WI310', 'G252040', 'G252070'), 'WI31040': ('WI310', 'G252050'),
    'WI33010': ('WI330', 'G502010', 'G502020', 'G502030'), 'WI33020': ('WI330', 'G256010'),
    'WI34010': ('WI340', 'G255030'), 'WI34020': ('WI340', 'G255010', 'G255020', 'G255040'),
    'WI40010': ('WI400', 'G301010', 'G302010', 'G302020'), 'WI40020': ('WI400', 'G302030'), 'WI40030': ('WI400', 'G303010'),
    'WI41010': ('WI410', 'G352020'), 'WI41020': ('WI410', 'G352010', 'G352030'), 'WI41030': ('WI410', 'G351010', 'G351020', 'G351030'),
    'WI50010': ('WI500', 'G401010'), 'WI50020': ('WI500', 'G403020', 'G403030', 'G403040', 'G405020'),
    'WI60010': ('WI600', 'G451020', 'G451030', 'G502050'), 'WI60020': ('WI600', 'G502040'),
    'WI61010': ('WI610', 'G452010'), 'WI61020': ('WI610', 'G452015'), 'WI61030': ('WI610', 'G452020'), 'WI61040': ('WI610', 'G452030', 'G452040'),
    'WI63010': ('WI630', 'G453510'), 'WI63020': ('WI630', 'G453520'), 'WI64010': ('WI640', 'G454010'), 'WI64020': ('WI640', 'G454020'),
}
SMALL_OF_KIND = {'spac': 'G403020', 'reit': 'G405020'}      # 원본은 스팩을 창업투자에 센다

# ── 원본 「외국인기관수급오실레이터 (업종)」 시트의 묶음 — 차례와 이름 그대로 ──────────────────
#   시장   그 시장 전 종목                     wi    공식 지수 목록(+ 목록에 아직 없는 상장사, members 참고)
#   theme  공식 테마 지수 목록                 etf   그 KRX 지수를 따라가는 ETF의 구성종목(거래소 지수 목록은 공개되지 않는다)
#   small  WICS 소분류                        sub   세부 업종지수 — WI_PARTS의 부모 지수와 소분류
#   마지막 칸 = 그 시장 종목만
INDEXES = (
    ('IKS001', '코스피', 'market', 'KOSPI', None),
    ('IKQ001', '코스닥', 'market', 'KOSDAQ', None),
    ('WSI0103', 'WISE 셀렉트 고배당 70 배당가중 지수', 'theme', 'WSI0103', None),
    ('WTI0501', 'WISE 2차전지 테마 지수', 'theme', 'WTI0501', None),
    ('WTI0103', 'WISE 화장품 지수', 'theme', 'WTI0103', None),
    ('IKR151', 'KRX 2차전지 TOP 10 지수', 'etf', '364980', None),
    ('IKR101', 'KRX 자동차', 'etf', '091180', None),
    ('IKR152', 'KRX 바이오 TOP 10 지수', 'etf', '364970', None),
    ('WI60010', '소프트웨어', 'sub', 'WI60010', None),
    ('G551020', '가스유틸리티', 'small', ('G551020',), None),
    ('G24530', 'KSQ 반도체와반도체장비', 'wi', 'WI620', 'KOSDAQ'),
    ('IKR102', 'KRX 반도체', 'etf', '091160', None),
    ('G404010', '손해보험', 'small', ('G404010',), None),
    ('IKR104', 'KRX 은행', 'etf', '091170', None),
    ('G203020', '항공사', 'small', ('G203020',), None),
    ('G203030', '해운사', 'small', ('G203030',), None),
    ('WI240', '조선', 'wi', 'WI240', None),
    ('IKR142', 'KRX K콘텐츠', 'etf', '266360', None),
    ('WI30020', '자동차부품', 'sub', 'WI30020', None),
    ('WI30010', '자동차', 'sub', 'WI30010', None),
    ('WI23020', '전기장비', 'sub', 'WI23020', None),
    ('WTI0101', 'WISE 여행레저 지수', 'theme', 'WTI0101', None),
    ('IKR140', 'KRX 경기소비재', 'etf', '266390', None),
    ('WI40010', '식품,음료', 'sub', 'WI40010', None),
    ('IKR111', 'KRX 건설', 'etf', '117700', None),
    ('IKR143', 'KRX 정보기술', 'etf', '266370', None),
    ('IKR115', 'KRX 보험', 'etf', '140700', None),
    ('G551010', '전기유틸리티', 'small', ('G551010',), None),
    ('WI100', '에너지', 'wi', 'WI100', None),
    ('WI110', '화학', 'wi', 'WI110', None),
    ('WI200', '비철,목재등', 'wi', 'WI200', None),
    ('WI210', '철강', 'wi', 'WI210', None),
    ('WI220', '건설,건축관련', 'wi', 'WI220', None),
    ('WI230', '기계', 'wi', 'WI230', None),
    ('G453010', '반도체와반도체장비', 'wi', 'WI620', None),
    ('WI250', '상사,자본재', 'wi', 'WI250', None),
    ('WI260', '운송', 'wi', 'WI260', None),
    ('WI300', '자동차', 'wi', 'WI300', None),
    ('WI320', '호텔,레저서비스', 'wi', 'WI320', None),
    ('WI33010', '미디어', 'sub', 'WI33010', None),
    ('WI340', '소매(유통)', 'wi', 'WI340', None),
    ('WI400', '필수소비재', 'wi', 'WI400', None),
    ('WI410', '건강관리', 'wi', 'WI410', None),
    ('WI500', '은행', 'wi', 'WI500', None),
    ('WI510', '증권', 'wi', 'WI510', None),
    ('WI520', '보험', 'wi', 'WI520', None),
    ('WI600', '소프트웨어', 'wi', 'WI600', None),
    ('WI610', 'IT하드웨어', 'wi', 'WI610', None),
    ('WI620', '반도체', 'wi', 'WI620', None),
    ('WI630', 'IT가전', 'wi', 'WI630', None),
    ('WI640', '디스플레이', 'wi', 'WI640', None),
    ('IKR116', 'KRX 운송', 'etf', '140710', None),
    ('WTI0102', 'WISE 미디어컨텐츠 지수', 'theme', 'WTI0102', None),
    ('IKR113', 'KRX 기계장비', 'etf', '102960', None),
    ('IKR112', 'KRX 증권', 'etf', '102970', None),
    ('G4530', '반도체와반도체장비', 'wi', 'WI620', None),
    ('WI41020', '생명과학', 'sub', 'WI41020', None),
    ('WI31010', '화장품', 'sub', 'WI31010', None),
    ('WTI0401', 'WISE 게임 테마 지수', 'theme', 'WTI0401', None),
    ('WI262010', 'KSQ 반도체', 'wi', 'WI620', 'KOSDAQ'),
    ('WI240010', 'KSQ 식품,음료', 'sub', 'WI40010', 'KOSDAQ'),
    ('WI233010', 'KSQ 미디어', 'sub', 'WI33010', 'KOSDAQ'),
    ('WI230020', 'KSQ 자동차부품', 'sub', 'WI30020', 'KOSDAQ'),
    ('WI41010', '제약', 'sub', 'WI41010', None),
    ('WI25010', '복합기업', 'sub', 'WI25010', None),
    ('IKR141', 'KRX 필수소비재', 'etf', '266410', None),
    ('WI330', '미디어,교육', 'wi', 'WI330', None),
    ('G201010', '우주항공과국방', 'small', ('G201010',), None),
    ('G2201010', 'KSQ 우주항공과국방', 'small', ('G201010',), 'KOSDAQ'),
    ('G404020', '생명보험', 'small', ('G404020',), None),
)
ETFS = tuple(sorted({x[3] for x in INDEXES if x[2] == 'etf'}))
EXTRA_SMALL = {'G551020': ('015360',)}     # INVENI — 우리 소분류는 가스가 아니지만 원본 가스유틸리티 시가총액에 들어 있다


# ── 그날 소속 — 공식 목록 ─────────────────────────────────────────────────────

def _list(code: str, day: str) -> list:
    """그날 지수 구성종목 코드. 휴장일이나 아직 안 올라온 날은 오류 없이 빈 목록이 온다."""
    import requests
    r = requests.get(URL, params={'ceil_yn': 1 if code in WTHEME else 0, 'dt': day.replace('-', ''), 'sec_cd': code}, headers=HDR, timeout=15)
    r.raise_for_status()
    return [x['CMP_CD'].strip() for x in (r.json() or {}).get('list') or [] if x.get('CMP_CD')]


def fetch_lists(day: str) -> dict | None:
    """그날 공식 목록 전부 → {'mid': {…}, 'wi': {…}, 'miss': [못 받은 코드]}. 그날 자료가 없으면 None."""
    def one(code):
        for wait in (0.5, 1.5, None):
            try:
                got = _list(code, day)
                if got:
                    return code, got
            except Exception as e:
                log.debug(f'[장부] {code} {day}: {e}')
            if wait:
                time.sleep(wait)
        return code, []
    if not one('G4530')[1]:
        return None
    with ThreadPoolExecutor(3) as ex:
        got = dict(ex.map(one, MIDS + WI28 + WTHEME))
    return {'mid': {c: ' '.join(sorted(got[c])) for c in MIDS if got[c]},
            'wi': {c: ' '.join(sorted(got[c])) for c in WI28 + WTHEME if got[c]},
            'miss': [c for c, v in got.items() if not v]}


def fetch_etfs() -> dict:
    """지금 ETF 구성종목 {ETF: '코드 코드 …'} — KIS는 비중 큰 30종목까지, 지난 날은 주지 않는다. 못 받은 ETF는 뺀다."""
    from managers import kis_auth

    def one(code):
        try:
            d = kis_auth.call_api(tr_id='FHKST121600C0', path='../../etfetn/v1/quotations/inquire-component-stock-price', code=code,
                                  extra_params={'FID_COND_SCR_DIV_CODE': '11216'})
            return code, sorted({(r.get('stck_shrn_iscd') or '').strip() for r in (d or {}).get('output2') or []} - {''})
        except Exception as e:
            log.debug(f'[장부] ETF {code}: {e}')
            return code, []
    with ThreadPoolExecutor(3) as ex:
        return {c: ' '.join(v) for c, v in ex.map(one, ETFS) if v}


def merge_lists(prev: dict | None, got: dict | None, etf: dict | None, day: str) -> dict:
    """그날 줄 — 받은 목록에 빠진 칸은 앞날 것으로 채운다. 하나도 못 받았으면 앞날 줄 그대로(from도 앞날)."""
    prev = prev or {}
    out = {'from': day if got else prev.get('from'), 'etf': {**(prev.get('etf') or {}), **(etf or {})}}
    for part in ('mid', 'wi'):
        out[part] = {**(prev.get(part) or {}), **((got or {}).get(part) or {})}
    if got and got.get('miss'):
        out['miss'] = got['miss']
    return out


def wi_sets(row: dict, small: dict, outside: dict) -> dict:
    """그날 줄 → {에프앤가이드 지수 · 테마 지수: {코드}} — 우선주는 목록에 있으면 그대로 둔다.

    공식 지수 목록에는 아직 편입 심사를 안 거친 상장사가 빠져 있는데 원본 숫자에는 들어 있다. 그런 종목은 같은 소분류가
    가장 많이 든 지수로 보낸다(09-28 원본과 시가총액 · 거래대금이 0.4% 안에서 맞음). 스팩은 창업투자가 든 지수로, 리츠는 은행(WI500)으로 간다.
    """
    wi = {k: set(v.split()) for k, v in (row.get('wi') or {}).items()}
    home = {c: k for k in WI28 for c in wi.get(k, ())}
    vote = defaultdict(Counter)
    for c, k in home.items():
        if small.get(c):
            vote[small[c]][k] += 1
    for c, s in small.items():
        if c not in home and vote.get(s):
            wi[vote[s].most_common(1)[0][0]].add(c)
    if 'WI500' in wi:
        wi['WI500'] |= {c for c, kind in outside.items() if kind == 'reit'}
    return wi


def members(row: dict, small: dict, market: dict, outside: dict) -> dict:
    """그날 줄 → {지수: {코드}} — 업종지수 수급(INDEXES)용.

    small   {코드: WICS 소분류 7자리} · market {코드: 시장} — 우리 명단 종목
    outside {코드: 종류} — 명단 밖 종목(스팩 · 리츠 · 우선주). 시장은 market에 함께 넣어 부른다
    우선주는 뺀다 — 원본의 지수 시가총액과 코스피 합계에 들어 있지 않다(거래대금 · 매수대금에는 들어 있어 sector_tv는 센다).
    """
    wi = wi_sets(row, small, outside)
    pref = {c for c, kind in outside.items() if kind == 'pref'}
    out = {}
    for code, _, rule, arg, mkt in INDEXES:
        if rule == 'market':
            got = {c for c, m in market.items() if m == arg}
        elif rule in ('wi', 'theme'):
            got = wi.get(arg, set())
        elif rule == 'etf':
            got = set((row.get('etf') or {}).get(arg, '').split())
        elif rule == 'small':
            got = {c for c, s in small.items() if s in arg} | set(EXTRA_SMALL.get(code, ()))
        else:
            got = part_of(arg, wi, small)
        got = got - pref
        out[code] = {c for c in got if market.get(c) == mkt} if mkt else got
    return out


def part_of(code: str, wi: dict, small: dict) -> set:
    """세부 업종지수의 종목 — small에 스팩 · 리츠의 소분류가 없으면 그 종목은 부모에만 든다."""
    parent, *subs = WI_PARTS[code]
    return {c for c in wi.get(parent, ()) if small.get(c) in subs} if subs else set(wi.get(parent, ()))


def mid_map(row: dict | None, now: dict, outside: dict) -> dict:
    """그날 WICS 중분류 {코드: 5자리} — 공식 목록이 먼저, 없는 종목은 now(지금 분류)와 종류로."""
    out = {**now, **{c: MID_OF_KIND[k] for c, k in outside.items() if k in MID_OF_KIND}}   # 우선주는 업종에 세지 않는다(원본과 같음)
    for mid, codes in ((row or {}).get('mid') or {}).items():
        out.update(dict.fromkeys(codes.split(), mid))
    return out


# ── 명단 밖 종목 — 스팩 · 리츠 · 지수에 든 우선주 ────────────────────────────────────────────────

def outside_codes(active: set, pref: set = frozenset()) -> dict:
    """지금 상장돼 있지만 우리 명단에 없는 스팩 · 리츠, 그리고 테마 지수 목록에 든 우선주(pref에서) → {코드: (이름, 종류, 시장)}. 이름에 '스팩'이 든 보통 회사(아인스팩씨엔에스)는 active라 빠진다."""
    import io
    import zipfile

    import requests
    from collect_listed_companies import _KIS_CODE_RE, _KIS_MASTER, _KIS_TAIL, _is_spac
    out = {}
    for market, url in _KIS_MASTER.items():
        r = requests.get(url, timeout=20)
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            text = zf.read(zf.namelist()[0]).decode('cp949', errors='replace')
        tail = _KIS_TAIL[market]
        for row in text.splitlines():
            if len(row) <= tail:
                continue
            code, name, group = row[:9].strip(), row[21:-tail].strip(), row[-tail:][:2]
            if code in active or not _KIS_CODE_RE.match(code):
                continue
            if group == 'ST' and _is_spac(name):
                out[code] = (name, 'spac', market)
            elif group in ('RT', 'MF'):                      # MF = 리츠처럼 부동산을 담은 회사형 펀드(맵스리얼티 한 종목)
                out[code] = (name, 'reit', market)
            elif code in pref:                               # WISE 고배당 70에 드는 우선주 몇 종목
                out[code] = (name, 'pref', market)
    return out


def day_rows(hist: dict, shares: int | None, days: set) -> dict:
    """KIS 투자자 일별 응답 → {날짜: COLS 차례 목록}. days = 우리 자료에 있는 거래일(그 밖의 날은 버린다)."""
    from collect_flow_empty import BUY_COLS
    from fill_new_listings import _num
    out = {}
    for d, r in hist.items():
        px, tv = _num(r.get('stck_clpr')), _num(r.get('acml_tr_pbmn'))
        if d not in days or not px:
            continue
        out[d] = [px, px * shares if shares else None, tv, _num(r.get('frgn_ntby_qty')), _num(r.get('orgn_ntby_qty')),
                  *(_num(r.get(BUY_COLS[k])) for k in COLS[5:])]
    return out


def fetch_outside(codes, days: set, anchors: list) -> tuple:
    """명단 밖 종목의 날짜별 값 → ({코드: {날짜: 목록}}, 실패 수). anchors = 거슬러 읽을 끝 날들(YYYY-MM-DD, 하나에 30거래일).

    오늘 행은 투자자 일별이 거절하므로 현재가 · 당일 수급으로 만든다(매수대금은 다음 날 채워진다).
    """
    from collect_flow_empty import _fetch_daily_raw
    from collect_market import fetch_investor_history
    from fill_new_listings import _num
    from managers import kis_auth
    today = date.today().isoformat()

    def one(code):
        for wait in (0.5, 1.0, None):
            try:
                d = kis_auth.call_api(tr_id='FHKST01010100', path='quotations/inquire-price', code=code)
                now = (d or {}).get('output') or {}
                shares = _num(now.get('lstn_stcn'))
                if not shares:
                    raise RuntimeError('현재가 응답 없음')
                got = {}
                for a in anchors:
                    got.update(day_rows(_fetch_daily_raw(code, a.replace('-', ''), strict=True), shares, days))
                px = _num(now.get('stck_prpr'))
                if today in days and px:
                    f, i = fetch_investor_history(code).get(today, (None, None))
                    got[today] = [px, px * shares, _num(now.get('acml_tr_pbmn')), f, i, None, None, None, None]
                return code, got
            except Exception as e:
                if wait is None:
                    log.debug(f'[장부] {code} 실패: {e}')
                    return code, None
                time.sleep(wait)
    out, failed = {}, 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for code, got in ex.map(one, codes):
            if got is None:
                failed += 1
            else:
                out[code] = got
    return out, failed


# ── 읽고 쓰기 ─────────────────────────────────────────────────────────────────

def _read(sb, kind: str, since: str) -> dict:
    """{날짜: payload}"""
    rows = fetch_all_pages(sb.table(TABLE).select('base_date,payload').eq('kind', kind).gte('base_date', since).order('base_date'))
    return {r['base_date']: r['payload'] for r in rows}


def _write(sb, kind: str, by_day: dict):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    items = sorted(by_day.items())
    for i in range(0, len(items), 5):
        sb.table(TABLE).upsert([{'kind': kind, 'base_date': d, 'payload': p, 'updated_at': now} for d, p in items[i:i + 5]],
                               on_conflict='kind,base_date', returning='minimal').execute()


def _back(day: str, n: int) -> str:
    return (date.fromisoformat(day) - timedelta(days=n)).isoformat()


class Basis:
    """장부에서 읽은 최근 구간. lists {날짜: 그날 줄} · rows {날짜: {코드: 목록}} · names {코드: (이름, 종류, 시장)}"""

    def __init__(self, lists: dict, rows: dict, names: dict):
        self.lists, self.rows, self.names = lists, rows, names
        self.kinds = {c: v[1] for c, v in names.items()}

    def list_of(self, day: str) -> dict | None:
        """그날 줄. 없으면 가장 가까운 앞날, 앞날도 없으면 가장 이른 날."""
        if day in self.lists:
            return self.lists[day]
        before = [d for d in self.lists if d < day]
        return self.lists[max(before) if before else min(self.lists)] if self.lists else None

    def mid_of(self, day: str, now: dict) -> dict:
        return mid_map(self.list_of(day), now, self.kinds)

    def market_rows(self, days) -> list:
        """명단 밖 종목을 market_data 행 모양으로."""
        return [{'stock_code': c, 'base_date': d, **dict(zip(COLS, v))} for d in days for c, v in (self.rows.get(d) or {}).items()]


def load(sb, since: str) -> Basis:
    rows, names = {}, {}
    for d, p in sorted(_read(sb, ROWS, since).items()):
        rows[d] = p.get('rows') or {}
        names.update({c: tuple(v) for c, v in (p.get('names') or {}).items()})
    return Basis(_read(sb, LISTS, since), rows, names)


def mark_close(sb) -> int:
    """15:45 마감 수집 뒤 — 명단 밖 종목의 오늘 거래대금을 적어 둔다. sync가 저녁에 나머지 칸을 채우고 이 값은 그대로 쓴다.

    원본의 오늘 거래대금은 장 마감 값이다. 저녁에 받으면 그 뒤 거래가 섞여 삼성전자우 한 종목만 1천억쯤 커지고, 고배당 70 줄이 통째로 밀린다.
    """
    from datetime import datetime

    from fill_new_listings import _num
    from managers import kis_auth
    now, day = datetime.now(), date.today().isoformat()
    if not 940 <= now.hour * 60 + now.minute < 970:          # 15:40~16:09에 받은 것만 마감 값으로 친다
        return 0
    have = load(sb, _back(day, 14))
    old = have.rows.get(day) or {}
    before = [d for d in have.rows if d < day]
    codes = [c for c in (have.rows[max(before)] if before else ()) if not (old.get(c) or [0] * 3)[2]]

    def one(code):
        for wait in (0.5, None):
            try:
                r = (kis_auth.call_api(tr_id='FHKST01010100', path='quotations/inquire-price', code=code) or {}).get('output') or {}
                px, shares = _num(r.get('stck_prpr')), _num(r.get('lstn_stcn'))
                if px and shares:
                    return code, [px, px * shares, _num(r.get('acml_tr_pbmn')), None, None, None, None, None, None]
            except Exception as e:
                log.debug(f'[장부] {code} 마감 거래대금 실패: {e}')
            if wait:
                time.sleep(wait)
        return code, None
    with ThreadPoolExecutor(WORKERS) as ex:
        got = {c: v for c, v in ex.map(one, codes) if v}
    if got:
        row = {**old, **got}
        _write(sb, ROWS, {day: {'rows': row, 'names': {c: list(have.names[c]) for c in row if c in have.names}}})
    log.info(f'[장부] {day} 명단 밖 {len(got)}/{len(codes)}종목의 마감 거래대금')
    return len(got)


def sync(sb, active: set, days: list, dry: bool = False) -> Basis:
    """매일 — 최근 거래일들의 소속과 명단 밖 종목을 장부에 맞추고 돌려준다. days = 우리 자료에 있는 거래일(오름차순).

    한쪽을 못 받아도 앞에 저장한 것으로 이어 간다. 저장된 것이 전혀 없을 때만 빈 장부가 된다(부르는 쪽이 알아서 뺀다).
    """
    t0, last = time.time(), days[-1]
    have = load(sb, days[0])

    # ① 그날 소속 — 당일 목록이 아닌 날(최근 것부터)만 다시 받는다
    # (몇 칸이 빈 날은 사흘까지만 — 지수가 없어지면 날마다 되풀이해 묻게 된다)
    todo = [d for d in days if (have.lists.get(d) or {}).get('from') != d
            or (d in days[-3:] and (have.lists[d].get('miss') or {*WI28, *WTHEME} - set(have.lists[d].get('wi') or ())))][-REFETCH:]
    fresh, etf = {}, {}
    try:
        etf = fetch_etfs()
    except Exception as e:
        log.warning(f'[장부] ETF 구성종목을 못 받아 앞날 것을 씁니다: {e}')
    for d in todo:
        try:
            got = fetch_lists(d)
        except Exception as e:
            log.warning(f'[장부] {d} 지수 목록 실패: {e}')
            got = None
        prev = have.lists.get(d) or have.list_of(d)
        if got or prev:
            row = merge_lists(prev, got, etf if d == last else None, d)
            if row != have.lists.get(d):
                have.lists[d] = fresh[d] = row
    if last in have.lists and etf and {**(have.lists[last].get('etf') or {}), **etf} != have.lists[last].get('etf'):
        have.lists[last] = fresh[last] = merge_lists(have.lists[last], None, etf, last)

    # ② 명단 밖 종목
    changed, failed = {}, 0
    try:
        newest = have.lists.get(last) or have.list_of(last) or {}
        names = outside_codes(active, {c for t in WTHEME for c in (newest.get('wi') or {}).get(t, '').split()} - active)
        yesterday = _back(date.today().isoformat(), 1)
        got, failed = fetch_outside(names, set(days), [min(last, yesterday)])
        have.names.update(names)
        have.kinds = {c: v[1] for c, v in have.names.items()}
        for d in days:
            old = have.rows.get(d) or {}
            row = {**old, **{c: v[d] for c, v in got.items() if d in v}}
            if d == last:                                                 # 판정일은 먼저 적은 거래대금(장 마감 값)을 지킨다 — 우리 명단도 그렇다(sync_buy)
                row = {c: [*v[:2], old[c][2], *v[3:]] if (old.get(c) or [0] * 3)[2] else v for c, v in row.items()}
            row = {c: v for c, v in row.items() if c not in active}       # 합병 상장으로 우리 명단에 들어온 스팩은 두 번 세지 않는다
            if row and row != have.rows.get(d):
                have.rows[d] = changed[d] = row
    except Exception as e:
        log.warning(f'[장부] 스팩 · 리츠를 못 읽어 앞에 저장한 것으로 계산합니다: {e}')
    if not dry:
        _write(sb, LISTS, fresh)
        _write(sb, ROWS, {d: {'rows': r, 'names': {c: list(have.names[c]) for c in r if c in have.names}} for d, r in changed.items()})
        for kind in (LISTS, ROWS):
            prune_snapshot(sb, TABLE, kind, _back(last, KEEP_DAYS))
    src = (have.list_of(last) or {}).get('from')
    late = (date.fromisoformat(last) - date.fromisoformat(src)).days if src else None
    (log.warning if failed or late is None or late > 6 else log.info)(
        f"[장부] {'dry-run ' if dry else ''}{last} · 지수 목록 {src} 것(다시 받은 날 {len(fresh)}) · 스팩 · 리츠 {len(have.names)}종목 "
        f"{len(changed)}일 고침" + (f' · 실패 {failed}종목' if failed else '') + f' · {time.time() - t0:.0f}초')
    return have


def index_name(code: str) -> str:
    return next((n for c, n, *_ in INDEXES if c == code), code)


def index_source(code: str) -> str:
    """화면에 적는 묶음의 출처 — 구성종목을 어디서 알았는지."""
    rule = next((x[2] for x in INDEXES if x[0] == code), '')
    return {'market': '전 종목', 'wi': '에프앤가이드 지수 구성종목', 'theme': '에프앤가이드 테마 지수 구성종목', 'etf': '같은 지수를 따라가는 ETF의 구성종목',
            'small': 'WICS 소분류', 'sub': '지수 안의 WICS 소분류'}.get(rule, '')


assert len(INDEXES) == len({x[0] for x in INDEXES}) == 70 and all(re.fullmatch(r'[A-Z0-9]+', x[0]) for x in INDEXES)
