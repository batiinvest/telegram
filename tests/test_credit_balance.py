"""collect_credit_balance — 신용공여 잔고 출처 전환(data.go.kr → freesis) · 실패 감지 (DB·네트워크 불요).

지키려는 것(2026-12-12 발견): freesis가 2026-11-27 저녁부터 서버(미국 IP)를 막았는데 잡이 로그만 남기고
job_runs에 ok=True로 찍혀 2주 넘게 몰랐다.
  · data.go.kr 금액(원)을 freesis와 같은 백만원·반올림으로 저장한다(단위 착오는 저장 전에 멈춘다).
  · 출처가 모두 실패 · 0건 · 최신일 멈춤이면 예외로 올린다 → 잡이 실패로 기록한다.
  · 하루 밀린 발표나 휴장일은 멈춤으로 보지 않는다."""
import sys
import types
from datetime import datetime

import pytest

import collect_credit_balance as ccb


# ── 단위 환산 · 응답 해석 ────────────────────────────────────────────────

@pytest.mark.parametrize('v, want', [
    ('24982051499999', 24982051),
    ('24982051500000', 24982052),       # 0.5는 올림
    (24982051500000, 24982052),
    ('24,982,051,000,000', 24982051),
    ('36661000000.0', 36661),
    (0, 0),
    (None, None), ('', None), ('-', None), (True, None),
])
def test_won_to_mil(v, want):
    assert ccb._won_to_mil(v) == want


def test_datago_items_shapes():
    one = {'basDt': '20261210'}
    assert ccb._datago_items({'items': {'item': [one, one]}}) == [one, one]
    assert ccb._datago_items({'items': {'item': one}}) == [one]      # 한 건이면 dict로 온다
    assert ccb._datago_items({'items': ''}) == []                    # 0건이면 ''
    assert ccb._datago_items({}) == []
    assert ccb._datago_items(None) == []


def _api_item(ymd='20261210', whl=24982051_000000, scrs=18968629_000000, kosdaq=6013422_000000):
    return {'basDt': ymd, 'crdTrFingWhl': whl, 'crdTrFingScrs': scrs, 'crdTrFingKosdaq': kosdaq,
            'crdTrLndrWhl': 36661_000000, 'crdTrLndrScrs': 30000_000000, 'crdTrLndrKosdaq': 6661_000000,
            'sbscCapLn': 0, 'dpsgScrtMogFing': 24529310_000000}


def test_parse_datago_items_maps_every_column():
    recs = ccb.parse_datago_items([_api_item(), {'basDt': '2026-12-1'}, {'basDt': None}])
    assert recs == [{
        'base_date': '2026-12-10', 'loan_total': 24982051, 'loan_kospi': 18968629, 'loan_kosdaq': 6013422,
        'stock_loan_total': 36661, 'stock_loan_kospi': 30000, 'stock_loan_kosdaq': 6661,
        'subscription_loan': 0, 'secured_loan': 24529310,
    }]
    assert set(recs[0]) - {'base_date'} == set(ccb.FREESIS_FIELDS.values())   # 두 출처가 같은 컬럼을 채운다


def test_parse_freesis_rows():
    recs = ccb.parse_freesis_rows([{'TMPV1': '20261210', 'TMPV2': 24982051, 'TMPV3': 18968629, 'TMPV4': 6013422,
                                    'TMPV5': 36661, 'TMPV6': None, 'TMPV7': 1, 'TMPV8': 0, 'TMPV9': 24529310},
                                   {'TMPV1': '합계'}])
    assert len(recs) == 1 and recs[0]['base_date'] == '2026-12-10'
    assert recs[0]['loan_kosdaq'] == 6013422 and recs[0]['stock_loan_kospi'] is None


# ── 값 점검(저장 전) ─────────────────────────────────────────────────────

def _rec(t=24982051, k=18968629, q=6013422, d='2026-12-10'):
    return {'base_date': d, 'loan_total': t, 'loan_kospi': k, 'loan_kosdaq': q}


def test_check_sane_accepts_rounding_gap():
    ccb.check_sane([_rec(), _rec(t=24982052), _rec(t=24982050)])     # freesis도 시장별 반올림으로 ±1이 흔하다


