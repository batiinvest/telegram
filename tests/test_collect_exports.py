"""collect_exports — data.go.kr 포털 거절(키·활용신청·한도) 때 바로 접기 (DB·네트워크 불요).

지키려는 것(2026-12-14·15 발견): 키는 있는데 관세청 API 활용신청이 없어 포털이 403 + 코드 30을 돌려줬다.
수집기는 이를 일시 오류로 보고 577계열 × 3회를 70분 동안 묻고 ERROR 580여 줄을 남겼다(운영 알림 'ERROR 급증').
  · 포털 오류 응답(cmmMsgHeader returnReasonCode)은 다시 묻지 않는다.
  · 거절된 API는 그 회차에서 더 부르지 않는다(API마다 따로 — 하나만 막혀도 나머지는 받는다).
  · 일반 응답·네트워크 오류는 전처럼 3번까지 다시 묻는다."""
import pytest
import requests

import collect_exports as ce

NOT_REG = b'''<?xml version="1.0" encoding="UTF-8"?>
<OpenAPI_ServiceResponse>
<cmmMsgHeader>
  <errMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</errMsg>
  <returnAuthMsg>\xeb\x93\xb1\xeb\xa1\x9d\xeb\x90\x98\xec\xa7\x80 \xec\x95\x8a\xec\x9d\x80 \xec\x84\x9c\xeb\xb9\x84\xec\x8a\xa4\xed\x82\xa4</returnAuthMsg>
  <returnReasonCode>30</returnReasonCode>
</cmmMsgHeader>
</OpenAPI_ServiceResponse>
'''

OK = b'''<?xml version="1.0" encoding="UTF-8"?>
<response><header><resultCode>00</resultCode><resultMsg>NORMAL SERVICE.</resultMsg></header>
<body><items><item><year>2026.10</year><hsCode>8542</hsCode><expDlr>100</expDlr></item></items>
<totalCount>1</totalCount></body></response>'''


class _Resp:
    def __init__(self, status, content):
        self.status_code, self.content = status, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f'{self.status_code} Client Error')


class _Session:
    def __init__(self, by_path):
        self.by_path, self.calls = by_path, []

    def get(self, url, params=None, timeout=None):
        self.calls.append(url)
        for k, v in self.by_path.items():
            if url.endswith(k):
                if isinstance(v, Exception):
                    raise v
                return v
        raise AssertionError(url)


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv('DATA_GO_KR_KEY', 'x' * 64)
    monkeypatch.setattr(ce, 'PAUSE', 0)
    monkeypatch.setattr(ce.time, 'sleep', lambda s: None)
    return ce.Customs()


def test_gateway_reason():
    assert ce._gateway_reason(NOT_REG) == ('30', 'SERVICE_KEY_IS_NOT_REGISTERED_ERROR')
    assert ce._gateway_reason(OK) is None
    assert ce._gateway_reason(b'') is None
    assert ce._gateway_reason(b'<cmmMsgHeader><broken') is None


def test_not_registered_stops_after_one_call(api):
    api.s = _Session({ce.PATH['nat']: _Resp(403, NOT_REG)})
    with pytest.raises(ce.ApiFatal, match='30'):
        api.items('nat', hsSgn='0402')
    with pytest.raises(ce.ApiFatal):     # 같은 API는 더 부르지 않는다
        api.items('nat', hsSgn='8542')
    assert len(api.s.calls) == 1
    assert '활용신청' in api.dead['nat']


def test_dead_is_per_api(api):
    api.s = _Session({ce.PATH['nat']: _Resp(403, NOT_REG), ce.PATH['cnty']: _Resp(200, OK)})
    with pytest.raises(ce.ApiFatal):
        api.items('nat', hsSgn='0402')
    rows = api.items('cnty', hsSgn='8542', cntyCd='US')
    assert rows and rows[0]['expDlr'] == '100'
    assert set(api.dead) == {'nat'}


def test_network_error_still_retries(api):
    api.s = _Session({ce.PATH['nat']: requests.ConnectionError('boom')})
    with pytest.raises(requests.ConnectionError):
        api.items('nat', hsSgn='0402')
    assert len(api.s.calls) == 3
    assert not api.dead


APP_ERR = b'''<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>APPLICATION_ERROR</errMsg>
<returnAuthMsg>APPLICATION_ERROR</returnAuthMsg><returnReasonCode>01</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>'''


class _Seq(_Session):
    """같은 주소에 차례로 다른 응답"""
    def __init__(self, seq):
        super().__init__({})
        self.seq = list(seq)

    def get(self, url, params=None, timeout=None):
        self.calls.append(url)
        return self.seq.pop(0)


def test_transient_gateway_error_retries_not_fatal(api):
    # 2026-12-17: 시군구 백필 중 01 APPLICATION_ERROR 한 번에 314쌍을 접었다 — 일시 오류는 다시 묻는다
    api.s = _Seq([_Resp(200, APP_ERR), _Resp(200, OK)])
    rows = api.items('nat', hsSgn='8542')
    assert rows and len(api.s.calls) == 2 and not api.dead


def test_transient_gateway_error_three_times_fails_series_only(api):
    api.s = _Seq([_Resp(200, APP_ERR)] * 3 + [_Resp(200, OK)])
    with pytest.raises(requests.HTTPError, match='일시 오류 01'):
        api.items('nat', hsSgn='8542')
    assert not api.dead
    assert api.items('nat', hsSgn='8541')       # 다음 계열은 계속 받는다


