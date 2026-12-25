# -*- coding: utf-8 -*-
"""방에 보내는 공시 본문(dart_layout)의 모양과 내용 (2026-12-24).

tests/dart_docs/<접수번호>.html 은 실제 공시에서 모양 속성만 뺀 원문이고, 같은 이름의 .txt 는 그 공시로 나가는
글이다(첫 줄 = 공시 이름). 배치를 일부러 바꿨으면 .txt 도 새 글로 고친다.
fake_insider·fake_owner 는 지분 보고서의 이름·생년월일·주소·전화를 지어낸 값으로 바꾼 것. 외부 의존 없음(DB·DART 접속 없음).
"""
import io
import re
import zipfile
from pathlib import Path

import pytest

import config
import dart_doc
import dart_form
import dart_layout
from dart_layout import B, E, dress, paragraphs, quarters, render, results

DOCS = Path(__file__).parent / 'dart_docs'
NAMES = sorted(p.stem for p in DOCS.glob('*.html'))


def show(html, name):
    return render(html, name).replace(B, '<b>').replace(E, '</b>')


def _in(v):
    return f'<span class="xforms_input">{v}</span>'.replace('\n', '<br>')


def krx(*rows, fix=()):
    """거래소 서식 흉내 — rows: (이름, 값) 또는 (묶음, [(이름, 값), …]), fix: 정정표의 (항목, 전, 후)"""
    top = ''
    if fix:
        top = ('<span>정정신고(보고)</span><table><tbody><tr><td><span>정정일자</span></td>'
               f'<td>{_in("2026-12-23")}</td></tr></tbody></table><table><tbody>'
               f'<tr><td><span>1. 정정관련 공시서류</span></td><td colspan="2">{_in("시험 공시")}</td></tr>'
               f'<tr><td><span>2. 정정관련 공시서류제출일</span></td><td colspan="2">{_in("2026-12-01")}</td></tr>'
               f'<tr><td><span>3. 정정사유</span></td><td colspan="2">{_in("내용 변경")}</td></tr>'
               '<tr><td colspan="3"><span>4. 정정사항</span></td></tr>'
               '<tr><td><span>정정항목</span></td><td><span>정정전</span></td><td><span>정정후</span></td></tr>'
               + ''.join(f'<tr><td>{_in(a)}</td><td>{_in(b)}</td><td>{_in(c)}</td></tr>' for a, b, c in fix)
               + '</tbody></table>')
    body = ''
    for name, val in rows:
        if isinstance(val, list):
            for i, (k, v) in enumerate(val):
                body += '<tr>' + (f'<td rowspan="{len(val)}"><span>{name}</span></td>' if not i else '')
                body += f'<td><span>{k}</span></td><td>{_in(v)}</td></tr>'
        elif re.search('기타|주요내용', name):      # 이름 줄 다음에 값이 한 줄을 다 쓰는 칸
            body += f'<tr><td colspan="3"><span>{name}</span></td></tr><tr><td colspan="3">{_in(val)}</td></tr>'
        else:
            body += f'<tr><td colspan="2"><span>{name}</span></td><td>{_in(val)}</td></tr>'
    return f'<html><body><div class="xforms">{top}<span>시험 공시</span><table><tbody>{body}</tbody></table></div></body></html>'


# ── 실제 공시 그대로 ────────────────────────────────────────────────────────

@pytest.mark.parametrize('no', NAMES)
def test_real_documents_come_out_as_agreed(no):
    name, _, want = (DOCS / f'{no}.txt').read_text(encoding='utf-8').partition('\n\n')
    assert show((DOCS / f'{no}.html').read_text(encoding='utf-8'), name).strip() == want.strip()


@pytest.mark.parametrize('no', NAMES)
def test_agreed_shape(no):
    """줄 머리에 그림 문자를 쓰지 않고(등락 표시만), 굵은 글자는 한 줄 안에서 닫고, 글을 '…'로 자르지 않는다"""
    body = (DOCS / f'{no}.txt').read_text(encoding='utf-8').partition('\n\n')[2]
    for ln in body.split('\n'):
        assert ln.count('<b>') == ln.count('</b>'), ln
        assert not ln.rstrip().endswith(('…', '...')), ln
        pictures = set(re.findall('[\U0001F000-\U0001FAFF\u2600-\u27BF]', ln))
        assert pictures <= {'🔴', '🔵'}, ln


# ── 빠뜨리지 않기 · 넣지 않기 ────────────────────────────────────────────────

def test_unknown_form_keeps_every_item():
    out = show(krx(('1. 새로 생긴 항목', '가나다'), ('2. 묶음', [('세부 하나(원)', '1,234'), ('세부 둘', '라마바')]),
                   ('3. 기타 투자판단에 참고할 사항', '- 사아자차카타파하는 처음 보는 항목입니다.')), '처음 보는 공시')
    for word in ('가나다', '1,234원', '라마바', '사아자차카타파하는 처음 보는 항목입니다.'):
        assert word in out


@pytest.mark.parametrize('doc, name, secrets, kept', [
    ('fake_insider', '임원ㆍ주요주주특정증권등소유상황보고서', ('800101', '세종대로', '02-000-0000', 'example.com', '김담당', '洪吉童'),
     '홍길동 (상무이사, 비등기임원)'),
    # 화천기공 20261223800711 — 새 최대주주의 생년월일이 그대로 나갈 뻔했다
    ('fake_owner', '최대주주등소유주식변동신고서(최대주주변경시)', ('생년월일', '820103', '000-00-00000', '02-000-0000', '김담당'),
     '<b>최대주주</b> 김하나 → 김두리'),
])
def test_personal_details_are_left_out(doc, name, secrets, kept):
    html = (DOCS / f'{doc}.html').read_text(encoding='utf-8')
    out = show(html, name)
    for secret in secrets:
        assert secret in html and secret not in out
    assert kept in out


def test_contact_lines_and_form_hints_are_not_sent():
    got = [t for _, t in paragraphs('(전 화) 02-000-0000\n(홈페이지)http://www.example.com\n(작성예시) 제OO회 전환사채\n- 자금은 2027년까지 씁니다.')]
    assert got == ['자금은 2027년까지 씁니다.']
    assert not paragraphs('법인등록번호: 000000-0000000\n사업자 등록번호 000-00-00000\n이사회의사록 20261222_1.jpg 확인서 (4)_1.png')
    assert [t for _, t in paragraphs('대표자: 홍길동\n등록 특허 10건을 넘겨받습니다.')] == ['대표자: 홍길동', '등록 특허 10건을 넘겨받습니다.']


def test_long_market_notice_is_sent_whole():
    """거래소 공시는 아무리 길어도 줄이지 않는다 — 4,000자가 넘으면 보내는 쪽(_split_text)이 나눈다"""
    lines = [f'- {i}번째 문장은 시험을 위해 길게 적은 내용이며 끝까지 그대로 나가야 합니다.' for i in range(1, 140)]
    out = show(krx(('1. 주요내용', '\n'.join(lines))), '투자판단 관련 주요경영사항')
    assert len(out) > 4000
    assert all(f'{i}번째 문장은' in out for i in range(1, 140))
    assert '원문에 더 있는 내용' not in out


def test_long_supervisory_report_names_what_was_cut():
    """금감원 서식은 표와 약정 전문이 길어 줄이되, 뺀 내용의 이름을 끝에 적는다"""
    para = ''.join(f'<P>{i}번째 조항은 아주 길게 적은 약정의 내용으로, 전문은 원문에서 볼 수 있습니다.</P>' for i in range(1, 160))
    html = ('<?xml version="1.0" encoding="utf-8"?><DOCUMENT><DOCUMENT-NAME>주요사항보고서</DOCUMENT-NAME><BODY>'
            '<TABLE><TBODY><TR><TD>1. 이사회결의일(결정일)</TD><TE>2026년 12월 23일</TE></TR>'
            '<TR><TD>2. 납입일</TD><TE>2026년 12월 30일</TE></TR></TBODY></TABLE>'
            f'<P>【약정의 주요 내용】</P>{para}</BODY></DOCUMENT>')
    out = show(html, '주요사항보고서(시험)')
    assert '2026-12-23' in out and len(out) < 4000
    assert '원문에 더 있는 내용' in out.split('\n')[-1]


# ── 원문 읽기 ───────────────────────────────────────────────────────────────

def test_line_breaks_reach_the_layout_but_not_the_old_parsers(monkeypatch):
    monkeypatch.setattr(dart_doc, '_download_html', lambda no: '가. 하나&cr;나. 둘')
    assert dart_doc.fetch_original('1') == '가. 하나&cr;나. 둘'
    assert dart_doc._fetch_html('1') == '가. 하나 나. 둘'
    monkeypatch.setattr(dart_doc, '_download_html', lambda no: None)
    assert dart_doc.fetch_original('1') is None and dart_doc._fetch_html('1') is None


def test_original_zip_keeps_only_the_line_break_mark(monkeypatch):
    raw = '<?xml version="1.0"?><DOCUMENT><P>첫 줄&amp;cr;둘째 줄&cr;셋째&amp;tab;줄&lf;끝</P></DOCUMENT>' + ' ' * 100
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('20261223000001.xml', raw.encode('utf-8'))

    class Session:
        def get(self, url, **kw):
            body = buf.getvalue() if 'zip.do' in url else b'viewDoc("20261223000001", "10000001")'
            return type('R', (), {'status_code': 200, 'content': body, 'headers': {}})()
    monkeypatch.setattr(dart_doc, '_session', Session())
    got = dart_doc._fetch_zip_original('20261223000001')
    assert '첫 줄&cr;둘째 줄&cr;셋째 줄 끝' in got


def test_document_is_fetched_once_and_released(monkeypatch):
    calls = []
    monkeypatch.setattr(dart_doc, '_download_html', lambda no: calls.append(no) or 'x')
    with dart_doc.one_disclosure():
        for _ in range(3):
            dart_doc.fetch_original('1')
            dart_doc._fetch_html('1')
        assert calls == ['1']
        dart_doc.fetch_original('2')
        assert list(dart_doc._keep.docs) == ['2']      # 다음 공시로 넘어가면 앞 원문은 놓는다
    assert dart_doc._keep.docs is None


def test_room_messages_ask_the_site_before_the_api(monkeypatch):
    """공식 API 원문은 줄바꿈이 지워져 글이 붙는다 — 방에 보낼 글은 홈페이지 원본부터, 그 밖은 API부터 받는다"""
    buf, asked = io.BytesIO(), []
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('1.xml', '주식 병합에 따른1주당')

    class Session:
        def get(self, url, **kw):
            asked.append('API')
            return type('R', (), {'status_code': 200, 'content': buf.getvalue(), 'headers': {}})()
    monkeypatch.setattr(config, 'DART_API_KEY', 'x')
    monkeypatch.setattr(dart_doc, '_session', Session())
    monkeypatch.setattr(dart_doc, '_fetch_zip_original', lambda no: asked.append('홈페이지') or {'1': '주식 병합에 따른&cr;1주당'}.get(no))
    with dart_doc.one_disclosure():
        assert dart_doc.fetch_original('1') == '주식 병합에 따른&cr;1주당' and asked == ['홈페이지']
        asked.clear()
        assert dart_doc.fetch_original('2') == '주식 병합에 따른1주당' and asked == ['홈페이지', 'API']      # 못 받으면 API
    asked.clear()
    assert dart_doc.fetch_original('1') == '주식 병합에 따른1주당' and asked == ['API']