@pytest.mark.parametrize('rec, word', [
    (_rec(t=24982051_000000, k=18968629_000000, q=6013422_000000), '단위'),   # 원 그대로 들어온 경우
    (_rec(t=249820, k=189686, q=60134), '단위'),                               # 억원
    (_rec(k=None), '비었음'),
    (_rec(t=25982051), '≠'),
])
def test_check_sane_rejects(rec, word):
    with pytest.raises(RuntimeError, match=word):
        ccb.check_sane([_rec(d='2026-12-09'), rec], 'data.go.kr')


# ── 출처 순서 ────────────────────────────────────────────────────────────

def test_fetch_falls_back_and_reports_every_source(monkeypatch):
    calls = []

    def no_key(s, e):
        calls.append('datago')
        raise RuntimeError('.env에 DATA_GO_KR_KEY(공공데이터포털 일반 인증키)가 없음')

    def ok(s, e):
        calls.append('freesis')
        return [_rec()]

    monkeypatch.setattr(ccb, 'SOURCES', (('data.go.kr', no_key), ('freesis', ok)))
    recs, src = ccb.fetch_credit_balance('20261128', '20261212')
    assert (src, calls, len(recs)) == ('freesis', ['datago', 'freesis'], 1)

    def timeout(s, e):
        raise ccb.requests.exceptions.ConnectTimeout('HTTPSConnectionPool(host=...) 아주 긴 문구')

    monkeypatch.setattr(ccb, 'SOURCES', (('data.go.kr', no_key), ('freesis', timeout)))
    with pytest.raises(RuntimeError) as ei:
        ccb.fetch_credit_balance('20261128', '20261212')
    assert str(ei.value) == ('data.go.kr: .env에 DATA_GO_KR_KEY(공공데이터포털 일반 인증키)가 없음'
                             ' · freesis: ConnectTimeout')      # requests 오류는 종류만 — 알림에서 안 잘린다


def test_fetch_zero_rows_and_bad_units_try_next_source(monkeypatch):
    monkeypatch.setattr(ccb, 'SOURCES', (('a', lambda s, e: []),
                                         ('b', lambda s, e: [_rec(t=1, k=1, q=0)]),
                                         ('c', lambda s, e: [_rec()])))
    recs, src = ccb.fetch_credit_balance('20261128', '20261212')
    assert src == 'c'

    monkeypatch.setattr(ccb, 'SOURCES', (('a', lambda s, e: []),))
    with pytest.raises(RuntimeError, match='a: 20261128~20261212 0건'):
        ccb.fetch_credit_balance('20261128', '20261212')


# ── data.go.kr 호출 ──────────────────────────────────────────────────────

class _Resp:
    def __init__(self, status, payload=None, text=''):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError('no json')
        return self._payload


def _ok_page(items, total):
    return _Resp(200, {'response': {'header': {'resultCode': '00', 'resultMsg': 'NORMAL SERVICE.'},
                                    'body': {'numOfRows': 2, 'pageNo': 1, 'totalCount': total,
                                             'items': {'item': items} if items else ''}}})


def test_fetch_datago_pages_and_exclusive_end(monkeypatch):
    monkeypatch.setenv('DATA_GO_KR_KEY', 'fake-key-for-test')
    monkeypatch.setattr(ccb, 'DATAGO_ROWS', 2)
    pages = [_ok_page([_api_item('20261208'), _api_item('20261209')], 3), _ok_page([_api_item('20261210')], 3)]
    seen = []

    def fake_get(url, params=None, timeout=None):
        seen.append(dict(params))
        return pages[len(seen) - 1]

    monkeypatch.setattr(ccb.requests, 'get', fake_get)
    monkeypatch.setattr(ccb.time, 'sleep', lambda s: None)
    recs = ccb.fetch_datago('20261128', '20261212')
    assert [r['base_date'] for r in recs] == ['2026-12-08', '2026-12-09', '2026-12-10']
    assert seen[0]['beginBasDt'] == '20261128' and seen[0]['endBasDt'] == '20261213'   # '미만' 조건이라 다음 날
    assert [p['pageNo'] for p in seen] == [1, 2] and seen[0]['resultType'] == 'json'


