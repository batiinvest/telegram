"""db_client — 공용 DB 연결은 HTTP/1.1, 끊긴 읽기는 다시 보낸다 (외부 네트워크 불요).

지키려는 것(2026-12-22 발견): supabase 기본 연결(HTTP/2)을 봇의 여러 스레드가 같이 써서 하루 5~10번
'Server disconnected'가 났고, 재시도 없는 자리에서 걸리면 데이터는 멀쩡한데 잡 실패 알림이 울리거나
(신용잔고) 그날 집계가 통째로 비었다(섹터요약).
  · 클라이언트는 HTTP/1.1로 붙는다.
  · 보내는 요청은 supabase 기본 클라이언트와 같다(주소 · 헤더 · 본문 · 제한시간).
  · 읽기만 다시 보낸다 — 쓰기는 두 번 들어갈 수 있어 한 번만 보낸다."""
import functools
import socket
import threading

import httpx
import pytest

import db_client

URL, KEY = 'https://example.supabase.co', 'test-key'
OK = {'status_code': 200, 'json': [{'a': 1}]}


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(db_client.time, 'sleep', lambda s: None)


@functools.lru_cache(maxsize=None)      # 만들 때마다 인증서를 읽어 느리다 — 종류마다 하나만
def _client(default=False):
    if default:
        from supabase import create_client
        return create_client(URL, KEY)
    return db_client.new_client(URL, KEY)


def _mock(handler, default=False):
    sb = _client(default)
    sb.postgrest.session._transport = httpx.MockTransport(handler)
    return sb


# ── 연결 방식 ────────────────────────────────────────────────────────────

def test_http1_with_default_timeout():
    s = db_client.new_client(URL, KEY).postgrest.session
    assert isinstance(s, db_client.DbHttpClient)
    assert s._transport._pool._http2 is False and s._transport._pool._http1 is True
    assert s.timeout == httpx.Timeout(120)


def test_singleton_and_bridge_use_new_client(monkeypatch):
    import supabase_bridge
    monkeypatch.setenv('SB_URL', URL)
    monkeypatch.setenv('SB_SERVICE_KEY', KEY)
    monkeypatch.setattr(db_client, '_client', None)
    a = db_client.get_supabase_client()
    assert a is db_client.get_supabase_client()
    assert isinstance(a.postgrest.session, db_client.DbHttpClient)
    monkeypatch.setattr(supabase_bridge, 'SB_URL', URL)
    monkeypatch.setattr(supabase_bridge, 'SB_KEY', KEY)
    b = supabase_bridge.SupabaseBridge()._get_client()
    assert isinstance(b.postgrest.session, db_client.DbHttpClient)


def test_missing_env_message(monkeypatch):
    for k in db_client._URL_KEYS + db_client._KEY_KEYS:
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match='환경변수 미설정'):
        db_client.new_client()


# ── 기본 클라이언트와 같은 요청을 보낸다 ─────────────────────────────────

CALLS = {
    'select': lambda sb: sb.table('t').select('a,b').eq('a', '1').in_('b', ['x', '한글']).order('a', desc=True).limit(3),
    'range': lambda sb: sb.table('t').select('*').range(1000, 1999),
    'count': lambda sb: sb.table('t').select('a', count='exact', head=True),
    'insert': lambda sb: sb.table('t').insert({'a': 1, 'b': '가'}),
    'upsert': lambda sb: sb.table('t').upsert([{'a': 1}, {'a': 2}], on_conflict='a'),
    'update': lambda sb: sb.table('t').update({'b': None}).eq('a', 1),
    'delete': lambda sb: sb.table('t').delete().lt('a', 5),
    'rpc': lambda sb: sb.rpc('fn', {'x': 1}),
}


