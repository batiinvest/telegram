# -*- coding: utf-8 -*-
"""market_warnings — 거래소 시장경보 지정 종목 알림 (외부 네트워크·DB 불요).

지키려는 것(2026-12-22 사용자 지적 "가독성이 안 좋다" + 대조에서 찾은 누락):
  · 전날 투자주의였다가 투자경고로 올라간 종목도 나온다(예전엔 빠졌다 — 한 달 49건 중 35건).
  · 한 줄에 한 종목, 중요한 구역부터, 투자주의는 지정 사유별로 묶는다.
  · 안내 문장은 맨 끝에 모으고, 그날 나온 구역 것만 적는다. 본문에는 이모지를 넣지 않는다.
  · 거래소 자료를 못 받으면 시세 코드로 만들고 사유가 빠졌다고 알린다(지어내지 않는다).
"""
import re
import sys
import types

import pytest

import market_warnings as mw

DAY, PREV = '2026-12-22', '2026-12-21'


def _row(code, name, reason=None, day='2026/12/22', mkt='KSQ'):
    r = {'ISU_CD': code, 'ISU_NM': name, 'MKT_ID': mkt, 'DESIGN_DD': day}
    if reason:
        r['SPOT_WTC_DTEC_DTL_TP_NM'] = reason
    return r


CARE = [
    _row('032830', '삼성생명', '매매관여과다종목', mkt='STK'),
    _row('069410', '엔텔스', '매매관여과다종목'), _row('069410', '엔텔스', '소수지점/계좌'),   # 사유 둘 = 행 둘
    _row('297890', 'HB솔루션', '소수지점/계좌'), _row('298690', '에어부산', '소수지점/계좌', mkt='STK'),
    _row('123840', '뉴온', '투자경고 지정예고'),
    _row('389030', '지니너스', '투자경고 지정예고'), _row('389030', '지니너스', '소수계좌 매수관여 과다'),
    _row('150900', '파수AI', '투자경고 지정해제'),
    _row('999999', '어제종목', '소수지점/계좌', day='2026/12/21'),
]
WARN = [_row('498150', '엠비디'), _row('217880', '틸론', mkt='KNX'), _row('196700', '웹스', day='2026/12/21')]


def test_message_layout():
    msg = mw.build_message(DAY, mw.from_krx(CARE, WARN, [], DAY))
    assert msg == (
        '📢 <b>거래소 시장경보 종목 · 12월 22일(화)</b>\n'
        '\n'
        '<b>투자경고 지정</b> 2종목\n• 엠비디\n• 틸론 (코넥스)\n'
        '\n'
        '<b>투자경고 지정예고</b> 2종목\n• 뉴온\n• 지니너스 (급등 뒤 소수 계좌 매수 과다)\n'
        '\n'
        '<b>투자경고 해제</b> 1종목\n• 파수AI\n'
        '\n'
        '<b>투자주의</b> 4종목\n'
        '\n'
        '소수 계좌 거래 집중\n• HB솔루션\n• 에어부산\n'
        '\n'
        '소수 계좌 거래 집중 + 특정 계좌 관여 과다\n• 엔텔스\n'
        '\n'
        '특정 계좌 관여 과다\n• 삼성생명\n'
        '\n'
        '<blockquote>'
        '<b>투자경고</b> 신용융자로 살 수 없음. 이틀간 40%(코넥스 20%) 이상 오르면 하루 거래정지될 수 있음\n'
        '<b>지정예고</b> 10거래일 안에 급등 요건을 다시 채우면 투자경고로 지정\n'
        '<b>해제</b> 10거래일 안에 이틀간 40% 이상 오르면 재지정될 수 있음\n'
        '<b>투자주의</b> 하루만 적용. 매매 제한 없음'
        '</blockquote>')


def test_body_has_no_emoji_and_one_stock_per_line():
    msg = mw.build_message(DAY, mw.from_krx(CARE, WARN, [_row('208640', '썸에이지')], DAY))
    head, body = msg.split('\n', 1)
    assert head.startswith('📢 ')
    assert not re.search('[\U0001F000-\U0001FAFF\u2600-\u27BF\u2139\uFE0F]', body)
    assert body.index('투자위험 지정') < body.index('투자경고 지정') < body.index('투자주의')
    bullets = [ln for ln in body.split('\n') if ln.startswith('• ')]
    assert len(bullets) == 1 + 2 + 2 + 1 + 4 and len(set(bullets)) == len(bullets)   # 한 종목은 한 번만


def test_only_that_day_and_unknown_reason_kept():
    g = mw.from_krx([_row('1', '새사유&종목', '처음 보는 사유'), _row('2', '어제', '종가급변', day='2026/12/21')],
                    [_row('3', '옛경고', day='2026/12/18')], [], DAY)
    assert [s.name for s in g['care']] == ['새사유&종목'] and g['care'][0].reasons == ('처음 보는 사유',)
    assert not g['warn']
    msg = mw.build_message(DAY, g)
    assert '처음 보는 사유\n• 새사유&amp;종목' in msg          # 모르는 사유는 그대로, &는 이스케이프
    assert '투자경고' not in msg                              # 나오지 않은 구역의 안내는 넣지 않는다


