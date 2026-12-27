"""
collect_etf_shares.py — 한국 ETF 좌수증가 Top30 → market_snapshot(kind='kr_etf_shares')

[원본] 태린이아빠 Market Dashboard v11.70 '한국 ETF 좌수증가'(공개 소스 app.py run_etf_share_top30 · _etfs_*, 12-12판).
  원본은 관리자가 날짜(YYYYMMDD) 시트마다 종목코드 · 종목명 · 상장좌수를 담은 엑셀을 올리면 최근 6개 날짜로 계산한다.
  · 최신 날과 그 전날에 모두 있는 ETF 중 '업종 대상'만 — 이름으로 나눠 레버리지·인버스 / 커버드콜·옵션 / 채권·금리·현금 /
    원자재·통화 / 해외주식 / 국내 시장대표지수가 아니고(국내주식·기타), 업종 단어가 걸리는 것.
  · 1일 · 3거래일 · 5거래일 좌수증감률 = 최신 상장좌수 ÷ k거래일 전 상장좌수 − 1(그 사이 날짜에 모두 있어야).
  · 정렬 기준 = 날짜가 6개면 5거래일, 4개 이상이면 3거래일, 아니면 1일. 그 값이 0보다 큰 것만 기준 큰 순(같으면 1일 큰 순)으로
    상위 30개를 고른 뒤 1일 증감률 큰 순으로 다시 놓는다.
  분류 단어표 · 시장대표지수 판별식은 원본 상수를 그대로 옮겼다(ast로 뽑음 — 바뀌면 다시 뽑을 것).
[자료] KIS 종목 마스터의 상장주식수(kis_master.etfs) — 지금 값만 주므로 날마다 kind='kr_etf_raw'에 쌓아 최근 6거래일로 계산한다.
  2026-12-24까지는 KRX 'ETF 전종목 시세'(로그인)였다. 로그인이 막혀 바꿨고, 12-24 상위 30개의 좌수가 KRX와 30 / 30 같다.
  지난 날은 다시 받을 수 없어 쌓은 날이 6일이 될 때까지는 원본 규칙대로 1일(2~3일치) · 3거래일(4~5일치) 기준으로 뽑는다.
  이어지지 않는 날(하루라도 못 받은 날) 앞은 쓰지 않는다 — '1일'이 이틀 치가 되지 않게.
[돌리는 때] 평일 저녁 두 번 · 다음 날 아침 한 번. 그날 값인지는 kis_etf.belongs가 가린다. 이미 적은 날은 건너뛴다.
"""
import argparse
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone

from db_client import get_supabase_client
from db_utils import prune_snapshot

log = logging.getLogger(__name__)

TABLE = 'market_snapshot'
KIND = 'kr_etf_shares'
KEEP_DAYS = 10
RAW = 'kr_etf_raw'             # 날짜별 상장좌수 {코드: [이름, 좌수]}
KEEP_RAW = 40
N_DATES = 6                    # 원본: dates = sorted(dates)[-6:]
TOP = 30
COLS = ('1일 좌수증감률', '3거래일 좌수증감률', '5거래일 좌수증감률')