@pytest.mark.parametrize('name', CALLS)
def test_same_request_as_default_client(name):
    seen = []

    def handler(req):
        seen.append((req.method, str(req.url), req.content, dict(req.headers), req.extensions.get('timeout')))
        return httpx.Response(**OK)

    for default in (True, False):
        CALLS[name](_mock(handler, default)).execute()
    assert len(seen) == 2 and seen[0] == seen[1]


# ── 읽기만 다시 보낸다 ───────────────────────────────────────────────────

def _flaky(fails, exc):
    n = {'sent': 0}

    def handler(req):
        n['sent'] += 1
        if n['sent'] <= fails:
            raise exc
        return httpx.Response(**OK)
    return handler, n


@pytest.mark.parametrize('exc', [
    httpx.RemoteProtocolError('Server disconnected'), httpx.ReadError('reset'),
    httpx.ConnectError('refused'), httpx.ConnectTimeout('timed out')])
@pytest.mark.parametrize('name', ['select', 'range', 'count'])
def test_dropped_read_is_resent(name, exc):
    handler, n = _flaky(2, exc)
    CALLS[name](_mock(handler)).execute()
    assert n['sent'] == 3


def test_read_gives_up_after_two_resends():
    handler, n = _flaky(9, httpx.RemoteProtocolError('Server disconnected'))
    with pytest.raises(httpx.RemoteProtocolError):
        CALLS['select'](_mock(handler)).execute()
    assert n['sent'] == 3


@pytest.mark.parametrize('name', ['insert', 'upsert', 'update', 'delete', 'rpc'])
def test_write_is_sent_once(name):
    handler, n = _flaky(1, httpx.RemoteProtocolError('Server disconnected'))
    with pytest.raises(httpx.RemoteProtocolError):
        CALLS[name](_mock(handler)).execute()
    assert n['sent'] == 1


def test_read_timeout_is_not_resent():
    handler, n = _flaky(1, httpx.ReadTimeout('timed out'))
    with pytest.raises(httpx.ReadTimeout):
        CALLS['select'](_mock(handler)).execute()
    assert n['sent'] == 1


# ── 진짜 소켓으로 끊어 보기 ──────────────────────────────────────────────

class _Server:
    """behave(몇 번째 연결인지) → 'ok'(답하고 말없이 끊음) · 'drop'(답 없이 끊음) · 'half'(본문 중간에 끊음)."""

    def __init__(self, behave):
        self.behave, self.requests, self.closed = behave, 0, threading.Event()
        self.sock = socket.create_server(('127.0.0.1', 0))
        self.url = 'http://127.0.0.1:%d' % self.sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        i = 0
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            i += 1
            data = b''
            while b'\r\n\r\n' not in data:
                data += c.recv(65536)
            head, body = data.split(b'\r\n\r\n', 1)
            want = next((int(h.split(b':')[1]) for h in head.split(b'\r\n')
                         if h.lower().startswith(b'content-length')), 0)
            while len(body) < want:
                body += c.recv(65536)
            self.requests += 1
            how = self.behave(i)
            if how != 'drop':
                out = b'[{"a":1}]'
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s'
                          % (len(out), out if how == 'ok' else out[:3]))
            c.close()
            self.closed.set()


@pytest.mark.parametrize('how', ['drop', 'half'])
def test_socket_dropped_read_recovers(how):
    srv = _Server(lambda i: how if i == 1 else 'ok')
    sb = db_client.new_client(srv.url, KEY)
    assert sb.table('t').select('a').execute().data == [{'a': 1}]
    assert srv.requests == 2


def test_socket_idle_close_is_noticed_before_write():
    """쉬는 사이 서버가 끊은 연결을 쓰기가 다시 쓰지 않는다 — HTTP/2는 여기서 Server disconnected로 죽는다."""
    srv = _Server(lambda i: 'ok')
    sb = db_client.new_client(srv.url, KEY)
    for _ in range(3):
        srv.closed.clear()
        assert sb.table('t').insert({'a': 1}).execute().data == [{'a': 1}]
        assert srv.closed.wait(5)
    assert srv.requests == 3