def test_huge_original_is_left_unread(monkeypatch):
    def huge(no): raise dart_doc._DocTooLarge
    monkeypatch.setattr(dart_doc, '_fetch_zip_original', huge)
    with dart_doc.one_disclosure():
        assert dart_doc.fetch_original('1') is None


def test_word_broken_by_a_narrow_cell_is_joined_only_when_seen_whole():
    assert '일부 또는 전부' in dart_form._heal('<P>사채의 일부 또     는 전부를</P><P>전부 또는 일부</P>')
    kept = '<P>가격 결     정 방법</P>'
    assert dart_form._heal(kept) == kept             # 붙어 적힌 곳이 없으면 그대로


def test_writers_hints_are_not_sent():
    html = ('<?xml version="1.0" encoding="utf-8"?><DOCUMENT><BODY><P>◆click◆ 『입력』 삽입 문구</P>'
            '<COMMENT>◆click◆ 여기에 적으세요</COMMENT>'
            '<TABLE><TBODY><TR><TD>1. 이사회결의일(결정일)</TD><TE>2026년 12월 23일</TE></TR>'
            '<TR><TD>2. 납입일</TD><TE>2026년 12월 30일</TE></TR></TBODY></TABLE></BODY></DOCUMENT>')
    out = show(html, '주요사항보고서(시험)')
    assert 'click' not in out and '여기에' not in out and '2026-12-23' in out


# ── 정정 — 무엇이 어떻게 바뀌었는지 ─────────────────────────────────────────

CONTRACT = (('1. 판매ㆍ공급계약 내용', '반도체 검사장비'),
            ('2. 계약내역', [('계약금액(원)', '12,000,000,000'), ('최근매출액(원)', '100,000,000,000'), ('매출액대비(%)', '12.0')]),
            ('3. 계약상대', '가나다전자'), ('5. 계약기간', [('시작일', '2026-12-01'), ('종료일', '2027-12-31')]))


def changes(out):
    return out.split('<b>바뀐 내용</b>\n')[1].split('\n\n')[0].split('\n')


@pytest.mark.parametrize('note, term, whose', [
    ('- 계약기간은 실착공일로부터 51개월입니다.\n- 당사는 계약상대의 주요주주임', '<b>계약기간</b> 실착공일로부터 51개월', ' (당사가 주요주주)'),
    ('- 공사기간은 공사착수일로부터 62개월임\n- 계약금액은 부가가치세를 뺀 금액임', '<b>공사기간</b> 공사착수일로부터 62개월', ''),
    ('- 계약기간은 인허가에 따라 바뀔 수 있습니다.', None, ''),
])
def test_contract_term_written_only_in_the_notes(note, term, whose):
    """HDC 20261224800949 — 기간 칸은 '-'로 비우고 참고사항에만 적으면 글에 계약기간이 없었다"""
    rows = [r for r in CONTRACT if '계약기간' not in r[0]] + [('5. 계약기간', [('시작일', '-'), ('종료일', '-')]), (NOTE, note)]
    out = show(krx(*rows), '단일판매ㆍ공급계약체결')
    assert (term in out.split('\n')) if term else not re.search('^<b>계약기간', out, re.M)
    assert f'<b>계약 상대</b> 가나다전자{whose}\n' in out + '\n'
    if term:
        assert out.count('개월') == 1 and ('부가가치세' in note) == ('부가가치세' in out)      # 위로 옮긴 문장은 되풀이하지 않는다


def _with_note(note, kind='공사수주', won='12,000,000,000'):
    rows = [('1. 판매ㆍ공급계약 구분', kind), ('- 체결계약명', '복합공간 조성사업'), ('2. 계약내역', [('계약금액(원)', won), ('최근매출액(원)', '100,000,000,000'), ('매출액대비(%)', '12.0')]),
            ('3. 계약상대', '가나다전자'), (NOTE, note)]
    return show(krx(*rows), '단일판매ㆍ공급계약체결')


@pytest.mark.parametrize('note, want', [
    ('- 계약금액은 총 도급금액 중 당사지분 28%에 해당하는 금액이며, 부가가치세 제외 금액임', '28% (계약금액은 이 지분만큼의 금액)'),      # HDC 20261224800949
    ('- 상기 계약금액은 총계약금액 16,000,000,000원 중 당사지분 75%에 해당함', '75% (전체 계약금액 160억원)'),
    ('- 상기 계약금액은 전체 계약금액 17,600백만원(VAT 포함) 중 당사분(75%)임', '75% (전체 계약금액 176억원, 부가세 포함)'),
    ('- 전체 공사금액은 24,000,000,000원이며 당사 지분은 12,000,000,000원입니다.', '50% (전체 계약금액 240억원)'),
    ('- 계약금액은 당사가 할당받은 약 80%의 지분율에 따른 금액임', '80% (계약금액은 이 지분만큼의 금액)'),
])
def test_our_share_of_a_joint_contract_is_told(note, want):
    """여럿이 함께 맡은 공사의 계약금액은 우리 몫인데, 참고사항을 읽어야만 알 수 있었다"""
    lines = _with_note(note).split('\n')
    assert lines[lines.index(next(ln for ln in lines if ln.startswith('<b>계약금액</b>'))) + 1] == f'<b>공사 지분</b> {want}'


@pytest.mark.parametrize('note', [
    '- 계약상대는 당사가 지분 100%를 보유한 종속회사임', '- 계약상대는 당사의 지분율 35.5% 출자 회사임', '- 당사 지분 100%에 해당하는 금액임', '- 계약금의 30%는 착수 때 받음', '- 계약금액은 부가가치세를 뺀 금액임',
])
def test_other_percentages_in_the_notes_are_not_our_share(note):
    assert '지분</b>' not in _with_note(note)
    assert '<b>계약 지분</b> 60% (' in _with_note('- 계약금액은 당사 지분 60%에 해당하는 금액임', kind='상품공급')


def test_changed_values_come_first_with_before_and_after():
    out = show(krx(*CONTRACT, fix=[('2. 계약내역 - 계약금액(원)', '10,000,000,000', '12,000,000,000'),
                                  ('5. 계약기간 - 종료일', '2027-06-30', '2027-12-31')]), '[기재정정]단일판매ㆍ공급계약체결')
    assert changes(out) == ['• 계약금액 100억원 → 120억원', '• 계약 종료일 2027-06-30 → 2027-12-31']
    assert out.index('바뀐 내용') < out.index('<b>계약금액</b> 120억원')


NOTE = '9. 기타 투자판단과 관련한 중요사항'
SELLERS = '''가. 양도인1 : 김갑동
- 주식수 : 보통주 100,000주
- 매매대금 : 1,000,000,000원
나. 양도인2 : 이을동
- 주식수 : 보통주 200,000주
- 매매대금 : 2,000,000,000원'''


def test_changed_lines_say_whose_they_are():
    """이름이 같은 줄은 같은 소제목 아래끼리만 견준다 — 육일씨엔에쓰 20261221900868에서 양수인의 날짜가 양도인 것과 짝지어졌다"""
    new = SELLERS.replace('200,000주', '150,000주').replace('2,000,000,000원', '1,500,000,000원')
    out = show(krx(*CONTRACT, (NOTE, new), fix=[(NOTE, SELLERS, new)]), '[기재정정]단일판매ㆍ공급계약체결')
    got = changes(out)
    assert got[1:] == ['  - 양도인2: 이을동', '    · 주식수 보통주 200,000주 → 150,000주', '    · 매매대금 20억원 → 15억원']
    assert '김갑동' not in '\n'.join(got)


def test_group_stays_whole_in_the_body():
    """바뀐 줄만 본문에서 빼면 남은 줄이 앞 소제목 것으로 읽힌다(현대바이오 20261223900543) — 묶음은 통째로 남긴다"""
    new = SELLERS.replace('2,000,000,000원', '1,500,000,000원')
    out = show(krx(*CONTRACT, (NOTE, new), fix=[(NOTE, SELLERS, new)]), '[기재정정]단일판매ㆍ공급계약체결')
    body = out.split('<b>참고사항</b>\n')[1]
    assert body.index('양도인1') < body.index('100,000주') < body.index('양도인2') < body.index('200,000주') < body.index('1,500,000,000원')


def test_same_as_before_mark_is_not_a_deletion():
    """'1) ~ 3) 좌동' — 성창기업지주 20261223800612에서 그대로인 항목 일곱 줄이 '(삭제)'로 나갔다"""
    old = '1) 상대방은 거제시입니다.\n2) 부지는 능포동입니다.\n3) 자기자본은 2012년 말 기준입니다.\n4) 기간은 2026년 말까지입니다.'
    new = '1) ~ 3) 좌동\n\n4) 기간은 2028년 말까지입니다.'
    out = show(krx(*CONTRACT, fix=[(NOTE, old, new)]), '[기재정정]단일판매ㆍ공급계약체결')
    assert '삭제' not in out and '좌동' not in out
    assert '2026 → <b>2028</b>년 말까지' in out


def test_deleted_lines_are_shown_once_under_their_title():
    old = SELLERS
    new = SELLERS.split('\n나.')[0] + '\n(삭제)'
    got = changes(show(krx(*CONTRACT, fix=[(NOTE, old, new)]), '[기재정정]단일판매ㆍ공급계약체결'))
    assert got[1:] == ['  - (삭제) 양도인2: 이을동', '    · 주식수: 보통주 200,000주', '    · 매매대금: 2,000,000,000원']


def test_text_around_an_omission_mark_is_not_joined():
    """'(중략)' 앞뒤는 다른 글이다 — 큐리언트 20261211000463에서 두 조항이 한 문장으로 붙었다"""
    got = [t for _, t in paragraphs('발행일로부터 2년이 되는 날(이하 "변경일")에\n(중략)\n만기보장수익률은 표면이율과 같습니다.')]
    assert got == ['발행일로부터 2년이 되는 날(이하 "변경일")에 (중략)', '만기보장수익률은 표면이율과 같습니다.']


def test_sentences_added_together_stay_together():
    """아이티엠반도체 20261223000786 — 두 문장을 한꺼번에 넣었는데 첫 문장만 남고 굵은 표시도 닫히지 않던 것"""
    was = '중도상환금액: 상환하는 원금에 상환할 때까지의 만기보장수익률로 계산한 이자를 더하고, 이미 지급한 표면이자(연체이자는 반영하지 않음)를 뺀 금액으로 한다.'
    new = ' 상환일과 이자지급기일이 다르면 앞 이자지급기일부터 상환일 전날까지의 이자를 날짜 수로 나누어 계산하며, 원 단위 미만은 버린다. 상환일이 영업일이 아니면 그 다음 영업일에 상환하고 그 뒤의 이자는 계산하지 않는다.'
    out = show(krx(('1. 상환 조건', was + new), fix=[('1. 상환 조건', was, was + new)]), '[기재정정]주요사항')
    assert f'<b>{new.strip()}</b>' in out
    raw = dart_layout.render(krx(('1. 상환 조건', was + new), fix=[('1. 상환 조건', was, was + new)]), '[기재정정]주요사항')
    assert all(ln.count(dart_layout.B) == ln.count(dart_layout.E) for ln in raw.split('\n'))
    gone = show(krx(('1. 상환 조건', was), fix=[('1. 상환 조건', was + new, was)]), '[기재정정]주요사항')
    assert f'(삭제: {new.strip()})' in gone


