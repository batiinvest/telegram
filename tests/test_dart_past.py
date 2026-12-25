# -*- coding: utf-8 -*-
"""알림에 붙는 지난 공시(dart_past) — 지난 1년 공급계약, 지난 3년 증자·사채 (2026-12-25).

DART 접속은 가짜다: 목록(list.json)과 원문(document.xml)을 여기서 만들어 준다. 회사 이름은 지어낸 것이다.
"""
import io
import logging
import re
import types
import zipfile

import pytest

import dart_past
from dart_layout import B, E, contract_facts

show = lambda s: s.replace(B, '<').replace(E, '>')
BODY = f'{B}계약 내용{E} 공장 신축\n\n{B}대금 지급 조건{E} 기성불\n\n{B}참고사항{E}\n• 바뀔 수 있음\n\n{B}관련 공시{E} 없음'


def contract(won, who):
    cell = '<tr><td><span>{}</span></td><td><span class="xforms_input">{}</span></td></tr>'
    return ('<html><body><div class="xforms"><table><tbody>' + cell.format('1. 판매ㆍ공급계약 구분', '공사수주')
            + f'<tr><td rowspan="2"><span>2. 계약내역</span></td><td><span>계약금액(원)</span></td><td><span class="xforms_input">{won}</span></td></tr>'
            + '<tr><td><span>매출액대비(%)</span></td><td><span class="xforms_input">10</span></td></tr>'
            + cell.format('3. 계약상대', who) + '</tbody></table></div></body></html>')