def test_api_error_keeps_code_and_message(api):
    bad = b'<response><header><resultCode>99</resultCode><resultMsg>\xec\xa1\xb4\xec\x9e\xac\xed\x95\x98\xec\xa7\x80 \xec\x95\x8a\xeb\x8a\x94 \xec\x8b\x9c\xeb\x8f\x84\xec\xbd\x94\xeb\x93\x9c\xec\x9e\x85\xeb\x8b\x88\xeb\x8b\xa4.</resultMsg></header></response>'
    api.s = _Session({ce.PATH['sgg']: _Resp(200, bad)})
    with pytest.raises(ce.ApiError) as e:
        api.items('sgg', HsSgn='190230', sidoCd='42')
    assert e.value.code == '99' and '시도코드' in e.value.msg
    assert len(api.s.calls) == 1 and not api.dead   # 포털 거절이 아니라 그 요청만의 오류


# ── 시군구 (2026-12-17 백필에서 발견) ─────────────────────────────────────

@pytest.mark.parametrize('sgg, city, want', [
    ('세종특별자치시', '세종시', True),          # 세종은 시도 이름 하나로 온다
    ('경기도 성남시 분당구', '성남시', True),
    ('강원특별자치도 원주시', '원주시', True),
    ('전남광주통합특별시 광산구', '광산구', True),
    ('경기도 고양시', '성남시', False),
])
def test_sgg_match(sgg, city, want):
    assert ce._sgg_match(sgg, city) is want


class _FakeApi:
    def __init__(self, by_code):
        self.by_code, self.asked = by_code, []

    def items(self, lvl, **p):
        self.asked.append(p['sidoCd'])
        v = self.by_code[p['sidoCd']]
        if isinstance(v, Exception):
            raise v
        return v


def test_fetch_sgg_skips_unknown_sido_code(monkeypatch):
    monkeypatch.setitem(ce.EI.SIDO, '강원', ['51', '42'])
    api = _FakeApi({'51': [{'priodTitle': '2026.08', 'sggNm': '강원특별자치도 원주시', 'expUsdAmt': '10', 'impUsdAmt': '1'}],
                    '42': ce.ApiError('sgg', '99', '존재하지 않는 시도코드입니다.')})
    rows = ce.fetch_sgg(api, '190230', '강원', '2026-08', '2026-08')
    assert rows == [('2026-08', '강원특별자치도 원주시', 10000.0, 1000.0)]   # 천 달러 → 달러


def test_sgg_amount_is_thousand_dollars():
    # 원본 「8월 확정」 두산(합) 2024-02 16,145,046달러 ↔ 시군구 API expUsdAmt 16144
    assert ce._kusd('16144') == 16144000
    assert abs(ce._kusd('16144') - 16145046) / 16145046 < 0.001     # 천 단위 버림 차이만 (달러로 읽으면 1/1000)
    assert ce._kusd('') is None and ce._kusd(None) is None and ce._kusd('0') == 0


def test_fetch_sgg_all_unknown_fails(monkeypatch):
    monkeypatch.setitem(ce.EI.SIDO, '강원', ['42'])
    api = _FakeApi({'42': ce.ApiError('sgg', '99', '존재하지 않는 시도코드입니다.')})
    with pytest.raises(RuntimeError, match='모두'):
        ce.fetch_sgg(api, '190230', '강원', '2026-08', '2026-08')


def test_fetch_sgg_other_api_error_raises(monkeypatch):
    monkeypatch.setitem(ce.EI.SIDO, '강원', ['51'])
    api = _FakeApi({'51': ce.ApiError('sgg', '01', 'APPLICATION ERROR')})
    with pytest.raises(ce.ApiError):
        ce.fetch_sgg(api, '190230', '강원', '2026-08', '2026-08')


def test_sido_codes_are_ones_api_knows():
    assert ce.EI.SIDO['강원'] == ['51'] and ce.EI.SIDO['전북'] == ['52']


def test_plain_http_error_still_retries(api):
    api.s = _Session({ce.PATH['nat']: _Resp(503, b'<html>busy</html>')})
    with pytest.raises(requests.HTTPError):
        api.items('nat', hsSgn='0402')
    assert len(api.s.calls) == 3


def test_part_until_month():
    flow, parts = ce.EI.parse_spec('854430#인천 연수구 + 8536#부산 강서구~2024-07 + 8504@US')
    assert flow == 'exp' and parts == [{'hs': '854430', 'cn': '', 'rg': '인천 연수구'},
                     {'hs': '8536', 'cn': '', 'rg': '부산 강서구', 'to': '2024-07'},
                     {'hs': '8504', 'cn': 'US', 'rg': ''}]


def test_sums_follow_original():
    """원본 합계 식 그대로(2026-12-28 사용자 결정) — 이상해 보여도 고치지 않는다."""
    it = {i['id']: i for i in ce.EI.items()}
    f177 = {(p['hs'], p['rg'], p.get('to')) for p in it['f177']['parts']}
    assert f177 == {('854430', '인천 연수구', None), ('854430', '인천 남동구', None), ('854430', '경기 화성시', None),
                    ('8536', '부산 강서구', '2024-07')}
    f074 = it['f074']['parts']
    assert all(p.get('to') == ('2024-07' if p['hs'] in ('8536', '8538') else None) for p in f074)
    assert sum('to' in p for p in f074) == 8
    assert [i for i, x in it.items() if any('to' in p for p in x['parts'])] == ['f074', 'f177']
    hynix = [('854232', '경기 이천시'), ('854232', '충북 청주시')]
    assert [(p['hs'], p['rg']) for p in it['f104']['parts']] == hynix
    assert [(p['hs'], p['rg']) for p in it['f103']['parts']] == hynix * 2
