# -*- coding: utf-8 -*-
"""뉴스봇 — 이름만 같은 다른 회사 기사 거르기 · 같은 소식 한 번만(2026-12-22 점검).

제목은 전부 12-08~17에 실제로 나간 기사. 외부 의존 없음(news_main은 test_news_bundle과 같은 스텁으로 불러온다)."""
import datetime as dt

import pytest

from test_news_bundle import _import_news_main

nm = _import_news_main()


@pytest.fixture(autouse=True)
def _names(monkeypatch):
    monkeypatch.setattr(nm, '_LISTED_NAMES', [
        '태광', '태광산업', '에스엠', '에스엠국일', '갤럭시아에스엠', '태웅', '태웅로직스', '스피어', 'MDS스피어',
        '디아이', '디아이동일', '농심', '농심홀딩스', '피엔티', '피엔티엠에스', 'ISC', '하이브', '현대모비스'])


@pytest.mark.parametrize('name,title', [
    ('태광', '태광산업, 케이조선 인수 철회…한국카본은 협의 지속'),
    ('태광', '태광그룹, 준법경영 체계 고도화···계열사 5곳 공정거래 평가 A등급'),
    ('태광', '멤레이비티, 태광파크에 유로스퀘어 계약 해지 통보'),
    ('에스엠', '에스엠국일, 대진기계 인수 본계약 체결…370억 규모'),
    ('에스엠', "소방청, 제18회 대한민국 소방산업대상 시상식 개최…지앤에스엠 대통령..."),
    ('에스엠', '조현준, 갤럭시아에스엠 지분 전량 딸에게 넘겼다…조인서 12.12% 확보'),
    ('태웅', "'100년의 꿈' 660억의 베팅…태웅로직스 성장공식, 적신호 '깜빡'"),
    ('스피어', '웍스피어 나인하이어, 대기업·중견기업 고객사 2년간 3배 이상 증가'),
    ('디아이', '디아이동일, 주식소각에 따른 변경상장 예정'),
    ('피엔티', '피엔티엠에스, 시가총액 200억원 미만 지속 시 관리종목 지정 우려'),
    ('ISC', 'KTC 기계ISC, 적십자병원 조직문화 진단 결과 공유…전문 분야 일터혁신...'),
    ('하이브', '캠프하이브, AI 콜트래킹 출시'),
    ('하이브', '모빌코리아, 제네시스 GV80 하이브리드용 기어오일 국내 생산 개시'),
])
def test_other_company_is_dropped(name, title):
    assert not nm.is_own_news([name], title)


@pytest.mark.parametrize('name,title', [
    ('태광', '태광, 미 LNG부터 데이터센터까지 플랜트 수주 호황…우주항공 추가 사...'),
    ('태광', '조선소 수주 잔고 효과 본격화…성광벤드·태광 무슨 이슈 있나'),
    ('태광', '태광 자회사 HYTC, 美 배터리 부품 공급계약 59억 해지'),
    ('태웅', '태웅, 기업설명회 개최'),
    ('디아이', '디아이 3만1400원, 반도체 검사장비주 강세 속 12.14% 상승'),
    ('ISC', "'4분기 최대 실적' ISC, 내년 'CPU와 ASIC'가 성장 견인"),
    ('하이브', '뉴진스 완전체 컴백은 없는데…민희진VS하이브, 오늘(9일) 255억 풋옵션...'),
    ('농심', '지주사 저평가 해소 기대감…LG·GS·농심홀딩스 주목'),      # 같은 그룹 지주사는 막지 않는다
])
def test_own_news_is_kept(name, title):
    assert nm.is_own_news([name], title)


def test_context_word_in_summary_and_alias():
    assert not nm.is_own_news(['현대모비스'], '복귀하지 못한 프림…스펠맨, 현대모비스와 일시 대체 연장', '프로농구 정관장이 …')
    assert nm.is_own_news(['큐리옥스바이오시스템즈', '큐리옥스'], '큐리옥스, 美 학회서 신제품 공개')


def _same(new, old, names=('한화오션',), nd='', od=''):
    return nm.same_story(nm.story_of(names, new, nd), nm.story_of(names, old, od))


def test_same_story_from_different_press():
    first = '한화오션, 3.2조원 LNG운반선 10척 수주…창사 이래 상선 단일계약 최대'
    assert _same('한화오션, 3.2조원 규모 LNG선 10척 수주… 상선 단일 최대 규모', first)
    body = '한화오션이 아시아 지역 선주로부터 LNG운반선 10척을 3조2222억원에 수주했다고 9일 공시했다. 상선 단일계약으로 최대다'
    assert _same('한화오션, 3.2조 수주 잭팟… 상선 단일 최대규모', first, nd=body, od=body)
    assert _same('SK하이닉스, 협력사 금융 지원 확대…저리 대출부터 납품대금 조기 지급...',
                 'SK하이닉스, 협력사 금융지원 확대…저리 대출부터 수출보증까지', ('SK하이닉스',))


def test_different_story_is_kept():
    first = '한화오션, 3.2조원 LNG운반선 10척 수주…창사 이래 상선 단일계약 최대'
    assert not _same('한화오션, 싱가포르 EPS서 2000억 규모 중형 가스선 첫 수주', first)
    assert not _same('한화오션 하청노조, 파업 계획 잠정 보류..정규직 노조 투표에 촉각', first)


def test_changed_outcome_is_never_dropped():
    """낱말이 거의 같아도 결과가 달라졌으면 새 소식이다."""
    old = '디앤디파마텍, 멧세라에 경구용 비만약 기술수출 계약 추진'
    assert not _same('디앤디파마텍, 멧세라에 경구용 비만약 기술수출 계약 해지 추진', old, ('디앤디파마텍',))
    assert not _same('엔켐, 회생절차 개시 신청 기각', '엔켐, 회생절차 개시 신청', ('엔켐',))


def test_threshold_zero_turns_it_off(monkeypatch):
    t = '한화오션, 3.2조원 LNG운반선 10척 수주'
    assert _same(t + '…상선 단일 최대', t + '…창사 이래 최대')
    monkeypatch.setattr(nm, 'STORY_SIM_THRESHOLD', 0)
    assert not _same(t + '…상선 단일 최대', t + '…창사 이래 최대')


def test_bot_drops_repeat_and_remembers_it():
    bot = nm.NaverNewsBot.__new__(nm.NaverNewsBot)
    bot._title_cache, bot._event_cache, bot._story_cache = {}, {}, {}
    bot._title_cache_ttl, bot._event_cache_ttl = dt.timedelta(hours=24), dt.timedelta(hours=6)
    a = '한화오션·한전기술, 부유식 원자력 발전선 공동개발 협약'
    b = "한화오션, 한전기술과 소형모듈원자로 적용 부유식 원전 공동개발 착수"
    d = '한화오션은 한국전력기술과 부유식 원자력 발전선 공동개발 업무협약을 체결했다고 밝혔다'
    assert not bot.is_duplicate(a, d, '한화오션', 'u1')
    bot._register_sent(a, d, '한화오션')
    assert bot.is_duplicate(b, d, '한화오션', 'u2')
    assert [main for _t, _s, main in bot._story_cache['한화오션']] == [True, False]
    assert not bot.is_duplicate(b, d, '삼성중공업', 'u3')            # 다른 종목 방은 따로 센다


def test_no_ops_notice_to_public_room():
    """네이버 한도 소진 안내가 종합방으로 가던 것(운영 알림은 관리자 방에만)."""
    import inspect
    assert 'DEFAULT_CHAT_ID,' not in inspect.getsource(nm.NaverNewsBot._wait_for_quota_reset)