@pytest.fixture
def dart(monkeypatch):
    """filings: [(날짜, 이름, 원문 또는 None)] — 원문이 None이면 아직 주지 않는 공시(status 014)"""
    d = types.SimpleNamespace(filings=[], asked=[], mine=contract('90,000,000,000', '(주)하늘'), pages=100)

    def get(path, **kw):
        d.asked.append((path, kw))
        if path == 'list.json':
            rows = [{'rcept_dt': x[0], 'report_nm': x[1], 'rcept_no': f'{x[0]}8{i:05d}'} for i, x in enumerate(d.filings)]
            part = rows[(kw['page_no'] - 1) * d.pages:][:d.pages]
            return types.SimpleNamespace(json=lambda: {'status': '000' if rows else '013', 'list': part, 'total_page': -(-len(rows) // d.pages)})
        html = d.filings[int(kw['rcept_no'][9:])][2]
        if html is None:
            return types.SimpleNamespace(content=b'<result><status>014</status></result>')
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, 'w') as z:
            z.writestr('a.xml', html)
        return types.SimpleNamespace(content=raw.getvalue())
    monkeypatch.setattr(dart_past, '_get', get)
    monkeypatch.setattr(dart_past, '_facts', type(dart_past._facts)())
    monkeypatch.setattr(dart_past, 'fetch_original', lambda no: d.mine)
    d.add = lambda name, body=BODY, **k: show(dart_past.add(body, {'rcept_no': '20261224800949', 'corp_code': '00100001', 'report_nm': name, **k}))
    return d


DEAL = '단일판매ㆍ공급계약체결'


def test_past_contracts_stand_before_the_notes(dart):
    dart.filings = [('20261208', DEAL, contract('181,200,000,000', '바람도시공사')), ('20260911', DEAL + '(자율공시)', contract('30,090,000,000', '주식회사 구름'))]
    blocks = dart.add(DEAL).split('\n\n')
    assert blocks[2].split('\n') == ['<지난 1년 공급계약 공시> 2건, 합계 2,113억원', '<최근 공급계약>', '• 2026-12-08 바람도시공사 1,812억원', '• 2026-09-11 구름 300.9억원']
    assert [b.split('\n')[0] for b in blocks[1:]] == ['<대금 지급 조건> 기성불', blocks[2].split('\n')[0], '<참고사항>', '<관련 공시> 없음']
    path, asked = dart.asked[0]
    assert path == 'list.json' and (asked['bgn_de'], asked['end_de']) == ('20251224', '20261223')      # 오늘 낸 것은 원문을 주지 않아 세지 않는다


def test_only_the_newest_five_are_listed(dart):
    dart.filings = [(f'2026{12 - i:02d}01', DEAL, contract(f'{i + 1}0,000,000,000', f'회사{i}')) for i in range(8)]
    dart.pages = 3                                # 목록이 여러 쪽이어도 모두 센다
    block = dart.add(DEAL).split('\n\n')[2].split('\n')
    assert block[0] == '<지난 1년 공급계약 공시> 8건, 합계 3,600억원 (이번이 가장 큼)' and len(block) == 2 + 5 and block[-1] == '• 2026-08-01 회사4 500억원'


def test_amounts_that_were_not_told(dart):
    """금액을 밝히지 않은 계약은 합계에서 빼고 그렇다고 적는다. 상대를 모르면 '상대 비공개'"""
    dart.filings = [('20261103', DEAL, contract('-', '-')), ('20261101', DEAL, contract('5,000,000,000', '국내 제조사')), ('20260301', '단일판매ㆍ공급계약해지', None)]
    assert dart.add(DEAL).split('\n\n')[2].split('\n') == [
        '<지난 1년 공급계약 공시> 2건, 금액을 밝힌 1건 합계 50억원, 해지 1건', '<최근 공급계약>', '• 2026-11-03 상대 비공개 (금액 비공개)', '• 2026-11-01 국내 제조사 50억원']


def test_no_total_when_a_document_did_not_come(dart):
    dart.filings = [('20261103', DEAL, contract('5,000,000,000', '바람')), ('20261101', DEAL, None)]
    assert dart.add(DEAL).split('\n\n')[2].split('\n') == ['<지난 1년 공급계약 공시> 2건', '<최근 공급계약>', '• 2026-11-03 바람 50억원', '• 2026-11-01']


def test_stops_reading_when_time_is_up(dart, monkeypatch):
    dart.filings = [('20261103', DEAL, contract('5,000,000,000', '바람')), ('20261101', DEAL, contract('5,000,000,000', '바람'))]
    clock = iter([0.0, 1.0, 99.0])
    monkeypatch.setattr(dart_past.time, 'monotonic', lambda: next(clock))
    assert dart.add(DEAL).split('\n\n')[2].split('\n')[0] == '<지난 1년 공급계약 공시> 2건'
    assert sum(p == 'document.xml' for p, _ in dart.asked) == 1


def test_first_one_and_only_one(dart):
    assert dart.add(DEAL).split('\n\n')[2] == '<지난 1년 공급계약 공시> 이번이 처음'
    dart.filings = [('20260604', DEAL, contract('14,970,000,000', '구름 Battery LLC'))]
    assert dart.add(DEAL).split('\n\n')[2] == '<지난 1년 공급계약 공시> 1건 (2026-06-04 구름 Battery LLC 149.7억원)'


def test_corrections_are_not_counted_but_attached_papers_are(dart):
    dart.filings = [('20261103', '[기재정정]' + DEAL, contract('5,000,000,000', '바람')), ('20261101', '[첨부정정]' + DEAL, contract('5,000,000,000', '바람'))]
    assert dart.add(DEAL).split('\n\n')[2].startswith('<지난 1년 공급계약 공시> 1건 (2026-11-01')


def test_a_document_is_read_once(dart):
    dart.filings = [('20261103', DEAL, contract('5,000,000,000', '바람')), ('20261101', DEAL, contract('5,000,000,000', '바람'))]
    dart.add(DEAL)
    dart.asked.clear()
    dart.add(DEAL)
    assert [p for p, _ in dart.asked] == ['list.json']


RAISE = '주요사항보고서(전환사채권발행결정)'


def test_past_issues_stand_after_the_first_block(dart):
    dart.filings = [('20261027', '주요사항보고서(유상증자결정)', None), ('20260722', '주요사항보고서(전환사채권발행결정)', None), ('20250401', '주요사항보고서(유상증자결정)', None),
                    ('20250301', '[기재정정]주요사항보고서(유상증자결정)', None), ('20250201', '주요사항보고서(자기주식처분결정)', None), ('20250101', '주요사항보고서(유상증자결정)(자회사의 주요경영사항)', None)]
    blocks = dart.add(RAISE).split('\n\n')
    assert blocks[1] == '<지난 3년 증자·사채 발행 결정> 3건 (유상증자 2건, 전환사채 1건, 최근 2026-10-27)' and len(blocks) == 5
    assert dart.asked[0][1]['bgn_de'] == '20231225' and dart.asked[0][1]['pblntf_detail_ty'] == 'B001'
    dart.filings = []
    assert dart.add(RAISE).split('\n\n')[1] == '<지난 3년 증자·사채 발행 결정> 이번이 처음'


@pytest.mark.parametrize('name', ['[기재정정]' + DEAL, '[기재정정]' + RAISE, '유상증자결정(자회사의 주요경영사항)', '주식소각결정', '단일판매ㆍ공급계약해지', '전환사채권발행결정(종속회사의주요경영사항)'])
def test_other_filings_are_left_alone(dart, name):
    assert dart.add(name) == show(BODY) and not dart.asked


def test_the_message_goes_out_even_if_dart_does_not_answer(dart, monkeypatch, caplog):
    def broken(path, **kw):
        raise ConnectionError('https://opendart.fss.or.kr/api/list.json?crtfc_key=SECRET')
    monkeypatch.setattr(dart_past, '_get', broken)
    with caplog.at_level(logging.WARNING):
        assert dart.add(DEAL) == show(BODY) and dart.add(RAISE) == show(BODY)
    assert 'ConnectionError' in caplog.text and 'SECRET' not in caplog.text      # 주소에 API 키가 있다
    monkeypatch.setattr(dart_past, '_get', lambda path, **kw: types.SimpleNamespace(json=lambda: {'status': '020', 'message': '한도 초과'}))
    assert dart.add(DEAL) == show(BODY)
    assert dart.add(DEAL, corp_code='') == show(BODY) and dart.add(DEAL, body='') == ''


def test_contract_facts():
    assert contract_facts(contract('81,200,000,000', '바람도시공사'), DEAL) == (81200000000, '바람도시공사')
    assert contract_facts(contract('-', '-'), DEAL)[0] is None and not re.search('[가-힣]', contract_facts(contract('-', '-'), DEAL)[1])
