"""
collect_sector_theme.py — 업종 수급 오실레이터(원본 34개 업종) → market_snapshot(kind='sector_theme')

[원본] 태린이아빠 Market Dashboard '업종 수급 오실레이터' — 원저자 엑셀 '업종그래프' 시트의 그림 34개(2026-12-22 판).
  업종마다 시가총액 선 + 5일 누적 (외국인+기관) 순매수 ÷ 시가총액의 MACD − 시그널.
[묶음] 원본 업종은 업종 ETF의 구성종목(KRX PDF)이다. 30개는 그 ETF 그대로, 4개(로봇 · 화장품 · 의료AI · 보안)는 원본이 손댄 목록(FIXED).
  근거: 원본 「2026.12.22 업종오실레이터」 파일(2026-09-01~12-22, 77거래일)의 업종별 시가총액이 우리 market_data 합계와
  34개 모두 0.01% 안에서 같다(지주사만 하루 0.23%). 9월 엑셀에 있는 10개 업종은 오실레이터도 상관 0.9984~0.9999.
  다른 점: 원본은 어느 하루(2026-11-02~12-09 사이)의 구성종목을 전 기간에 쓰고, 여기는 ETF가 바뀐 날부터 새 구성으로 더한다.
  원본 엑셀은 창의 첫날부터, 우리 공용 함수는 5일 합이 처음 생기는 날부터 EMA를 시작한다 — 마지막 값은 같고 창 앞쪽만 다르다.
[계산] 식은 WICS 중분류 업종 수급(collect_sector_flow)과 같은 함수를 쓴다 — 상수를 바꾸면 종목 · 업종 · 여기가 함께 바뀐다.
  날마다의 합계는 '그날의 구성종목'으로 낸다. 구성이 바뀐 날만 hist에 적어 둔다(정기변경 · 액티브 ETF).
[저장] 한 줄(그날)에 날짜별 순매수 · 시가총액 · 오실레이터를 모두 담는다. 다음 날은 앞 줄을 이어받아 최근 SYNC_DAYS일만 다시 더한다
  (수급은 30거래일까지 사후 정산됨). market_data는 120일만 남으므로 앞 줄을 잃으면 그래프가 짧아진다 → KEEP_DAYS 동안 여러 줄을 남긴다.
[실행] 평일 저녁 수급 정산(job_flow_empty) 뒤.  python3 collect_sector_theme.py [--dry] [--dump FILE]
  처음 한 번: --seed FILE — {업종: {'net':{날짜:[순매수, 수급있는시총, 시총]}, 'hist':[[날짜,[코드]]]}} 앞 이력을 넣고 --days 115로 돈다.
"""
import argparse
import json
import logging
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot

log = logging.getLogger(__name__)

TABLE = 'market_snapshot'
KIND = 'sector_theme'
KEEP_DAYS = 20
SYNC_DAYS = 45            # 매일 다시 더하는 범위(달력일) — 수급 정산 30거래일을 덮는다
MAX_DATES = 210           # 남기는 거래일 — 그림 6개월(약 125일) + 오실레이터 창 77일
FULL_DAY = 0.9            # 그날 행 수가 최대의 이 비율 이상이어야 전 종목이 저장된 날로 본다
STALE_DAYS = 14           # 구성종목을 이보다 오래 새로 못 받으면 실패로 알린다
EOK = 1e8

