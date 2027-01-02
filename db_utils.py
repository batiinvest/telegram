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

# 표마다 한 줄을 하나로 정하는 열 — 여러 페이지로 나눠 읽을 때의 정렬 기준.
# 정렬 없이 1,000줄씩 읽으면 페이지마다 DB가 줄을 다른 순서로 줘서 같은 줄이 두 번 들어오고 다른 줄은 빠진다.
# 2026-12-21 업종 등락률: 312종목 중 57종목이 빠지고 나머지가 겹쳐, 바이오(+4.2%)가 1위인 날에
# '오늘은 로봇(+4.4%)이 주도'로 나갔다(실제 로봇 +2.7%).
# market_data를 id로 정렬하면 날짜 조건을 두고도 21만 줄을 훑을 수 있어 (날짜, 종목)으로 정렬한다.
_ROW_KEYS = {
    'market_data':           ('base_date', 'stock_code'),
    'companies':             ('id',),
    'financials':            ('id',),
    'leading_stocks':        ('id',),
    'consensus_estimates':   ('id',),
    'insider_trades':        ('id',),
    'export_items':          ('id',),
    'export_workdays':       ('ym',),
    'fear_greed_daily':      ('base_date',),
    'us_market':             ('base_date', 'ticker', 'industry'),
    'short_selling_history': ('base_date', 'stock_code'),
}


def _stable_order(q):
    """조회에 정렬이 없거나 모자라면 _ROW_KEYS의 열을 뒤에 붙인다(부르는 쪽이 정한 정렬이 먼저).

    표를 모르면 그대로 두되, 정렬이 아예 없으면 기록을 남긴다 — 새 표를 여러 페이지로 읽으려면
    .order()를 직접 붙이거나 _ROW_KEYS에 넣는다."""
    req = getattr(q, 'request', None)
    path, params = getattr(req, 'path', None), getattr(req, 'params', None)
    if path is None or params is None:       # 시험용 가짜 조회 등
        return q
    table = str(path).split('?')[0].rstrip('/').rsplit('/', 1)[-1]
    have = [c.split('.')[0] for v in params.get_list('order') for c in v.split(',') if c]
    keys = _ROW_KEYS.get(table)
    if keys is None:
        if not have:
            log.warning(f"[db_utils] {table}: 정렬 없이 여러 페이지로 읽음 — 줄이 겹치거나 빠질 수 있음")
        return q
    if 'id' in have:                         # id까지 정렬돼 있으면 순서가 이미 하나로 정해진다
        return q
    for c in keys:
        if c not in have:
            q = q.order(c)
    return q


def fetch_all_pages(query_builder, page_size: int = 1000) -> list:
    """
    Supabase 페이지네이션 공통 헬퍼.

    Args:
        query_builder : range() 호출 전까지 빌드된 Supabase 쿼리 객체
        page_size     : 한 페이지당 row 수 (기본 1000 — Supabase 기본 limit 동일)

    Returns:
        전체 rows 리스트. 페이지 조회가 3회 재시도 후에도 실패하면
        부분 데이터를 반환하지 않고 RuntimeError를 올린다.

    정렬: 부르는 쪽이 정렬을 안 붙였으면 표의 고유 열로 붙인다(_stable_order).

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
    query_builder = _stable_order(query_builder)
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


def prune_snapshot(sb, table: str, kind: str, cutoff: str, attempts: int = 2) -> bool:
    """market_snapshot 보존기간 정리 — 실패해도 잡을 실패시키지 않는다.

    본 성과물(upsert)이 끝난 뒤의 뒷정리라, 여기서 터져도 그날 데이터는 멀쩡하고
    다음 회차가 같은 조건으로 다시 지우므로 자가복구된다. 그런데 Supabase 연결이
    일시적으로 끊기면(httpx 'Server disconnected') 이 한 줄 때문에 잡 실패 알림이
    울렸다 — 2026-12-21 job_kr_etf_shares(데이터는 19:40:10에 정상 저장됨).
    그래서 한 번 더 시도하고, 그래도 안 되면 경고만 남기고 True 경로를 막지 않는다.
    """
    for i in range(attempts):
        try:
            sb.table(table).delete().eq('kind', kind).lt('base_date', cutoff).execute()
            return True
        except Exception as e:
            if i + 1 < attempts:
                time.sleep(1)
                continue
            log.warning(f'[보존정리] {table}/{kind} < {cutoff} 실패 — 다음 회차에 다시 정리: {e}')
    return False


def save_gap(sb, table: str, kind: str, base_date: str, payload: dict) -> bool:
    """ETF 이격도 그림의 전체 기간 계열(us_etf_gap · kr_etf_gap)을 저장하고 지난 날은 지운다.

    그림에만 쓰는 덧붙임이라, 여기서 실패해도 본 결과와 잡은 그대로 둔다(화면은 최근 247거래일로 그린다).
    """
    from datetime import datetime, timezone
    try:
        sb.table(table).upsert({'kind': kind, 'base_date': base_date, 'payload': payload,
                                'updated_at': datetime.now(timezone.utc).isoformat()}, on_conflict='kind,base_date').execute()
    except Exception as e:
        log.warning(f'[{kind}] 전체 기간 이격도 저장 실패(본 결과는 정상): {str(e)[:120]}')
        return False
    return prune_snapshot(sb, table, kind, base_date)
