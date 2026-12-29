"""투자노트 — 미국 주식 · IRP 표의 시세와 기준가 기록 (12-29)

[원본] 태린이아빠 「포트폴리오 관리샘플」의 '미장' · 'IRP' 시트. 기준가 = 순자산 ÷ 원본좌수 × 1000.
  원본은 미국 현재가를 손으로 적고, IRP는 ETF 목록 시트에서 이름 · 현재가 · 시가총액을 찾아 온다. 여기서는 둘 다 자동으로 채운다.
  순자산 = Σ(현보유 × 종가) + 현금, 좌수 = Σ note_flows.units — 국내 표와 같은 규칙(10-04 사용자 결정).

두 가지를 한다
  lists(book)  종목을 고를 때 쓰는 목록 → market_snapshot(kind = 'us_list' · 'kr_etf_list'), 마지막 하루만 둔다
               KIS 종목 마스터(로그인 없는 공개 파일) — 미국은 나스닥 · 뉴욕 · 아멕스 약 13,000종목의 한글 이름과 전날 종가
  nav(book)    표에 있는 종목의 종가와 그날 기준가 → note_nav (수량이 없는 종목의 종가도 넣는다 — 편입가능 수량을 셈해야 하므로)
               미국 = 야후 종가(못 받으면 목록의 값) · IRP = KIS 현재가(장 마감 뒤라 종가)

실행:  python3 collect_note_books.py us|irp [--dry]
"""
import sys
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv()

import kis_master
from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)
TABLE = 'market_snapshot'
LIST = {'us': 'us_list', 'irp': 'kr_etf_list'}


def yahoo(code: str) -> str:
    """KIS 표기 → 야후 표기 (BRK/B → BRK-B)."""
    return code.replace('/', '-')


def us_asof(rows: list, flow: dict | None) -> str | None:
    """미국 목록의 값이 어느 날 종가인지 — 파일에 날짜가 없어 '미국 가격 압력'의 종가와 견준다. 열에 아홉이 같아야 그날로 본다."""
    if not flow:
        return None
    px = {r[0]: r[2] for r in rows}
    pair = [(px[i['t']], i['c']) for i in flow.get('items', []) if px.get(i['t']) and i.get('c') and i.get('d') == flow.get('asof')]
    same = sum(abs(a - b) <= max(.006, b * .0001) for a, b in pair)
    return flow['asof'] if len(pair) >= 100 and same / len(pair) >= .9 else None


def compute(items: list, close: dict, cash: float, units: float) -> dict:
    """원본 식 — 주식평가액 = Σ(현보유 × 현재가), 기준가 = 순자산 ÷ 좌수 × 1000."""
    stock = sum(float(i['quantity'] or 0) * close[i['code']] for i in items if i['code'] in close)
    nav = stock + cash
    return {'stock_value': round(stock, 2), 'cash': round(cash, 2), 'nav': round(nav, 2), 'units': units,
            'price': round(nav / units * 1000, 4) if units > 0 else None,
            'detail': {i['code']: [float(i['quantity'] or 0), close.get(i['code'])] for i in items}}


def lists(sb, book: str, dry: bool = False) -> dict:
    kind = LIST[book]
    old = sb.table(TABLE).select('base_date,payload->asof,payload->n').eq('kind', kind).order('base_date', desc=True).limit(1).execute().data
    if book == 'us':
        rows = kis_master.load_us()
        flow = sb.table(TABLE).select('payload->asof,payload->items').eq('kind', 'us_flow').order('base_date', desc=True).limit(1).execute().data
        asof = us_asof(rows, flow[0] if flow else None)
    else:
        rows = [[c, r.name, r.price, round(r.price * r.shares / 1e8, 2) if r.price else None] for c, r in sorted(kis_master.etfs().items())]
        asof = None                                             # 다음 거래일 기준가 = 마지막 종가
    day = (datetime.now(timezone.utc) + timedelta(hours=9)).date().isoformat()
    p = {'asof': asof, 'n': len(rows), 'rows': rows}
    if not dry and not (book == 'us' and asof and old and old[0]['asof'] == asof and old[0]['n'] == len(rows)):
        sb.table(TABLE).upsert({'kind': kind, 'base_date': day, 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, kind, day)
    log.info(f"[투자노트] {kind} {len(rows)}종목 · 종가 날짜 {asof or '—'}{' (dry-run)' if dry else ''}")
    return p


def ready(sb) -> bool:
    try:
        for t in ('note_items', 'note_flows', 'note_cash', 'note_nav'):
            sb.table(t).select('book').limit(1).execute()
        return True
    except Exception as e:
        if 'PGRST205' in str(e) or '42P01' in str(e):          # 표가 없음 — sql/note_books.sql 실행 전
            return False
        raise


def us_close(codes: list, listed: dict) -> tuple:
    """(날짜, {종목: 종가}) — 야후 종가(배당을 빼지 않은 값). 한 종목이라도 못 받으면 그 종목만 목록의 값."""
    from collect_market_check import fetch
    names = {yahoo(c): c for c in codes}
    d = fetch(sorted({*names, 'SPY'}), (date.today() - timedelta(days=12)).isoformat(), adjusted=False)
    day, got = d['SPY'].dropna().index[-1], {}
    for y, c in names.items():
        s = d[y].dropna() if y in d else []
        if len(s) and (day - s.index[-1]).days <= 5:
            got[c] = round(float(s.iloc[-1]), 4)
        elif listed.get(c):
            got[c] = listed[c]
        else:
            log.warning(f'[투자노트] 미국 {c} 가격 없음 — 평가액에서 빠짐')
    return day.strftime('%Y-%m-%d'), got


def irp_close(sb, codes: list) -> tuple:
    from collect_portfolio_nav import _kis_close
    last = sb.table('market_data').select('base_date').order('base_date', desc=True).limit(1).execute().data
    got = {}
    for c in codes:
        p = _kis_close(c)
        if p:
            got[c] = p
        else:
            log.warning(f'[투자노트] IRP {c} 가격 없음 — 평가액에서 빠짐')
    return last[0]['base_date'], got


def nav(sb, book: str, listed: list, dry: bool = False) -> dict:
    items = fetch_all_pages(sb.table('note_items').select('code,quantity').eq('book', book).eq('closed', False).order('id'))
    if not items:
        return {}
    codes = [i['code'] for i in items]
    day, close = us_close(codes, {r[0]: r[2] for r in listed}) if book == 'us' else irp_close(sb, codes)
    c = sb.table('note_cash').select('cash').eq('book', book).limit(1).execute().data
    units = sum(float(f['units'] or 0) for f in fetch_all_pages(sb.table('note_flows').select('units').eq('book', book).order('id')))
    p = compute(items, close, float(c[0]['cash'] or 0) if c else 0.0, units)
    if not dry:
        sb.table('note_nav').upsert({'book': book, 'base_date': day, **p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                                    on_conflict='book,base_date', returning='minimal').execute()
    log.info(f"[투자노트] {book} {day} {len(close)}/{len(codes)}종목 가격 · 기준가 {'기록' if p['price'] else '없음(입금 기록 전)'}")
    return {'date': day, 'n': len(close)}


def run(book: str, dry: bool = False) -> dict:
    sb = get_supabase_client()
    p = lists(sb, book, dry)
    if not ready(sb):
        log.info('[투자노트] sql/note_books.sql 실행 전 — 종목 목록만 저장')
        return {'n': p['n']}
    return {'n': p['n'], **nav(sb, book, p['rows'], dry)}


if __name__ == '__main__':
    print(run('irp' if 'irp' in sys.argv else 'us', dry='--dry' in sys.argv))
