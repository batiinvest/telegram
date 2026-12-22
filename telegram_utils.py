"""
telegram_utils.py — 텔레그램 공통 유틸
────────────────────────────────────────
여러 파일에 중복 정의된 공통 로직을 단일 진입점으로 통합합니다.

포함:
  - get_admin_chat_id()  : bot_commands / pro_channel / sms_webhook / run_all 4중 중복 통합
  - LOW_TRUST_SOURCES    : news_main / realtime_alert 2중 중복 통합
"""

import logging
import os

log = logging.getLogger(__name__)
log.setLevel(logging.INFO)

# ── 저신뢰 뉴스 출처 (기본값 — DB에서 덮어씀) ────────────────────────────────
LOW_TRUST_SOURCES: list[str] = [
    'blog.naver', 'cafe.naver', 'tistory', 'brunch',
    'newspim', 'fntoday', 'edaily',
]


# ── 어드민 채팅방 ID ──────────────────────────────────────────────────────────

_last_admin = ''     # DB에서 마지막으로 읽은 관리자 방 — DB가 잠깐 끊긴 사이에 쓴다


def _private_chat(chat_id) -> str:
    """공개방 이름('@…')이면 '' — 관리자 알림은 누구나 볼 수 있는 방으로 보내지 않는다."""
    cid = str(chat_id or '').strip()
    return '' if cid.startswith('@') else cid


def get_admin_chat_id(fallback: str = '') -> str:
    """
    운영 알림을 받을 관리자 방 번호(단일 진입점). 못 찾으면 '' — 호출부는 보내지 않는다.
    우선순위: app_config(pro_admin_chat_id → admin_chat_id) → 마지막으로 읽은 값
              → .env ADMIN_CHAT_ID → fallback

    공개방 이름은 어느 단계에서도 돌려주지 않는다. 예전엔 DB가 끊기면 호출부가 준 fallback(종합방)을 그대로
    돌려줘서, DB 끊김을 알리는 '[잡 실패] … Server disconnected'가 종합방에 올라갔다(2026-10-11·12-14·
    12-18·12-21·12-22). 알릴 일이 생기는 때가 곧 DB를 못 읽는 때라 DB 없이도 찾을 수 있어야 한다.

    bot_commands.py / pro_channel.py / sms_webhook.py / run_all.py 의
    _get_admin_chat() 4중 중복을 통합합니다.
    """
    global _last_admin
    try:
        from supabase_bridge import bridge as _bridge
        found = _private_chat(_bridge.get_admin_chat_id())
        if found:
            _last_admin = found
            return found
    except Exception as e:
        log.debug(f"[telegram_utils] get_admin_chat_id 실패: {e}")

    for cid in (_last_admin, os.getenv('ADMIN_CHAT_ID'), fallback):
        if cid := _private_chat(cid):
            return cid
    log.warning("⚠️ [관리자 방] 번호를 찾지 못함 — 알림을 보내지 않습니다 (공개방으로 대신 보내지 않음)")
    return ''
