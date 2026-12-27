"""업종지수 수급 오실레이터 — 원본 「외국인기관수급오실레이터 (업종)」 시트의 업종지수 68개와 코스피 · 코스닥 (2026-12-27).

원본의 식
  시기외 = 5일 누적 (외국인+기관) 순매수대금 ÷ 시가총액
  오실   = MACD(EMA 2/13 − EMA 2/27) − 시그널(EMA 2/10), EMA는 첫 값에서 시작, 최근 77거래일
  그래프뽑기 = 기간 안 분위수(상위10·25·평균·하위25·하위10)로 현재 위치를 본다
식은 종목 수급 오실레이터(collect_flow_empty)와 같은 함수(_osc_window·_position·_stage)를 쓴다 — 상수를 바꾸면 종목 · 업종이 함께 바뀐다.

[무엇을 더하나] 원본은 DataGuide의 지수 수급 · 시가총액을 읽는다. 우리는 그날 그 지수에 든 종목의 (주식 수 × 종가)를 더한다
  — 원본의 종목 순매수도 주식 수 × 종가다(9월 4,000칸 중 3,963칸이 1백만원 안에서 같음). 구성종목 · 스팩 · 리츠는 장부(original_basis)에서 읽는다.
  지난 날은 그날의 구성종목으로 더한다. 34개 세부 업종(collect_sector_theme)은 한 목록을 온 기간에 쓴다 — 두 원본의 방식이 다르다.

[저장] market_snapshot kind='sector_index', base_date = 마지막 거래일. 모양은 세부 업종(sector_theme)과 같다(화면이 같은 함수로 그림).
  날짜별 합계가 들어 있어 최근 SYNC_DAYS일만 다시 더하고 그 앞은 앞 회차 것을 잇는다. 지난 줄은 KEEP_DAYS일 남긴다.

[지난 이야기] 2026-12-27까지는 WICS 중분류 28개 × 시장으로 계산해 sector_flow_daily · sector_flow_osc 표에 썼다.
  원본과 묶음이 달라(28개 중 13개만 겹침) 그만뒀다. 두 표는 더 쓰지도 읽지도 않는다.

실행: 매일 18:50 잡(수급 정산 · 주도 업종 뒤) run() / 손으로 python3 collect_sector_flow.py [--dry] [--days 달력일]
"""
import argparse
import logging
import statistics
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot

log = logging.getLogger(__name__)

TABLE, KIND = 'market_snapshot', 'sector_index'
KEEP_DAYS = 20        # 저장 줄 보존(달력일)
SYNC_DAYS = 45        # market_data로 다시 더하는 범위(달력일) — 수급 정산(30거래일)을 덮는다
MIN_COVER = 0.9       # 그날 업종 시가총액 중 수급이 있는 비중이 이보다 작으면 그날은 뺀다
FULL_DAY = 0.9        # market_data 한 날의 행 수가 최대의 이 비율 이상이어야 전종목 날로 본다
STOCKS = 40           # 화면에 보일 구성종목 수(시가총액 큰 차례)
EOK = 10 ** 8


# ── 식 — 세부 업종(collect_sector_theme)도 함께 쓴다 ─────────────────────────

def _x_series(days: dict, dates: list) -> list:
    """5일 비율 x(d) = Σ(d-4..d) 순매수 금액 ÷ 그날 수급 있는 시가총액 × 100(%) — 5일 모두 유효해야."""
    from collect_flow_empty import OSC_N
    ok = {d for d, (net, capf, cap) in days.items() if cap and capf / cap >= MIN_COVER}
    out = []
    for i in range(OSC_N - 1, len(dates)):
        win = dates[i - OSC_N + 1:i + 1]
        if all(d in ok for d in win):
            out.append((dates[i], sum(days[d][0] for d in win) / days[dates[i]][1] * 100))
    return out


def _gauge(vals: list) -> dict:
    """수급 칸 — collect_flow_empty._stat과 같은 분위수(Excel PERCENTILE.INC)."""
    q10 = statistics.quantiles(vals, n=10, method='inclusive')
    q4 = statistics.quantiles(vals, n=4, method='inclusive')
    cur = vals[-1]
    return {'lv': [round(v, 6) for v in (q10[8], q4[2], statistics.fmean(vals), q4[0], q10[0])],
            'cur': round(cur, 6), 'prev': round(vals[-2], 6)}


