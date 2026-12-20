# -*- coding: utf-8 -*-
"""앱 '멤버 관리' 화면 요청 처리 — bot_requests의 member_* 요청 (12-20).

req_type / payload → result
  member_search    {q}                          → {mode, q, members:[…], took}
       q = 이름(일부) · @아이디 · 숫자 id
       이름     : 관리자 계정(Telethon)으로 모든 방 검색, 1~3분 — 들어가 있는 방·마지막 접속
       @아이디  : 관리자 계정으로 id를 찾은 뒤 숫자 id와 같은 길
       숫자 id  : 봇 getChatMember로 방마다 확인, 15~30초 — 들어가 있는 방·차단된 방
  member_kick      {user_id, room_id, name?}     → 그 방에서 내보냄(ban→unban, 다시 들어올 수 있음)
  member_ban_all   {user_id, name?, reason?}     → 모든 방에서 차단
  member_unban_all {user_id, name?}              → 모든 방에서 차단 해제

모두 admin만 — 요청한 사람(requested_by)의 app_users.role이 admin이어야 한다.
bot_requests의 RLS는 editor면 아무 요청이나 넣을 수 있어서 여기서 한 번 더 막는다.
운영 계정(KICK_EXEMPT_IDS·ROOM_ADMIN_IDS·관리자 본인)과 봇 자신은 내보내기·차단하지 않는다.
차단·해제·내보내기는 ban_log가 member_bans에 남긴다(source='app', by=요청한 사람).
"""
import os
import time
import logging

from dotenv import load_dotenv

load_dotenv('/home/kjhofone/.env')

import ban_log
import spam_guard as _sg

log = logging.getLogger(__name__)

TYPES = ('member_search', 'member_kick', 'member_ban_all', 'member_unban_all')
SLOW_TYPES = ('member_search',)    # 1~3분 — bot_requests가 따로 스레드로 돌려 공지가 밀리지 않게

RELOGIN_APP = ('관리자 계정(@BatiInvestment) 로그인이 풀려 이름·@아이디로는 찾을 수 없습니다. '
               '숫자 ID로는 찾을 수 있습니다. 다시 로그인: 서버에서 python3 scripts/telethon_relogin.py')


# ── 권한·보호 ───────────────────────────────────────────────
def require_admin(sb, user_id):
    if not user_id:
        raise PermissionError('요청한 사람을 알 수 없습니다')
    rows = sb.table('app_users').select('role').eq('id', user_id).limit(1).execute().data or []
    if not rows or rows[0].get('role') != 'admin':
        raise PermissionError('admin만 할 수 있습니다')


_bot_id = {'v': None}


def protected_ids():
    """내보내기·차단하면 안 되는 계정 — 스태프 화이트리스트 + 방 관리자 화이트리스트 + 봇 자신."""
    ids = set(_sg._exempt_ids())
    for x in os.environ.get('ROOM_ADMIN_IDS', '533725430').replace(' ', '').split(','):
        if x.lstrip('-').isdigit():
            ids.add(int(x))
    if _bot_id['v'] is None:
        me = (_sg._tg('getMe').get('result') or {}).get('id')
        if me:
            _bot_id['v'] = int(me)
    if _bot_id['v']:
        ids.add(_bot_id['v'])
    return ids


def _uid(payload):
    try:
        return int(payload.get('user_id'))
    except (TypeError, ValueError):
        raise ValueError('user_id가 숫자가 아닙니다')


def _guard(uid):
    if uid in protected_ids():
        raise PermissionError('운영 계정·봇은 내보내거나 차단할 수 없습니다')


# ── 방 ─────────────────────────────────────────────────────
def _rooms(sb):
    rows = sb.table('rooms').select('id,name,chat_id').execute().data or []
    out = []
    for r in rows:
        c = str(r.get('chat_id') or '').strip()
        if not c:
            continue
        out.append({'room_id': r['id'], 'name': r['name'],
                    'cid': int(c) if c.lstrip('-').isdigit() else c})
    return out


_IN = ('member', 'administrator', 'creator')