def test_short_named_change_is_kept_when_the_same_name_repeats():
    """순번마다 같은 이름이 되풀이되는 정정표 — 뒤 값이 앞 값을 덮어쓰지 않는다"""
    out = show(krx(('1. 담보제공 내역', '가나다'), fix=[('순번1 담보설정금액(원)', '1,000,000,000', '1,200,000,000'),
                                                  ('순번2 담보설정금액(원)', '3,000,000,000', '3,500,000,000')]),
               '[기재정정]최대주주변경을수반하는주식담보제공계약체결')
    text = '\n'.join(changes(out))
    assert '10억원 → 12억원' in text and '30억원 → 35억원' in text


def test_name_added_to_a_list_is_told_as_an_addition():
    """리가켐바이오 20261224900860 — '미국 식품의약국 (FDA) → 미국 식품의약국 (FDA), 캐나다 보건부'로는 무엇이 늘었는지 찾아 읽어야 했다"""
    was, new = '미국 식품의약국 (FDA)', '미국 식품의약국 (FDA)\n캐나다 보건부 (Health Canada)'
    got = changes(show(krx(('3. 임상시험승인기관', new), fix=[('3. 임상시험승인기관', was, new)]), '[기재정정]주요사항'))
    assert got == ['• 임상시험승인기관에 추가: 캐나다 보건부 (Health Canada)']


# ── 긴 글의 단계 ────────────────────────────────────────────────────────────

def test_blank_line_in_the_filing_keeps_two_lines_apart():
    """리가켐바이오 20261224900860 — 한 줄 띄고 쓴 소제목이 폭에 맞춰 끊긴 줄처럼 앞 문장 끝에 붙었다"""
    first, title, last = '재발성 다발성골수종 환자에서 안전성과 내약성을 평가', '제 1b상 (용량 확장 단계)', '권장 용량에서 예비 효능을 평가'
    out = show(krx((NOTE, f'제 1a상 (용량 증량 단계)\n{first}\n\n{title}\n{last}')), '투자판단 관련 주요경영사항')
    lines = [ln.strip(' •-·') for ln in out.split('\n')]
    assert first in lines and any(ln.startswith(title) for ln in lines)


def test_before_and_after_labels_open_their_own_line():
    """'… 매 결산기말 (변경 후)'처럼 앞줄에 붙으면 뜻이 뒤집힌다"""
    out = show(krx((NOTE, '배당기준일 안내\n(변경 전)\n매 결산기말 주주에게 지급한다\n(변경 후)\n이사회가 정한 날의 주주에게 지급한다')), '기타 경영사항(자율공시)')
    assert '결산기말 주주에게 지급한다 (변경' not in out and out.index('변경 전') < out.index('매 결산기말') < out.index('변경 후') < out.index('이사회가 정한')


def test_leading_sentence_does_not_upset_the_outline():
    """맨 앞의 '- 본 공시는 …입니다.' 때문에 '1. → 가. → -'의 단계가 뒤집히지 않는다(와이지-원 20260210900969)"""
    text = '''- 본 공시는 보통주 전환청구에 관한 공시입니다.
1. 전환청구일: 2026년 2월 10일
2. 자본금 변동현황
가. 보통주
- 전환청구전 : 100주
- 전환청구후 : 200주
나. 우선주
- 전환청구전 : 300주
- 전환청구후 : 200주
- 상기 상장일은 관계기관의 일정에 따라 변경될 수 있습니다.'''
    assert [d for d, _ in paragraphs(text)] == [0, 0, 0, 1, 2, 2, 1, 2, 2, 0]


def test_excerpt_starting_in_the_middle_of_a_list():
    """'가. 나. 2.' — 앞의 1번을 잘라 낸 토막에서 2번은 가·나 아래가 아니다"""
    got = paragraphs('가. 양도인1 : 김갑동\n- 주식수 : 100주\n나. 양도인2 : 이을동\n- 주식수 : 200주\n2. 양수인 : 가나다\n3. 매매대금 : 10억원')
    assert [d for d, _ in got] == [0, 1, 0, 1, 0, 0]


@pytest.mark.parametrize('text, want', [
    ('※ 상기 1차 지급액 중 일부는 반환되었습니다.', '상기 1차 지급액 중 일부는 반환되었습니다.'),
    ('상기 2. 계약내역의 매출액은 연결 기준입니다.', '계약내역의 매출액은 연결 기준입니다.'),
    ("상기 '2. 취득금액'은 수수료를 더한 값입니다.", '취득금액은 수수료를 더한 값입니다.'),
    # 뜻이 있는 숫자까지 지워 '째 납입분', '및 제2항에도', '주당 취득가액'이 됐던 것
    ('1번째 납입분은 12월에 냅니다.', '1번째 납입분은 12월에 냅니다.'),
    ('제1항 및 제2항에도 불구하고 계약을 해지할 수 있습니다.', '제1항 및 제2항에도 불구하고 계약을 해지할 수 있습니다.'),
    ('위 1) 내지 3)에 의하여 정합니다.', '위 1) 내지 3)에 의하여 정합니다.'),
    ("상기 '1주당 취득가액'은 수수료를 뺀 값입니다.", "상기 '1주당 취득가액'은 수수료를 뺀 값입니다."),
])
def test_only_numbers_that_point_at_an_item_are_dropped(text, want):
    assert [t for _, t in paragraphs(text)] == [want]


@pytest.mark.parametrize('text, want', [
    # '개요'의 '요'를 문장 끝으로 보아 제목과 내용이 두 줄이 됐다
    ('1. 사업개요\n서울특별시 구로구 일원에 공동주택을 조성하는 공사임.\n2. 공사기간\n착공일부터 30개월', ['사업개요: 서울특별시 구로구 일원에 공동주택을 조성하는 공사임.', '공사기간: 착공일부터 30개월']),
    # 줄이 토씨부터 시작하면 앞줄에 이어진 글이다(삼성전자 20261209800011)
    ("이 중 '타법인 증권 취득자금(원)'\n은 합병대가의 변동에 따라 바뀔 수 있음.", ["이 중 '타법인 증권 취득자금(원)'은 합병대가의 변동에 따라 바뀔 수 있음."]),
    ('- 「주식·사채 등의 전자등록에 관한 법률」\n시행에 따라 시작일과 종료일은 적지 않습니다.', ['「주식·사채 등의 전자등록에 관한 법률」 시행에 따라 시작일과 종료일은 적지 않습니다.']),
])
def test_broken_lines_are_put_back_together(text, want):
    assert [t for _, t in paragraphs(text)] == want


# ── 배치 고르기 · 표 읽기 ───────────────────────────────────────────────────

def test_table_typed_as_text_names_its_columns():
    """오리온 20261210800165 — '총매출 * 1,089 1,346'만으로는 어느 나라 숫자인지 알 수 없다"""
    got = paragraphs('- 11월 당월 한국 중국 합계\n- 총매출 * 1,089 1,346 2,435\n- 순매출 ** 978 -1,123 2,101\n- 상기 총매출은 차감하기 전의 금액입니다.')
    assert got == [(0, '11월 당월'), (1, '총매출: 한국 1,089, 중국 1,346, 합계 2,435'), (1, '순매출: 한국 978, 중국 -1,123, 합계 2,101'),
                   (0, '상기 총매출은 차감하기 전의 금액입니다.')]
    dates = [t for _, t in paragraphs('- 대상기술: 경구용 비만 치료제\n- 최초계약체결일: 2023. 04. 25.\n- 수정계약체결일: 2024. 03. 15.')]
    assert dates == ['대상기술: 경구용 비만 치료제', '최초계약체결일: 2023. 04. 25.', '수정계약체결일: 2024. 03. 15.']


def test_pairs_after_a_title_go_under_it():
    """OCI홀딩스 20261209800748 — 제목과 그 아래 항목이 같은 단계로 나오던 것"""
    got = paragraphs('- 자기주식 취득 내용\n- 이사회 결의일: 2026.02.09\n- 취득 주식수: 99,868주\n- 취득 금액: 9,999,987,000원\n- 자본금의 감소는 없습니다.')
    assert [d for d, _ in got] == [0, 1, 1, 1, 0]
    # 육일씨엔에쓰 20261221900868 — 제 아래 줄이 있는 '양도인2'까지 앞사람의 항목으로 내려갔다
    got = paragraphs('1. 양도인: 김하나 외 1인\n- 양도인별 내역\n- 주식수: 100주\n- 양도일: 2026.12.18\n- 매매대금: 100,000원\n나. 양도인2: 김두리\n- 주식수: 200주\n- 매매대금: 200,000원\n다. 양도인3: 김세찬\n- 주식수: 300주\n- 매매대금: 300,000원')
    assert [d for d, _ in got] == [0, 1, 2, 2, 2, 1, 2, 2, 1, 2, 2]


def test_payment_terms_split_and_broken_words_joined():
    """퓨런티어 20261223900894 — 줄바꿈이 사라져 붙은 지급 조건, 칸 폭에 끊긴 토씨, 역슬래시로 적은 원화 기호"""
    got = [t for _, t in paragraphs('선수금 10%: PO후 즉시 T/T- 잔금 90%: 선적일로부\n터 120일 후 지급')]
    assert got == ['선수금 10%: PO후 즉시 T/T', '잔금 90%: 선적일로부터 120일 후 지급']
    assert paragraphs('환율 \\1,337.60 적용')[0][1] == '환율 ₩1,337.60 적용'


def test_layout_follows_the_name_not_the_bracket():
    """'주권매매거래정지(단일판매공급계약)'은 공급계약이 아니라 거래정지다(기가비스 20261214900176)"""
    out = show(krx(('1. 대상종목', '가나다(주) 보통주'), ('2. 정지사유', '단일판매공급계약'),
                   ('3. 정지기간', [('가. 정지일시', '2026-12-14 10:43:00'), ('나. 만료일시', '30분 경과시점까지')])), '주권매매거래정지(단일판매공급계약)')
    assert '<b>정지 사유</b> 단일판매공급계약' in out and '<b>정지 시작</b> 2026-12-14 10:43:00' in out
    assert '계약금액' not in out


