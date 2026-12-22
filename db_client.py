"""
db_client.py — 수집 스크립트용 Supabase 클라이언트 팩토리
────────────────────────────────────────────────────────
collect_*.py / backfill_*.py 등 17개 파일에서 각자
create_client(SB_URL, SB_SERVICE_KEY)를 호출하는 중복을 통합합니다.

사용법:
    from db_client import get_supabase_client
    sb = get_supabase_client()

봇 런타임용 클라이언트: supabase_bridge.bridge._get_client() 사용
수집 스크립트용 클라이언트: 이 파일 사용 (bridge에 의존하지 않음)
둘 다 new_client()로 만든다 — create_client를 직접 부르면 HTTP/2로 붙는다(아래 '연결 방식').
"""

import os
import time
import logging

import httpx
from dotenv import load_dotenv
load_dotenv()

log = logging.getLogger(__name__)

# ── 연결 방식 ────────────────────────────────────────────────────────────────
# supabase 기본 연결은 HTTP/2라, 스레드가 몇 개든 연결 하나에 요청을 겹쳐 싣는다. 봇처럼 여러
# 스레드가 클라이언트 하나를 같이 쓰면 그 연결의 상태가 깨져 서버가 끊고, 걸려 있던 요청이 한꺼번에
# 'Server disconnected' · ConnectionTerminated로 죽는다. 재시도 없는 자리에서 걸리면 잡 실패가 된다
# (2026-12-22 job_collect_credit_balance · job_sector_summary).
# 같은 날 서버 실측(스레드 4개, 한 줄 조회): HTTP/2 627건 중 61건 오류, HTTP/1.1 821건 중 0건.
# HTTP/1.1은 동시에 나가는 요청마다 연결을 따로 쓰고, 쉬던 연결이 끊겼는지 보내기 전에 확인한다.
_TIMEOUT = 120              # 초 — supabase 기본값과 같다
_RESEND_WAITS = (0.5, 1.5)  # 읽기를 다시 보내기 전에 쉬는 초 (최대 2번)
_READS = ("GET", "HEAD")
_DROPPED = (httpx.RemoteProtocolError, httpx.NetworkError, httpx.ConnectTimeout)


class DbHttpClient(httpx.Client):
    """읽기(GET · HEAD)는 응답을 다 받기 전에 연결이 끊기면 다시 보낸다.

    쓰기는 다시 보내지 않는다 — 서버가 이미 처리하고 응답만 잃었을 수 있어 insert가 두 번 들어간다.
    다시 보내도 되는 쓰기(upsert 등)는 부르는 쪽이 collect_utils.safe_execute로 감싼다.
    응답 제한시간 초과(ReadTimeout)도 그대로 올린다 — 120초씩 세 번 기다리게 된다.
    """

    def send(self, request, **kwargs):
        if request.method in _READS:
            for i, wait in enumerate(_RESEND_WAITS, 1):
                try:
                    return super().send(request, **kwargs)
                except _DROPPED as e:
                    log.warning("[db_client] 연결 끊김 — 다시 조회 %d/%d %s: %s",
                                i, len(_RESEND_WAITS), request.url.path, str(e) or type(e).__name__)
                    time.sleep(wait)
        return super().send(request, **kwargs)


# 과거 스크립트마다 서로 다른 환경변수명을 써온 이력이 있어
# 모든 변형을 우선순위대로 흡수한다(superset). 이렇게 하면 어떤 .env
# 구성이든 개별 파일이 기존에 인식하던 변수명을 잃지 않는다.
_URL_KEYS = ("SB_URL", "SUPABASE_URL")
_KEY_KEYS = ("SB_SERVICE_KEY", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_KEY", "SB_KEY")
_client = None


def _resolve(names):
    """주어진 환경변수명들을 순서대로 시도해 첫 비어있지 않은 값 반환."""
    for n in names:
        v = os.getenv(n)
        if v:
            return v
    return ""


def new_client(url: str = "", key: str = ""):
    """
    Supabase 클라이언트를 새로 만든다 (HTTP/1.1 · 끊긴 읽기는 다시 보냄 — 위 '연결 방식').
    url · key를 안 주면 환경변수에서 찾는다:
    URL: SB_URL / SUPABASE_URL 중 하나,
    KEY: SB_SERVICE_KEY / SUPABASE_SERVICE_ROLE_KEY / SUPABASE_KEY / SB_KEY 중 하나.
    (호출 시점에 환경변수를 해석하므로 import 순서/지연 load_dotenv 영향 없음)
    """
    url = url or _resolve(_URL_KEYS)
    key = key or _resolve(_KEY_KEYS)
    if not url or not key:
        raise RuntimeError(
            "Supabase 환경변수 미설정: "
            "URL(SB_URL/SUPABASE_URL) 및 "
            "KEY(SB_SERVICE_KEY/SUPABASE_SERVICE_ROLE_KEY/SUPABASE_KEY/SB_KEY) "
            "중 각각 하나 이상 설정 필요"
        )
    try:
        from supabase import create_client, ClientOptions
    except ImportError:
        raise RuntimeError("supabase 패키지 없음: pip install supabase")
    http = DbHttpClient(http2=False, timeout=_TIMEOUT, follow_redirects=True)
    return create_client(url, key, ClientOptions(httpx_client=http))


def get_supabase_client():
    """서비스 키 Supabase 클라이언트 싱글톤 반환 — 여러 스레드가 함께 써도 된다."""
    global _client
    if not _client:
        _client = new_client()
        log.info("[db_client] Supabase 연결 완료")
    return _client