def lookup_by_id(sb, uid):
    """숫자 id가 어느 방에 있고 어느 방에서 차단됐는지 — 봇 getChatMember, 방마다 한 번."""
    rooms = _rooms(sb)
    inside, banned, user = [], [], None
    for r in rooms:
        res = _sg._tg('getChatMember', chat_id=r['cid'], user_id=int(uid))
        if not res.get('ok'):
            continue                              # 'user not found' 등 — 텔레그램이 모르는 id
        m = res.get('result') or {}
        user = user or m.get('user')
        st = m.get('status')
        if st in _IN or (st == 'restricted' and m.get('is_member')):
            inside.append({'room_id': r['room_id'], 'name': r['name'],
                           'admin': st in ('administrator', 'creator')})
        elif st == 'kicked':
            banned.append(r['name'])
    name, username = '', ''
    if user:
        name = ' '.join(x for x in (user.get('first_name'), user.get('last_name')) if x).strip()
        username = ('@' + user['username']) if user.get('username') else ''
    return {
        'id': int(uid), 'name': name or str(uid), 'username': username,
        'rooms': [x['name'] for x in inside], 'room_list': inside,
        'banned_rooms': banned, 'rooms_total': len(rooms),
        'last_seen': None, 'known': user is not None,
    }


# ── 요청 처리 ───────────────────────────────────────────────
def _search(sb, payload, by):
    q = str(payload.get('q') or '').strip()
    if not q or len(q) > 40:
        raise ValueError('찾을 말을 1~40자로 넣으세요')
    t0 = time.time()
    if q.lstrip('-').isdigit():
        mode, members = 'id', [lookup_by_id(sb, int(q))]
    else:
        try:
            import inactive_kick as _ik
        except Exception as e:
            raise RuntimeError(f'관리자 계정 모듈을 불러오지 못했습니다: {e}')
        try:
            if q.startswith('@'):
                uid, nm = _ik.resolve_username(q)
                m = lookup_by_id(sb, uid)
                if m['name'] == str(uid):
                    m['name'] = nm
                mode, members = 'id', [m]
            else:
                mode, members = 'name', _ik.search_members(q, limit=20)
        except _ik.SessionExpired:
            raise RuntimeError(RELOGIN_APP)
        except ValueError as e:
            raise ValueError(f'{q}: {e}')
    prot = protected_ids()
    for m in members:
        m['protected'] = m['id'] in prot
    log.info(f"[member_admin] 검색 '{q}' → {len(members)}명 ({mode}, {round(time.time() - t0)}초)")
    return {'mode': mode, 'q': q, 'members': members, 'took': round(time.time() - t0)}


def _kick(sb, payload, by):
    uid = _uid(payload)
    _guard(uid)
    try:
        rid = int(payload.get('room_id'))
    except (TypeError, ValueError):
        raise ValueError('room_id가 숫자가 아닙니다')
    room = next((r for r in _rooms(sb) if r['room_id'] == rid), None)
    if not room:
        raise ValueError('방을 찾을 수 없습니다(채팅방 번호가 없는 방)')
    st = ((_sg._tg('getChatMember', chat_id=room['cid'], user_id=uid).get('result') or {}).get('status'))
    if st in ('administrator', 'creator'):
        raise PermissionError(f"{room['name']} 방 관리자는 내보낼 수 없습니다")
    if st not in _IN and st != 'restricted':
        return {'ok': False, 'room': room['name'], 'already': st or 'unknown'}
    b = _sg._tg('banChatMember', chat_id=room['cid'], user_id=uid)
    if not b.get('ok'):
        raise RuntimeError(f"내보내기 실패({room['name']}): {b.get('description', '')}")
    _sg._tg('unbanChatMember', chat_id=room['cid'], user_id=uid, only_if_banned=True)   # 다시 들어올 수 있게
    ban_log.record('kick_room', uid, name=payload.get('name', ''), room_name=room['name'],
                   rooms_ok=1, rooms_total=1, source='app', reason=payload.get('reason', ''), by=by)
    return {'ok': True, 'room': room['name']}


def _ban_all(sb, payload, by):
    uid = _uid(payload)
    _guard(uid)
    reason = (str(payload.get('reason') or '').strip() or '앱 멤버 관리')[:200]
    res, total = _sg.ban_many([uid], source='app', reason=reason,
                              names={uid: payload.get('name', '')}, by=by)
    return {'rooms_ok': res[uid], 'rooms_total': total}


def _unban_all(sb, payload, by):
    uid = _uid(payload)
    n = _sg.unban_all(uid, source='app', reason=(str(payload.get('reason') or '').strip() or '앱 멤버 관리')[:200],
                      name=payload.get('name', ''), by=by)
    return {'rooms_ok': n}


_HANDLERS = {
    'member_search': _search,
    'member_kick': _kick,
    'member_ban_all': _ban_all,
    'member_unban_all': _unban_all,
}


def handle(rtype, sb, payload, by):
    """bot_requests._process_one이 부른다 — admin 확인 뒤 처리, 결과 dict(→ bot_requests.result)."""
    require_admin(sb, by)
    return _HANDLERS[rtype](sb, payload or {}, by)
