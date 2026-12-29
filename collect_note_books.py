"""투자노트 — 미국 주식 · IRP 표의 종목 목록과 IRP 현재가 (12-29)

[원본] 태린이아빠 「포트폴리오 관리샘플」의 '미장' · 'IRP' 시트. 화면과 식은 앱 js/note-book.js.
  🔴 원본과 똑같이(12-29 사용자) — 미국 현재가와 순자산은 사람이 적는 칸이라 여기서 채우지 않는다.
  원본 IRP는 종목명 · 시가총액 · 현재가를 'etf' 시트에서 찾아 온다 → 여기서 그 자리를 채운다.

  lists(book)   종목을 고를 때 쓰는 목록 → market_snapshot(kind = 'us_list' · 'kr_etf_list'), 마지막 하루만 둔다
                KIS 종목 마스터(로그인 없는 공개 파일) — 미국은 [기호, 이름], IRP는 [코드, 이름, 가격, 시가총액(억)]
  irp_prices()  IRP 표에 있는 종목의 그날 종가 → note_nav.detail {종목: [수량, 종가]} (KIS 현재가, 장 마감 뒤)
                목록의 가격은 저녁에도 하루 전 종가라 따로 받는다. note_nav.nav(적은 순자산)는 건드리지 않는다

실행:  python3 collect_note_books.py us|irp [--dry]
"""
import sys
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv()

import kis_master
from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)
TABLE = 'market_snapshot'
LIST = {'us': 'us_list', 'irp': 'kr_etf_list'}


def lists(sb, book: str, dry: bool = False) -> int:
    if book == 'us':
        rows = kis_master.load_us()
    else:
        rows = [[c, r.name, r.price, round(r.price * r.shares / 1e8, 2) if r.price else None] for c, r in sorted(kis_master.etfs().items())]
    day = (datetime.now(timezone.utc) + timedelta(hours=9)).date().isoformat()
    if not dry:
        sb.table(TABLE).upsert({'kind': LIST[book], 'base_date': day, 'payload': {'n': len(rows), 'rows': rows}, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, LIST[book], day)
    log.info(f"[투자노트] {LIST[book]} {len(rows)}종목{' (dry-run)' if dry else ''}")
    return len(rows)


def irp_prices(sb, dry: bool = False) -> dict:
    from collect_portfolio_nav import _kis_close
    items = fetch_all_pages(sb.table('note_items').select('code,quantity').eq('book', 'irp').eq('closed', False).order('id'))
    if not items:
        return {}
    detail = {}
    for i in items:
        p = _kis_close(i['code'])
        if p:
            detail[i['code']] = [float(i['quantity'] or 0), p]
        else:
            log.warning(f"[투자노트] IRP {i['code']} 가격 없음 — 화면은 목록의 가격을 쓴다")
    day = sb.table('market_data').select('base_date').order('base_date', desc=True).limit(1).execute().data[0]['base_date']
    if detail and not dry:
        sb.table('note_nav').upsert({'book': 'irp', 'base_date': day, 'detail': detail, 'updated_at': datetime.now(timezone.utc).isoformat()},
                                    on_conflict='book,base_date', returning='minimal').execute()
    log.info(f'[투자노트] IRP {day} {len(detail)}/{len(items)}종목 가격')
    return {'date': day, 'prices': len(detail)}


def run(book: str, dry: bool = False) -> dict:
    sb = get_supabase_client()
    return {'n': lists(sb, book, dry), **(irp_prices(sb, dry) if book == 'irp' else {})}


if __name__ == '__main__':
    print(run('irp' if 'irp' in sys.argv else 'us', dry='--dry' in sys.argv))