def test_table_without_marked_heads_is_read_by_columns():
    """열 이름 표시가 없는 표 — 티와이홀딩스 20261223800759의 배정 대상 명단이 '<3,901,729> 1년간 보호예수'로 나갔다"""
    cells = lambda *r: '<tr>' + ''.join(f'<td><p>{c}</p></td>' for c in r) + '</tr>'
    names = cells('제3자배정 대상자', '회사 또는 최대주주와의 관계', '배정주식수', '비 고')
    rows = cells('가나은행', '채권자', '3,901,729', '1년간 보호예수') + cells('(주)다라', '채권자', '516,166', '1년간 보호예수')
    form = dart_form.read_form(f'<html><body><table>{names}{rows}</table></body></html>')
    grid = next(n for n in form.nodes if isinstance(n, dart_form.Grid))
    assert grid.head[0] == '제3자배정 대상자' and [r[2] for r in grid.rows] == ['3,901,729', '516,166']
    pair = dart_form.read_form('<html><body><table>' + cells('회사명', '가나다', '대표이사', '홍길동') + cells('자본금(원)', '1,000', '발행주식', '200') + '</table></body></html>')
    assert not any(isinstance(n, dart_form.Grid) for n in pair.nodes)      # 이름과 값이 번갈아 오는 표는 그대로


def test_two_ratios_share_one_bracket():
    """'양도금액 53.5억원 (총자산 426.1억원 (자기자본 326.2억원의 16.39%)의 12.55%)' — 모아라이프플러스 20261223000701"""
    out = show(krx(('1. 양도내역', [('양도금액(원)(A)', '5,350,000,000'), ('총자산(원)(B)', '42,610,000,000'), ('총자산대비(%)(A/B)', '12.55'),
                                ('자기자본(원)(C)', '32,620,000,000'), ('자기자본대비(%)(A/C)', '16.39')])), '처음 보는 양도 결정')
    line = next(ln for ln in out.split('\n') if '53.5억원' in ln)
    assert '총자산 426.1억원의 12.55%' in line and '자기자본 326.2억원의 16.39%' in line
    assert line.count('(') == line.count(')') and '((' not in line and '원 (자기자본' not in line.split('53.5억원 ')[1]


# ── 증권신고서류 ────────────────────────────────────────────────────────────

def fss(body, head=''):
    return f'<?xml version="1.0" encoding="utf-8"?><DOCUMENT><BODY>{head}{body}</BODY></DOCUMENT>'


def table(head, *rows):
    line = lambda tag, cells: '<TR>' + ''.join(f'<{tag}>{c}</{tag}>' for c in cells) + '</TR>'
    return f"<TABLE><THEAD>{line('TH', head)}</THEAD><TBODY>{''.join(line('TD', r) for r in rows)}</TBODY></TABLE>"


OFFER = ('<P>요약정보</P><P>2. 모집 또는 매출에 관한 일반사항</P>'
         + table(['증권의 종류', '증권수량', '액면가액', '모집(매출) 가액', '모집(매출) 총액', '모집(매출) 방법'],
                 ['기명식보통주', '1,000,000', '500', '5,000', '5,000,000,000', '주주배정후 실권주 일반공모'])
         + table(['청약기일', '납입기일', '청약공고일', '배정공고일', '배정기준일'],
                 ['2027년 01월 18일 ~ 2027년 01월 19일', '2027년 01월 26일', '-', '-', '2026년 12월 15일'])
         + table(['구 분', '금 액'], ['운영자금', '3,000,000,000'], ['채무상환자금', '2,000,000,000']))
RISKS = '<TITLE ATOC="Y">III. 투자위험요소</TITLE><P>' + '아주 긴 위험 요소 설명입니다. ' * 50 + '</P>'


def test_share_offering_shows_price_schedule_and_use_of_money():
    out = show(fss('<TITLE ATOC="Y" AASSOCNOTE="TTL_CEO_CERT">대표이사 등의 확인</TITLE>' + OFFER + RISKS), '증권신고서(지분증권)')
    for word in ('1,000,000주', '50억원', '5,000원', '주주배정후 실권주 일반공모', '2027-01-18 ~ 2027-01-19', '2027-01-26',
                 '2026-12-15', '운영자금 30억원', '채무상환자금 20억원', '원문에 더 있는 내용'):
        assert word in out
    assert '아주 긴 위험 요소' not in out


def test_corrected_offering_reads_only_the_front(monkeypatch):
    """표지에 확인서가 없는 정정 소액공모 — 모아데이타 20261223000676은 140만 자를 모두 읽느라 3초가 걸렸다"""
    fix = ('<TITLE ATOC="Y" AASSOCNOTE="CORRECTION">정 정 신 고 (보고)</TITLE><P>1. 정정대상 공시서류 : 소액공모공시서류</P>'
           + table(['항 목', '정 정 전', '정 정 후'], ['납입기일', '2027년 01월 20일', '2027년 01월 26일']))
    html = fss(fix + '<TITLE ATOC="Y">소액공모 공시서류</TITLE>' + OFFER + RISKS)
    front = dart_layout._front(html, True)
    assert '납입기일' in front and '1,000,000' in front and '아주 긴 위험 요소' not in front
    assert '2027-01-20 → 2027-01-26' in show(html, '[기재정정]소액공모공시서류(지분증권)')


SHELF = ('<P>일괄신고의 대상 증권 : 가나다증권 공모 파생결합사채</P><TABLE><TBODY>'
         '<TR><TD>발행예정기간</TD><TE>2027년 01월 01일 ~ 2027년 12월 31일</TE></TR>'
         '<TR><TD>발행예정금액</TD><TE>3,000,000,000,000</TE></TR></TBODY></TABLE>')


@pytest.mark.parametrize('name', ['일괄신고서(파생결합사채)', '[기재정정]일괄신고서(파생결합사채)'])
def test_shelf_registration_says_what_when_and_how_much(name):
    out = show(fss(SHELF), name)
    assert '<b>발행할 증권</b> 가나다증권 공모 파생결합사채' in out
    assert '2027-01-01 ~ 2027-12-31' in out and '3조원' in out


def test_early_redemption_steps_are_listed_one_by_one():
    """ELS 조기상환 — 다섯 차수를 한 칸에 이어 적어 한 덩어리로 나갔다(미래에셋증권 20261208000103)"""
    steps = '(2) 1차 자동조기상환평가일에 [85%] 이상인 경우 -> 액면금액 * 100% 지급(3) 2차 자동조기상환평가일에 [70%] 이상인 경우 -> 액면금액 * 100% 지급'
    out = show(fss('<P>종목명 : 가나다증권 제1회 파생결합증권</P>'
                   + table(['구분', '모집총액', '기초자산'], ['제1회', '10,000,000,000', 'KOSPI200 지수'])
                   + '<P>나. 상황별 손익구조</P>' + table(['구분', '내용', '투자수익률(세전)'], ['자동조기상환', steps, '0%(액면금액 지급)'])),
               '일괄신고추가서류(파생결합증권-주가연계증권)')
    assert '• 자동조기상환 → 0%(액면금액 지급)\n  - 1차 자동조기상환평가일에 85% 이상인 경우 → 액면금액 × 100% 지급\n  - 2차 자동' in out


def test_subscription_results_name_the_series():
    out = show(fss('<P>종목명 : 가나다증권 파생결합증권</P>'
                   + table(['회 차', '모집 총액', '청약현황 건수', '청약현황 금액', '최종배정현황 건수', '최종배정현황 금액'],
                           ['38330', '10,000,000,000', '54', '2,547,000,000', '54', '2,547,000,000'],
                           ['38331', '10,000,000,000', '12', '199,000,000', '12', '199,000,000'])), '증권발행실적보고서')
    assert '• 제38330회: 모집 100억원, 청약 25.5억원, 배정 25.5억원\n• 제38331회: 모집 100억원, 청약 2억원, 배정 2억원' in out


# ── 실적 줄 · 옛 글을 같은 모양으로 ─────────────────────────────────────────

def test_result_lines():
    out = results('2026년 연간 실적 (연결)', {'매출액': 120e8, '영업이익': 10e8, '순이익': -5e8},
                  {'매출액': 100e8, '영업이익': -3e8, '순이익': 2e8}, [('부채비율', '45%')]).replace(B, '<b>').replace(E, '</b>')
    assert out.split('\n')[0] == '<b>2026년 연간 실적 (연결)</b>'
    assert out.split('\n')[1:] == ['• 매출액 120억원 (전년 100억원, 🔴 +20.0%)', '• 영업이익 10억원 (전년 -3억원, 흑자 전환)',
                                   '• 순이익 -5억원 (전년 2억원, 적자 전환)', '', '<b>재무 상태</b>', '• 부채비율 45%']


def test_quarter_lines_name_the_quarter_and_basis():
    out = quarters([('2026년 3분기', 120e8, 10e8, 8e8, '이번 발표'), ('2026년 2분기', 100e8, -3e8, None, '')], '연결')
    out = out.replace(B, '<b>').replace(E, '</b>')
    assert '2026년 3분기' in out and '이번 발표' in out and '120억원' in out
    assert '2026년 2분기' in out and '-3억원' in out and 'None' not in out


def test_old_text_is_dressed_in_the_same_shape():
    out = dress('📋 사유: 자금 조달\n════════════\n- 첫째\n💰 계약금액: 120억원').replace(B, '<b>').replace(E, '</b>')
    assert out.split('\n') == ['<b>사유</b> 자금 조달', '', '• 첫째', '<b>계약금액</b> 120억원']


# ── 날짜 · 단위 · 번호 ──────────────────────────────────────────────────────

@pytest.mark.parametrize('text, want', [
    ('2026년 4/4분기', '2026년 4/4분기'),          # 태림포장 20261224000277 — '2026-04-04분기'가 됐다
    ('2026년 4월 4일', '2026-04-04'), ('2026/4/4', '2026-04-04'), ('2026.12.24', '2026-12-24'),
])
def test_quarter_is_not_a_date(text, want):
    assert dart_layout.dates(text) == want


def test_unit_written_in_the_line_name_wins():
    """지역난방공사 20261224800189 — 열판매량 1,475천Gcal이 표 전체 단위를 따라 1,475억원이 됐다"""
    assert dart_layout._own_unit('열판매량(천Gcal)') == '천Gcal' and dart_layout._own_unit('수주(백만불, 누계기준)') == '백만불'
    assert dart_layout._own_unit('영업이익(연결)') == '' and dart_layout._own_unit('매출액') == ''


RESULT = (('당기실적', '2026-07-01', '2026-09-30'), ('전기실적', '2026-04-01', '2026-06-30'), ('전년동기실적', '2025-07-01', '2025-09-30'))


def _result(unit_row, *rows):
    """잠정실적 표 — unit_row: 머리줄의 단위 자리에 적힌 글, rows: (이름, 이번, 전기, 증감, 전환, 전년, 증감, 전환)"""
    cell = lambda t, v=True: f'<td><span class="xforms_input">{t}</span></td>' if v else f'<td><span>{t}</span></td>'
    span = ''.join(f'<tr>{cell(n, False)}{cell(a)}{cell("~", False)}{cell(b)}</tr>' for n, a, b in RESULT)
    head = f'<tr>{cell(unit_row, False)}' + ''.join(cell(t, False) for t in ('당기실적', '전기실적', '전기대비증감율(%)', '흑자적자전환여부', '전년동기실적', '전년동기대비증감율(%)', '흑자적자전환여부')) + '</tr>'
    body = ''.join('<tr>' + cell(r[0], False) + ''.join(cell(x) for x in r[1:]) + '</tr>' for r in rows)
    return f'<html><body><div class="xforms"><table><tbody>{span}</tbody></table><table><tbody>{head}{body}</tbody></table></div></body></html>'


