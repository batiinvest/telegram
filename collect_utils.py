"""
collect_utils.py — 수집 스크립트 공통 유틸
────────────────────────────────────────────
collect_*.py / backfill_*.py 에서 반복되는 패턴을 통합합니다.

포함:
  - fetch_all_pages()  : 인라인 while True: .range() 패턴 통합 (db_utils 위임)
  - batch_upsert()     : for i in range(0, len(records), N): 패턴 통합
  - require_env()      : 필수 환경변수 검증
  - is_reit()          : 리츠(부동산투자회사) 판별 — 종목 목록 · 재무 수집에서 뺀다
"""

import logging
import os
import time

log = logging.getLogger(__name__)

try:
    import httpx as _httpx
except Exception:
    _httpx = None

_TRANSIENT_MARKERS = (
    "server disconnected", "connection reset", "connection aborted",
    "connection refused", "read timed out", "timed out", "temporarily unavailable",
    "remote protocol", "connection error", "broken pipe", "eof occurred",
)


def safe_execute(builder, retries: int = 2, base_sleep: float = 0.6, label: str = ""):
    """PostgREST 빌더의 .execute()를 일시적 연결오류(Server disconnected 등) 시
    새 연결로 재시도. httpx keepalive 재사용 끊김 대응. 비일시 오류는 즉시 재발생.
    (db_utils.fetch_all_pages와 동일하게 빌더에 .execute() 재호출.)"""
    _tt = ()
    if _httpx is not None:
        _tt = (_httpx.RemoteProtocolError, _httpx.ReadError, _httpx.WriteError,
               _httpx.ConnectError, _httpx.ConnectTimeout, _httpx.ReadTimeout,
               _httpx.PoolTimeout)
    for attempt in range(retries + 1):
        try:
            return builder.execute()
        except Exception as e:
            transient = isinstance(e, _tt) or any(
                m in str(e).lower() for m in _TRANSIENT_MARKERS)
            if attempt < retries and transient:
                log.warning("[safe_execute] 재시도 %d/%d%s: %s"
                            % (attempt + 1, retries, ((" " + label) if label else ""), e))
                time.sleep(base_sleep * (attempt + 1))
                continue
            raise


# ── 페이지네이션 ──────────────────────────────────────────────────────────────

def fetch_all_pages(query_builder, page_size: int = 1000) -> list:
    """
    Supabase 전체 페이지 조회.
    db_utils.fetch_all_pages() 에 위임 (단일 진입점).

    사용법:
        from collect_utils import fetch_all_pages
        rows = fetch_all_pages(sb.from_('market_data').select('*').eq('col', val))
    """
    from db_utils import fetch_all_pages as _fap
    return _fap(query_builder, page_size)


# ── 배치 upsert ───────────────────────────────────────────────────────────────

def batch_upsert(sb, table: str, records: list,
                 conflict_col: str, chunk: int = 100,
                 progress_label: str = "", ignore_duplicates: bool = False,
                 sleep: float = 0, raise_on_error: bool = False) -> int:
    """
    레코드 리스트를 청크 단위로 upsert.
    collect_*.py 전반의 `for i in range(0, len(records), N):` 패턴 통합.

    기본값은 기존 동작과 동일(하위호환). 옵션으로 인라인 변형을 흡수:
      progress_label   : 지정 시 청크 성공마다 `"{label}: {done}/{total}개"` info 로그
      ignore_duplicates: True면 upsert에 ignore_duplicates=True 전달 (신규 삽입 전용)
      sleep            : 청크 사이 대기 초 (레이트리밋 완화)
      raise_on_error   : True면 청크 실패를 삼키지 않고 재발생(중단) — try/except 없던 인라인용

    Returns:
        성공 upsert 건수
    """
    if not records:
        return 0
    total_recs = len(records)
    total = 0
    for i in range(0, total_recs, chunk):
        batch = records[i:i + chunk]
        try:
            kwargs = {"on_conflict": conflict_col}
            if ignore_duplicates:
                kwargs["ignore_duplicates"] = True
            safe_execute(sb.table(table).upsert(batch, **kwargs), label=(table + " upsert"))
            total += len(batch)
            if progress_label:
                log.info(f"{progress_label}: {min(i + chunk, total_recs)}/{total_recs}개")
        except Exception as e:
            if raise_on_error:
                raise
            log.error(f"[collect_utils] batch_upsert 오류 ({table} chunk {i}): {e}")
        if sleep:
            time.sleep(sleep)
    return total


# ── 부분 컬럼 배치 갱신 ────────────────────────────────────────────────────────