def series(v: dict, dates: list) -> dict:
    """한 묶음의 날짜별 합계 {날짜: [순매수(원), 수급 있는 시총, 시총]} → 화면이 읽는 칸(x·pct·gauge·stage·net·cap·cf·osc)."""
    from collect_flow_empty import MIN_SER, OSC_WARMUP, SPAN, _osc_window, _position, _stage
    xs, osc, last = _x_series(v, dates), {}, None
    at = {d: i for i, d in enumerate(dates)}
    for d, _ in xs:
        run = [o for _, o in _osc_window(xs, dates[:at[d] + 1])]     # 그날 원본이 보여 줄 값(최근 77거래일로 새로 계산)
        if len(run) > OSC_WARMUP:
            osc[d], last = run[-1], run
    gauge = pct = None
    if last and dates[-1] in osc:
        win = last[OSC_WARMUP:][-SPAN:]
        if len(win) >= MIN_SER:
            gauge = {**_gauge(win), **(_position(last) or {})}
            pct = round(sum(1 for o in win if o < last[-1]) / len(win) * 100, 1)
    return {'x': round(xs[-1][1], 6) if xs and xs[-1][0] == dates[-1] else None, 'pct': pct, 'gauge': gauge, 'stage': _stage(gauge),
            'net': [round(v[d][0] / EOK, 2) if d in v else None for d in dates],
            'cap': [round(v[d][2] / EOK) if d in v else None for d in dates],
            'cf': {d: round(v[d][1] / EOK) for d in dates if d in v and v[d][1] != v[d][2]},
            'osc': [round(osc[d], 6) if d in osc else None for d in dates]}


# ── 합계 ──────────────────────────────────────────────────────────────────────

def add_up(sums: dict, rows, inside: dict):
    """market_data 모양의 행을 {지수: {날짜: [순매수, 수급 있는 시총, 시총]}}에 더한다. inside {날짜: {코드: (지수, …)}}"""
    for r in rows:
        px, cap = r.get('price'), r.get('market_cap')
        if not px or not cap:
            continue
        f, i = r.get('foreign_net_buy'), r.get('institution_net_buy')
        net = None if f is None and i is None else ((f or 0) + (i or 0)) * px
        for k in (inside.get(r['base_date']) or {}).get(r['stock_code'], ()):
            a = sums[k][r['base_date']]
            a[2] += cap
            if net is not None:
                a[0] += net
                a[1] += cap


def _inside(basis, days: list, small: dict, market: dict) -> dict:
    """날짜마다 {코드: (그 종목이 든 지수, …)} — 목록이 앞날과 같으면 다시 만들지 않고 함께 쓴다."""
    import original_basis as ob
    market = {**market, **{c: v[2] for c, v in basis.names.items()}}
    out, made = {}, {}
    for d in days:
        row = basis.list_of(d) or {}
        key = repr([row.get('wi'), row.get('etf')])
        if key not in made:
            by = defaultdict(list)
            for k, codes in ob.members(row, small, market, basis.kinds).items():
                for c in codes:
                    by[c].append(k)
            made[key] = {c: tuple(ks) for c, ks in by.items()}
        out[d] = made[key]
    return out


def _sum_market(codes: list, since: str, inside: dict) -> tuple:
    """market_data를 200종목씩 읽어 바로 더한다 → (합계, {날짜: 시세가 있는 종목 수}). 8만여 행을 한꺼번에 들고 있지 않는다."""
    from collect_flow_empty import _thread_client

    def page(chunk):
        part = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
        rows = fetch_all_pages(
            _thread_client().table('market_data')
              .select('stock_code,base_date,price,market_cap,foreign_net_buy,institution_net_buy')
              .in_('stock_code', chunk).gte('base_date', since).order('stock_code').order('base_date'))
        add_up(part, rows, inside)
        return part, Counter(r['base_date'] for r in rows if r['price'] and r['market_cap'])
    sums, seen = defaultdict(lambda: defaultdict(lambda: [0, 0, 0])), Counter()
    with ThreadPoolExecutor(4) as ex:
        for part, n in ex.map(page, [codes[i:i + 200] for i in range(0, len(codes), 200)]):
            seen.update(n)
            for k, v in part.items():
                for d, a in v.items():
                    b = sums[k][d]
                    b[0], b[1], b[2] = b[0] + a[0], b[1] + a[1], b[2] + a[2]
    return sums, seen


def full_days(seen: dict) -> list:
    """전 종목이 저장된 거래일(오름차순) — 장중에 일부만 들어온 날은 합계가 업종을 대표하지 못한다."""
    top = max(seen.values(), default=0)
    return sorted(d for d, n in seen.items() if n >= top * FULL_DAY)


# ── 저장 모양 ─────────────────────────────────────────────────────────────────

def unpack(p: dict | None) -> dict:
    """저장된 payload → {지수: {날짜: [순매수, 수급 있는 시총, 시총]}}"""
    return {t['etf']: {d: [n * EOK, (t.get('cf') or {}).get(d, c) * EOK, c * EOK]
                       for d, n, c in zip(p['dates'], t['net'], t['cap']) if n is not None and c}
            for t in (p or {}).get('themes') or []}


