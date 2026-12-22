# -*- coding: utf-8 -*-
"""저녁 공시 요약 — 주요 공시가 말없이 빠지지 않는다(2026-12-22 점검).

공시 이름과 본문 줄은 전부 실제로 나간 것(8~12월). 원문은 test_message_review_1222와 같은 스텁으로 넣는다."""
import re

import pytest

import disclosure_digest as dd
from test_message_review_1222 import digest

INNO = ("📌 케이캡(tegoprazan) 유럽 기술수출 계약 체결\n"
        "  • 계약상대방: A. Menarini International -국가 : 이탈리아 -최근 사업연도 매출액 : 48.9억유로(약 7조 473억원)\n"
        "  • 계약금액:\n      최대 529,500,000유로 (약 7,631억원)\n"
        "      세부 항목별 금액은 계약 상대방과의 비밀유지 합의에 따라 비공개함")


@pytest.mark.parametrize('nm, detail, line', [
    ('투자판단관련주요경영사항 (케이캡(tegoprazan) 유럽 기술수출 계약 체결)', INNO,
     '• 회사 — 케이캡(tegoprazan) 유럽 기술수출 계약 체결 · 최대 529,500,000유로 (약 7,631억원)'),
    ('투자판단관련주요경영사항 (케이캡(tegoprazan) 일본 공동개발 및 기술수출 계약 체결)',
     '📌 …\n  • 계약상대방: Fuji -최근 사업연도 매출액 : 623.9억엔(약 5,095억원)\n  • 총 계약금 및 항목별 계약금액은 비공개',
     '• 회사 — 케이캡(tegoprazan) 일본 공동개발 및 기술수출 계약 체결 · 금액 비공개'),   # 상대방 매출을 계약금액으로 적지 않는다
    ('투자판단관련주요경영사항 (경구용 비만치료제 기술이전 계약 해지청구권 행사 통지)', '',
     '• 회사 — 경구용 비만치료제 기술이전 계약 해지청구권 행사 통지'),
    ('투자판단관련주요경영사항(임상시험계획승인신청등결정)', '📌 AMB303의 제 1상 임상시험계획 승인',
     '• 회사 — AMB303의 제 1상 임상시험계획 승인'),
    ('투자판단관련주요경영사항', '📌 완도금일 해상풍력 발전사업 LOA 수령', '• 회사 — 완도금일 해상풍력 발전사업 LOA 수령'),
    ('주요사항보고서(전환사채권발행결정)', '💰 발행금액: 1,500억원\n💵 전환가액: 17,370원/주',
     '• 회사 전환사채 1,500억원 발행 결정 · 전환가 17,370원'),
    ('주요사항보고서(신주인수권부사채권발행결정)', '💰 발행금액: 1,000억원\n💵 전환가액: 43,704원/주',
     '• 회사 신주인수권부사채 1,000억원 발행 결정 · 행사가 43,704원'),
    ('기타주요경영사항 (제5회 무기명식 무보증 사모 전환사채권 발행결정 철회)', '',
     '• 회사 제5회 무기명식 무보증 사모 전환사채권 발행결정 철회'),
    ('전환사채(해외전환사채포함)발행후만기전사채취득', '💰 취득 권면총액: 11억원 (취득금액 11억원)',
     '• 회사 전환사채 11억원 만기 전 취득'),
    ('유상증자또는주식관련사채등의발행결과(자율공시)',
     '📢 유상증자 발행결과\n📋 국내사모 전환사채 발행 · 제11회\n💰 조달금액: 160억원', '• 회사 전환사채 160억원 발행 완료'),
    ('증권발행결과(자율공시) (제3자배정 유상증자)', '📋 제3자배정 유상증자 · 보통주\n💰 조달금액: 999억원',
     '• 회사 유상증자 999억원 발행 완료'),
    ('주요사항보고서(무상증자결정)', '🎁 무상배정: 1주당 2주', '• 회사 무상증자 1주당 2주'),
    ('유상증자1차발행가액결정', '💰 1차 발행가액: 6,720원 (액면 500원)', '• 회사 유상증자 1차 발행가 6,720원'),
    ('유상증자최종발행가액확정', '2. 확정발행가액(1주당): 가. 확정가액(원) 9,940', '• 회사 유상증자 확정 발행가 9,940원'),
    ('유상증자또는주식관련사채등의청약결과', '📊 청약률: 105.2%', '• 회사 청약률 105.2% (초과청약)'),
    ('현금ㆍ현물배당결정', '💰 결산배당 · 현금배당\n💵 1주당 600원 (시가배당률 3.51%)',
     '• 회사 결산배당 1주당 600원 (시가배당률 3.51%)'),
    ('영업양도결정(종속회사의주요경영사항)', '', '• 회사 종속회사 영업양도 결정'),
    ('소송등의제기ㆍ신청(일정금액이상의청구)', '⚖️ 사건: 집행판결\n💰 청구금액: 138억원 (자기자본 대비 4.1%)',
     '• 회사 — 소송 제기(집행판결) · 청구 138억원 (자기자본 대비 4.1%)'),
    ('반기또는분기매출액미달사실발생', '', '• 회사 — 반기또는분기매출액미달사실발생'),       # 모르는 종류도 이름은 남는다
])
def test_every_kind_gets_a_line(monkeypatch, nm, detail, line):
    assert line in digest(monkeypatch, [('회사', 'major', nm)], {'1': detail}).split('\n')


