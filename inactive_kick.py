# -*- coding: utf-8 -*-
"""미접속(last-seen) 멤버 강퇴 (Telethon 유저 클라이언트).

봇 메뉴(/미접속)에서 방 목록을 보고 방을 선택 → 명단 확인 → 강퇴한다.

판정:
  - UserStatusOffline.was_online 이 (now - INACTIVE_DAYS) 이전        -> 대상
  - UserStatusLastMonth (지난달)                                      -> 대상
  - 삭제된 계정(user.deleted)                                          -> 대상(정리)
  - Recently / LastWeek / Online / 숨김(Empty/None)                   -> 유지(안전)
제외: 관리자/봇/본인.
방식: kick_participant(ban->unban) = 재입장 가능. FloodWait 자동 대기.
강퇴 직전 last-seen 재확인(스캔 후 활동 재개자 제외).
대상 방: rooms.chat_id 가 숫자(-100…)인 전체 방.
"""
import os
import sys
import time
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta

import requests
from dotenv import load_dotenv, dotenv_values
from supabase import create_client
from telethon.sync import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.types import (
    UserStatusOffline, UserStatusLastMonth,
    UserStatusOnline, UserStatusRecently, UserStatusLastWeek,
)
from telethon.tl.types import ChannelParticipantsAdmins

_ENV_PATH = "/home/kjhofone/.env"
load_dotenv(_ENV_PATH)

INACTIVE_DAYS = 5
KICK_SLEEP = 1.5          # 강퇴 간 간격(초) — 계정 보호
CACHE_TTL_MIN = 30        # 스캔 결과 재사용 시간(분)
SAMPLE_N = 8              # 명단 미리보기 개수
REPORT_PATH = "/home/kjhofone/logs/inactive_kick_report.txt"

_API_ID = int(os.environ["TELETHON_API_ID"])
_API_HASH = os.environ["TELETHON_API_HASH"]
_SESSION = os.environ.get("TELETHON_SESSION", "")
_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")

# 마지막 스캔 후보 캐시 (메뉴 강퇴에 사용)
_LAST = {"ts": None, "rooms": {}, "total": 0}
_LOCK = threading.Lock()

RELOGIN_HINT = ("🔐 관리자 계정(@BatiInvestment) 로그인이 풀려 있어 미접속 강퇴·이름 검색을 쓸 수 없습니다.\n"
                "서버에서 다시 로그인하세요: python3 scripts/telethon_relogin.py\n"
                "로그인하면 봇 재시작 없이 바로 적용됩니다.")


class SessionExpired(RuntimeError):
    """관리자 계정 Telethon 세션이 로그아웃 상태 — 재로그인 필요."""


def _current_session():
    """.env를 매번 다시 읽는다 — 재로그인 스크립트가 바꾼 세션을 봇 재시작 없이 쓴다."""
    try:
        s = (dotenv_values(_ENV_PATH).get("TELETHON_SESSION") or "").strip()
    except Exception:
        s = ""
    return s or _SESSION


@contextmanager
def _client():
    """인증된 Telethon 클라이언트. 로그아웃 상태면 바로 SessionExpired.
    예전 `with TelegramClient(...)`는 start()가 전화번호 input()을 기다려,
    입력이 없는 봇 서비스에선 'EOF when reading a line'으로만 실패했다(12-12)."""
    client = TelegramClient(StringSession(_current_session()), _API_ID, _API_HASH)
    client.connect()
    try:
        if not client.is_user_authorized():
            raise SessionExpired(RELOGIN_HINT)
        yield client
    finally:
        client.disconnect()


def session_ok():
    """세션 점검 — True 로그인됨 · False 로그아웃 · None 접속 실패(판단 보류)."""
    try:
        with _client():
            return True
    except SessionExpired:
        return False
    except Exception as e:
        logging.warning(f"[inactive_kick] 세션 점검 접속 실패: {type(e).__name__}: {e}")
        return None


def _sb():
    return create_client(os.environ["SB_URL"], os.environ["SB_SERVICE_KEY"])


def _target_rooms():
    rows = _sb().table("rooms").select("id,name,chat_id,status,members") \
        .order("status").order("name").execute().data or []
    return [r for r in rows if str(r.get("chat_id") or "").lstrip("-").isdigit()]