# ── 원본 _etfs_* 상수(그대로) ─────────────────────────────────────────────
SECTORS = [('반도체/장비', ['반도체', 'hbm', '파운드리', '메모리반도체', '반도체소부장', 'dram', '낸드', '칩스']),
 ('2차전지/배터리', ['2차전지', '배터리', '리튬', '이차전지', '전기차배터리']),
 ('전력/원전', ['전력', '원자력', '원전', '전선', '송배전', '변압기', '전력기기', '에너지인프라', 'smr', '전력설비']),
 ('방산/우주', ['방산', '방위', '우주', '항공우주', '방위산업']), ('조선/해운', ['조선', '해운', '조선업', '선박']),
 ('바이오/헬스', ['바이오', '헬스케어', '제약', '의료', '신약', '의약']), ('금융/은행', ['은행', '금융', '보험', '증권', '금융지주']),
 ('로봇/AI', ['로봇', '휴머노이드', '인공지능', 'ai', '인공지능', '자율주행']), ('자동차/모빌리티', ['자동차', '미래차', '모빌리티', '전기차', '전장']),
 ('IT/소프트웨어', ['소프트웨어', '인터넷', '게임', '클라우드', '200it', 'it플러스', '테크', '정보기술', '플랫폼', '빅테크']),
 ('소비/유통', ['소비', '화장품', '뷰티', '여행', '레저', '식품', '음식료', '패션', '유통', '엔터', '미디어', '콘텐츠', '한류', 'kpop', 'k-pop']),
 ('건설/인프라', ['건설', '인프라', '부동산', '리츠', '건축', '산업재']), ('에너지/정유', ['정유', '석유', '에너지', '신재생', '태양광', '수소', '풍력']),
 ('소재/철강', ['철강', '비철', '구리', '소재', '희토류', '광산']), ('배당/가치', ['고배당', '배당', '밸류업', '주주환원', '가치주', '우량주'])]
OVERSEAS_WORDS = ['미국', '중국', '차이나', '일본', '인도', '인디아', '대만', '베트남', '홍콩', '글로벌', '선진국', '신흥국', '유럽', '프랑스', '독일', '영국', '브라질', '멕시코', '아시아',
 '나스닥', 'nasdaq', 's&p', 'sp500', '다우존스', 'dow', '러셀', 'russell', 'msci world', '미국채', '엔비디아', '테슬라', '애플', '마이크로소프트', '일본',
 'us ', 'usd', '인도네시아', '항셍', '해외', '중화권', '미중', '유로존', '필라델피아', '월드', 'world', '인도니프티']
BONDS_WORDS = ['채권', '국고채', '국채', '단기채', '머니마켓', '금리', 'cd금리', 'sofr', 'kofr', 'mmf', '통안채', '종합채', '회사채', '우량채', 'krf', '특수은행채', '파킹', '달러단기',
 '예금', '금융채', '현금', '초단기', 'rp액티브']
COMMODITY_WORDS = ['금현물', '금선물', '은선물', '귀금속', '원유', '천연가스', 'wti', '브렌트', '원자재', '구리선물', '달러선물', '엔선물', '통화선물', '골드선물', '은현물']
DERIVATIVE_WORDS = ['레버리지', '인버스', '2x', '3x', '-2x', '-1x']
STRATEGY_WORDS = ['커버드콜', 'coveredcall', '타겟데일리', '타겟위클리', '옵션프리미엄']
BROAD_PATTERNS = ['^(?:코스피|kospi)(?:200|100|50)?(?:tr|선물|레버리지|인버스|동일가중|액티브|중소형|위클리|타겟|$|\\()',
 '^(?:코스닥|kosdaq)(?:150|100|50)?(?:tr|선물|레버리지|인버스|동일가중|액티브|위클리|타겟|$|\\()', '^krx(?:300|100|200|종합)(?:tr|레버리지|액티브|$|\\()',
 '^200(?:tr|선물|레버리지|인버스|동일가중|액티브|커버드콜|위클리|타겟|$|\\()', '^150(?:tr|선물|레버리지|인버스|액티브|$|\\()', '^(?:msci|ftse)korea(?:tr|액티브|$|\\()',
 '^한국(?:시장|종합주가지수)(?:$|\\()']
NAME_PREFIX = re.compile('^(?:KODEX|TIGER|ACE|RISE|SOL|PLUS|HANARO|KOSEF|KIWOOM|TIMEFOLIO|KoAct|KOACT|1Q|WON|BNK|FOCUS|ARIRANG|TREX|KINDEX|KBSTAR|SMART|MASTER|WOORI|TRUSTON|UNICORN|DS|DAISHIN|HK|KCGI|WOORI|ITF|히어로즈)\\s+', re.I)


