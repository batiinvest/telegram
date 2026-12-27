"""
collect_active_etf.py
─────────────────────
액티브 ETF 구성종목(PDF) 일별 → active_etf_holdings 저장 (화면: 프론트 js/active-etf.js '액티브 ETF' 페이지)

[원본] 태린이아빠 「액티브ETF를 관찰하자」(2026-09-18 자료)
  DataGuide 'ETP Components per CU'로 ETF 30개의 CU당 구성종목(주식수·금액·금액기준 구성비중)을
  현재(CPD)와 과거 두 날짜로 받아, 3개씩 묶은 요약 시트 10개에서 종목마다
  현재 비중 · 과거 비중 · 비중차이(현재−과거) · 증가율(현재÷과거−1, 과거에 없으면 '신규편입')을 본다.
  (비교 계산은 화면이 한다 — 여기서는 날짜별 원자료만 쌓는다)

[출처] KIS ETF 구성종목(kis_etf.components) — 2026-12-28부터. 그 앞은 KRX 'ETF 포트폴리오 구성(PDF)'(로그인)이었고,
  KRX가 회원 정보를 없애 로그인이 막혀 바꿨다. 12-24 대조:
  · 수량 778 / 778 같음. KRX 금액 = 수량 × 그날 공식 종가라 market_data 종가를 곱해 774 / 774 같다
    (market_data에 없는 우선주 셋은 KIS 현재가).
  · ⚠ 비중이 큰 30종목까지만 온다. 30종목이 넘는 ETF 15개는 나머지를 한 줄(item_code REST, '그 밖 N종목')로 묶어 적는다.
    나머지 금액 = 주식 전체 금액(응답 머리) − 30종목. 이렇게 낸 비중은 KRX 값과 778칸 중 775칸이 0.01%p 안이다.
  · 현금 = NAV × CU당 좌수 − 주식 전체. 저장 순서는 KRX와 같다(주식은 금액 큰 순, 현금은 맨 끝).
  지금 구성만 주므로 지난 날은 채울 수 없다. 받은 값이 그날 것인지는 kis_etf.belongs가 가린다.

실행: python3 collect_active_etf.py [--dry] [--force]   # force = 마지막 거래일 값임을 사람이 확인했을 때
"""
import logging
import sys

from dotenv import load_dotenv
load_dotenv()

from logger_config import get_logger
from db_client import get_supabase_client
from db_utils import fetch_all_pages

log = get_logger(__name__)

REST = 'REST'                    # 30종목 밖을 묶은 줄의 item_code — 화면 js/active-etf.js와 같은 이름
CASH = 'KRD010010001'
MKT = {'KOSPI': 'STK', 'KOSDAQ': 'KSQ'}

# 앞의 10개 = 원본 요약 시트(탭) — 시트 이름과 ETF 순서 그대로
GROUPS = [
    ('반도체 및 중소형 액티브', ['0239Z0', '0239Y0', '438740']),
    ('코스닥액티브',            ['0163Y0', '0162Y0', '0166N0']),
    ('반도체',                  ['494220', '474590', '388420']),
    ('코스닥액티브2, 배당성장', ['0204S0', '0220B0', '441800']),
    ('신재생, 2차전지',         ['385510', '404120', '422420']),
    ('이노, 소비, AI인프라',    ['385710', '0208N0', '487130']),
    ('코스피, 조선, 테크',      ['385720', '445150', '471780']),
    ('수출, 로봇, 컬쳐',        ['0074K0', '445290', '410870']),
    ('밸류업, 제조업, 바이오',  ['495060', '0166S0', '0168K0']),
    ('바이오',                  ['463050', '462900', '0000Z0']),
    # 위 원본에는 없고 「ETF 편입변화 결과분석」(12-24)의 32개에만 드는 넷 — 화면 '구성 변화 모아보기'가 쓴다. 탭 이름은 우리가 붙임(12-27)
    ('주주가치, 반도체2, 친환경차', ['494330', '0243M0', '0254H0', '385600']),
]


def _has_schema(sb) -> bool:
    try:
        sb.table('active_etf_holdings').select('base_date').limit(1).execute()
        sb.table('active_etfs').select('code').limit(1).execute()
        return True
    except Exception:
        return False


def rows_of(day: str, code: str, comp: dict, closes: dict, known: dict) -> list:
    """ETF 하나의 저장 줄. closes = {종목: 그날 공식 종가}, known = {종목: (이름, 시장)} — 앞날 저장분과 종목 마스터."""
    stocks = [dict(s, won=int(s['qty'] * (closes.get(s['code']) or s['price']))) for s in comp['stocks']]
    top = sum(s['won'] for s in stocks)
    n_rest = comp['n'] - len(stocks)
    # 머리의 주식 전체 금액은 KIS 현재가로 잰 값 — 30종목에서 공식 종가와 벌어진 만큼 맞춘다
    now = sum(s['amt'] for s in stocks)
    total = comp['total'] * top / now if n_rest > 0 and now else top
    lines = [(s['code'], s['name'] or known.get(s['code'], ('', None))[0], known.get(s['code'], ('', None))[1], s['qty'], s['won'])
             for s in sorted(stocks, key=lambda s: -s['won'])]
    if n_rest > 0:
        lines.append((REST, f'그 밖 {n_rest}종목', None, None, int(total - top)))
    lines.append((CASH, known.get(CASH, ('원화현금', None))[0], None, None, int(comp['nav_cu'] - total)))
    whole = sum(x[4] for x in lines)
    return [{'base_date': day, 'etf_code': code, 'item_code': c, 'item_name': n, 'mkt': m, 'shares': q, 'amount': won,
             'weight': round(won / whole * 100, 2) if whole else None, 'seq': i}
            for i, (c, n, m, q, won) in enumerate(lines, 1)]


