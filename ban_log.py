# -*- coding: utf-8 -*-
"""차단·해제·내보내기 기록 — Supabase member_bans 표 (12-20, 앱 '멤버 관리' 화면).

어디서 막았든(앱 버튼 · 봇 DM /차단 · 그룹 답장 /차단 · 스팸 알림 버튼 · 피싱 자동 차단)
spam_guard의 ban_many / unban_all / ban_in 과 member_admin의 방 내보내기가 여기로 한 줄씩 남긴다.

action: ban_all(모든 방 차단) · unban_all(모든 방 차단 해제) · ban_room(한 방 차단) · kick_room(한 방에서 내보냄, 다시 들어올 수 있음)
source: app(앱 멤버 관리) · bot(관리자가 봇에서) · auto(봇이 스스로, 피싱 자동 차단 등)

기록은 곁가지다 — 표가 아직 없거나(sql/member_bans.sql 실행 전) DB가 실패해도
차단 자체를 막으면 안 되므로 예외를 삼키고 경고만 남긴다.
"""
import logging
from datetime import datetime, timezone

log = logging.getLogger(__name__)

ACTIONS = {"ban_all", "unban_all", "ban_room", "kick_room"}
SOURCES = {"app", "bot", "auto"}
_warned = {"missing": False}


def _clip(s, n):
    s = "" if s is None else str(s)
    return s[:n]


def record(action, uid, *, name="", username="", room_name=None, rooms_ok=None,
           rooms_total=None, source="bot", reason="", by=None):
    """한 줄 남기기. 성공 True, 실패(표 없음 포함) False — 호출한 쪽은 결과를 볼 필요 없다."""
    if action not in ACTIONS or source not in SOURCES:
        log.warning(f"[ban_log] 모르는 값 action={action} source={source} — 기록 안 함")
        return False
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return False
    un = _clip(username, 64).lstrip("@")
    row = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "user_id": uid,
        "user_name": _clip(name, 120) or None,
        "username": un or None,
        "room_name": _clip(room_name, 120) or None,
        "rooms_ok": rooms_ok,
        "rooms_total": rooms_total,
        "source": source,
        "reason": _clip(reason, 200) or None,
        "by_user": by or None,
    }
    try:
        from db_client import get_supabase_client
        get_supabase_client().table("member_bans").insert(row).execute()
        return True
    except Exception as e:
        msg = str(e)
        if "member_bans" in msg and ("does not exist" in msg or "schema cache" in msg or "42P01" in msg):
            if not _warned["missing"]:
                _warned["missing"] = True
                log.warning("[ban_log] member_bans 표가 없습니다 — sql/member_bans.sql 실행 전까지 기록 안 함")
            return False
        log.warning(f"[ban_log] 기록 실패 action={action} uid={uid}: {type(e).__name__}: {msg[:200]}")
        return False


def record_many(action, results, *, names=None, rooms_total=None, source="bot", reason="", by=None):
    """{uid: 성공 방 수} 묶음을 한 줄씩. names={uid: 표시이름}."""
    names = names or {}
    for uid, ok in (results or {}).items():
        nm = names.get(uid) or names.get(str(uid)) or ""
        record(action, uid, name=nm, rooms_ok=ok, rooms_total=rooms_total,
               source=source, reason=reason, by=by)
