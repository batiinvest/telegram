"""sector_tv.py — 업종별 거래대금 변화 세 장 → market_snapshot(kind='sector_tv')

[원본] 태린이아빠 「외국인기관수급오실레이터 (업종)」의 '업종비중' 시트. 세 장이 나란히 있고 줄마다 네 칸, 첫 칸이 큰 차례
  wics  WICS 대 · 중 · 소분류 117줄(전체 시장)     ksq  같은 분류를 코스닥 종목만으로     wi  에프앤가이드 업종지수 74개 + 테마 지수 7개
  ① 거래대금 오늘 − 5거래일 평균(오늘 포함)   ② 거래대금 오늘 − 20거래일 평균(오늘 포함)
  ③ 연기금 · 사모 · 투신이 산 금액, 하루치 — 판정일이 아니라 그 전 거래일 것   ④ ③ − 세 투자자 × 5일 = 15칸의 평균(원본 식 그대로)
[재료] collect_leading이 읽은 행 + 원본 기준 장부(스팩 · 리츠 · 지수에 든 우선주 · 그날 지수 목록). 셈은 collect_leading.sector_interest 한 곳
[소속] 대 · 중분류는 그날 공식 중분류 목록, 소분류는 companies.wics_code, 세부 업종지수는 original_basis.WI_PARTS
[검산] 2026-09-28 원본에 저장된 숫자 — tests/test_original_answers.py
[원본과 다른 점] 종목이 하나도 없는 줄은 빈칸으로 맨 아래 둔다 — 원본에는 0이나 자료 제공처의 엉뚱한 값(코스닥 은행 −347만억 따위)이 남아 있다
[소분류가 다른 곳] 원본 WICS 소분류(자료 제공처)와 네이버가 주는 소분류가 몇 종목 다르다 — 09-28 기준으로 확인된 것은 시험 파일에 적어 둠
[돌리는 때] collect_leading.run 안에서 — 저녁 18:50 · 다음 날 아침. 같은 날짜는 덮어쓴다.
"""
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import original_basis as ob
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'sector_tv', 10
MIN_ROWS = {'wics': 100, 'ksq': 90, 'wi': 70}      # 이보다 적으면 재료가 빠진 것 — 앞날 것을 두고 적지 않는다