def same_as(comps: dict, before: dict) -> bool:
    """받은 구성이 앞날과 모두 같나 — 두 날에 다 있는 종목의 수량으로 본다(30종목 안팎을 오간 것은 바뀐 게 아니다)."""
    return all(before[c][s['code']][1] == s['qty'] for c, v in comps.items() if c in before
               for s in v['stocks'] if s['code'] in before[c])


def _last(sb, day: str) -> tuple:
    """day 앞에 저장된 마지막 날과 그날 구성 → (날짜, {ETF: {종목: (이름, 수량, 시장)}})."""
    r = (sb.table('active_etf_holdings').select('base_date').lt('base_date', day)
         .order('base_date', desc=True).limit(1).execute().data)
    if not r:
        return None, {}
    out = {}
    for x in fetch_all_pages(sb.table('active_etf_holdings').select('etf_code,item_code,item_name,shares,mkt')
                             .eq('base_date', r[0]['base_date']).order('etf_code').order('item_code')):
        out.setdefault(x['etf_code'], {})[x['item_code']] = (x['item_name'], x['shares'], x['mkt'])
    return r[0]['base_date'], out


def run(dry: bool = False, force: bool = False) -> dict:
    """마지막 거래일의 구성을 저장한다. 이미 있는 ETF는 건너뛴다. 반환 {'dates': [...], 'rows': n}."""
    import kis_etf
    import kis_master
    from market_close import latest_full_day
    sb = get_supabase_client()
    if not _has_schema(sb):
        log.warning('[액티브ETF] sql/active_etf.sql 미실행 — 건너뜀')
        return {}
    day, _ = latest_full_day(sb)
    if not day:
        raise RuntimeError('전 종목 시세가 저장된 거래일을 찾지 못했습니다')
    codes = [c for _, cs in GROUPS for c in cs]
    have = {r['etf_code'] for r in sb.table('active_etf_holdings').select('etf_code').eq('base_date', day).eq('seq', 1).execute().data or []}
    todo = codes if dry else [c for c in codes if c not in have]
    if not todo:
        log.info(f'[액티브ETF] {day} 이미 저장했습니다')
        return {'dates': [], 'rows': 0}

    master = kis_master.load()
    gone = [c for c in codes if c not in master]
    if gone:
        log.warning(f'[액티브ETF] 종목 마스터에 없는 ETF {gone} — 상장폐지·코드 변경 확인 필요')
    comps = kis_etf.components([c for c in todo if c in master])
    if not comps:
        raise RuntimeError('ETF 구성종목을 하나도 받지 못했습니다(KIS)')
    last, before = _last(sb, day)
    # 그날 저녁에 일부만 받아 둔 날은 날짜를 이미 가렸다 — 나머지를 이어서 받는다
    settled = have and kis_etf.kst_today().isoformat() == day
    if not (dry or force or settled) and not kis_etf.belongs(sb, '액티브ETF', day, bool(last) and same_as(comps, before), last):
        return {'dates': [], 'rows': 0, 'waiting': day}

    items = sorted({s['code'] for v in comps.values() for s in v['stocks']})
    closes = {}
    for i in range(0, len(items), 200):
        closes.update({r['stock_code']: r['price'] for r in sb.table('market_data').select('stock_code,price')
                       .eq('base_date', day).in_('stock_code', items[i:i + 200]).execute().data or []})
    rows = []
    for c, v in comps.items():
        known = {k: (n, m) for k, (n, _q, m) in before.get(c, {}).items()}
        known.update({s['code']: (master[s['code']].name, MKT[master[s['code']].market]) for s in v['stocks'] if s['code'] in master})
        rows += rows_of(day, c, v, closes, known)
    part = sum(v['n'] > len(v['stocks']) for v in comps.values())
    log.info(f"[액티브ETF] {'dry-run ' if dry else ''}{day} ETF {len(comps)}개 · {len(rows)}행 (30종목까지만 온 ETF {part}개)")
    if dry:
        return {'dates': [day], 'rows': len(rows), 'data': rows}
    sb.table('active_etfs').upsert([
        {'code': c, 'isin': master[c].isin, 'name': master[c].name, 'grp': g, 'grp_ord': gi, 'ord': oi}
        for gi, (g, cs) in enumerate(GROUPS) for oi, c in enumerate(cs) if c in master], on_conflict='code').execute()
    # ETF마다 한 번에 — seq 1이 있으면 그 ETF는 다 저장된 것으로 본다
    for c in comps:
        sb.table('active_etf_holdings').upsert([r for r in rows if r['etf_code'] == c],
                                               on_conflict='base_date,etf_code,item_code').execute()
    if len(comps) < len([c for c in todo if c in master]):
        raise RuntimeError(f'ETF {len(todo) - len(comps)}개의 구성종목을 받지 못했습니다 — 다음 실행이 이어서 받습니다')
    return {'dates': [day], 'rows': len(rows)}


if __name__ == '__main__':
    logging.getLogger('httpx').setLevel(logging.WARNING)
    print({k: v for k, v in run(dry='--dry' in sys.argv, force='--force' in sys.argv).items() if k != 'data'})