def batch_update_existing(sb, table: str, records: list,
                          key_cols: tuple = ('stock_code', 'base_date'),
                          conflict_col: str = 'stock_code,base_date',
                          chunk: int = 500) -> int:
    """
    존재하는 행만 부분 컬럼 upsert (행 단위 update 루프의 배치 대체).

    upsert는 미존재 키에 스켈레톤 행(나머지 컬럼 null)을 만들어 버리므로,
    존재 키를 먼저 조회해 걸러낸 뒤 upsert 한다. records의 각 dict는
    key_cols를 포함하고 컬럼 구성이 동일해야 한다(PostgREST 벌크 제약).

    Returns:
        갱신(upsert) 건수 — 미존재로 스킵된 행은 제외
    """
    if not records:
        return 0
    k_code, k_date = key_cols
    by_date: dict = {}
    for r in records:
        by_date.setdefault(r[k_date], []).append(r)

    updatable = []
    for d, rows in by_date.items():
        codes = [r[k_code] for r in rows]
        existing = set()
        for i in range(0, len(codes), 500):
            try:
                res = safe_execute(sb.table(table).select(k_code)
                        .eq(k_date, d).in_(k_code, codes[i:i + 500]), label=(table + " select"))
                existing.update(x[k_code] for x in (res.data or []))
            except Exception as e:
                log.error(f"[collect_utils] batch_update_existing 존재조회 오류 ({table} {d}): {e}")
        updatable.extend(r for r in rows if r[k_code] in existing)

    skipped = len(records) - len(updatable)
    if skipped:
        log.info(f"[collect_utils] {table} 미존재 {skipped}건 스킵 (스켈레톤 행 생성 방지)")
    # 존재 행만 부분 컬럼 UPDATE.
    # ⚠️ upsert(on_conflict)는 INSERT 후보의 NOT NULL(corp_name 등)을 충돌판정보다
    #   먼저 검사해 부분 갱신이 23502로 실패하므로, 행 단위 실제 UPDATE로 처리.
    updated = 0
    for r in updatable:
        vals = {c: v for c, v in r.items() if c not in (k_code, k_date)}
        if not vals:
            continue
        try:
            safe_execute(sb.table(table).update(vals)
                .eq(k_code, r[k_code]).eq(k_date, r[k_date]), label=(table + " update"))
            updated += 1
        except Exception as e:
            log.error(f"[collect_utils] batch_update_existing UPDATE 오류 ({table} {r[k_code]} {r[k_date]}): {e}")
    return updated


# ── 환경변수 검증 ─────────────────────────────────────────────────────────────

# 이름 규칙으로 못 잡는 리츠(이름에 '리츠'가 끝에 없음). 맵스리얼티는 지금 '미래에셋맵스리츠'.
_REIT_NAMES = {"이리츠코크렙", "맵스리얼티"}


def is_reit(name: str) -> bool:
    """리츠(부동산투자회사) 판별 — 종목명 · DART 회사명 기준.

    부동산을 담는 그릇이라 사업 · 재무를 보는 화면에서 의미가 없다(스팩과 같은 이유) → 종목 목록
    (collect_listed_companies)과 재무 수집(collect_financials · 저녁 재무수집 잡 · 재무백필)에서 뺀다.
    ⚠️ '리츠'를 포함하는지로 보면 **메리츠금융지주 · 블리츠웨이엔터테인먼트 · 메리츠제1호스팩**까지 걸린다(2026-09 실측).
    이름이 '리츠'로 끝나는지를 본다 — 상장 리츠는 SK리츠 · 롯데리츠처럼 예외 없이 '리츠'로 끝났다(실측 22/22).
    DART 회사명은 '(주)케이탑자기관리부동산투자회사'처럼 나와서 '부동산투자회사'도 본다.
    2026-12-20: 결산이 6개월 · 3개월인 리츠 22곳은 한 사업연도에 같은 종류 보고서가 2~4번 나오는데 DART 재무 API는
    늦게 낸 것 하나만 줘서 분기 칸이 어긋났다 — 화면에 안 나오는 종목이라 재무 수집에서 뺐다(사용자 결정).
    """
    n = (name or "").replace(" ", "").replace("(주)", "").replace("주식회사", "")
    return n.endswith("리츠") or n.upper().endswith("REIT") or "부동산투자회사" in n or n in _REIT_NAMES


def require_env(*names: str) -> dict:
    """
    필수 환경변수가 모두 설정됐는지 확인.
    없으면 RuntimeError 발생.

    Returns:
        {name: value} dict
    """
    result = {}
    missing = []
    for name in names:
        val = os.getenv(name, "")
        if not val:
            missing.append(name)
        else:
            result[name] = val
    if missing:
        raise RuntimeError(f"필수 환경변수 미설정: {', '.join(missing)}")
    return result