def _is_broad_index(name: str) -> bool:
    """원본 _etfs_is_broad_index — 운용사 머리말을 떼고 코스피 · 코스닥 · KRX · 200 등 시장대표지수형인지."""
    n = NAME_PREFIX.sub('', name.strip()).strip().lower().replace(' ', '')
    return any(re.search(p, n) for p in BROAD_PATTERNS)


def classify(name) -> dict:
    """원본 _etfs_classify — 유형 · 업종 · 업종대상(국내주식·기타이고 업종 단어가 걸리면)."""
    s = str(name).lower().replace(' ', '')
    broad = _is_broad_index(str(name))
    if any(x in s for x in DERIVATIVE_WORDS):
        kind = '레버리지·인버스'
    elif any(x in s for x in STRATEGY_WORDS):
        kind = '커버드콜·옵션'
    elif any(x in s for x in BONDS_WORDS):
        kind = '채권·금리·현금'
    elif any(x in s for x in COMMODITY_WORDS):
        kind = '원자재·통화'
    elif any(x in s for x in OVERSEAS_WORDS):
        kind = '해외주식'
    elif broad:
        kind = '국내 시장대표지수'
    else:
        kind = '국내주식·기타'
    sector = '기타/미분류'
    for label, words in SECTORS:
        if any(w in s for w in words):
            sector = label
            break
    return {'kind': kind, 'sector': sector, 'broad': broad, 'target': kind == '국내주식·기타' and sector != '기타/미분류'}


def _numeric(v):
    """원본 _etfs_numeric"""
    if v is None or str(v).strip() == '':
        return None
    try:
        x = float(str(v).replace(',', '').replace('%', '').strip())
        return x if x == x and abs(x) != float('inf') else None
    except (TypeError, ValueError):
        return None


def _growth(a, b):
    """원본 _etfs_safe_growth"""
    return b / a - 1 if a is not None and b is not None and a > 0 else None


def compute(history: list, dates: list) -> dict:
    """history: 날짜 오름차순 [{code: (name, shares)}], dates: 같은 순서 'YYYY-MM-DD'. 원본 run_etf_share_top30과 같은 순서."""
    if len(history) < 2:
        raise RuntimeError('날짜가 최소 2개 필요합니다')
    rows, n_target = [], 0
    for code in sorted(history[-1].keys() & history[-2].keys()):
        name = history[-1][code][0]
        c = classify(name)
        if not c['target']:
            continue
        n_target += 1

        def growth(k):
            if len(history) < k + 1 or any(code not in h for h in history[-k - 1:]):
                return None
            return _growth(history[-k - 1][code][1], history[-1][code][1])
        rows.append({'code': code, 'name': name, 'sector': c['sector'], 'g1': growth(1), 'g3': growth(3), 'g5': growth(5),
                     'shares': history[-1][code][1]})
    key = 'g5' if len(dates) >= 6 else 'g3' if len(dates) >= 4 else 'g1'
    pos = [r for r in rows if r[key] is not None and r[key] > 0]
    if key != 'g1':
        pos.sort(key=lambda r: (r[key], r['g1'] if r['g1'] is not None else float('-inf')), reverse=True)
    else:
        pos.sort(key=lambda r: r[key], reverse=True)
    top = pos[:TOP]
    top.sort(key=lambda r: r['g1'] if r['g1'] is not None else float('-inf'), reverse=True)   # 원본: 1일 큰 순(stable)
    rnd = lambda v: None if v is None else round(v, 6)
    by_sector = {}
    for r in top:
        by_sector[r['sector']] = by_sector.get(r['sector'], 0) + 1
    return {
        'asof': dates[-1], 'dates': dates, 'observations': len(dates),
        'sort_basis': COLS[('g1', 'g3', 'g5').index(key)], 'sort_key': key,
        'n_etf': len(history[-1]), 'n_target': n_target, 'n_positive': len(pos),
        'table': [{**r, 'g1': rnd(r['g1']), 'g3': rnd(r['g3']), 'g5': rnd(r['g5'])} for r in top],
        'by_sector': sorted(by_sector.items(), key=lambda x: -x[1]),
    }


