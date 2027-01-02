"""
stage_sheet.py
──────────────
실적 국면 한 종목 화면의 재료 — 원본 「확정실적 분석」의 '확정실적그래프' · '실적확인' 시트 (2027-01-02)

earnings_stage.py가 만든 분기 이력에 그 두 시트가 쓰는 칸을 붙인다. 국면 계산은 건드리지 않는다.
  np   순이익(지배주주, 억원) — '실적확인' 6행
  px   '확정실적그래프' 7행의 수정주가. 원본 '주가' 시트는 분기 칸과 날짜 칸이 어긋나 있어 분기 뒤 두 번째 날짜를 집는다 — 그대로 옮김:
       1분기 → 그해 8월 말 · 2분기 → 그해 11월 말 · 3분기 → 이듬해 4월 5일 · 4분기 → 이듬해 5월 말
  px2  '실적확인' 18행의 수정주가. '수정주가' 시트는 반대로 앞으로 어긋나 있다 — 그대로 옮김:
       1분기 → 앞 해 11월 말 · 2분기 → 그해 2월 말 · 3분기 → 그해 5월 말 · 4분기 → 그해 8월 말
       둘 다 그 날짜가 아직 안 왔으면 최근 종가(원본의 'CPD-1TD' 칸). 주말 · 휴일이면 그 앞 거래일.
  2020년까지의 분기(매출 · 영업이익 · 증가율, 국면 없음) — 원본은 2015년 3분기부터, 우리는 지난 보고서를 읽어 둔 2017년부터
  est  다음 분기 추정치 한 칸(네이버 증권에 전망이 있는 종목만). 원본의 추정 칸은 DataGuide 유료 자료로 다섯 분기다.

재료: 서버 data/fin_hist.db — val(지난 손익, collect_fin_hist.py) · px(kind 'se' 월말 수정 종가 · 'sa' 4월 5일 수정 종가 · 'nq' 다음 분기 전망).
  월말 주가는 KIS 월봉 한두 번, 4월 5일은 해마다 일봉 한 번. 한 번 받은 뒤에는 80일마다 월봉만 다시 보고, 액면분할 등으로
  지난 값이 바뀌었으면(또는 주식수가 2% 넘게 바뀌면) 4월 5일 값까지 다시 받는다. 매일 01:00 전 종목 표 잡 뒤에 돈다.

실행: python3 stage_sheet.py [--limit 종목수]     # 주가 채우기
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from dotenv import load_dotenv

load_dotenv('/home/kjhofone/.env')

from logger_config import get_logger

log = get_logger(__name__)

FIRST = 2017                                       # 지난 손익이 시작하는 해
DAYS = {1: (0, 8), 2: (0, 11), 3: (1, 4), 4: (1, 5)}            # 분기 → (해 더하기, 달) — '확정실적그래프'. 4월은 5일, 나머지는 말일
DAYS2 = {1: (-1, 11), 2: (0, 2), 3: (0, 5), 4: (0, 8)}          # '실적확인'


def price_on(y, q, table, eom, apr, last, today):
    """그 분기 칸이 집는 수정주가. 날짜가 아직 안 왔으면 최근 종가, 상장 전이라 없으면 None."""
    dy, m = table[q]
    y += dy
    if (y, m) >= (today.year, today.month) and not (m == 4 and (y, m) == (today.year, today.month) and today.day > 5):
        return last
    return apr.get(str(y)) if m == 4 else eom.get(f'{y}{m:02d}')


def _prev(y, q, n=4):
    t = y * 4 + q - 1 - n
    return t // 4, t % 4 + 1


def extend(history, val, px, last, today) -> list:
    """history(earnings_stage.build_record) → 앞 분기 · 순이익 · 주가 · 추정 칸을 붙인 새 목록.
    val {(y, q, span, src): (매출, 영업이익, 순이익, …)} 원, px {'se','sa','nq'}, last 최근 종가."""
    from collect_all_stocks import quarter_of
    from earnings_stage import yoy
    if not history:
        return history
    eok = lambda v: None if v is None else round(v / 1e8, 2)
    key = lambda h: (int(h['p'][:4]), int(h['p'][5]))
    have = {key(h): h for h in history}
    first, end = min(have), max(have)
    out, t = [], (FIRST, 1)
    while t <= end:
        h = dict(have.get(t) or {})
        if not h and t < first:
            rev, op = eok(quarter_of(val, *t, 0)), eok(quarter_of(val, *t, 1))
            if rev is not None or op is not None:
                h = {'p': f'{t[0]}Q{t[1]}', 'rev': rev, 'op': op}
        if h:
            h['np'] = eok(quarter_of(val, *t, 2))
            h['px'] = price_on(*t, DAYS, px.get('se') or {}, px.get('sa') or {}, last, today)
            h['px2'] = price_on(*t, DAYS2, px.get('se') or {}, px.get('sa') or {}, last, today)
            out.append(h)
        t = (t[0] + 1, 1) if t[1] == 4 else (t[0], t[1] + 1)
    at = {key(h): h for h in out}
    nq = px.get('nq') or {}
    nx = _prev(*end, -1)
    if nq.get('key') == f'{nx[0]}{nx[1] * 3:02d}' and any(v is not None for v in nq['v']):
        rev, op, np_ = nq['v']
        e = {'p': f'{nx[0]}Q{nx[1]}', 'rev': rev, 'op': op, 'np': np_, 'px': None, 'est': 1,
             'px2': price_on(*nx, DAYS2, px.get('se') or {}, px.get('sa') or {}, last, today)}
        out.append(e)
        at[nx] = e
    for k, h in at.items():                       # 앞 해 값이 새로 생긴 분기의 증가율
        was = at.get(_prev(*k))
        if not was:
            continue
        for g, v in (('sg', 'rev'), ('og', 'op')):
            if h.get(g) is None:
                r = yoy(h.get(v), was.get(v))
                h[g] = None if r is None else round(r, 2)
        if h.get('sp') is None and h.get('sg') is not None and h.get('og') is not None:
            h['sp'] = round(h['sg'] - h['og'], 2)
    return out


def add(records, sb, db, today=None) -> int:
    """계산한 행들의 history를 바꿔 끼운다. 종목 하나가 잘못돼도 나머지는 그대로 간다."""
    from db_utils import fetch_all_pages
    from market_close import latest_full_day
    today = today or date.today()
    last = {r['stock_code']: r['price'] for r in fetch_all_pages(
        sb.table('market_data').select('stock_code,price').eq('base_date', latest_full_day(sb)[0]).order('stock_code'))}
    n = 0
    for r in records:
        c = r['stock_code']
        try:
            val = {(y, q, sp, s): x for y, q, sp, s, *x in db.execute('select y, q, span, src, rev, op, ni, eq, eps from val where code = ?', (c,))}
            px = {k: json.loads(b) for k, b in db.execute("select kind, body from px where code = ? and kind in ('se', 'sa', 'nq')", (c,))}
            r['history'] = extend(r['history'], val, px, last.get(c), today)
            n += 1
        except Exception as e:
            log.warning(f'[실적국면] {c} 지난 분기 · 주가를 붙이지 못함: {e}')
    return n


# ── 주가 받기 ───────────────────────────────────────────────────────────
def _eom(bars, code, today) -> dict:
    """{YYYYMM: 월말 수정 종가} — 끝난 달만."""
    got = {}
    for a, b in ((f'{FIRST}0201', '20211231'), ('20220101', f'{today:%Y%m%d}')):
        for d, v in bars(code, a, b, 'M', True):
            got[d[:6]] = v
    return {m: v for m, v in sorted(got.items()) if m < f'{today:%Y%m}' and m[4:] in ('02', '05', '08', '11')}


def _apr(bars, code, years) -> dict:
    out = {}
    for y in years:
        b = bars(code, f'{y}0320', f'{y}0405', 'D', True)
        if b:
            out[str(y)] = max(b)[1]
    return out


def one(code, old, whole, today, bars):
    """한 종목 → {'se':…, 'sa':…}. 지난 월말 값이 그대로면 4월 5일 값은 새 해만 더 받는다."""
    se, was, sa = _eom(bars, code, today), old.get('se') or {}, dict(old.get('sa') or {})
    first = min((int(m[:4]) for m in se), default=today.year)          # 상장 전 해는 부르지 않는다
    years = [y for y in range(max(FIRST + 1, first), today.year + 1) if date(y, 4, 5) < today]
    same = all(se.get(m) == v for m, v in was.items())
    if whole or not same or not was:
        sa = {}
    sa.update(_apr(bars, code, [y for y in years if str(y) not in sa]))
    return {'se': se, 'sa': sa}


def refresh(db, shares, today=None, limit=None, workers=4, bars=None) -> tuple:
    """새 종목 · 80일이 지난 종목 · 주식수가 바뀐 종목 · 4월 6일 뒤 새 해 값이 없는 종목. (받음, 실패)"""
    if bars is None:
        from collect_all_stocks import _bars as bars
    today = today or date.today()
    db.execute('create table if not exists px(code text, kind text, body text, sh real, at text, primary key(code, kind))')
    have = {(c, k): (b, sh, at) for c, k, b, sh, at in db.execute("select code, kind, body, sh, at from px where kind in ('se', 'sa')")}
    jobs = []
    for i, (c, sh) in enumerate(shares.items()):
        h = have.get((c, 'se'))
        split = bool(h and h[1] and sh and abs(sh / h[1] - 1) > .02)
        new_year = bool(h) and today > date(today.year, 4, 5) and (c, 'sa') in have and str(today.year) not in have[(c, 'sa')][0]
        if not h or split or new_year or (today - date.fromisoformat(h[2])).days > 80 + i % 20:
            jobs.append((c, {k: json.loads(have[(c, k)][0]) for k in ('se', 'sa') if (c, k) in have}, split))
    jobs = jobs[:limit]

    def go(j):
        try:
            return j[0], one(*j, today, bars)
        except Exception as e:
            return j[0], e

    n = bad = 0
    with ThreadPoolExecutor(workers) as ex:
        for k in range(0, len(jobs), 60):
            part = list(ex.map(go, jobs[k:k + 60]))
            good = [(c, kind, json.dumps(v), shares.get(c), str(today)) for c, got in part if not isinstance(got, Exception) for kind, v in got.items()]
            n, bad = n + len(good) // 2, bad + sum(isinstance(g, Exception) for _, g in part)
            with db:
                db.executemany('insert or replace into px values(?,?,?,?,?)', good)
    log.info(f'[실적국면] 분기 주가 새로 받음 {n}종목 · 실패 {bad} · 남은 것 없음' if not limit else f'[실적국면] 분기 주가 {n}종목 · 실패 {bad}')
    return n, bad


def run(limit=None) -> tuple:
    import collect_fin_hist
    from db_client import get_supabase_client
    from db_utils import fetch_all_pages
    from market_close import latest_full_day
    sb = get_supabase_client()
    codes = {r['stock_code'] for r in fetch_all_pages(sb.table('earnings_stage').select('stock_code').order('stock_code'))}
    rows = fetch_all_pages(sb.table('market_data').select('stock_code,price,listing_shares').eq('base_date', latest_full_day(sb)[0]).order('stock_code'))
    rows.sort(key=lambda r: -((r['price'] or 0) * (r['listing_shares'] or 0)))
    db = collect_fin_hist.open_db()
    try:
        return refresh(db, {r['stock_code']: r['listing_shares'] for r in rows if r['stock_code'] in codes}, limit=limit)
    finally:
        db.close()


if __name__ == '__main__':
    print(run(int(sys.argv[sys.argv.index('--limit') + 1]) if '--limit' in sys.argv else None))
