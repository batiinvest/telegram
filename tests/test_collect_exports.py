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


def test_plain_http_error_still_retries(api):
    api.s = _Session({ce.PATH['nat']: _Resp(503, b'<html>busy</html>')})
    with pytest.raises(requests.HTTPError):
        api.items('nat', hsSgn='0402')
    assert len(api.s.calls) == 3
