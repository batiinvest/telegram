"""
db_utils.py — 공통 DB 유틸
────────────────────────────
supabase_bridge.SupabaseBridge.fetch_all_pages()와 동일한 로직을
bridge 의존 없이 독립적으로 사용할 수 있는 모듈.

사용법:
    from db_utils import fetch_all_pages

    rows = fetch_all_pages(
        sb.from_('market_data')
          .select('base_date,stock_code,price')
          .eq('stock_code', '005930')
          .order('base_date', desc=False)
    )
"""

import logging
import time

log = logging.getLogger(__name__)


def fetch_all_pages(query_builder, page_size: int = 1000) -> list:
    """
    Supabase 페이지네이션 공통 헬퍼.

    Args:
        query_builder : range() 호출 전까지 빌드된 Supabase 쿼리 객체
        page_size     : 한 페이지당 row 수 (기본 1000 — Supabase 기본 limit 동일)

    Returns:
        전체 rows 리스트. 페이지 조회가 3회 재시도 후에도 실패하면
        부분 데이터를 반환하지 않고 RuntimeError를 올린다.

    주의:
        query_builder 객체는 재사용이 안 되는 경우가 있으므로
        필요하면 람다/팩토리 방식으로 전달.
    """
    all_rows: list = []
    for rows in iter_pages(query_builder, page_size):
        all_rows.extend(rows)
    return all_rows


def iter_pages(query_builder, page_size: int = 1000):
    """fetch_all_pages와 같은 규칙으로 한 페이지씩 돌려준다(제너레이터).

    페이지마다 3번까지 시도하고(2초 · 4초 쉬고 다시), 끝내 실패하면 부분 결과로 끝내지 않고
    RuntimeError를 올린다. 큰 표를 받아 곧바로 dict · set으로 접을 때 쓴다 — 전체 목록을
    한꺼번에 쥐지 않아 메모리가 덜 든다(e2-micro).
    예: 11-21 재무 백필이 재무 캐시(financials 54페이지)를 받던 중 연결이 한 번 끊겨('175' —
    HTTP/2 스트림 번호) 재시도 없이 통째로 실패했다.
    """
    page: int = 0
    total: int = 0
    while True:
        rows = None
        for attempt in (1, 2, 3):
            try:
                res = query_builder.range(
                    page * page_size,
                    (page + 1) * page_size - 1,
                ).execute()
                rows = res.data or []
                break
            except Exception as e:
                if attempt == 3:
                    log.error(f"[db_utils] 페이지 조회 실패 (page={page}, 3회 시도): {e}")
                    raise RuntimeError(
                        f"페이지 조회 불완전 — page={page}에서 중단 (수집 {total:,}행)"
                    ) from e
                log.warning(f"[db_utils] 페이지 조회 재시도 {attempt}/2 (page={page}): {e}")
                time.sleep(2 * attempt)
        if rows:
            yield rows
        total += len(rows)
        if len(rows) < page_size:
            break
        page += 1