def _should_kick(user, cutoff):
    """(kick?, reason)"""
    if getattr(user, "deleted", False):
        return True, "deleted"
    if getattr(user, "bot", False):
        return False, ""
    st = user.status
    if isinstance(st, UserStatusOffline):
        wo = st.was_online
        if wo is not None and wo < cutoff:
            return True, "offline " + wo.strftime("%Y-%m-%d")
        return False, ""
    if isinstance(st, UserStatusLastMonth):
        return True, "lastmonth"
    return False, ""


def _display_name(u):
    if getattr(u, "deleted", False):
        return "(삭제계정)"
    nm = (u.first_name or "")
    if u.last_name:
        nm += " " + u.last_name
    nm = nm.strip()
    if nm:
        return nm
    if u.username:
        return "@" + u.username
    return str(u.id)


def _exempt_ids():
    """강퇴 전역 예외(관리자/스태프). .env KICK_EXEMPT_IDS(콤마) + 운영계정."""
    ids = set()
    raw = os.environ.get("KICK_EXEMPT_IDS", "")
    for x in raw.replace(" ", "").split(","):
        if x.lstrip("-").isdigit():
            ids.add(int(x))
    return ids


def _scan_room(client, room, cutoff, me_id):
    """단일 방 스캔 → (seen, [uid,...], [name 샘플]). 권한없음/오류 시 예외."""
    cid = int(room["chat_id"])
    perm = client.get_permissions(cid, "me")
    if not (perm.is_admin and perm.ban_users):
        raise PermissionError("no ban rights")
    admin_ids = {a.id for a in client.iter_participants(
        cid, filter=ChannelParticipantsAdmins)}
    exempt = _exempt_ids()
    cands = []
    samples = []
    seen = 0
    for u in client.iter_participants(cid):
        seen += 1
        if u.id == me_id or u.id in admin_ids or u.id in exempt:
            continue
        ok, _ = _should_kick(u, cutoff)
        if ok:
            cands.append(u.id)
            if len(samples) < SAMPLE_N:
                samples.append(_display_name(u))
    return seen, cands, samples


def scan_candidates():
    """전체 방 스캔 → 후보 캐시 갱신. (rooms_dict, total)."""
    rooms = _target_rooms()
    cutoff = datetime.now(timezone.utc) - timedelta(days=INACTIVE_DAYS)
    out = {}
    total = 0
    with _client() as client:
        me_id = client.get_me().id
        for r in rooms:
            try:
                seen, cands, samples = _scan_room(client, r, cutoff, me_id)
            except Exception:
                continue
            out[r["id"]] = {
                "name": r["name"], "status": r["status"],
                "chat_id": r["chat_id"], "cands": cands,
                "samples": samples, "seen": seen,
            }
            total += len(cands)
    with _LOCK:
        _LAST["ts"] = datetime.now(timezone.utc)
        _LAST["rooms"] = out
        _LAST["total"] = total
    return out, total


def get_cache():
    with _LOCK:
        return dict(_LAST["rooms"]), _LAST["total"], _LAST["ts"]


def cache_age_min():
    with _LOCK:
        ts = _LAST["ts"]
    if not ts:
        return None
    return (datetime.now(timezone.utc) - ts).total_seconds() / 60.0


def cache_fresh():
    with _LOCK:
        has = bool(_LAST["rooms"])
    a = cache_age_min()
    return has and a is not None and a < CACHE_TTL_MIN


def room_brief(room_id):
    """확인창용 (name, count, [samples], is_paid)."""
    with _LOCK:
        rooms = dict(_LAST["rooms"])
    if room_id == "all":
        total = sum(len(v["cands"]) for v in rooms.values())
        return "전체", total, [], False
    info = rooms.get(int(room_id)) if str(room_id).isdigit() else None
    if not info:
        return "", 0, [], False
    return info["name"], len(info["cands"]), info.get("samples", []), (info.get("status") == "paid")