def test_fetch_datago_key_error_message_has_no_key(monkeypatch):
    monkeypatch.setenv('DATA_GO_KR_KEY', 'fake-key-for-test')
    body = {'OpenAPI_ServiceResponse': {'cmmMsgHeader': {'errMsg': 'SERVICE_KEY_IS_NOT_REGISTERED_ERROR',
                                                         'returnAuthMsg': '등록되지 않은 서비스키',
                                                         'returnReasonCode': '30'}}}
    monkeypatch.setattr(ccb.requests, 'get', lambda url, params=None, timeout=None: _Resp(403, body))
    with pytest.raises(RuntimeError) as ei:
        ccb.fetch_datago('20261128', '20261212')
    assert 'SERVICE_KEY_IS_NOT_REGISTERED_ERROR' in str(ei.value) and 'fake-key-for-test' not in str(ei.value)


def test_fetch_datago_xml_error(monkeypatch):
    monkeypatch.setenv('DATA_GO_KR_KEY', 'fake-key-for-test')
    xml = ('<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>'
           '<returnAuthMsg>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR</returnAuthMsg>'
           '</cmmMsgHeader></OpenAPI_ServiceResponse>')
    monkeypatch.setattr(ccb.requests, 'get', lambda url, params=None, timeout=None: _Resp(200, None, xml))
    with pytest.raises(RuntimeError, match='LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR'):
        ccb.fetch_datago('20261128', '20261212')


def test_fetch_datago_without_key(monkeypatch):
    monkeypatch.delenv('DATA_GO_KR_KEY', raising=False)
    monkeypatch.setattr(ccb, 'load_dotenv', lambda *a, **k: False)     # 서버 .env를 다시 읽는 자리
    with pytest.raises(RuntimeError, match='DATA_GO_KR_KEY'):
        ccb.fetch_datago('20261128', '20261212')


# ── 최신일 멈춤 ──────────────────────────────────────────────────────────

DEC = ['2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04',
       '2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10', '2026-12-11']
MON_1900 = datetime(2026, 12, 14, 19, 0)
MON_1030 = datetime(2026, 12, 14, 10, 30)


@pytest.mark.parametrize('latest, now, n', [
    ('2026-12-11', MON_1900, 0),    # 금요일분이 월요일 오후에 나왔다 — 정상
    ('2026-12-10', MON_1900, 1),    # 금요일분 발표가 밀림 — 봐준다
    ('2026-12-09', MON_1900, 2),    # 목 · 금 둘 다 없음 → 멈춤
    ('2026-12-10', MON_1030, 0),    # 오전엔 금요일분이 아직 안 나온 게 정상
    ('2026-12-09', MON_1030, 1),
    ('2026-12-08', MON_1030, 2),
    ('2026-11-25', datetime(2026, 12, 11, 10, 30), 10),   # 이번 사고: 11-26부터 비었음
])
def test_missing_trading_days(latest, now, n):
    cal = ['2026-11-26', '2026-11-27', '2026-11-30'] + DEC
    assert len(ccb.missing_trading_days(latest, cal, now)) == n


def test_missing_trading_days_skips_holidays():
    """추석처럼 긴 휴장 뒤 첫 거래일 — 달력(fear_greed_daily)에 휴장일이 없으니 멈춤으로 안 본다."""
    cal = ['2026-09-22', '2026-09-23', '2026-09-28', '2026-09-29']
    assert ccb.missing_trading_days('2026-09-22', cal, datetime(2026, 9, 28, 10, 30)) == []
    assert ccb.missing_trading_days('2026-09-23', cal, datetime(2026, 9, 29, 19, 0)) == ['2026-09-28']


class _FakeSB:
    """table().select().order().limit()/gt().lt().execute().data 흉내."""
    def __init__(self, data):
        self.data = data

    def table(self, name):
        return _FakeQ(self.data[name])