# WICS 대(3자리) · 중(5자리) · 소분류(7자리) — 원본의 117줄
WICS = {
    'G10': '에너지', 'G1010': '에너지', 'G101010': '에너지장비및서비스', 'G101020': '석유와가스', 'G15': '소재', 'G1510': '소재', 'G151010': '화학', 'G151030': '포장재',
    'G151040': '비철금속', 'G151050': '철강', 'G151060': '종이와목재', 'G20': '산업재', 'G2010': '자본재', 'G201010': '우주항공과국방', 'G201020': '건축제품', 'G201025': '건축자재',
    'G201030': '건설', 'G201035': '가구', 'G201040': '전기장비', 'G201050': '복합기업', 'G201060': '기계', 'G201065': '조선', 'G201070': '무역회사와판매업체',
    'G2020': '상업서비스와공급품', 'G202010': '상업서비스와공급품', 'G2030': '운송', 'G203010': '항공화물운송과물류', 'G203020': '항공사', 'G203030': '해운사', 'G203040': '도로와철도운송',
    'G203050': '운송인프라', 'G25': '경기관련소비재', 'G2510': '자동차와부품', 'G251010': '자동차부품', 'G251020': '자동차', 'G2520': '내구소비재와의류', 'G252040': '가정용기기와용품',
    'G252050': '레저용장비와제품', 'G252060': '섬유,의류,신발,호화품', 'G252065': '화장품', 'G252070': '문구류', 'G2530': '호텔,레스토랑,레저등', 'G253010': '호텔,레스토랑,레저',
    'G253020': '다각화된소비자서비스', 'G2550': '소매(유통)', 'G255010': '판매업체', 'G255020': '인터넷과카탈로그소매', 'G255030': '백화점과일반상점', 'G255040': '전문소매',
    'G2560': '교육서비스', 'G256010': '교육서비스', 'G30': '필수소비재', 'G3010': '식품과기본식료품소매', 'G301010': '식품과기본식료품소매', 'G3020': '식품,음료,담배', 'G302010': '음료',
    'G302020': '식품', 'G302030': '담배', 'G3030': '가정용품과개인용품', 'G303010': '가정용품', 'G35': '건강관리', 'G3510': '건강관리장비와서비스', 'G351010': '건강관리장비와용품',
    'G351020': '건강관리업체및서비스', 'G351030': '건강관리기술', 'G3520': '제약과생물공학', 'G352010': '생물공학', 'G352020': '제약', 'G352030': '생명과학도구및서비스', 'G40': '금융',
    'G4010': '은행', 'G401010': '은행', 'G4020': '증권', 'G402010': '증권', 'G4030': '다각화된금융', 'G403020': '창업투자', 'G403030': '카드', 'G403040': '기타금융',
    'G4040': '보험', 'G404010': '손해보험', 'G404020': '생명보험', 'G4050': '부동산', 'G405020': '부동산', 'G45': 'IT', 'G4510': '소프트웨어와서비스', 'G451020': 'IT서비스',
    'G451030': '소프트웨어', 'G4520': '기술하드웨어와장비', 'G452010': '통신장비', 'G452015': '핸드셋', 'G452020': '컴퓨터와주변기기', 'G452030': '전자장비와기기', 'G452040': '사무용전자제품',
    'G4530': '반도체와반도체장비', 'G453010': '반도체와반도체장비', 'G4535': '전자와 전기제품', 'G453510': '전자제품', 'G453520': '전기제품', 'G4540': '디스플레이', 'G454010': '디스플레이패널',
    'G454020': '디스플레이장비및부품', 'G50': '커뮤니케이션서비스', 'G5010': '전기통신서비스', 'G501010': '다각화된통신서비스', 'G501020': '무선통신서비스', 'G5020': '미디어와엔터테인먼트',
    'G502010': '광고', 'G502020': '방송과엔터테인먼트', 'G502030': '출판', 'G502040': '게임엔터테인먼트', 'G502050': '양방향미디어와서비스', 'G55': '유틸리티', 'G5510': '유틸리티',
    'G551010': '전기유틸리티', 'G551020': '가스유틸리티', 'G551030': '복합유틸리티', 'G551050': '독립전력생산및에너지거래',
}
# 에프앤가이드 업종지수 — 5자리는 큰 지수, 7자리는 세부
WI = {
    'WI100': '에너지', 'WI10010': '에너지', 'WI110': '화학', 'WI11010': '화학', 'WI200': '비철,목재등', 'WI20010': '포장재,종이와목재', 'WI20020': '비철금속', 'WI210': '철강',
    'WI21010': '철강', 'WI220': '건설,건축관련', 'WI22010': '건설,건축제품,건축자재', 'WI22020': '가구', 'WI230': '기계', 'WI23010': '기계', 'WI23020': '전기장비', 'WI240': '조선',
    'WI24010': '조선', 'WI250': '상사,자본재', 'WI25010': '복합기업', 'WI25020': '상사', 'WI25030': '기타자본재', 'WI260': '운송', 'WI26010': '운송', 'WI300': '자동차',
    'WI30010': '자동차', 'WI30020': '자동차부품', 'WI310': '화장품,의류,완구', 'WI31010': '화장품', 'WI31020': '의류', 'WI31030': '문구,가정용품', 'WI31040': '완구,레저용품',
    'WI320': '호텔,레저서비스', 'WI32010': '호텔,레저서비스', 'WI330': '미디어,교육', 'WI33010': '미디어', 'WI33020': '교육', 'WI340': '소매(유통)', 'WI34010': '백화점',
    'WI34020': '기타유통', 'WI400': '필수소비재', 'WI40010': '식품,음료', 'WI40020': '담배', 'WI40030': '필수가정용품', 'WI410': '건강관리', 'WI41010': '제약',
    'WI41020': '생명과학', 'WI41030': '건강관리장비,서비스', 'WI500': '은행', 'WI50010': '은행', 'WI50020': '기타금융', 'WI510': '증권', 'WI51010': '증권', 'WI520': '보험',
    'WI52010': '보험', 'WI600': '소프트웨어', 'WI60010': '소프트웨어', 'WI60020': '게임소프트웨어', 'WI610': 'IT하드웨어', 'WI61010': '통신장비', 'WI61020': '핸드셋',
    'WI61030': '컴퓨터', 'WI61040': '전자장비,사무용전자제품', 'WI620': '반도체', 'WI62010': '반도체', 'WI630': 'IT가전', 'WI63010': '전자제품', 'WI63020': '전기제품',
    'WI640': '디스플레이', 'WI64010': '디스플레이패널', 'WI64020': '디스플레이장비', 'WI700': '통신서비스', 'WI70010': '통신서비스', 'WI800': '유틸리티', 'WI80010': '유틸리티',
}
THEMES = {'WSI0103': '고배당 70', 'WTI0101': '여행레저', 'WTI0102': '미디어컨텐츠', 'WTI0103': '화장품 테마', 'WTI0401': '게임 테마', 'WTI0501': '2차전지 테마', 'WTI0502': 'K게임 테마'}