@pytest.mark.parametrize('unit_row, value, want', [
    ('구분(단위 : 조원, %)', '195.00', '195조원'),              # 삼성전자 20261008800004 — '195원'으로 읽었다
    ('구분(단위 : 억원, %)', '1,234', '1,234억원'), ('구분(단위 : 백만원, %)', '3,748', '37.5억원'),
    ('구분 : 단위(천톤)', '1,853', '1,853천톤'),                # 한국가스공사 20261210800127 — '18.5억원'으로 읽었다
    ('구분(단위:대,%)', '58,232', '58,232대'), ('구분(대,%)', '58,232', '58,232대'),
])
def test_unit_of_the_table_is_read_from_its_head(unit_row, value, want):
    out = show(_result(unit_row, ('매출액', value, '1', '3.2', '-', '1', '5.0', '-')), '영업(잠정)실적(공정공시)')
    assert f'\n• 매출액 {want} (전분기 대비 🔴 +3.2%, 전년 대비 🔴 +5.0%)' in out


def test_sums_in_another_unit_are_not_money():
    """판매 대수를 매출액으로 넘기면 지난 분기·증권사 예상과 견주게 된다"""
    assert dart_layout.announced(_result('구분(단위 : 조원, %)', ('매출액', '195.00', '1', '3.2', '-', '1', '5.0', '-'), ('영업이익', '107.40', '1', '3.2', '-', '1', '5.0', '-'))) \
        == {'revenue': 195 * 10 ** 12, 'operating_profit': 1074 * 10 ** 11}
    assert dart_layout.announced(_result('구분(단위:대,%)', ('매출액', '58,232', '1', '3.2', '-', '1', '5.0', '-'))) == {}


def test_impossible_unit_is_read_as_won():
    """CG인바이츠 20261223900435 — 원 단위 숫자에 '백만원'이라고 적어 자산이 6경원이 됐다"""
    assert dart_layout._true_unit(['60,039,956,600', '30,670,739,700'], '백만원') == '원'
    assert dart_layout._true_unit(['1,500,000', '300'], '백만원') == '백만원'


def test_number_that_belongs_to_the_sentence_is_kept():
    got = [t for _, t in paragraphs('1) 계약금은 서명한 날 냅니다.\n2) 잔금은 납품한 날 냅니다.\n2)에 따라 낸 돈은 돌려주지 않습니다.')]
    assert got == ['계약금은 서명한 날 냅니다.', '잔금은 납품한 날 냅니다.', '2)에 따라 낸 돈은 돌려주지 않습니다.']
    assert paragraphs('본 건의 총 계약금액은 100억원이며, 상기2의 계약금액은 당사 지분 20%에 해당하는 금액임.')[0][1] == \
        '본 건의 총 계약금액은 100억원이며, 상기 계약금액은 당사 지분 20%에 해당하는 금액임.'
    assert paragraphs('교환비율은 1 : 0.5 입니다.')[0][1] == '교환비율은 1 : 0.5 입니다.'


def test_yearly_terms_of_a_long_contract_are_one_line_each():
    text = '- 장기1차\n계약기간 : 2024.01.01 ~ 2024.12.31\n계약금액 : 1,000,000,000원\n- 장기2차\n계약기간 : 2025.01.01 ~ 2025.12.31\n계약금액 : 2,000,000,000원'
    assert paragraphs(text) == [(0, '장기1차: 2024.01.01 ~ 2024.12.31, 1,000,000,000원'), (0, '장기2차: 2025.01.01 ~ 2025.12.31, 2,000,000,000원')]


def test_agenda_is_in_order_and_term_is_not_its_number():
    """마스턴프리미어리츠 20261224800133 — '제13기 재무제표 승인'의 13을 의안 번호로 보아 제1호가 빠졌다"""
    got = dart_layout._agenda('제2-1호 의안 : 사내이사 홍길동 선임의 건\n제1호 의안 : 제13기 재무제표 승인의 건\n제2호 의안 : 이사 선임의 건')
    assert got == [('1', '제13기 재무제표 승인의 건'), ('2', '이사 선임의 건'), ('2-1', '사내이사 홍길동 선임의 건')]


# ── 정정 — 더 까다로운 표 ───────────────────────────────────────────────────

def test_numbers_changed_name_by_name():
    by = dart_layout._by_name
    assert by('매출액 : 1,118 영업이익 : 265', '매출액 : 990 영업이익 : 122', '억원') == '매출액 1,118억원 → 990억원, 영업이익 265억원 → 122억원'
    assert by('매출액은 1,118억원이고 영업이익은 265억원임', '매출액은 990억원이고 영업이익은 122억원임', '억원') == ''


def test_number_left_beside_a_deletion_mark():
    """'나. (삭제)' 뒤의 '다.'도 번호다 — LG에너지솔루션 20261217800476"""
    was = '가. 첫 줄은 그대로 둡니다.\n나. 둘째 줄은 뺍니다.\n다. 셋째 줄도 그대로 둡니다.'
    now = was.replace('둘째 줄은 뺍니다.', '(삭제)')
    assert paragraphs(now) == [(0, '첫 줄은 그대로 둡니다.'), (0, '셋째 줄도 그대로 둡니다.')]
    out = show(krx(*CONTRACT, (NOTE, now), fix=[(NOTE, was, now)]), '[기재정정]단일판매ㆍ공급계약체결')
    assert changes(out) == ['• 참고사항: (삭제) 둘째 줄은 뺍니다.']


def test_birth_dates_are_not_sent_even_when_corrected():
    out = show(krx(('1. 장소', '부산'), fix=[('[이사선임 세부내역] 출생년도(홍길동)', '1971-10', '1972-08'), ('1. 장소', '서울', '부산')]),
               '[기재정정]주주총회소집결의')
    assert '1971' not in out and '1972' not in out
    assert changes(out) == ['• [이사선임 세부내역] 출생년도(홍길동) 고쳐 적음', '• 장소 서울 → 부산']


def test_contact_person_is_left_out_unless_it_is_all():
    """온코닉테라퓨틱스 20261224900551 — 전망을 고치며 함께 바뀐 공시담당자 이름"""
    who = ('4. 연락처', '공시담당자 김하나', '공시담당자 김두리')
    out = show(krx(('1. 장소', '부산'), fix=[('1. 장소', '서울', '부산'), who]), '[기재정정]기업설명회(IR)개최')
    assert changes(out) == ['• 장소 서울 → 부산']
    assert '연락처' in show(krx(('1. 장소', '부산'), fix=[who]), '[기재정정]기업설명회(IR)개최')


def test_dates_changed_only_in_a_column_name():
    """KS인더스트리 20261224000394 — 다른 사채의 날짜까지 한 줄에 길게 이어졌다"""
    name = '전환(행사) 가능기간 2025년 11월 27일 ~ 2027년 10월 26일 - {} -'
    assert dart_layout._head_change(name.format('2028년 03월 11일 ~ 2029년 08월 10일'), name.format('2028년09월22일 ~ 2030년02월21일')) == \
        '전환(행사) 가능기간 2028-03-11 ~ 2029-08-10 → 2028-09-22 ~ 2030-02-21'


def title(text):
    return f'<TITLE ATOC="Y">{text}</TITLE>'


def pairs(*rows):
    return '<TABLE><TBODY>' + ''.join(f'<TR><TD>{k}</TD><TE>{v}</TE></TR>' for k, v in rows) + '</TBODY></TABLE>'


def grid(head, *rows):
    return ('<TABLE><THEAD><TR>' + ''.join(f'<TH>{h}</TH>' for h in head) + '</TR></THEAD><TBODY>'
            + ''.join('<TR>' + ''.join(f'<TE>{c}</TE>' for c in r) + '</TR>' for r in rows) + '</TBODY></TABLE>')


def test_list_of_past_corrections_becomes_a_count():
    """모아데이타 20261223000622 · 다보링크 20261223000440 — 지난 정정 십여 건이 사유 자리에 그대로 나갔다"""
    past = ('2026.05.29[정정]주요사항보고서(유상증자결정)- 납입일 변경에 따른 정정2026.07.16[정정]주요사항보고서(유상증자결정)- 발행가액 변경에 따른 정정'
            '2026.12.23[정정]주요사항보고서(유상증자결정)- 납입일을 다시 변경')
    out = show(fss('<P>정 정 신 고 (보고)</P><P>2026년 12월 23일</P>'
                   + pairs(('1. 정정대상 공시서류 :', '주요사항보고서(유상증자결정)'), ('2. 정정대상 공시서류의 최초제출일 :', '2026년 05월 28일'))
                   + title('3. 정정사항') + grid(['항 목', '정정사유', '정 정 전', '정 정 후'], ['5. 납입일', '일정 변경', '2026년 12월 23일', '2027년 01월 08일'])
                   + pairs(('5. 납입일', '2027년 01월 08일'), ('이사회결의일(결정일)', '2026년 05월 28일'))
                   + title('【제3자배정으로서 주요사항보고서가 5회 이상 정정되는 경우】') + pairs(('정정 사유', past), ('향후 계획', '일정대로 납입되도록 하겠습니다.'))),
               '[기재정정]주요사항보고서(유상증자결정)')
    assert out.split('\n')[0] == '<b>정정 사유</b> 납입일을 다시 변경 (2026-05-28 공시를 정정, 앞서 2번 정정함)'
    assert '2026.07.16' not in out and '일정대로 납입되도록' in out


def test_total_row_of_a_price_table_is_not_a_note():
    """이엠앤아이 20261223000794 — 산정표의 '합 계 171,863 155,975,437' 한 줄이 참고사항으로 나갔다"""
    out = show(fss(pairs(('5. 납입일', '2026년 12월 31일'), ('합 계', '171,863 155,975,437'), ('합 계', '3명')) + title('【기타 투자판단에 참고할 사항】') + '<P>- 신주는 보호예수되지 않습니다.</P>'),
               '주요사항보고서(유상증자결정)')
    assert '171,863' not in out and '3명' in out and '보호예수되지 않습니다' in out


@pytest.mark.parametrize('name, title, text, want', [
    ('개선기간 종료에 따른 상장폐지 여부 결정 안내', '㈜가나다 개선기간 종료에 따른 상장폐지 여부 결정 안내',
     "'26.12.24 동 개선기간이 종료되었습니다.\n이에 동사는 종료일로부터 15일('27.01.18 限, 영업일 기준) 이내 개선계획 이행내역서 등을 제출하여야 하고, 거래소는 상장폐지 여부를 결정할 예정입니다.",
     '<b>결과</b> 개선기간 종료, 상장폐지 여부 심의 예정 (서류 제출 기한 2027-01-18)\n\n• '),
    ('상장적격성 실질심사 결과 안내', '㈜가나다 상장적격성 실질심사 결과 안내',
     "'26.12.08 기업심사위원회는 동사 주권의 상장폐지 여부에 대해 심의하였으며, 그 결과 \"상장폐지\"로 의결하였습니다.\n동사는 상장폐지에 대한 통보를 받은 날로부터 15일(영업일 기준) 이내에 이의신청을 할 수 있습니다.",
     '<b>결과</b> 상장폐지 결정\n<b>이의신청 기한</b> 통보일로부터 15영업일\n\n• '),
    ('주가 미달에 따른 상장폐지 우려 관련 안내', '㈜가나다 주가 미달에 따른 상장폐지 우려 관련 안내',
     '45일 이상 계속되지 못하는 경우 상장폐지 사유에 해당됩니다.', '• 45일 이상')])
