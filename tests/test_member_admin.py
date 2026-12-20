# -*- coding: utf-8 -*-
"""앱 '멤버 관리'(member_admin) · 차단 기록(ban_log) 시험 — 12-20.

내보내기·차단은 되돌리기 번거로운 쓰기라 '누가 시킬 수 있나'와 '누구는 절대 안 되나'를 고정한다.
텔레그램·Supabase는 가짜로 바꿔 끼운다(네트워크 없음).
"""
import pytest

import ban_log
import member_admin as MA
import spam_guard as SG


# ── 가짜 Supabase ───────────────────────────────────────────
class _Q:
    def __init__(self, db, table):
        self.db, self.table, self.filters = db, table, {}

    def select(self, *_a, **_k):
        return self

    def eq(self, k, v):
        self.filters[k] = v
        return self

    def limit(self, *_a):
        return self

    def insert(self, row):
        self.db.inserted.append((self.table, row))
        return self

    def execute(self):
        rows = [r for r in self.db.tables.get(self.table, [])
                if all(r.get(k) == v for k, v in self.filters.items())]

        class R:
            data = rows
        return R()


class FakeSB:
    def __init__(self, tables=None):
        self.tables = tables or {}
        self.inserted = []

    def table(self, name):
        return _Q(self, name)


ROOMS = [
    {'id': 1, 'name': '알테오젠', 'chat_id': '-1001'},
    {'id': 2, 'name': '펩트론', 'chat_id': '-1002'},
    {'id': 3, 'name': '바이오 산업방', 'chat_id': '@Kbiochat'},
    {'id': 4, 'name': '미연결 방', 'chat_id': ''},
]
USERS = [{'id': 'u-admin', 'role': 'admin'}, {'id': 'u-editor', 'role': 'editor'}]


@pytest.fixture
def sb():
    return FakeSB({'rooms': ROOMS, 'app_users': USERS})


@pytest.fixture
def tg(monkeypatch):
    """가짜 텔레그램 — calls에 (method, params) 기록. members[(cid, uid)] = status."""
    state = {'calls': [], 'members': {}}

    def fake(method, **p):
        state['calls'].append((method, p))
        if method == 'getMe':
            return {'ok': True, 'result': {'id': 999}}
        if method == 'getChatMember':
            st = state['members'].get((p['chat_id'], p['user_id']))
            if st is None:
                return {'ok': False, 'description': 'user not found'}
            return {'ok': True, 'result': {'status': st,
                                           'user': {'id': p['user_id'], 'first_name': '홍길동', 'username': 'hong'}}}
        return {'ok': True, 'result': True}
    monkeypatch.setattr(SG, '_tg', fake)
    monkeypatch.setattr(SG, '_all_room_cids', lambda: [-1001, -1002, '@Kbiochat'])
    monkeypatch.setattr(MA, '_bot_id', {'v': None})
    return state


@pytest.fixture
def logs(monkeypatch):
    rows = []
    monkeypatch.setattr(ban_log, 'record', lambda action, uid, **kw: rows.append((action, int(uid), kw)) or True)
    return rows


# ── 권한 ───────────────────────────────────────────────────
def test_admin_only(sb, tg):
    with pytest.raises(PermissionError):
        MA.handle('member_ban_all', sb, {'user_id': 5}, 'u-editor')
    with pytest.raises(PermissionError):
        MA.handle('member_ban_all', sb, {'user_id': 5}, None)
    with pytest.raises(PermissionError):
        MA.handle('member_ban_all', sb, {'user_id': 5}, 'u-nobody')
    assert not [c for c in tg['calls'] if c[0] == 'banChatMember']


@pytest.mark.parametrize('uid', [533725430, 999])   # 관리자 본인(스태프 기본) · 봇 자신
def test_protected_never_banned_or_kicked(sb, tg, uid):
    for rtype in ('member_ban_all', 'member_kick'):
        with pytest.raises(PermissionError):
            MA.handle(rtype, sb, {'user_id': uid, 'room_id': 1}, 'u-admin')
    assert not [c for c in tg['calls'] if c[0] == 'banChatMember']


def test_kick_env_exempt(sb, tg, monkeypatch):
    monkeypatch.setenv('KICK_EXEMPT_IDS', '777, 888')
    with pytest.raises(PermissionError):
        MA.handle('member_kick', sb, {'user_id': 888, 'room_id': 1}, 'u-admin')