# 원본 화면에 놓인 순서 그대로 (업종, ETF 단축코드)
THEMES = [
    ('은행', '091170'), ('보험', '140700'), ('증권', '102970'), ('건설', '117700'), ('게임', '300950'), ('태양광ESS', '457990'),
    ('로봇', '445290'), ('에너지화학', '117460'), ('반도체', '091160'), ('우주항공', '421320'), ('AI전력', '487240'), ('바이오', '244580'),
    ('바이오TOP10', '364970'), ('자동차', '091180'), ('2차전지', '305540'), ('지주사', '307520'), ('콘텐츠', '266360'),
    ('네트워크인프라', '367760'), ('화장품', '228790'), ('방산', '449450'), ('소프트웨어', '157490'), ('중국소비', '150460'),
    ('생활소비재', '227560'), ('음식료', '438900'), ('친환경', '381570'), ('고배당', '210780'), ('조선', '466920'),
    ('반도체전공정', '475300'), ('반도체후공정', '475310'), ('의료기기', '307510'), ('원전', '433500'), ('의료AI', '483020'),
    ('코스닥바이오', '261070'), ('보안', ''),
]
# 원본이 ETF 구성에서 종목을 손으로 빼거나 넣은 업종 — ETF를 따라가지 않고 원본과 같은 목록을 쓴다 {업종: (설명, [코드])}.
#   2026-12-22 원본 파일의 날짜별 시가총액이 0.01% 안에서 맞는 조합으로 찾았다. 원본 목록이 바뀌면 여기만 고친다(고친 날부터 새 목록으로 더한다).
FIXED = {
    '로봇': ('KODEX 로봇액티브에서 삼성전자 제외', ['000660', '005380', '011070', '012330', '018260', '030200', '030530', '035420', '035720', '054950', '056080', '058610',
        '060280', '064350', '066570', '090460', '098460', '108490', '160190', '267250', '277810', '307950', '348340', '388720',
        '389500', '437730', '454910', '455900', '459510', '464080', '466100']),
    '화장품': ('TIGER 화장품에서 브이티 · 파마리서치 제외, 엔에프씨 추가', ['051900', '090430', '114840', '123330', '161890', '192820', '214420', '226320', '237880', '241710', '251970', '257720',
        '265740', '278470', '352480', '439090', '483650']),
    '의료AI': ('KIWOOM 의료AI에서 셀트리온 · 삼성바이오로직스 · SK바이오팜 제외', ['0007C0', '041920', '043150', '069620', '085660', '108860', '303810', '315640', '322510', '328130', '338220', '376270',
        '380550', '382150', '388870', '389030', '394800', '405100', '458870', '468530', '475960']),
    '보안': ('원본이 고른 보안 종목', ['042510', '053800', '067920', '115440', '136540', '150900', '158430', '203650', '263860', '356680', '434480', '443670',
        '456010']),
}


# ── 구성종목 ──────────────────────────────────────────────────────────────────

def stock_codes(pdf: list) -> list:
    """KRX PDF 행 → 구성 종목코드(정렬). 현금 · 선물처럼 종목이 아닌 줄은 뺀다."""
    out = set()
    for r in pdf:
        v = (r.get('COMPST_ISU_CD') or r.get('COMPST_ISU_CD2') or '').strip()
        m = re.match(r'KR7([0-9A-Z]{6})', v)
        v = m.group(1) if m else v
        if re.fullmatch(r'\d[0-9A-Z]{5}', v):
            out.add(v)
    return sorted(out)


def fetch_comp(day: str) -> tuple:
    """그날 구성종목 {업종: [코드]}, {업종: ETF 이름} — KRX(로그인). 받지 못한 업종은 빠진다."""
    from collect_active_etf import Krx
    krx = Krx()
    krx.login()
    etfs, comp, names = krx.etf_list(), {}, {}
    for name, code in THEMES:
        if name in FIXED:
            continue
        if code not in etfs:
            log.warning(f'[업종수급 34] {name} — KRX ETF 목록에 {code} 없음')
            continue
        names[name] = etfs[code]['name']
        codes = stock_codes(krx.pdf(etfs[code]['isin'], date.fromisoformat(day)))
        if codes:
            comp[name] = codes
    return comp, names


def add_comp(hist: list, day: str, codes: list) -> list:
    """구성 이력 [[날짜, [코드]], …]에 그날 구성을 더한다. 앞과 같으면 그대로 — 바뀐 날만 남긴다."""
    hist = [h for h in hist if h[0] < day]
    if codes and (not hist or hist[-1][1] != codes):
        hist.append([day, codes])
    return hist


def comp_at(hist: list, day: str) -> list:
    """그날 쓰이던 구성 — 이력의 첫날보다 앞이면 첫 구성."""
    cur = hist[0][1] if hist else []
    for d, codes in hist:
        if d > day:
            break
        cur = codes
    return cur


# ── 합계 ──────────────────────────────────────────────────────────────────────

def _load(codes: list, since: str) -> list:
    from collect_flow_empty import _thread_client

    def page(chunk):
        return fetch_all_pages(_thread_client().table('market_data')
                               .select('stock_code,base_date,price,market_cap,foreign_net_buy,institution_net_buy')
                               .in_('stock_code', chunk).gte('base_date', since).order('base_date').order('stock_code'))
    rows = []
    with ThreadPoolExecutor(3) as ex:
        for part in ex.map(page, [codes[i:i + 150] for i in range(0, len(codes), 150)]):
            rows += part
    return rows