def test_market_notice_starts_with_the_result(name, title, text, want):
    """거래소 안내문은 끝까지 읽어야 결론이 나온다 — 결론이 난 것만 맨 위에 한 줄(우려 · 예고에는 없음)"""
    out = show(krx(('1. 제목', title), ('2. 내용', text)), f'기타시장안내              ({name})')
    assert out.startswith(want)
    assert '제목' not in out                    # 공시 이름의 괄호 안과 같은 제목


def test_withdrawn_decision_tells_why_and_what():
    """코아스템켐온 20261208900663 · 명신산업 20261030800557 — '전체 삭제' 한 줄로 끝나 무엇을 왜 거둬들였는지 알 수 없었다"""
    note = '회사의 사정으로 임시주주총회를 열지 않기로 하였습니다.'
    fix = (('1. 일시', '날짜: 2027-01-15\n시간: 오전 9시', '-'), ('2. 장소', '서울시 어느 회의장', '-'), ('3. 의결권행사기준일', '2026-12-15', '-'),
           ('4. 이사회결의일(결정일)', '2026-11-30', '-'), ('-감사(사외이사가 아닌 감사위원)참석여부', '참석', '-'),
           ('5. 기타 투자판단에 참고할 사항', '안건은 바뀔 수 있습니다.', note),
           ('[주주총회 안건 세부내역]', '1. 정관 변경의 건\n2. 사내이사 선임의 건\n2-1. 사내이사 김하나\n2-2. 사내이사 김두리', '-'),
           ('[이사선임 세부내역]', '성명: 김하나\n출생년월: 1963-07', '-'))
    out = show(krx(('1. 일시', '-'), ('5. 기타 투자판단에 참고할 사항', note), fix=fix), '[기재정정]주주총회소집결의              (임시주주총회-철회)')
    assert ('<b>바뀐 내용</b> 앞서 낸 결정을 철회(전체 삭제)\n<b>참고사항</b> ' + note + '\n\n<b>철회한 내용</b>\n• 일시 2027-01-15 오전 9시\n• 장소 서울시 어느 회의장\n'
            '• 의결권행사기준일 2026-12-15\n• 주주총회 안건 세부내역\n  - 정관 변경의 건\n  - 사내이사 선임의 건\n    · 사내이사 김하나\n    · 사내이사 김두리') in out
    assert '1963' not in out and '참석' not in out


def _linked(*items):
    """파생결합사채 설명서 흉내 — items: (종목명, 모집총액, 기초자산, 만기일)"""
    body = '<P>투 자 설 명 서</P>' + pairs(('2. 모집가액 :', '100,000,000,000 원'), ('3. 청약기간 :', '2026년 12월 24일'), ('4. 납입기일 :', '2026년 12월 24일')) + '<P>[ 모집 또는 매출의 개요 ]</P>'
    for name, total, base, due in items:
        body += pairs(('[종목명 :', f'{name} ]'), ('투자위험등급', '4등급')) + pairs(('기초자산의 종류', base), ('모집(매출)총액', total), ('청약기간', '2026년 12월 24일'), ('만기일', due))
    return fss(body)


def test_every_product_in_a_prospectus_is_listed():
    """SK증권 20261223000442 — '[종목명 :'의 괄호 때문에 '신고서 전문'만 남았고, 종목이 여럿인 설명서는 첫 종목만 나갔다"""
    one = ('가나증권 제3334회 파생결합사채', '50,000,000,000원', '한국전력 보통주', '2027년 12월 24일')
    two = ('가나증권 제[3335]회 파생결합사채', '50,000,000,000원', '삼성전자 보통주 / SK하이닉스 보통주', '[2029년 12월 24일]')
    out = show(_linked(one, two), '투자설명서(일괄신고)')
    assert ('<b>상품</b> 2종\n• 가나증권 제3334회 파생결합사채\n  - 500억원, 한국전력 보통주, 만기 2027-12-24\n• 가나증권 제3335회 파생결합사채\n'
            '  - 500억원, 삼성전자 보통주, SK하이닉스 보통주, 만기 2029-12-24\n\n<b>모집 금액</b> 1,000억원 (모두 합쳐)') in out
    assert show(_linked(one), '투자설명서(일괄신고)').startswith('<b>상품</b> 가나증권 제3334회 파생결합사채\n<b>모집 금액</b> 500억원\n<b>기초자산</b> 한국전력 보통주\n')


# ── 배치마다 ────────────────────────────────────────────────────────────────

def test_answer_to_an_inquiry():
    """케이아이엔엑스 20261224900285 — 답변 글 끝에 붙은 지난 공시 목록과 담당자"""
    text = ('당사는 매각을 검토하고 있으나 정해진 것은 없습니다.\n나중에 정해지면 다시 공시하겠습니다.\n\n※ 관련공시\n2026.10.28 조회공시요구(풍문 또는 보도)\n'
            '2026.10.29 조회공시요구(풍문 또는 보도)에 대한 답변(미확정)\n\n(공시책임자) 전무 김하나')
    out = show(krx(('1. 제목', '풍문 또는 보도에 대한 조회공시 답변'), ('답변내용', text), ('조회공시요구일', '2026-10-28'),
                   ('조회공시답변일', '2026-12-24'), ('재공시 기한', [('기한', '2027-01-22')])), '조회공시요구(풍문또는보도)에대한답변(미확정)')
    assert ('<b>회사 답변</b>\n• 당사는 매각을 검토하고 있으나 정해진 것은 없습니다.\n• 나중에 정해지면 다시 공시하겠습니다.\n\n'
            '<b>물은 날</b> 2026-10-28\n<b>다시 알릴 날</b> 2027-01-22\n\n<b>관련 공시</b>\n• 2026-10-28 조회공시요구(풍문 또는 보도)\n') in out
    assert '김하나' not in out
    # 더블유씨피 20261223900774 — 요구만 온 공시는 시한만 남고 무엇을 물었는지가 없었다
    ask = '<html><body><p>조회공시 요구(현저한 시황변동)</p><p>가나다(주), 현저한 시황변동에 대한 조회공시 요구(2026.12.23)</p>' + krx(('2. 공시시한', '2026-12-24 18:00')).split('<body>')[1]
    assert '<b>거래소가 물은 것</b> 현저한 시황변동 (2026-12-23 요구)' in show(ask, '조회공시요구(현저한시황변동)              ')


def test_effective_notice_says_which_and_when():
    out = show('<html><body><table><tr><td>효력발생안내</td></tr><tr><td><p><span>2026.12.16.</span> 제출된 <span>일괄신고서</span>는 <span>2026.12.24.</span> '
               '자로 그 효력이 발생되었습니다.</p></td></tr><tr><td><p>※ 투자자 유의사항 <br/>증권신고의 효력발생은 정부가 증권의 가치를 보증하는 것이 아닙니다.</p>'
               '</td></tr></table></body></html>', '효력발생안내( 2026.12.16. 제출 일괄신고서 )')
    assert out.strip() == '<b>신고서</b> 일괄신고서 (2026-12-16 제출)\n<b>효력 발생일</b> 2026-12-24'


def test_withdrawn_trading_plan():
    """메가엠디 20261224000294 — 날마다의 거래 열여덟 줄과 용어 설명 대신, 산 만큼과 그만둔 만큼"""
    cols = ['거래방법', '특정증권등의 종류', '특정증권등의 수(주식수)①', '취득/처분 단가(원)②', '거래금액③', '비 고']
    out = show(fss(pairs(('(성 명)', '가나다홀딩스'), ('(주 소)', '서울시 어느 길 1')) + title('1. 철회사유') + title('가. 철회사유 보고일') + '<P>2026년 12월 24일</P>'
                   + title('나. 철회사유') + pairs(('철회사유 발생일', '2026년 12월 23일'), ('철회사유', '3. 시장상황변동 주가가 30% 넘게 변동'))
                   + title('2. 철회하는 거래계획의 개요') + title('가. 거래계획보고서 제출일') + '<P>2026년 10월 30일</P>' + title('다. 철회대상 거래계획')
                   + grid(['거래개시일 (결제일)', '거래종료일 (결제일)', *cols], ['2026년 11월 30일', '2026년 12월 29일', '장내매수(+)', '보통주', '1,000,000', '1,200', '1,200,000,000', '-'])
                   + '<P>① 특정증권등의 수 : 주권인 경우 그 주식의 수를 의미</P>' + title('라. 철회시점까지 거래내역')
                   + grid(['체결일', '결제일', *cols], ['2026년 11월 26일', '2026년 11월 30일', '장내매수(+)', '보통주', '100,000', '1,500', '150,000,000', '-'],
                          ['2026년 11월 27일', '2026년 12월 01일', '장내매수(+)', '보통주', '200,000', '1,650', '330,000,000', '-'])
                   + '<P>주) 총 매수수량 300,000주, 총 거래금액 480,000,000원 입니다.</P>' + title('마. 철회하는 거래내용')
                   + grid(['거래방법', '특정증권등의 종류', '특정증권등의 수(주)', '거래금액', '비 고'], ['장내매수(+)', '보통주', '700,000', '720,000,000', '-'])),
               '임원ㆍ주요주주특정증권등거래계획철회보고서')
    assert out.strip() == '''<b>보고자</b> 가나다홀딩스
<b>철회 사유</b> 시장상황변동 주가가 30% 넘게 변동 (2026-12-23 발생)

<b>원래 계획</b> 2026-10-30 보고
• 2026-11-30 ~ 2026-12-29 (30일) 장내매수 보통주 1,000,000주, 1주당 1,200원, 모두 12억원

<b>그동안 거래한 것</b>
• 장내매수 보통주 300,000주, 평균 1,600원, 모두 4.8억원 (2026-11-26 ~ 2026-11-27, 2일)

<b>하지 않기로 한 거래</b>
• 장내매수 보통주 700,000주, 7.2억원'''