KSQ_OUT = ('G551020', 'G551030', 'G551050')         # 원본 코스닥 장에 없는 세 줄
NAMES = {'wics': WICS, 'ksq': {k: v for k, v in WICS.items() if k not in KSQ_OUT}, 'wi': {**WI, **THEMES}}


def belong(basis, small: dict, market: dict, target: str) -> dict:
    """{코드: (묶음 …)} — 묶음은 ('wics', 코드) · ('ksq', 코드) · ('wi', 코드). small · market은 우리 명단 종목의 소분류 · 시장."""
    row = basis.list_of(target) or {}
    small = {**{c: s for c, s in small.items() if s}, **{c: ob.SMALL_OF_KIND[k] for c, k in basis.kinds.items() if k in ob.SMALL_OF_KIND}}
    market = {**market, **{c: v[2] for c, v in basis.names.items()}}
    mids = basis.mid_of(target, {c: s[:5] for c, s in small.items()})
    only = Counter(k[:5] for k in WICS if len(k) == 7)
    out = {}
    for c, mid in mids.items():
        s = small.get(c, '')
        if s[:5] != mid:                                     # 그날 공식 중분류와 어긋난 소분류 — 갈 곳이 하나뿐이면 그리로
            s = next(k for k in WICS if len(k) == 7 and k[:5] == mid) if only[mid] == 1 else s
        keys = (mid[:3], mid, s)
        out[c] = [('wics', k) for k in keys if k] + ([('ksq', k) for k in keys if k] if market.get(c) == 'KOSDAQ' else [])
    wi = ob.wi_sets(row, small, basis.kinds)
    for k in (*WI, *THEMES):
        for c in (ob.part_of(k, wi, small) if k in ob.WI_PARTS else wi.get(k, ())):
            out.setdefault(c, []).append(('wi', k))
    return {c: tuple(v) for c, v in out.items()}


def compute(rows: list, basis, small: dict, market: dict, target: str) -> dict | None:
    """→ {'date', 'buy_date', 'wics' · 'ksq' · 'wi': [[코드, 이름, ①, ②, ③, ④] …]} — 억원, ① 큰 차례, 종목이 없는 줄은 빈칸으로 맨 끝"""
    from collect_leading import sector_interest
    got = sector_interest(rows, belong(basis, small, market, target), target)
    out = {'date': target, 'buy_date': None, 'wics': [], 'ksq': [], 'wi': []}
    eok = lambda v: None if v is None else round(v / 1e8, 2)
    for (tab, code), g in got.items():
        if code not in NAMES[tab] or g.get('tv_avg5') is None or g.get('tv_avg20') is None:
            continue
        now, b, b5 = g.get('tv_now') or 0, g.get('buy3_now'), g.get('buy3_avg5')
        out['buy_date'] = out['buy_date'] or g.get('buy_date')
        out[tab].append([code, NAMES[tab][code], eok(now - g['tv_avg5']), eok(now - g['tv_avg20']), eok(b), eok(b - b5) if b is not None and b5 is not None else None])
    if any(len(out[t]) < n for t, n in MIN_ROWS.items()):
        log.warning(f'[업종 거래대금] {target} 줄이 모자라 적지 않습니다: {[len(out[t]) for t in MIN_ROWS]}')
        return None
    for t in MIN_ROWS:
        out[t].sort(key=lambda r: (-r[2], r[0]))
        have = {r[0] for r in out[t]}
        out[t] += [[k, v, None, None, None, None] for k, v in NAMES[t].items() if k not in have]
    return out


def run(sb, rows: list, basis, small: dict, market: dict, target: str, dry: bool = False) -> dict | None:
    if basis is None or not basis.list_of(target):
        log.warning(f'[업종 거래대금] {target} 원본 기준 장부가 없어 건너뜁니다')
        return None
    p = compute(rows, basis, small, market, target)
    if not p:
        return None
    if not dry:
        from db_utils import prune_snapshot
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': target, 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (date.fromisoformat(target) - timedelta(days=KEEP_DAYS)).isoformat())
    log.info(f"[업종 거래대금] {'dry-run ' if dry else ''}{target} · 전체 {len(p['wics'])} · 코스닥 {len(p['ksq'])} · 지수 {len(p['wi'])}줄 · "
             f"산 금액 {p['buy_date']} · 맨 위 {', '.join(r[1] for r in p['wics'][:3])}")
    return p