class _FakeQ:
    def __init__(self, rows):
        self.rows = list(rows)

    def select(self, *a):
        return self

    def order(self, col, desc=False):
        self.rows.sort(key=lambda r: r[col], reverse=desc)
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    def gt(self, col, v):
        self.rows = [r for r in self.rows if r[col] > v]
        return self

    def lt(self, col, v):
        self.rows = [r for r in self.rows if r[col] < v]
        return self

    def execute(self):
        return types.SimpleNamespace(data=self.rows)


def _sb(latest):
    return _FakeSB({ccb.TABLE: [{'base_date': '2026-12-01'}, {'base_date': latest}],
                    ccb.CAL_TABLE: [{'base_date': d} for d in DEC]})


def test_check_fresh():
    assert ccb.check_fresh(_sb('2026-12-11'), MON_1900) == '2026-12-11'
    assert ccb.check_fresh(_sb('2026-12-10'), MON_1900) == '2026-12-10'
    with pytest.raises(RuntimeError, match='2026-12-09에서 멈춤 — 발표됐어야 할 2거래일'):
        ccb.check_fresh(_sb('2026-12-09'), MON_1900)
    with pytest.raises(RuntimeError, match='비었음'):
        ccb.check_fresh(_FakeSB({ccb.TABLE: [], ccb.CAL_TABLE: []}), MON_1900)


def test_run_raises_when_stale_even_after_upsert(monkeypatch):
    """받기는 했는데 출처가 옛날 값만 줄 때 — 저장은 하고, 잡은 실패로 남긴다."""
    stored = []
    monkeypatch.setattr(ccb, 'fetch_credit_balance', lambda s, e: ([_rec(d='2026-12-09')], 'data.go.kr'))
    monkeypatch.setattr(ccb, 'get_supabase_client', lambda: _sb('2026-12-09'))
    monkeypatch.setattr(ccb, 'batch_upsert', lambda sb, t, recs, col, **kw: stored.extend(recs) or len(recs))
    monkeypatch.setattr(ccb, 'datetime', types.SimpleNamespace(now=lambda: MON_1900, strptime=datetime.strptime))
    with pytest.raises(RuntimeError, match='멈춤'):
        ccb.run()
    assert stored and stored[0]['base_date'] == '2026-12-09'


# ── 잡 기록: 본문이 mark_failed를 부르면 job_runs ok=False ──────────────────

@pytest.fixture
def ji(monkeypatch):
    """job_infra를 Supabase · 텔레그램 · KIS 없이 불러온다(스텁은 이 테스트 동안만)."""
    cfg = types.ModuleType('config')
    cfg.DEFAULT_CHAT_ID, cfg.INDUSTRY_CHAT_IDS, cfg.COMPANY_CHAT_IDS, cfg.COMPANY_CODES = '0', {}, {}, {}
    mgr = types.ModuleType('managers')
    mgr.market_timer = types.SimpleNamespace(is_kr_holiday=lambda: False)
    sa = types.ModuleType('stock_api')
    sent = []
    sa.send_telegram = lambda *a, **k: sent.append(a) or True
    for name, mod in (('config', cfg), ('managers', mgr), ('stock_api', sa),
                      ('supabase_bridge', types.ModuleType('supabase_bridge'))):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setenv('ADMIN_CHAT_ID', '-100777')     # DB가 없을 때 쓰는 관리자 방
    monkeypatch.delitem(sys.modules, 'job_infra', raising=False)
    import job_infra
    import job_state
    job_state._reset()
    job_infra._sent = sent
    yield job_infra
    job_state._reset()
    sys.modules.pop('job_infra', None)


def test_swallowed_error_with_mark_failed_is_recorded_as_failure(ji):
    @ji._job(holiday=True)
    def job_fake_credit():
        try:
            raise RuntimeError('data.go.kr: .env에 DATA_GO_KR_KEY가 없음 · freesis: ConnectTimeout')
        except Exception as e:
            ji.mark_failed(e)      # job_collect_credit_balance와 같은 모양

    job_fake_credit()
    res = ji._JOB_RESULTS['job_fake_credit']
    assert res['ok'] is False and 'freesis: ConnectTimeout' in res['error']
    assert ji._sent and '잡 실패' in ji._sent[0][1]
    assert ji._sent[0][0] == '-100777'                 # 종합방(DEFAULT_CHAT_ID)이 아니라 관리자 방