def full_days(rows: list) -> list:
    """전 종목이 저장된 날만 — 장중에 일부 종목만 들어온 날은 합계가 업종을 대표하지 못한다."""
    n = defaultdict(int)
    for r in rows:
        if r.get('price') and r.get('market_cap'):
            n[r['base_date']] += 1
    top = max(n.values(), default=0)
    return sorted(d for d, c in n.items() if c >= top * FULL_DAY)


def aggregate(rows: list, hist: dict) -> dict:
    """market_data 행 · {업종: 구성 이력} → {업종: {날짜: [순매수(원), 수급 있는 시총, 시총]}} — 날마다 그날의 구성으로 더한다."""
    at = {(r['stock_code'], r['base_date']): r for r in rows if r.get('price') and r.get('market_cap')}
    out = {name: {} for name in hist}
    for d in full_days(rows):
        for name, h in hist.items():
            net = capf = cap = 0
            for c in comp_at(h, d):
                r = at.get((c, d))
                if not r:
                    continue
                cap += r['market_cap']
                f, i = r['foreign_net_buy'], r['institution_net_buy']
                if f is not None or i is not None:
                    net += ((f or 0) + (i or 0)) * r['price']
                    capf += r['market_cap']
            if cap:
                out[name][d] = [net, capf, cap]
    return out


# ── 저장 모양 ─────────────────────────────────────────────────────────────────

def unpack(p: dict | None) -> tuple:
    """저장된 payload → ({업종: {날짜: [순매수, 수급시총, 시총]}}, {업종: 구성 이력}, {업종: ETF 이름})."""
    days, hist, names = {}, {}, {}
    for t in (p or {}).get('themes') or []:
        cf = t.get('cf') or {}
        days[t['name']] = {d: [n * EOK, cf.get(d, c) * EOK, c * EOK]
                           for d, n, c in zip(p['dates'], t['net'], t['cap']) if n is not None and c}
        hist[t['name']], names[t['name']] = t['hist'], t.get('etf_name')
    return days, hist, names


def build(days: dict, hist: dict, etf_names: dict, stocks: dict) -> dict:
    """날짜별 합계 → 화면이 읽는 payload. stocks: {코드: (이름, 최신 시총)}."""
    from collect_flow_empty import MIN_SER, OSC_WARMUP, SPAN, _osc_window, _position, _stage
    from collect_sector_flow import _gauge, _x_series
    dates = sorted({d for v in days.values() for d in v})[-MAX_DATES:]
    if not dates:
        raise RuntimeError('업종 수급(34) — 합계할 날이 없습니다')
    old = (date.fromisoformat(dates[-1]) - timedelta(days=SYNC_DAYS + 15)).isoformat()
    themes = []
    for name, code in THEMES:
        v = days.get(name)
        if not v or dates[-1] not in v:
            log.warning(f'[업종수급 34] {name} — {dates[-1]} 합계 없음, 뺌')
            continue
        xs, osc, last = _x_series(v, dates), {}, None
        for d, _ in xs:
            run = [o for _, o in _osc_window(xs, dates[:dates.index(d) + 1])]     # 그날 원본이 보여 줄 값(최근 77거래일로 새로 계산)
            if len(run) > OSC_WARMUP:
                osc[d], last = run[-1], run
        gauge = pct = None
        if last and dates[-1] in osc:
            win = last[OSC_WARMUP:][-SPAN:]
            if len(win) >= MIN_SER:
                gauge = {**_gauge(win), **(_position(last) or {})}
                pct = round(sum(1 for o in win if o < last[-1]) / len(win) * 100, 1)
        h = hist[name]
        keep = [i for i, x in enumerate(h) if x[0] <= old]
        cur = [(c, *stocks[c]) for c in h[-1][1] if c in stocks]
        themes.append({
            'name': name, 'etf': code, 'etf_name': etf_names.get(name), 'fixed': name in FIXED, 'n': len(cur),
            'x': round(xs[-1][1], 6) if xs and xs[-1][0] == dates[-1] else None, 'pct': pct, 'gauge': gauge, 'stage': _stage(gauge),
            'stocks': [[c, n, round(cap / EOK)] for c, n, cap in sorted(cur, key=lambda s: -s[2])],
            'net': [round(v[d][0] / EOK, 2) if d in v else None for d in dates],
            'cap': [round(v[d][2] / EOK) if d in v else None for d in dates],
            'cf': {d: round(v[d][1] / EOK) for d in dates if d in v and v[d][1] != v[d][2]},
            'osc': [round(osc[d], 6) if d in osc else None for d in dates],
            'hist': h[keep[-1] if keep else 0:],
        })
    return {'asof': dates[-1], 'dates': dates, 'n': len(themes), 'themes': themes}