def test_reversed_meaning_is_gone(monkeypatch):
    """해지가 새 수주로, 철회가 증자 결정으로, 시장조성 계약이 공급계약으로 실리던 것."""
    t = digest(monkeypatch, [('에이치와이티씨', 'major', '단일판매ㆍ공급계약해지'),
                             ('크라우드웍스', 'major', '기타주요경영사항 (제3자배정 유상증자결정 철회)'),
                             ('한국경제TV', 'major', '유동성공급계약의체결')], {'1': '🏢 상대방: HLBMA LLC'})
    assert '공급계약·수주' not in t
    assert '✂️ <b>공급계약 해지</b> (상대방)\n• 에이치와이티씨 — HLBMA LLC' in t
    assert '• 크라우드웍스 제3자배정 유상증자결정 철회' in t
    assert '한국경제TV' not in t and '유동성공급계약 1건' in t


def test_left_out_filings_are_counted(monkeypatch):
    rows = [('가', 'major', '[기재정정]단일판매ㆍ공급계약체결'), ('나', 'major', '[기재정정]단일판매ㆍ공급계약체결'),
            ('다', 'major', '현금ㆍ현물배당을위한주주명부폐쇄(기준일)결정'), ('라', 'normal', '대표이사변경'),
            ('마', 'skip', '임원ㆍ주요주주특정증권등소유상황보고서')]
    assert digest(monkeypatch, rows).split('\n')[-1] == (
        '<i>※ 뺀 공시: 정정 2건 · 배당·권리 기준일 1건 · 일반 등급 1건 · 지분보고 등 1건 — 자세한 내용은 종목방</i>')


def test_long_lists_say_how_many_more(monkeypatch):
    rows = [(f'회사{i}', 'major', '주식소각결정') for i in range(13)]
    rows += [(f'우려{i}', 'urgent', '기타시장안내 (주가 미달에 따른 상장폐지 우려 관련 안내)') for i in range(10)]
    rows += [(f'계약{i}', 'major', '단일판매ㆍ공급계약체결') for i in range(45)]
    t = digest(monkeypatch, rows)
    assert t.count(' 주식소각 결정') == 10 and '• 외 3곳' in t
    assert '상장폐지 우려 10곳' in t and ' 외 2곳' in t
    assert '• 외 37건' in t                                    # 본문을 다 못 연 계약까지 센다


def test_filing_survives_a_parser_error(monkeypatch):
    import sys
    t0 = [('코미코', 'major', '주요사항보고서(전환사채권발행결정)')]
    digest(monkeypatch, t0)
    monkeypatch.setattr(sys.modules['dart_parser'], 'get_disclosure_detail',
                        lambda *a: (_ for _ in ()).throw(ValueError('원문 없음')))
    import types, datetime
    q = types.SimpleNamespace(execute=lambda: types.SimpleNamespace(
        data=[{'target': '코미코', 'content': f'[공시/major] {t0[0][2]} #1'}]))
    for n in ('select', 'gte', 'lt', 'like', 'order', 'limit'):
        setattr(q, n, lambda *a, **k: q)
    t = dd.generate(types.SimpleNamespace(table=lambda _: q), day=datetime.date(2026, 12, 21))
    assert '• 코미코 — 전환사채권발행결정' in t


def test_known_names_all_have_a_place():
    """8~12월에 나간 주요 공시 이름 — 칸이 '그 밖'으로 떨어지지 않는다."""
    for nm in ('단일판매ㆍ공급계약체결', '최대주주변경', '주식소각결정', '회사합병결정', '회사분할결정', '주요사항보고서(유상증자결정)',
               '유무상증자결정(종속회사의주요경영사항)', '영업양수결정', '채무인수결정(자회사의 주요경영사항)',
               '전환청구권ㆍ신주인수권ㆍ교환청구권행사', '주요사항보고서(자기전환사채매도결정)'):
        assert dd._bucket(nm) in ('contract', 'gov', 'capital', 'bond'), nm
    assert re.match('-', dd._bucket('권리락 (무상증자)'))