def fetch_now() -> dict:
    """지금 상장좌수 {code: [이름, 좌수]} — ETF 전부."""
    from kis_master import etfs
    return {c: [r.name, r.shares] for c, r in etfs().items()}


def unchanged(now: dict, before: dict) -> bool:
    """두 날에 다 있는 ETF의 좌수가 하나도 안 바뀌었나."""
    both = now.keys() & before.keys()
    return all(now[c][1] == before[c][1] for c in both)


def joined(days: list, raw: dict) -> list:
    """days(거래일, 오름차순)의 끝에서부터 빈 날 없이 이어지는 날들."""
    out = []
    for d in reversed(days):
        if d not in raw:
            break
        out.insert(0, d)
    return out


def _save(sb, kind: str, day: str, payload: dict, keep: int):
    sb.table(TABLE).upsert({'kind': kind, 'base_date': day, 'payload': payload,
                            'updated_at': datetime.now(timezone.utc).isoformat()}, on_conflict='kind,base_date').execute()
    prune_snapshot(sb, TABLE, kind, (date.fromisoformat(day) - timedelta(days=keep)).isoformat())


def run(dry: bool = False, force: bool = False) -> dict:
    """force = 지금 받은 값이 마지막 거래일 것임을 사람이 확인했을 때(날짜 가르기를 건너뛴다)."""
    from kis_etf import belongs, trading_days
    from market_close import latest_full_day
    sb = get_supabase_client()
    day, _ = latest_full_day(sb)
    if not day:
        raise RuntimeError('전 종목 시세가 저장된 거래일을 찾지 못했습니다')
    days = trading_days(sb, day, N_DATES)
    raw = {r['base_date']: r['payload']['etf'] for r in sb.table(TABLE).select('base_date,payload').eq('kind', RAW)
           .lte('base_date', day).order('base_date', desc=True).limit(N_DATES).execute().data or []}
    if day not in raw:
        now = fetch_now()
        last = max(raw, default=None)
        if not (dry or force) and not belongs(sb, 'ETF좌수', day, bool(last) and unchanged(now, raw[last]), last):
            return {'date': day, 'waiting': True}
        raw[day] = now
        if not dry:
            _save(sb, RAW, day, {'etf': now}, KEEP_RAW)
    elif not dry and sb.table(TABLE).select('base_date').eq('kind', KIND).eq('base_date', day).limit(1).execute().data:
        log.info(f'[ETF좌수] {day} 이미 계산했습니다')
        return {'date': day, 'done': True}
    use = joined(days, raw)
    if len(use) < 2:
        log.warning(f'[ETF좌수] {day} 앞날의 좌수가 없어 증감을 셈하지 않습니다')
        return {'date': day, 'waiting': True}
    p = compute([{c: tuple(v) for c, v in raw[d].items()} for d in use], use)
    if not dry:
        _save(sb, KIND, p['asof'], p, KEEP_DAYS)
    t = p['table']
    log.info(f"[ETF좌수] {'dry-run ' if dry else ''}{p['asof']} · {p['observations']}일 · ETF {p['n_etf']} · 업종 대상 {p['n_target']}"
             f" · {p['sort_basis']} > 0 {p['n_positive']} → Top{len(t)}" + (f" · 1위 {t[0]['name']} {t[0]['g1']}" if t else ''))
    return {'date': p['asof'], 'payload': p}


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s - %(message)s')
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--force', action='store_true', help='날짜 가르기를 건너뛰고 마지막 거래일 값으로 적는다(사람이 확인한 뒤)')
    ap.add_argument('--dump', help='계산 결과를 이 경로에 JSON으로 저장')
    a = ap.parse_args()
    r = run(dry=a.dry, force=a.force)
    if a.dump and r.get('payload'):
        with open(a.dump, 'w', encoding='utf-8') as fh:
            json.dump(r['payload'], fh, ensure_ascii=False)
    print({k: v for k, v in r.items() if k != 'payload'})