def build(sums: dict, stocks: dict) -> dict:
    """{지수: {날짜: 합계}} · {지수: [(코드, 이름, 시총)]} → payload. 마지막 날 합계가 없는 지수는 뺀다."""
    import original_basis as ob
    from collect_sector_theme import MAX_DATES
    dates = sorted({d for v in sums.values() for d in v})[-MAX_DATES:]
    if not dates:
        raise RuntimeError('업종지수 수급 — 합계할 날이 없습니다')
    themes = []
    for code, name, *_ in ob.INDEXES:
        v = sums.get(code)
        if not v or dates[-1] not in v:
            log.warning(f'[업종지수] {code} {name} — {dates[-1]} 합계 없음, 뺌')
            continue
        cur = sorted(stocks.get(code) or [], key=lambda s: (-s[2], s[0]))
        themes.append({'name': name, 'etf': code, 'etf_name': ob.index_source(code), 'fixed': False, 'n': len(cur),
                       'stocks': [[c, n, round(cap / EOK)] for c, n, cap in cur[:STOCKS]], **series(v, dates)})
    return {'asof': dates[-1], 'dates': dates, 'n': len(themes), 'themes': themes}


def compute(sb, days: int = SYNC_DAYS) -> dict:
    """최근 days일을 다시 더하고 그 앞은 저장된 것을 이어 payload를 만든다(쓰지 않음)."""
    import original_basis as ob
    before = sb.table(TABLE).select('payload').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    since = (date.today() - timedelta(days=days)).isoformat()
    basis = ob.load(sb, since)
    if not basis.lists:
        raise RuntimeError('원본 기준 장부가 비어 있습니다 — collect_leading이 먼저 돌아야 합니다')
    newest = sb.table('market_data').select('base_date').order('base_date', desc=True).limit(1).execute().data[0]['base_date']
    if newest not in basis.lists:
        log.warning(f'[업종지수] 장부에 {newest} 줄이 없어 앞날 구성종목으로 계산합니다')
    # 상장이 없어진 회사도 넣는다 — 지난 날에는 그 지수에 들어 있었고, 자료가 없는 날은 저절로 빠진다
    comp = [c for c in fetch_all_pages(sb.table('companies').select('code,name,market,wics_code').order('code')) if c['code'] not in basis.names]
    small = {c['code']: c['wics_code'] for c in comp if c.get('wics_code')}
    market = {c['code']: c['market'] for c in comp}
    inside = _inside(basis, sorted({*basis.lists, newest}), small, market)
    sums, seen = _sum_market(sorted(market), since, inside)
    full = [d for d in full_days(seen) if d in inside]
    add_up(sums, basis.market_rows(full), inside)

    merged = unpack(before[0]['payload'] if before else None)
    for k, v in sums.items():
        merged.setdefault(k, {}).update({d: a for d, a in v.items() if d in full})
    last, names = full[-1], {**{c['code']: c['name'] for c in comp}, **{c: v[0] for c, v in basis.names.items()}}
    caps = {r['stock_code']: r['market_cap'] for r in fetch_all_pages(
        sb.table('market_data').select('stock_code,market_cap').eq('base_date', last).order('stock_code')) if r.get('market_cap')}
    caps.update({c: v[1] for c, v in (basis.rows.get(last) or {}).items() if v[1]})
    stocks = defaultdict(list)
    for c, ks in inside[last].items():
        if c in caps:
            for k in ks:
                stocks[k].append((c, names.get(c, c), caps[c]))
    p = build(merged, stocks)
    p['comp_day'] = (basis.list_of(last) or {}).get('from')
    for t in p['themes']:                         # 앱에 종목 화면이 없는 스팩 · 리츠는 끝에 1 — 화면이 누르는 단추로 그리지 않는다
        t['stocks'] = [x + [1] if x[0] in basis.names else x for x in t['stocks']]
    return p


def run(dry: bool = False, days: int = SYNC_DAYS) -> int:
    """매일 — 수급 정산과 장부 맞추기(collect_leading) 뒤. 저장한 묶음 수를 돌려준다."""
    sb = get_supabase_client()
    p = compute(sb, days)
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': p['asof'], 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (date.fromisoformat(p['asof']) - timedelta(days=KEEP_DAYS)).isoformat())
    top = sorted((t for t in p['themes'] if t['osc'][-1] is not None), key=lambda t: -t['osc'][-1])
    log.info(f"[업종지수] {'dry-run ' if dry else ''}{p['asof']} · 묶음 {p['n']} · {len(p['dates'])}일 · 구성종목 {p['comp_day']}"
             + (f" · 가장 높음 {top[0]['name']} {top[0]['osc'][-1]:+.4f}% · 가장 낮음 {top[-1]['name']} {top[-1]['osc'][-1]:+.4f}%" if top else ''))
    return p['n']


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s - %(message)s')
    for _n in ('httpx', 'httpcore', 'hpack', 'urllib3'):
        logging.getLogger(_n).setLevel(logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--days', type=int, default=SYNC_DAYS, help='market_data로 다시 더할 범위(달력일)')
    a = ap.parse_args()
    print(f'완료: 묶음 {run(dry=a.dry, days=a.days)}개')
