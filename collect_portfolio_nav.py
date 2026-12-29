"""
collect_portfolio_nav.py
────────────────────────
투자노트 국내 표의 시세 없는 종목(헤지 ETF 등) 현재가 → portfolio_nav.detail  (평일 16:30)

[원본] 태린이아빠 「포트폴리오 관리샘플」 국장 시트 — 원본좌수와 순자산은 사람이 적고, 기준가 = 순자산 ÷ 좌수 × 1000은 화면이 센다.
  🔴 12-29 사용자 결정 "똑같이 바꾸기": 순자산 · 현금 · 좌수 · 기준가를 여기서 자동으로 만들어 적지 말 것(10-04 방식은 끝).
  상장 종목 현재가는 화면이 market_data에서 읽는다. 거기 없는 종목(원본 11~13행의 헤지 ETF 셋과 표에 넣은 다른 ETF)만
  KIS 현재가(장 마감 뒤라 종가)로 받아 detail = {코드: [현보유, 종가]}로 남긴다.

실행:  python3 collect_portfolio_nav.py
"""
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv()

from logger_config import get_logger
from db_client import get_supabase_client
from db_utils import fetch_all_pages

log = get_logger(__name__)


def _kis_close(code: str):
    from managers import kis_auth
    d = kis_auth.call_api(tr_id='FHKST01010100', path='quotations/inquire-price', code=code)
    try:
        p = float(((d or {}).get('output') or {}).get('stck_prpr') or 0)
    except ValueError:
        p = 0
    return p or None


HEDGE = ('251340', '114800', '494310')     # 원본 11~13행 — 화면 js/watchlist.js WL_HEDGE와 같게


def run() -> dict:
    sb = get_supabase_client()
    latest = sb.table('market_data').select('base_date').order('base_date', desc=True).limit(1).execute().data
    day = latest[0]['base_date'] if latest else (datetime.now(timezone.utc) + timedelta(hours=9)).date().isoformat()
    qty = {c: 0 for c in HEDGE}
    for r in fetch_all_pages(sb.table('watchlist').select('stock_code,quantity').order('id')):
        qty[r['stock_code']] = qty.get(r['stock_code'], 0) + int(r.get('quantity') or 0)
    codes = sorted(qty)
    have = {r['stock_code'] for r in sb.table('market_data').select('stock_code,price').eq('base_date', day).in_('stock_code', codes).execute().data
            if r.get('price')}
    detail = {}
    for c in codes:
        if c in have:
            continue
        p = _kis_close(c)
        if p:
            detail[c] = [qty[c], p]
        else:
            log.warning(f'[투자노트] {c} 가격 없음 — 화면은 앞날 값을 씁니다')
    if not detail:                         # 하나도 못 받은 날은 적지 않는다 — 화면이 앞날 줄을 읽게
        return {'date': day, 'prices': 0}
    sb.table('portfolio_nav').upsert({'base_date': day, 'detail': detail, 'updated_at': datetime.now(timezone.utc).isoformat()},
                                     on_conflict='base_date').execute()
    log.info(f'[투자노트] {day} 시세 없는 종목 현재가 {len(detail)}개')
    return {'date': day, 'prices': len(detail)}


if __name__ == '__main__':
    run()