def kick_cached(room_id):
    """캐시된 후보를 강퇴(강퇴 직전 last-seen 재확인). (done, total, name)."""
    with _LOCK:
        rooms = dict(_LAST["rooms"])
    if not rooms:
        return 0, 0, ""
    if room_id == "all":
        targets = list(rooms.items())
        name = "전체"
    else:
        rid = int(room_id)
        info = rooms.get(rid)
        targets = [(rid, info)] if info else []
        name = info["name"] if info else ""
    cutoff = datetime.now(timezone.utc) - timedelta(days=INACTIVE_DAYS)
    exempt = _exempt_ids()
    done = total = 0
    with _client() as client:
        for rid, info in targets:
            if not info:
                continue
            cid = int(info["chat_id"])
            cand_set = set(info["cands"])
            total += len(cand_set)
            if cand_set:
                # 참가자 순회로 entity 확보 + 강퇴 직전 재확인
                for u in client.iter_participants(cid):
                    if u.id not in cand_set:
                        continue
                    if u.id in exempt:
                        continue
                    if not _should_kick(u, cutoff)[0]:
                        continue  # 스캔 후 활동 재개 → 제외
                    try:
                        client.kick_participant(cid, u)
                        done += 1
                        time.sleep(KICK_SLEEP)
                    except FloodWaitError as fw:
                        time.sleep(fw.seconds + 2)
                        try:
                            client.kick_participant(cid, u)
                            done += 1
                        except Exception:
                            pass
                    except Exception:
                        pass
            # 강퇴 끝난 방은 캐시 비워 재클릭 중복 방지
            with _LOCK:
                if rid in _LAST["rooms"]:
                    _LAST["rooms"][rid]["cands"] = []
                    _LAST["rooms"][rid]["samples"] = []
                _LAST["total"] = sum(len(v["cands"]) for v in _LAST["rooms"].values())
    return done, total, name


# ── 전체 스캔+강퇴 (CLI / 스케줄용) ─────────────────────────────
def scan_and_kick(dry_run=True):
    rooms = _target_rooms()
    cutoff = datetime.now(timezone.utc) - timedelta(days=INACTIVE_DAYS)
    started = datetime.now(timezone.utc)
    lines = []
    total_seen = total_kick = total_done = 0
    with _client() as client:
        me_id = client.get_me().id
        for r in rooms:
            tag = f"{r['name']}({r['status']})"
            try:
                seen, cands, _ = _scan_room(client, r, cutoff, me_id)
            except Exception as e:
                lines.append(f"❌ {tag}: {type(e).__name__}")
                continue
            total_seen += seen
            total_kick += len(cands)
            if not dry_run:
                cid = int(r["chat_id"])
                for uid in cands:
                    try:
                        client.kick_participant(cid, uid)
                        total_done += 1
                        time.sleep(KICK_SLEEP)
                    except FloodWaitError as fw:
                        time.sleep(fw.seconds + 2)
                        try:
                            client.kick_participant(cid, uid)
                            total_done += 1
                        except Exception:
                            pass
                    except Exception:
                        pass
            mark = "🔸" if cands else "✅"
            lines.append(f"{mark} {tag}: {len(cands)}명 / {seen}명")
    mode = "DRY-RUN" if dry_run else "LIVE"
    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    header = (
        f"📋 미접속({INACTIVE_DAYS}일) 강퇴 — {mode}\n"
        f"방 {len(rooms)}개 / 스캔 {total_seen}명 / 대상 {total_kick}명"
        + (f" / 강퇴 {total_done}명" if not dry_run else "")
        + f" / {elapsed:.0f}s\n"
    )
    report = header + "\n".join(lines)
    try:
        with open(REPORT_PATH, "w", encoding="utf-8") as f:
            f.write(report)
    except Exception:
        pass
    return report, total_kick, total_done


def send_admin(text):
    try:
        from telegram_utils import get_admin_chat_id
        admin = get_admin_chat_id()
    except Exception:
        admin = os.environ.get("ADMIN_CHAT_ID", "")
    if not admin or not _BOT_TOKEN:
        return
    url = f"https://api.telegram.org/bot{_BOT_TOKEN}/sendMessage"
    buf = ""
    for ln in text.split("\n"):
        if len(buf) + len(ln) + 1 > 3800:
            requests.post(url, json={"chat_id": admin, "text": buf}, timeout=15)
            buf = ln
        else:
            buf = (buf + "\n" + ln) if buf else ln
    if buf:
        requests.post(url, json={"chat_id": admin, "text": buf}, timeout=15)


def job_inactive_kick():
    """스케줄러용 — 전체 실제 강퇴 + 관리자 리포트."""
    report, _, _ = scan_and_kick(dry_run=False)
    send_admin(report)