def test_terms_that_let_the_issuer_wait_are_told():
    """신한카드 20261224000493 · 에코프로 20261224000135 — '통지'가 든 문장을 절차로 보아 이자를 미루고 만기를 늘릴 수 있다는 말이 빠졌다"""
    out = show(fss(pairs(('2. 사채의 권면(전자등록)총액 (원)', '30,000,000,000'), ('5. 사채만기일(기간)', '2056년 12월 29일'),
                         ('이자지급 정지(유예) 가능 여부 및 조건', '(1) 선택적 연기 : 발행회사는 그 재량으로, 이자지급일로부터 10 영업일 전까지 보유자에게 통지하여 예정된 이자 지급을 '
                          '다음 이자지급일까지 연기할 수 있다. (2) 필요적 연기 : 부실금융기관으로 지정된 경우 발행회사는 이자의 지급을 연기할 수 있다.'),
                         ('만기연장 조건 및 방법', '발행회사는 그 선택에 따라 만기일 30영업일 전까지 한국예탁결제원에 서면으로 통지한 후 같은 조건으로 만기를 연장할 수 있다.'))),
               '주요사항보고서(자본으로인정되는채무증권발행결정)')
    assert '• 선택적 연기: 발행회사는 그 재량으로' in out and '• 필요적 연기: 부실금융기관으로' in out
    assert '<b>만기 연장</b> 발행회사는 그 선택에 따라 만기일 30영업일 전까지' in out


def test_row_that_only_hangs_on_the_row_above_is_skipped():
    """버킷스튜디오 20261223000489 — 세 행에 걸친 칸 때문에 같은 줄이 세 번 나갔다"""
    html = fss('<TABLE><THEAD><TR><TH>거래정지일</TH><TH>최종종가</TH><TH>평가방법</TH><TH>평가금액</TH></TR></THEAD><TBODY>'
               '<TR><TE ROWSPAN="3">2026년 11월 13일</TE><TE ROWSPAN="3">521</TE><TE>시가</TE><TE>500</TE></TR><TR><TE>-</TE><TE>-</TE></TR><TR><TE>수익가치</TE><TE>700</TE></TR>'
               '</TBODY></TABLE>')
    table_ = next(n for n in dart_form.read_form(html).nodes if isinstance(n, dart_form.Grid))
    assert [r[2:] for r in table_.rows] == [['시가', '500'], ['수익가치', '700']]


# ── 각주 ────────────────────────────────────────────────────────────────────

def plain(out):
    return out.text().replace(B, '<b>').replace(E, '</b>')


def test_footnote_goes_under_the_trade_it_explains():
    """비고 칸에 '주1)'만 적고 설명은 표 밑에 둔 보고서 — 어느 거래의 설명인지 알 수 없었다"""
    trade = lambda day, way, qty, price, memo: {'보고사유': way, '변동일': day, '특정증권등의종류': '보통주', '증감': qty, '단가(원)': price, '비고': memo}
    out = dart_layout.Out()
    dart_layout._trades([trade('2026년 12월 01일', '장내매수(+)', '1,000', '5,000', '-'), trade('2026년 12월 02일', '장내매수(+)', '3,000', '6,000', '-'),
                         trade('2026년 12월 03일', '상속(+)', '2,000', '-', '주1)'), trade('2026년 12월 04일', '장내매도(-)', '-500', '7,000', '주2)')], False, out,
                        dart_layout._footnotes('주1) 상속으로 받은 주식입니다.\n주2) 세금을 내려고 팔았습니다.'))
    assert plain(out).split('\n') == [
        '<b>변동 내역</b>', '• 2026-12-01 ~ 2026-12-02 장내매수 🔴 +4,000주, 평균 5,750원',
        '• 2026-12-03 상속 🔴 +2,000주', '  - 상속으로 받은 주식입니다.', '• 2026-12-04 장내매도 🔵 -500주, 1주당 7,000원', '  - 세금을 내려고 팔았습니다.']


def test_marks_without_a_partner_are_removed():
    out = dart_layout.Out()
    for text in ('첫 줄 (주1)', '둘째 줄 (주3)', '주1) 첫 줄의 설명', '주2) 아무도 가리키지 않는 설명', '가나다(주) 1,000주'):
        out.bullet(text)
    assert plain(out).split('\n') == ['• 첫 줄 (주1)', '• 둘째 줄', '• 주1) 첫 줄의 설명', '• 아무도 가리키지 않는 설명', '• 가나다(주) 1,000주']


def test_option_shares_split_by_exercise_period():
    out = show(fss(pairs(('부여방법', '신주교부'), ('부여일자', '2026년 12월 24일')) + title('【대상자별 부여내역】')
                   + grid(['부여대상자명', '회사와의 관계', '부여주식(주) 보통주식', '비 고'], ['김하나', '미등기임원', '20,000', '주1) 6,000주 주2) 14,000주'],
                          ['ㅇㅇㅇ', '직원', '5,000', '주1) 5,000주'], ['ㅇㅇㅇ', '직원', '5,000', '주1) 5,000주'])
                   + '<P>주1) 2028.12.24 ~ 2033.12.23</P><P>주2) 2029.12.24 ~ 2034.12.23</P>'), '주식매수선택권부여에관한신고')
    assert out.split('<b>대상자별</b>\n')[1].split('\n')[:4] == [
        '• 김하나 (미등기임원) 20,000주: 주1) 6,000주, 주2) 14,000주', '• 직원 2명 10,000주: 주1) 10,000주',
        '• 주1) 2028.12.24 ~ 2033.12.23', '• 주2) 2029.12.24 ~ 2034.12.23']


# ── 주주총회 서류 ────────────────────────────────────────────────────────────
# 3월에 한꺼번에 나오는 소집공고·위임장 서류 — 정관 조문과 후보자 표가 길어 옛 글은 의안 이름만 나갔다. 사람 이름은 모두 지어낸 것.

def _p(text):
    return ''.join(f'<P>{x}</P>' for x in text.split('\n'))


def meeting(agenda, *parts, name='주주총회소집공고'):
    """소집공고 흉내 — agenda: 회의목적사항 글, parts: ('□ 구역 이름', 구역 내용)…"""
    body = _p('주주총회 소집공고\n(제10기 정기주주총회)\n1. 일 시 : 2027년 3월 26일(금) 오전 9시\n2. 장 소 : 서울특별시 중구 시험로 1 강당\n3. 회의목적사항\n'
              f'{agenda}\n4. 경영참고사항 비치')
    body += title('III. 경영참고사항') + title('2. 주주총회 목적사항별 기재사항') + ''.join(title(h) + b for h, b in parts)
    return show(fss(body), name)


def _under(out, head):
    """굵은 소제목 아래의 줄들"""
    return out.split(f'<b>{head}</b>')[1].split('\n\n')[0].strip('\n').split('\n')


CHARTER = ['변경전 내용', '변경후 내용', '변경의 목적']


def test_meeting_agenda_keeps_broken_names_and_repeated_numbers():
    """의안 이름이 다음 줄로 넘어간 것, 같은 번호를 두 번 적은 것, 주주제안 표시, 다음 구역 제목이 붙지 않는 것"""
    out = meeting('나. 부의안건\n제1호 의안 : 제10기 (2026. 1. 1. ~ 2026. 12. 31.)\n재무제표(이익잉여금처분계산서 포함)\n및 연결재무제표 승인의 건\n(1주당 현금 배당금 400원)\n'
                  '제2호 의안 : 정관 일부 변경의 건 ※ 주주제안\n제2-1호 의안 : 이사회 내 위원회 설치\n다. 제3호 의안: 감사위원 선임의 건\n'
                  '제3-1호 의안 : 감사위원 김하나 선임의 건\n제3-1호 의안 : 감사위원 김두리 선임의 건')
    assert _under(out, '의안') == [
        '• 제1호 제10기 (2026. 1. 1. ~ 2026. 12. 31.) 재무제표(이익잉여금처분계산서 포함) 및 연결재무제표 승인의 건 (1주당 현금 배당금 400원)',
        '• 제2호 정관 일부 변경의 건 ※ 주주제안', '  - 제2-1호 이사회 내 위원회 설치',
        '• 제3호 감사위원 선임의 건', '  - 제3-1호 감사위원 김하나 선임의 건', '  - 제3-1호 감사위원 김두리 선임의 건']


def test_charter_changes_show_only_what_changed():
    out = meeting('제1호 의안 : 정관 일부 변경의 건', ('□ 정관의 변경', grid(
        CHARTER,
        ['제2조(목적)&cr;1. 반도체 제조업&cr;2. 위에 부대되는 사업', '제2조(목적)&cr;1. (현행과 같음)&cr;2. 로봇 제조업&cr;3. 위에 부대되는 사업', '사업목적 추가'],
        ['제34조(이사의 수)&cr;① 이사는 3인 이상으로 하고, 사외이사는 이사총수의 4분의 1 이상으로 한다.&cr;② (생략)',
         '제34조(이사의 수)&cr;① 이사는 3인 이상으로 하고, 독립이사는 이사총수의 3분의 1 이상으로 한다.&cr;② (현행과 동일)', '상법 개정 반영'],
        ['(신설)', '부 칙 &lt;2027.03.26&gt;&cr;제1조(시행일) 이 정관은 2027년 3월 26일부터 시행한다.', '시행일'])))
    assert _under(out, '정관 변경') == [
        '• 제2조(목적): 사업목적 추가', '  - (추가) 로봇 제조업',
        '• 제34조(이사의 수): 상법 개정 반영', '  - 이사는 3인 이상으로 하고, 사외이사는 → <b>독립이사는</b> 이사총수의 4 → <b>3</b>분의 1 이상으로 한다.',
        '• 부칙: 시행일', '  - 제1조(시행일) 이 정관은 2027년 3월 26일부터 시행한다.']
    assert '현행' not in out and '생략' not in out


SEATS = ['후보자성명', '생년월일', '사외이사 후보자여부', '감사위원회 위원인 이사 분리선출 여부', '최대주주와의 관계', '추천인']
CAREER = ['후보자성명', '주된직업', '세부경력 기간', '세부경력 내용', '당해법인과의 최근3년간 거래내역']


def test_candidates_show_their_seat_and_not_their_birthday():
    """'사외이사 후보자여부' 칸이 채워졌다고 모두 사외이사로 적어, 사내이사 후보가 독립이사로 나갈 뻔했다"""
    out = meeting('제1호 의안 : 이사 선임의 건', ('□ 이사의 선임', grid(
        SEATS, ['김하나', '1970.01.02', '사내이사', '-', '본인', '이사회'], ['김두리', '1971.02.03', '해당', '분리선출', '없음', '사외이사후보추천위원회'],
        ['김세찬', '1972.03.04', '미해당', '-', '해당사항 없음', '이사회'], ['김네온', '1973.04.05', '기타비상무이사', '-', '-', '이사회']) + grid(
        CAREER, ['김하나', '시험전자 대표이사', '2020 ~ 현재&cr;2015 ~ 2019', '現) 시험전자 대표이사&cr;前) 시험화학 전무', '해당사항 없음'],
        ['김두리', '변호사', '2010 ~ 현재', '- 시험법무법인 변호사', '없음'], ['김세찬', '회계사', '2012 ~ 현재', '시험회계법인', '자문 계약'],
        ['김네온', '기업인', '2018 ~ 현재', '시험투자 상무', '-'])),
        ('□ 감사위원회 위원의 선임', grid(SEATS, ['김두리', '1971.02.03', '해당', '분리선출', '없음', '사외이사후보추천위원회'])
         + grid(CAREER, ['김두리', '변호사', '2010 ~ 현재', '- 시험법무법인 변호사', '없음'])))
    assert _under(out, '이사 후보') == [
        '• 김하나 (사내이사, 최대주주 본인, 추천 이사회): 시험전자 대표이사', '  - 2020 ~ 현재 시험전자 대표이사', '  - 2015 ~ 2019 시험화학 전무',
        '• 김두리 (사외이사, 감사위원 분리선출, 추천 사외이사후보추천위원회): 변호사', '  - 2010 ~ 현재 시험법무법인 변호사',
        '• 김세찬 (추천 이사회): 회계사', '  - 2012 ~ 현재 시험회계법인', '  - 회사와의 최근 3년 거래: 자문 계약',
        '• 김네온 (기타비상무이사, 추천 이사회): 기업인', '  - 2018 ~ 현재 시험투자 상무']
    assert _under(out, '감사위원 후보') == ['• 김두리 (사외이사, 감사위원 분리선출, 추천 사외이사후보추천위원회): 경력은 위와 같음']
    assert not re.search(r'197\d', out)