# ── 방에서 내보내기 ─────────────────────────────────────────
def test_kick_is_ban_then_unban_and_logged(sb, tg, logs):
    tg['members'][(-1001, 5)] = 'member'
    res = MA.handle('member_kick', sb, {'user_id': 5, 'room_id': 1, 'name': '홍길동'}, 'u-admin')
    assert res == {'ok': True, 'room': '알테오젠'}
    seq = [m for m, _ in tg['calls'] if m in ('banChatMember', 'unbanChatMember')]
    assert seq == ['banChatMember', 'unbanChatMember']          # 다시 들어올 수 있게 풀어 둔다
    assert logs == [('kick_room', 5, {'name': '홍길동', 'room_name': '알테오젠', 'rooms_ok': 1, 'rooms_total': 1,
                                      'source': 'app', 'reason': '', 'by': 'u-admin'})]


def test_kick_room_admin_refused(sb, tg):
    tg['members'][(-1001, 5)] = 'administrator'
    with pytest.raises(PermissionError):
        MA.handle('member_kick', sb, {'user_id': 5, 'room_id': 1}, 'u-admin')


def test_kick_not_in_room_is_noop(sb, tg, logs):
    tg['members'][(-1001, 5)] = 'left'
    res = MA.handle('member_kick', sb, {'user_id': 5, 'room_id': 1}, 'u-admin')
    assert res['ok'] is False and res['already'] == 'left'
    assert not [c for c in tg['calls'] if c[0] == 'banChatMember'] and not logs


def test_kick_unknown_room(sb, tg):
    with pytest.raises(ValueError):
        MA.handle('member_kick', sb, {'user_id': 5, 'room_id': 4}, 'u-admin')   # chat_id 없는 방


# ── 숫자 id 찾기 ────────────────────────────────────────────
def test_lookup_by_id(sb, tg):
    tg['members'][(-1001, 5)] = 'member'
    tg['members'][(-1002, 5)] = 'kicked'
    tg['members'][('@Kbiochat', 5)] = 'administrator'
    m = MA.lookup_by_id(sb, 5)
    assert m['name'] == '홍길동' and m['username'] == '@hong' and m['known']
    assert [r['name'] for r in m['room_list']] == ['알테오젠', '바이오 산업방']
    assert m['room_list'][1]['admin'] is True
    assert m['banned_rooms'] == ['펩트론'] and m['rooms_total'] == 3


def test_search_numeric_marks_protected(sb, tg):
    res = MA.handle('member_search', sb, {'q': '533725430'}, 'u-admin')
    assert res['mode'] == 'id' and res['members'][0]['protected'] is True


@pytest.mark.parametrize('q', ['', '   ', 'x' * 41])
def test_search_bad_query(sb, tg, q):
    with pytest.raises(ValueError):
        MA.handle('member_search', sb, {'q': q}, 'u-admin')


# ── 차단 기록이 차단 함수에 붙어 있다 ─────────────────────────
def test_ban_many_logs_each_user(tg, logs):
    res, total = SG.ban_many([5, 6], source='auto', reason='피싱', names={5: '가'})
    assert total == 3 and res == {5: 3, 6: 3}
    assert [(a, u) for a, u, _ in logs] == [('ban_all', 5), ('ban_all', 6)]
    assert logs[0][2]['name'] == '가' and logs[0][2]['source'] == 'auto' and logs[1][2]['name'] == ''


def test_ban_all_default_source_is_bot(tg, logs):
    assert SG.ban_all(5) == 3
    assert logs[0][2]['source'] == 'bot'


def test_unban_all_logs(tg, logs):
    assert SG.unban_all(5, name='가') == 3
    assert logs == [('unban_all', 5, {'name': '가', 'rooms_ok': 3, 'rooms_total': 3,
                                      'source': 'bot', 'reason': '', 'by': None})]


def test_ban_in_logs_only_when_ok(tg, logs, monkeypatch):
    assert SG.ban_in(-1001, 5, room_name='알테오젠') is True
    monkeypatch.setattr(SG, '_tg', lambda m, **p: {'ok': False})
    assert SG.ban_in(-1001, 6) is False
    assert [(a, u) for a, u, _ in logs] == [('ban_room', 5)]


# ── 기록 모듈 자체 ──────────────────────────────────────────
def test_record_rejects_unknown_values():
    assert ban_log.record('nuke', 5) is False
    assert ban_log.record('ban_all', 5, source='hacker') is False
    assert ban_log.record('ban_all', 'abc') is False


def test_record_swallows_db_error(monkeypatch):
    import db_client

    def boom():
        raise RuntimeError('relation "member_bans" does not exist')
    monkeypatch.setattr(db_client, 'get_supabase_client', boom)
    assert ban_log.record('ban_all', 5) is False      # 표가 없어도 예외 없이 넘어간다