def _all_search_rooms():
    """검색 대상 전체 방 — 숫자 chat_id + @username 모두 (본방/산업방 포함). [(cid, 방이름, room_id)]"""
    rows = _sb().table("rooms").select("id,name,chat_id").execute().data or []
    out = []
    for r in rows:
        c = str(r.get("chat_id") or "").strip()
        if not c:
            continue
        cid = int(c) if c.lstrip("-").isdigit() else c
        out.append((cid, r["name"], r.get("id")))
    return out


def last_seen(u):
    """마지막 접속 — 사람이 읽는 말. 숨긴 사람은 텔레그램이 알려 주지 않는다."""
    if getattr(u, "deleted", False):
        return "삭제된 계정"
    st = getattr(u, "status", None)
    if isinstance(st, UserStatusOnline):
        return "접속 중"
    if isinstance(st, UserStatusRecently):
        return "최근"
    if isinstance(st, UserStatusOffline) and st.was_online:
        return st.was_online.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
    if isinstance(st, UserStatusLastWeek):
        return "1주 안"
    if isinstance(st, UserStatusLastMonth):
        return "1달 안"
    return "숨김"


def _sm_add(found, u, nm, rid=None):
    e = found.get(u.id)
    if e:
        if nm not in e["rooms"]:
            e["rooms"].append(nm)
            e["room_list"].append({"room_id": rid, "name": nm})
    else:
        un = (u.username or "")
        found[u.id] = {
            "id": u.id,
            "name": _display_name(u),
            "username": ("@" + un) if un else "",
            "rooms": [nm],
            "room_list": [{"room_id": rid, "name": nm}],
            "last_seen": last_seen(u),
        }


def search_members(query, limit=8, deep=True):
    """이름/username 부분일치로 전체 방(숫자 id + @username) 멤버 검색.
    1) 서버측 prefix 검색(빠름) → 2) 결과 없으면 수동 전체 스캔(부분일치, 중간 매칭까지).
    반환: [{'id','name','username','rooms':[방이름…],'room_list':[{room_id,name}…],'last_seen'}] — 정확일치·다방 우선.
    (앱 '멤버 관리'는 room_list로 방마다 '내보내기'를 건다)"""
    q = str(query).strip()
    ql = q.lower()
    found = {}
    rooms = _all_search_rooms()
    with _client() as client:
        # 1) 빠른 서버측 prefix 검색
        for cid, nm, rid in rooms:
            try:
                for u in client.iter_participants(cid, search=q):
                    if getattr(u, "bot", False):
                        continue
                    _sm_add(found, u, nm, rid)
            except Exception:
                continue
        # 2) prefix로 못 찾으면 수동 부분일치 전체 스캔
        if not found and deep:
            for cid, nm, rid in rooms:
                try:
                    for u in client.iter_participants(cid):
                        if getattr(u, "bot", False):
                            continue
                        dn = (_display_name(u) or "").lower()
                        un = (u.username or "").lower()
                        if ql in dn or ql in un:
                            _sm_add(found, u, nm, rid)
                except Exception:
                    continue
    out = list(found.values())
    out.sort(key=lambda c: (0 if c["name"] == q else 1, -len(c["rooms"])))
    return out[:limit]


def search_members_by_name(query, limit=8, deep=True):
    """봇 DM '아이디 차단' 이름 검색용 — 예전 반환 모양 그대로({id,name,username,rooms})."""
    return [{k: c[k] for k in ("id", "name", "username", "rooms")}
            for c in search_members(query, limit=limit, deep=deep)]


def resolve_username(username):
    """@아이디 → (uid, 표시이름). 봇 getChat은 봇이 아는 사람만 되지만 관리자 계정은 공개 아이디면 다 찾는다."""
    un = str(username).strip().lstrip("@")
    with _client() as client:
        from telethon.tl.types import User
        u = client.get_entity(un)
        if not isinstance(u, User):
            raise ValueError("사람 계정이 아닙니다(채널·그룹)")
        return int(u.id), _display_name(u)


if __name__ == "__main__":
    live = "--live" in sys.argv
    rpt, tkick, tdone = scan_and_kick(dry_run=not live)
    print(rpt)
    if "--notify" in sys.argv:
        send_admin(rpt)