@pytest.mark.parametrize('raw, want', [
    ('6,000,000,000', '60억원'), ('한도 4,000 백만원', '40억원'), ('700백만원원', '7억원'), ('12.8억', '12.8억원'), ('30억원', '30억원')])
def test_pay_limit_is_written_in_one_unit(raw, want):
    assert dart_layout._pay(raw) == want


def test_pay_limits_compare_with_last_year():
    pay = lambda n, cap, paid: (_p('(당 기)') + pairs(('이사의 수 (사외이사수)', n), ('보수총액 또는 최고한도액', cap)) + _p('(전 기)')
                                + pairs(('이사의 수 (사외이사수)', n), ('실제 지급된 보수총액', paid), ('최고한도액', '3,000,000,000')))
    out = meeting('제1호 의안 : 이사 보수한도 승인의 건', ('□ 이사의 보수한도 승인', pay('5( 3 )', '4,000 백만원', '1,280백만원')))
    assert '<b>이사 보수한도</b> 40억원 (5명 중 사외이사 3명, 전기 한도 30억원, 전기 지급액 12.8억원)' in out


def test_other_motions_are_told_under_their_own_names():
    """웰킵스하이텍·슈피겐코리아 — '□' 구역이 제목 서식 없이 적혀 있거나 한 구역에 이어 적힌 의안이 통째로 빠졌다"""
    merge = _p('□ 주식 병합 승인의 건\n가. 목적 : 유통주식수 조절') + grid(['구분', '병합 전', '병합 후'], ['1주당 액면가액', '500원', '1,000원'], ['발행주식총수', '2,000,000주', '1,000,000주'])
    pay = _p('(당 기)') + pairs(('이사의 수 (사외이사수)', '3(1)'), ('보수총액 또는 최고한도액', '10억원'))
    dividend = _p('제3호 의안 : 제10기 현금 배당의 건\n□ 배당총액 : 733,000,000원\n□ 배당 방식 : 전액 현금')
    out = meeting('제1호 의안 : 주식 병합 승인의 건\n제2호 의안 : 이사 보수한도 승인의 건\n제3호 의안 : 제10기 현금 배당의 건',
                  ('□ 이사의 보수한도 승인', pay + merge), ('□ 기타 주주총회의 목적사항', dividend))
    assert '<b>이사 보수한도</b> 10억원 (3명 중 사외이사 1명)' in out
    assert '<b>주식 병합 승인의 건</b>' in out and '유통주식수 조절' in out
    assert '1주당 액면가액 500원 → 1,000원' in out and '발행주식총수 2,000,000주 → 1,000,000주' in out
    assert _under(out, '제3호 제10기 현금 배당의 건') == ['• 배당총액: 733,000,000원', '• 배당 방식: 전액 현금']


def test_changed_rules_keep_their_steps():
    """GST — 퇴직금 규정의 전·후 표가 두 문단으로 풀려 어디가 바뀌었는지 알 수 없었다"""
    out = meeting('제1호 의안 : 임원 퇴직금 규정 변경의 건', ('□ 기타 주주총회의 목적사항', _p('제1호 의안 : 임원 퇴직금 규정 변경의 건') + grid(
        CHARTER, ['제3조(지급기준)&cr;① 퇴직금은 평균임금의 2배로 한다.', '제3조(지급기준)&cr;① 퇴직금은 평균임금의 3배로 한다.', '지급률 조정'],
        ['제7조(기타)&cr;1. 중간에 정산하지 않는다.', '제7조(기타)&cr;1. 중간에 정산하지 않는다.&cr;2. 법이 정한 때에는 정산할 수 있다.', '조문 정비'])))
    assert _under(out, '제1호 임원 퇴직금 규정 변경의 건') == [
        '• 제3조(지급기준): 지급률 조정', '  - 퇴직금은 평균임금의 2 → <b>3</b>배로 한다.', '• 제7조(기타): 조문 정비', '  - (추가) 법이 정한 때에는 정산할 수 있다.']


def test_stock_options_say_who_and_how_many():
    out = meeting('제1호 의안 : 주식매수선택권 부여의 건', ('□ 주식매수선택권의 부여', _p('가. 주식매수선택권을 부여받을 자의 성명') + grid(
        ['성명', '직위', '직책', '교부할 주식의 종류', '교부할 주식수'], ['김하나', '임원', '연구소장', '보통주', '10,000'], ['김두리', '임원', '영업본부장', '보통주', '5,000'], ['총(2)명', '-', '-', '-', '총(15,000)주'])
        + _p('나. 주식매수선택권의 부여방법, 행사가격 및 행사기간') + grid(['구 분', '내 용', '비 고'], ['부여방법', '신주교부', '-'], ['행사가격 및 행사기간', '행사가격: 10,000원&cr;행사기간: 2029년 3월 26일 ~ 2034년 3월 25일', '-'])))
    assert _under(out, '주식매수선택권 부여')[:3] == ['• 받는 사람 2명, 모두 15,000주', '  - 김하나 (임원, 연구소장) 10,000주', '  - 김두리 (임원, 영업본부장) 5,000주']
    assert '신주교부' in out and '행사가격: 10,000원' in out and '2029년 3월 26일 ~ 2034년 3월 25일' in out


def test_corrected_agenda_is_compared_by_name():
    """한독 — 의안 하나를 보고사항으로 돌리며 번호가 모두 밀려, 의안마다 '바뀌었다'고 나갔다"""
    old = '나. 의 결 사 항\n제1호 의안: 재무제표 승인의 건\n제2호 의안: 정관 변경의 건\n제3호 의안: 이사 보수한도 승인의 건'
    new = '나. 의 결 사 항\n제1호 의안: 정관 변경의 건\n제2호 의안: 이사 보수한도 승인의 건\n제3호 의안: 자기주식 소각의 건'
    assert dart_layout._agenda_changes(old, new) == ['(추가) 자기주식 소각의 건', '(삭제) 재무제표 승인의 건']


def test_long_charter_gives_way_before_the_rest():
    """상법 개정에 맞춘 조문 여러 개로 글이 길어지면 조문 글부터 줄이고, 조문 이름·까닭과 다른 의안은 남긴다"""
    law = [[f'제{n}조(시험 조문 {n})&cr;① 옛 글입니다.', f'제{n}조(시험 조문 {n})&cr;① ' + f'새로 적은 {n}번째 조문은 상법이 정하는 바에 따라 이렇게 길게 적습니다. ' * 6, '상법 개정 반영'] for n in range(10, 32)]
    out = meeting('제1호 의안 : 정관 일부 변경의 건\n제2호 의안 : 이사 선임의 건', ('□ 정관의 변경', grid(CHARTER, *law)),
                  ('□ 이사의 선임', grid(SEATS, ['김하나', '1970.01.02', '사내이사', '-', '없음', '이사회']) + grid(CAREER, ['김하나', '기업인', '2020 ~ 현재', '시험전자 대표이사', '-'])))
    assert len(out) < 3600
    assert all(f'• 제{n}조(시험 조문 {n}): 상법 개정 반영' in out for n in range(10, 32))
    assert '• 김하나 (사내이사, 추천 이사회): 기업인' in out and '정관 조문 전문' in out.split('<b>원문에 더 있는 내용</b>')[1]


@pytest.mark.parametrize('old, new, want', [
    ('본점은 경기도 화성시에 둔다.', '본점은 서울특별시 내에 둔다.', '본점은 경기도 화성시에 → <b>서울특별시 내에</b> 둔다.'),
    ('주주 총회의 결의로 한다.', '주주총회의 결의로 정한다.', '주주총회의 결의로 한다 → <b>정한다</b>.')])
def test_changes_inside_a_sentence(old, new, want):
    got = dart_layout._inline(old, new)
    assert got and got.replace(B, '<b>').replace(E, '</b>') == want


@pytest.mark.parametrize('old, new, want', [
    ('계약금액은 607,785,401,531원(부가가치세 포함)이며 당사 지분은 70%임.', '계약금액은 693,484,114,632원(부가가치 세 포함)이며 당사 지 분은 73.47%임.',
     '계약금액은 607,785,401,531 → <b>693,484,114,632</b>원(부가가치세 포함)이며 당사 지분은 70 → <b>73.47</b>%임.'),
    ('이사회 결정에 따라 2026년 12월 18일 신청서를 접수하였습니다.', '이사회 결정에 따라 202 6 년 12월 1 8 일 신청서를 접수하였고, 명령을 받았습니다.',
     '이사회 결정에 따라 2026년 12월 18일 신청서를 접수하였습니다 → <b>접수하였고, 명령을 받았습니다</b>.'),
    ('당사는 2026년 9월 30일 임상시험 계획을 신청하였습니다.', '당사는 2026년 09월 30일 임상시험 계획을 승인받았습니다.', '당사는 2026년 09월 30일 임상시험 계획을 신청하였습니다 → <b>승인받았습니다</b>.'),
    ('이사의 임기는 3년으로 하고 총회의 종결시까지 그임기를 연장한다.', '이사의 임기는 2년으로 하고 총회의 종결시까지 그 임기를 연장한다.',
     '이사의 임기는 3 → <b>2</b>년으로 하고 총회의 종결시까지 그 임기를 연장한다.'),
    ('이번 보고서 1,048,233 8.75', '이번 보고서 876,233 7.31', '이번 보고서 1,048,233 → <b>876,233</b> 8.75 → <b>7.31</b>')])
def test_spacing_slips_are_not_changes(old, new, want):
    """효성·대동·올릭스 — 띄어쓰기가 깨지거나 '9월'을 '09월'로 고친 것까지 바뀐 내용으로 나갔다"""
    assert dart_layout._inline(old, new).replace(B, '<b>').replace(E, '</b>') == want


def test_renamed_motion_with_sub_items():
    """젬백스 20261222900519 — 괄호 안 설명만 뺀 의안을 '삭제'와 '추가'로 두 번 적었다"""
    got = dart_layout._agenda_changes('제1호 의안: 영업양도 승인의 건\n제2호 의안: 정관 일부 변경의 건(상호 변경 등)', '제1호 의안: 영업양도 승인의 건\n제2호 의안: 정관 일부 변경의 건\n제2-1호 의안: 상호 변경')
    assert got == ['정관 일부 변경의 건 (삭제: (상호 변경 등))', '(추가) 상호 변경']