def test_down_from_risk_is_marked():
    g = mw.from_krx([], [_row('208640', '썸에이지')], [], DAY, prev_codes={'208640': '03'})
    assert '• 썸에이지 (투자위험에서 내려옴)' in mw.build_message(DAY, g)


def test_nothing_designated_means_no_message():
    assert mw.build_message(DAY, mw.from_krx([], [_row('3', '옛경고', day='2026/12/18')], [], DAY)) == ''


# ── 거래소 자료를 못 받은 날 — 시세 코드 ─────────────────────────────────────

def _code(code, name, warn):
    return {'stock_code': code, 'corp_name': name, 'market_warn_code': warn}


TODAY = [_code('498150', '엠비디', '02'), _code('196700', '웹스', '02'), _code('150900', '파수AI', '01'),
         _code('101000', 'KS인더스트리', '01'), _code('032830', '삼성생명', '01'), _code('208640', '썸에이지', '03')]
YESTERDAY = {'498150': '01', '196700': '02', '150900': '02', '101000': '01', '208640': '02'}


def test_codes_catch_upgrades_and_releases():
    g = {k: [s.name for s in v] for k, v in mw.from_codes(TODAY, YESTERDAY).items()}
    assert g == {
        'risk': ['썸에이지'],                       # 02 → 03
        'warn': ['엠비디'],                         # 01 → 02 (예전엔 빠졌다). 02 → 02인 웹스는 이미 지정된 종목
        'notice': [],
        'release': ['파수AI'],                      # 02 → 01
        'care': ['KS인더스트리', '삼성생명'],         # 01 → 01도 오늘 다시 지정된 것
    }


class _Q:
    """market_data 조회 흉내 — 거래일 목록과 그날 경고 종목만 답한다."""

    def __init__(self, by_day):
        self.by_day, self.day, self.before, self.cols = by_day, None, None, ''

    def select(self, cols):
        self.cols = cols
        return self

    def eq(self, col, v):
        self.day = v
        return self

    def lt(self, col, v):
        self.before = v
        return self

    def neq(self, *a): return self
    def order(self, *a, **k): return self
    def limit(self, n): return self
    def range(self, a, b): return self

    def execute(self):
        if self.cols == 'base_date':
            days = sorted((d for d in self.by_day if not self.before or d < self.before), reverse=True)
            return types.SimpleNamespace(data=[{'base_date': d} for d in days[:1]])
        return types.SimpleNamespace(data=list(self.by_day.get(self.day, [])))


def _sb(by_day):
    return types.SimpleNamespace(table=lambda name: _Q(by_day))


SB = {DAY: TODAY, PREV: [_code(c, '', w) for c, w in YESTERDAY.items()]}


def test_make_uses_exchange_data():
    msg = mw.make(_sb(SB), fetch=lambda: (CARE, WARN, []))
    assert msg == mw.build_message(DAY, mw.from_krx(CARE, WARN, [], DAY))


@pytest.mark.parametrize('fetch', [
    lambda: (_ for _ in ()).throw(RuntimeError('KRX 로그인 실패')),            # 로그인·연결 실패
    lambda: ([_row('1', '내일종목', '종가급변', day='2026/12/23')], [], []),      # 지정일이 그날이 아님
])
def test_make_falls_back_and_says_reasons_are_missing(fetch):
    msg = mw.make(_sb(SB), fetch=fetch)
    assert msg.split('\n')[1] == '거래소 자료를 받지 못해 지정 사유는 빠졌습니다.'
    assert '<b>투자경고 지정</b> 1종목\n• 엠비디' in msg and '내일종목' not in msg


def test_make_without_previous_day_does_not_guess():
    def boom():
        raise RuntimeError('x')
    assert mw.make(_sb({DAY: TODAY}), fetch=boom) == ''
    assert mw.make(_sb({}), fetch=boom) == ''


def test_fetch_retries_once(monkeypatch):
    calls = []

    class Krx:
        def login(self):
            calls.append('login')
            if len(calls) == 1:
                raise RuntimeError('KRX 로그인 실패')

        def get(self, bld, **kw):
            calls.append((bld[-5:], kw.get('inqTp')))
            return {'output': [{'ISU_CD': bld[-5:]}]}

    monkeypatch.setitem(sys.modules, 'collect_active_etf', types.SimpleNamespace(Krx=Krx))
    care, warn, risk = mw.fetch_krx(wait=0)
    assert calls == ['login', 'login', ('22801', '1'), ('23101', None), ('23401', None)]
    assert (care[0]['ISU_CD'], warn[0]['ISU_CD'], risk[0]['ISU_CD']) == ('22801', '23101', '23401')


@pytest.mark.parametrize('empty', [mw.BLD_CARE, mw.BLD_WARN])
def test_fetch_empty_answer_is_a_failure(monkeypatch, empty):
    """한쪽 목록만 비어도 실패로 본다 — 그대로 보내면 그 구역이 소리 없이 빠진다."""
    class Krx:
        def login(self): pass
        def get(self, bld, **kw): return {} if bld == empty else {'output': [{'ISU_CD': '1'}]}
    monkeypatch.setitem(sys.modules, 'collect_active_etf', types.SimpleNamespace(Krx=Krx))
    with pytest.raises(RuntimeError, match='비어 있음'):
        mw.fetch_krx(wait=0)