def _previous(sb) -> dict | None:
    r = sb.table(TABLE).select('payload').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    return r[0]['payload'] if r else None


def run(dry: bool = False, days: int = SYNC_DAYS, seed: dict | None = None) -> dict:
    sb = get_supabase_client()
    before = _previous(sb)
    past, hist, names = unpack(before)
    for name, s in (seed or {}).items():
        past[name], hist[name] = s['net'], s['hist']
    today = sb.table('fear_greed_daily').select('base_date').order('base_date', desc=True).limit(1).execute().data[0]['base_date']
    err = None
    try:
        comp, got = fetch_comp(today)
        names.update(got)
        for name, codes in comp.items():
            hist[name] = add_comp(hist.get(name, []), today, codes)
    except Exception as e:                                        # 구성은 날마다 크게 바뀌지 않는다 — 앞 구성으로 그날 값을 낸다
        comp, err = {}, e
        log.warning(f'[업종수급 34] 구성종목을 새로 받지 못해 앞 구성을 씁니다: {e}')
    if not hist:
        raise RuntimeError(f'구성종목이 없습니다: {err}')
    for name, (label, codes) in FIXED.items():
        names[name], hist[name] = label, add_comp(hist.get(name, []), today, codes)
    since = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    codes = sorted({c for h in hist.values() for _, cs in h for c in cs})
    rows = _load(codes, since)
    fresh = aggregate(rows, hist)
    merged = {name: {**past.get(name, {}), **fresh[name]} for name in hist}
    last = max(r['base_date'] for r in rows)
    info = {r['code']: r['name'] for r in fetch_all_pages(sb.table('companies').select('code,name').order('code'))}
    stocks = {r['stock_code']: (info.get(r['stock_code'], r['stock_code']), r['market_cap'])
              for r in rows if r['base_date'] == last and r.get('market_cap')}
    p = build(merged, hist, names, stocks)
    comp_day = p['comp_day'] = today if comp else (before or {}).get('comp_day')
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': p['asof'], 'payload': p,
                                'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (date.fromisoformat(p['asof']) - timedelta(days=KEEP_DAYS)).isoformat())
    top = sorted((t for t in p['themes'] if t['osc'][-1] is not None), key=lambda t: -t['osc'][-1])
    log.info(f"[업종수급 34] {'dry-run ' if dry else ''}{p['asof']} · 업종 {p['n']} · {len(p['dates'])}일 · 구성 {comp_day}"
             + (f" · 가장 높음 {top[0]['name']} {top[0]['osc'][-1]:+.4f}% · 가장 낮음 {top[-1]['name']} {top[-1]['osc'][-1]:+.4f}%" if top else ''))
    if err and (not comp_day or (date.fromisoformat(today) - date.fromisoformat(comp_day)).days > STALE_DAYS):
        raise RuntimeError(f'구성종목을 {comp_day} 뒤로 받지 못했습니다: {err}')
    return {'date': p['asof'], 'n': p['n'], 'payload': p}


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s - %(message)s')
    for _n in ('httpx', 'httpcore', 'urllib3'):
        logging.getLogger(_n).setLevel(logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--days', type=int, default=SYNC_DAYS, help='market_data로 다시 더할 범위(달력일)')
    ap.add_argument('--seed', help='앞 이력 JSON')
    ap.add_argument('--dump', help='계산 결과를 이 경로에 JSON으로 저장')
    a = ap.parse_args()
    seed = None
    if a.seed:
        with open(a.seed, encoding='utf-8') as fh:
            seed = json.load(fh)
    r = run(dry=a.dry, days=a.days, seed=seed)
    if a.dump:
        with open(a.dump, 'w', encoding='utf-8') as fh:
            json.dump(r['payload'], fh, ensure_ascii=False)
    print({k: v for k, v in r.items() if k != 'payload'})
