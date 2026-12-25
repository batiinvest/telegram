# -*- coding: utf-8 -*-
"""공시 한 건이 방으로 나가기까지 (2026-12-24) — 원문·DB·발송은 모두 가짜(외부 의존 없음).

본문의 모양은 test_dart_layout이, 결론과 접기는 test_dart_brief가 본다. 여기서는 그것이 제대로 실려 나가는지를 본다:
굵은 글자와 특수문자, 긴 글 나누기, 배치를 못 만들었을 때, 실적 공시에 붙는 지난 분기와 증권사 예상.
"""
import re
import sys
import types
from pathlib import Path

import pytest

import dart_doc
import dart_layout
import dart_parser
import dart_rules
import earnings_surprise
from managers import TelegramBotManager

DOCS = Path(__file__).parent / 'dart_docs'
doc = lambda no: (DOCS / f'{no}.html').read_text(encoding='utf-8')
SUPPLY, QUARTER, MONTH = '20261221800290', '20261021900206', '20261216801175'      # 공급계약 · 분기 실적 · 한 달 실적


class DB:
    """financials 조회 흉내 — 넣어 둔 행을 최신순으로 돌려준다."""
    def __init__(self, rows): self.rows, self.n = rows, None
    def table(self, name): assert name == 'financials'; return DB(self.rows)
    def select(self, *a): return self
    def eq(self, *a): return self
    def or_(self, *a): return self
    def order(self, *a, **k): return self
    def limit(self, n): self.n = n; return self

    def execute(self):
        rows = sorted(self.rows, key=lambda r: (r['bsns_year'], r['quarter']), reverse=True)
        return types.SimpleNamespace(data=rows[:self.n])


def fin(year, q, rev, op, net, fs='OFS', **more):
    return {'bsns_year': year, 'quarter': f'Q{q}', 'fs_div': fs, 'revenue': rev, 'operating_profit': op, 'net_income': net,
            'debt_ratio': None, 'current_ratio': None, 'roe': None, **more}


PAST = [fin(2026, 2, 35.3e8, 3.0e8, 5.8e8), fin(2026, 1, 41.4e8, -12.6e8, -25.7e8), fin(2025, 4, 40e8, -5e8, None),
        fin(2025, 3, 23.6e8, -20e8, -30e8), fin(2025, 2, 40e8, -1e8, -1e8), fin(2025, 1, 41e8, -1e8, -1e8)]


@pytest.fixture
def bot(monkeypatch):
    if 'main' not in sys.modules:
        try:
            import ai_analyst   # noqa: F401
        except ImportError:     # 로컬에 google-genai가 없을 때만 대역
            monkeypatch.setitem(sys.modules, 'ai_analyst', types.SimpleNamespace(analyze_disclosure_gemini=None))
    try:
        import main
    except ImportError as e:
        pytest.skip(str(e))
    b = main.DartRoutingBot.__new__(main.DartRoutingBot)
    b.history = types.SimpleNamespace(contains=lambda r: False, add=lambda r: None)
    b._pending, b._day_stats, b._bcast_seen, b._main_urgent = {}, {'by_level': {}}, {}, {}
    b._get_cap, b._has_consolidated = (lambda c: None), (lambda c: True)
    b.docs, b.sent, b.asked = {}, [], []
    monkeypatch.setattr(main, '_BRIDGE_OK', False)
    monkeypatch.setattr(main.time, 'sleep', lambda *_: None)
    monkeypatch.setitem(main.COMPANY_CODES, '가나다', '000000')
    monkeypatch.setattr(main.stock_api, 'send_telegram', lambda chat, msg, *a, **k: b.sent.append(msg) or True)
    monkeypatch.setattr(main.stock_api, 'get_stock_price', lambda code: '12/22 종가 71,200원 (🔴 +1.42%)')
    monkeypatch.setattr(main.stock_api, 'get_company_chat_id', lambda *a, **k: '@room')
    monkeypatch.setattr(dart_doc, '_download_html', lambda no: b.asked.append(no) or b.docs.get(no))
    monkeypatch.setattr(earnings_surprise, 'compute_surprise', lambda *a: None)
    monkeypatch.setattr(earnings_surprise, 'record_if_surprise', lambda *a: None)

    def message(name, html, no='20261224000001'):
        b.docs[no], b.sent[:], b.asked[:] = html, [], []
        assert b._process_item({'rcept_no': no, 'corp_name': '가나다', 'report_nm': name, 'stock_code': '000000'}) == 'sent'
        assert b.sent and set(b.sent) == {b.sent[0]}      # 방마다 같은 글
        return b.sent[0]
    b.message, b.main = message, main
    return b


def use_db(bot, monkeypatch, rows):
    monkeypatch.setattr(bot.main, '_BRIDGE_OK', True)
    monkeypatch.setattr(bot.main, '_bridge', types.SimpleNamespace(_get_client=lambda: DB(rows), log_notice=lambda **k: None), raising=False)


def balanced(text):
    return all(ln.count('<b>') == ln.count('</b>') and ln.count('<a ') == ln.count('</a>') for ln in text.split('\n')) \
        and re.findall(r'</?blockquote', text) in ([], ['<blockquote', '</blockquote'])


# ── 글 한 통의 모양 ─────────────────────────────────────────────────────────

def test_whole_message(bot):
    msg = bot.message('[기재정정]단일판매ㆍ공급계약체결', doc(SUPPLY))
    head, name, body, *_, link = msg.split('\n\n')
    assert head.split('\n') == ['<b>[가나다]</b>', '<b>방위사업청과 8,612억원 공급계약 (최근 매출액의 3.23%)</b>', '12/22 종가 71,200원 (🔴 +1.42%)']
    assert name == '[기재정정] 단일판매ㆍ공급계약체결' and re.search(r'^<b>계약기간</b> \S', body, re.M)
    assert link.startswith("🔗 <a href='http://dart.fss.or.kr/")
    fold = re.search(r'\n\n<blockquote expandable>(.+)</blockquote>\n\n🔗 ', msg, re.S)[1]      # 접은 글은 링크 바로 앞에 하나
    assert '<b>공급지역</b> 대한민국' in fold and '<b>참고사항</b>' in fold
    assert balanced(msg) and dart_layout.B not in msg and dart_layout.E not in msg
    assert bot.asked == ['20261224000001']      # 원문은 한 번만 받는다(같은 사건 판정과 본문이 돌려 쓴다)


@pytest.mark.parametrize('name, level', [('횡령ㆍ배임사실확인', 'urgent'), ('주식소각결정', 'major'), ('주식등의대량보유상황보고서(일반)', None)])
@pytest.mark.parametrize('corp', ['가나다', '모니터링밖'])
def test_message_opens_with_the_company_and_no_label(bot, monkeypatch, name, level, corp):
    """12-25 사용자 요청 — [주요]·[긴급]·[시장속보] 같은 표시와 그 앞의 그림을 붙이지 않는다"""
    if level:
        assert dart_rules.classify_disclosure(name) == level
    monkeypatch.setattr(bot, '_get_cap', lambda code: 2e12)
    got = bot._process_item({'rcept_no': '20261224000010', 'corp_name': corp, 'report_nm': name, 'stock_code': '999999'})
    assert (got == 'ignored') == (corp == '모니터링밖' and level is None)      # 모니터링 밖 회사의 보통 공시는 보내지 않는다
    assert all(m.startswith(f'<b>[{corp}]</b>\n<b>') and not re.search('주요\\]|긴급|속보|[🚨🔥📌📄📊📘💰]', m) for m in bot.sent) and (bot.sent or got == 'ignored')


def test_markup_characters_in_the_filing_do_not_break_the_message(bot):
    html = ('<html><body><div class="xforms"><table><tbody><tr><td><span>1. 계약상대</span></td>'
            '<td><span class="xforms_input">A&amp;B &lt;본사&gt;</span></td></tr><tr><td><span>2. 비고</span></td>'
            '<td><span class="xforms_input">1 &lt; 2</span></td></tr></tbody></table></div></body></html>')
    msg = bot.message('처음 보는 공시', html)
    assert 'A&amp;B &lt;본사&gt;' in msg and '1 &lt; 2' in msg
    assert set(re.findall(r'<(/?\w+)', msg)) <= {'b', '/b', 'a', '/a'}


def test_long_message_is_split_between_lines(bot):
    text = '<br>'.join(f'- {i}번째 문장은 시험을 위해 길게 적은 내용이며 끝까지 그대로 나가야 합니다.' for i in range(1, 140))
    html = ('<html><body><div class="xforms"><table><tbody><tr><td colspan="2"><span>1. 주요내용</span></td></tr>'
            f'<tr><td colspan="2"><span class="xforms_input">{text}</span></td></tr></tbody></table></div></body></html>')
    msg = bot.message('투자판단 관련 주요경영사항', html)
    parts = TelegramBotManager._split_text(msg)
    assert len(parts) == 2 and all(len(p) <= 4000 and balanced(p) for p in parts)
    assert all(f'• {i}번째 문장은' in msg for i in range(1, 140))


# ── 본문을 못 만들었을 때 ────────────────────────────────────────────────────

def test_old_text_in_the_new_shape_when_layout_fails(bot, monkeypatch):
    monkeypatch.setattr(dart_layout, 'render', lambda *a: 1 / 0)
    dart_parser.PARSER_STATS.clear()
    msg = bot.message('단일판매ㆍ공급계약체결', doc(SUPPLY))
    assert '<b>계약금액</b> ' in msg and balanced(msg)
    assert dart_parser.PARSER_STATS['layout_fail'] == 1 and not dart_parser.PARSER_STATS['layout']


def test_broken_document_is_not_laid_out(bot):
    """마지막 수단인 DART 화면 HTML은 금감원 서식의 한글이 깨져 온다 — 깨진 글을 방에 싣지 않고, 옛 글에서 성한 줄만 보낸다"""
    html = doc(SUPPLY).replace('주식회사', '주\ufffd?회사').replace('공급', '\ufffd?급').replace('(원)', '(원)\ufffd?\ufffd?\ufffd?')
    dart_parser.PARSER_STATS.clear()
    msg = bot.message('단일판매ㆍ공급계약체결', html)
    assert dart_parser.PARSER_STATS['layout_fail'] == 1
    assert '\ufffd' not in msg and '계약기간' in msg


def test_unavailable_document_sends_title_only(bot):
    """5MB를 넘는 원문은 받지 않는다 — 제목과 링크만"""
    msg = bot.message('[기재정정]증권신고서(합병)', None)
    head, link = msg.split('\n\n')
    assert head.split('\n')[1] == '<b>[기재정정] 증권신고서(합병)</b>' and link.startswith('🔗 ')      # 결론을 못 지으면 공시 이름이 그 자리에


def test_same_event_check_still_reads_the_old_text(bot, monkeypatch):
    """dart_rules.event_fingerprint와 저녁 요약이 '계약금액: …' 줄을 읽는다 — 새 배치를 넘기면 같은 사건을 못 알아본다"""
    seen = []
    monkeypatch.setattr(bot, '_trim_broadcast', lambda targets, corp, code, nm, detail, *a, **k: seen.append(detail) or targets, raising=False)
    msg = bot.message('단일판매ㆍ공급계약체결', doc(SUPPLY))
    assert re.search(r'계약금액: ', seen[0]) and dart_layout.B not in seen[0]
    assert '계약금액: ' not in msg


def test_periodic_report_carries_no_body_but_a_correction_does(bot):
    assert dart_parser.get_disclosure_body('1', '사업보고서 (2026.12)') == ''
    bot.docs['1'] = doc('20261222900314')
    assert dart_parser.get_disclosure_body('1', '분기보고서 (2026.09)') == '' and bot.asked == []
    assert '바뀐 내용' in dart_parser.get_disclosure_body('1', '[기재정정]분기보고서 (2026.09)')
    assert dart_parser.get_disclosure_body('1', '대규모기업집단현황공시') == ''


# ── 감사의견 ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize('opinion, urgent', [('의견거절', True), ('적정', False), (None, False)])
def test_audit_opinion_other_than_clean_is_urgent(bot, monkeypatch, opinion, urgent):
    levels = []
    monkeypatch.setattr(bot.main, 'get_audit_opinion', lambda no: opinion)
    monkeypatch.setattr(bot, '_trim_broadcast', lambda targets, corp, code, nm, detail, level, cid, **k: levels.append(level) or targets, raising=False)
    msg = bot.message('감사보고서제출', None)
    assert (levels == ['urgent']) == urgent
    assert msg.split('\n')[1] == ('<b>감사의견 의견거절</b>' if urgent else '<b>감사보고서제출</b>')


# ── 실적 공시에 붙는 지난 분기 · 증권사 예상 ────────────────────────────────

def test_past_quarters_follow_the_announced_one(bot, monkeypatch):
    use_db(bot, monkeypatch, PAST)
    msg = bot.message('영업(잠정)실적(공정공시)', doc(QUARTER))
    blocks = msg.split('\n\n')
    at = next(i for i, b in enumerate(blocks) if b.startswith('<b>최근 분기 실적'))
    block = blocks[at]
    assert blocks[at - 1].startswith('<b>2026년 3분기 실적</b>\n') and at < next(i for i, b in enumerate(blocks) if '<blockquote' in b)      # 이번 실적 바로 다음, 접지 않는다
    assert block.split('\n') == [
        '<b>최근 분기 실적 (별도)</b> 매출액 / 영업이익 / 순이익 순',
        '• 2026년 3분기 37.5억원 / 11.8억원 / 3,500만원 (이번 발표)',
        '• 2026년 2분기 35.3억원 / 3억원 / 5.8억원',
        '• 2026년 1분기 41.4억원 / -12.6억원 / -25.7억원',
        '• 2025년 4분기 40억원 / -5억원 / -',
        '• 2025년 3분기 23.6억원 / -20억원 / -30억원']


def test_amounts_are_read_from_the_rows():
    """라온피플 20261021900206 — 세전이익과 순이익이 똑같이 35백만원이라 옛 추출은 순이익을 잃었다"""
    assert dart_layout.announced(doc(QUARTER)) == {'revenue': 3748000000, 'operating_profit': 1176000000, 'net_income': 35000000}
    assert dart_layout.announced(doc(MONTH)) == {'revenue': 2259620000000}      # 매출액만 낸 달
    assert dart_layout.announced(doc(SUPPLY)) == {}


def test_quarter_already_stored_is_not_listed_twice(bot, monkeypatch):
    use_db(bot, monkeypatch, [fin(2026, 3, 37.5e8, 11.8e8, 0.35e8)] + PAST)
    msg = bot.message('영업(잠정)실적(공정공시)', doc(QUARTER))
    assert msg.count('2026년 3분기 37.5억원') == 1


def test_basis_is_told_when_the_two_differ(bot, monkeypatch):
    use_db(bot, monkeypatch, [dict(r, fs_div='CFS') for r in PAST])
    msg = bot.message('영업(잠정)실적(공정공시)', doc(QUARTER))
    assert '<b>최근 분기 실적 (연결)</b>' in msg and '(이번 발표, 별도 기준)' in msg


@pytest.mark.parametrize('name, no', [
    ('영업(잠정)실적(공정공시)', MONTH),                              # 11월 한 달 매출액이 '26.4Q'로 나갔다
    ('영업(잠정)실적(공정공시)(자회사의 주요경영사항)', QUARTER),      # 자회사 실적을 모회사의 지난 분기·예상과 견주게 된다
])
def test_monthly_and_subsidiary_results_stand_alone(bot, monkeypatch, name, no):
    use_db(bot, monkeypatch, PAST)
    if '자회사' in name:
        monkeypatch.setattr(earnings_surprise, 'compute_surprise', lambda *a: pytest.fail('자회사 실적을 예상과 견줬다'))
    msg = bot.message(name, doc(no))
    assert '최근 분기 실적' not in msg and '매출액' in msg


def test_month_is_not_compared_with_a_quarterly_estimate(bot, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(dart_doc, '_download_html', lambda no: doc(no))
    monkeypatch.setattr(earnings_surprise, 'get_consensus_op', lambda *a: 10.0)
    assert earnings_surprise.compute_surprise('000000', MONTH) is None
    assert earnings_surprise.compute_surprise('000000', QUARTER)['surprise_pct'] == 18.0


@pytest.mark.parametrize('sp, want', [
    ({'op_actual': 629, 'op_consensus': 412, 'surprise_pct': 52.7}, '<b>어닝 서프라이즈</b> 🔴 영업이익이 예상(412억원)보다 52.7% 많음'),
    ({'op_actual': 420, 'op_consensus': 412, 'surprise_pct': 1.9}, '<b>증권사 예상과 비교</b> 🔴 영업이익이 예상(412억원)보다 1.9% 많음'),
    ({'op_actual': 300, 'op_consensus': 412, 'surprise_pct': -27.2}, '<b>증권사 예상과 비교</b> 🔵 영업이익이 예상(412억원)보다 27.2% 적음'),
    ({'op_actual': 412, 'op_consensus': 412, 'surprise_pct': 0.0}, '<b>증권사 예상과 비교</b> 영업이익이 예상(412억원)과 같음'),
    ({'op_actual': -30, 'op_consensus': 412, 'surprise_pct': -107.3}, '<b>증권사 예상과 비교</b> 🔵 영업이익 412억원을 예상했는데 -30억원 적자'),
    ({'op_actual': 30, 'op_consensus': -12, 'surprise_pct': None, 'turnaround': True}, '<b>어닝 서프라이즈</b> 🔴 증권사는 영업적자(-12억원)를 예상했는데 30억원 흑자'),
])
def test_estimate_line_comes_first(bot, monkeypatch, sp, want):
    monkeypatch.setattr(earnings_surprise, 'compute_surprise', lambda *a: sp)
    msg = bot.message('영업(잠정)실적(공정공시)', doc(QUARTER))
    assert msg.split('\n\n')[1:3] == ['영업(잠정)실적(공정공시)', want]


# ── 정기보고서 — 실적 요약 ──────────────────────────────────────────────────

def test_periodic_report_shows_results_for_the_period(bot, monkeypatch):
    use_db(bot, monkeypatch, [fin(2026, 3, 40e8, 5e8, 4e8, debt_ratio=45.4, current_ratio=210.0, roe=8.23)] + PAST)
    body = bot.message('분기보고서 (2026.09)', None).split('\n\n')
    assert body[0].split('\n')[1] == '<b>2026년 3분기 누적 영업이익 -4.6억원 (전년 대비 적자 79.1% 줄어듦), 매출액 116.7억원 (🔴 +11.6%)</b>'
    assert body[2].split('\n') == ['<b>2026년 3분기 누적 실적 (별도)</b>',
                                   '• 매출액 116.7억원 (전년 104.6억원, 🔴 +11.6%)', '• 영업이익 -4.6억원 (전년 -22억원, 적자 79.1% 줄어듦)',
                                   '• 순이익 -15.9억원 (전년 -32억원, 적자 50.3% 줄어듦)']
    assert body[3].split('\n') == ['<b>재무 상태</b>', '• 부채비율 45%', '• 유동비율 210%', '• ROE 8.2%']


def test_periodic_report_falls_back_to_the_latest_quarter(bot, monkeypatch):
    use_db(bot, monkeypatch, PAST)
    assert '<b>가장 최근 실적 2026년 2분기 (별도)</b>' in bot.message('분기보고서 (2026.09)', None)
    use_db(bot, monkeypatch, [])
    assert bot.message('분기보고서 (2026.09)', None).split('\n\n')[1].startswith('🔗 ')      # 자료가 없으면 제목만


# ── 모니터링 밖 회사 (2026-12-25: 셀트리온 유럽 승인 권고 등이 어느 방에도 안 나갔다) ─────────────

SMALL, BIG = dart_rules.CAP_MAIN, dart_rules.CAP_LARGE      # 1,000억 · 1조


@pytest.mark.parametrize('name, floor', [
    ('투자판단 관련 주요경영사항(유럽 품목허가 승인 권고)', SMALL), ('주식소각결정', SMALL), ('주요사항보고서(유상증자결정)', SMALL),
    ('주요사항보고서(회사분할결정)(자회사의 주요경영사항)', SMALL), ('주요사항보고서(전환사채권발행결정)', SMALL), ('주요사항보고서(교환사채권발행결정)', SMALL),
    ('단일판매ㆍ공급계약체결', SMALL),
    ('영업(잠정)실적(공정공시)', BIG), ('투자판단 관련 주요경영사항(임상시험결과)', BIG), ('주요사항보고서(자기주식취득결정)', BIG), ('신규시설투자등', BIG),
    ('타법인주식및출자증권취득결정', BIG), ('풍문또는보도에대한해명(미확정)', BIG), ('장래사업ㆍ경영계획(공정공시)', BIG),
    ('[기재정정]주식소각결정', 0), ('[첨부추가]주요사항보고서(유상증자결정)', 0),                                      # 새 소식이 아니다
    ('합병등종료보고서(합병)', 0), ('유상증자최종발행가액확정', 0), ('전환사채(해외전환사채포함)발행후만기전사채취득', 0), ('소규모합병 승인 이사회 결의 결과보고', 0),
    ('임원ㆍ주요주주특정증권등소유상황보고서', 0), ('기업설명회(IR)개최(안내공시)', 0), ('사업보고서 (2026.12)', 0), ('현금ㆍ현물배당결정', 0),
])
def test_how_big_a_company_outside_the_watch_list_must_be(name, floor):
    assert dart_rules.outside_floor(name) == floor


@pytest.mark.parametrize('cap, name, sent', [
    (2e12, '주식소각결정', True), (0.2e12, '주식소각결정', True), (0.09e12, '주식소각결정', False), (None, '주식소각결정', False),       # 시총을 모르면 보내지 않는다
    (2e12, '신규시설투자등', True), (0.9e12, '신규시설투자등', False),
    (2e12, '[기재정정]주식소각결정', False), (2e12, '기업설명회(IR)개최(안내공시)', False),
])
def test_company_outside_the_watch_list_reaches_the_main_room_only(bot, monkeypatch, cap, name, sent):
    rooms = []
    monkeypatch.setattr(bot.main.stock_api, 'send_telegram', lambda chat, msg, *a, **k: rooms.append((chat, msg)) or True)
    monkeypatch.setattr(bot.main.stock_api, 'get_company_chat_id', lambda *a, **k: None)
    monkeypatch.setattr(bot, '_get_cap', lambda code: cap)
    got = bot._process_item({'rcept_no': '20261224000009', 'corp_name': '모니터링밖', 'report_nm': name, 'stock_code': '999999'})
    assert got == ('sent' if sent else 'ignored') and [c for c, _ in rooms] == ([bot.main.DEFAULT_CHAT_ID] if sent else [])
    assert not sent or rooms[0][1].startswith('<b>[모니터링밖]</b>\n')


@pytest.mark.parametrize('head, minor', [
    ('자사주 1,588주 소각, 392만원', True), ('자사주 2,595주 소각, 1,583만원 (발행주식의 0.01%)', True), ('자사주 5,598주 취득, 2.6억원', True),
    ('자사주 92,101주 소각, 3.4억원 (발행주식의 0.22%)', False), ('자사주 600,000주 취득, 408억원 (시총의 0.01%)', False),
    ('자사주 보통주 1,553,637주·종류주 1,005,000주 소각, 552.4억원', False), ('자사주 50,000,000주 소각, 3조 1,000억원 (발행주식의 0.05%)', False),
    ('자회사 Baram Limited, 1,683억원 주주배정 유상증자 (발행주식의 63.1%), 1주당 2.7억원', True),
    ('자회사 바람포디, 1,750억원 제3자배정 유상증자 (발행주식의 36.5%), 1주당 3,593원', False),
    ('900억원 주주배정후 실권주 일반공모 유상증자 (시총의 73.5%), 1주당 3,165원', False),
    ('자사주 취득 신탁계약 100억원 체결', False), ('주식소각결정', False),
])
def test_small_things_of_companies_outside_the_list_are_left_out(head, minor):
    assert dart_rules.is_minor(head) == dart_rules.is_minor(head, 2e12) == minor


@pytest.mark.parametrize('head, cap, minor', [
    ('자사주 5,941주 소각, 장부가 14.2억원 (발행주식의 0.01%)', 1.12e12, True),          # 지금 값으로는 1억원
    ('자사주 90,000주 소각, 장부가 3억원 (발행주식의 0.09%)', 20e12, False),              # 싸게 산 주식 — 지금 값으로는 180억원
    ('자사주 1,390,752주 소각, 장부가 63.3억원 (발행주식의 3.96%)', 0.21e12, False),
    ('자사주 보통주 1,553,637주·종류주 1,005,000주 소각, 장부가 552.4억원', 1e12, False),
    ('자사주 5,941주 소각, 장부가 14.2억원 (발행주식의 0.01%)', None, False),              # 시총을 모르면 적힌 금액으로
    ('자회사 가나다, 자사주 5,941주 소각, 장부가 14.2억원 (발행주식의 0.01%)', 1.12e12, False),
])
def test_book_value_is_weighed_by_what_the_shares_are_worth_now(head, cap, minor):
    assert dart_rules.is_minor(head, cap) == minor


@pytest.mark.parametrize('corp, code, got', [('모니터링밖', '999999', 'filtered'), ('가나다', '000000', 'sent')])
def test_small_things_of_the_watched_companies_still_go_out(bot, monkeypatch, corp, code, got):
    seen = []
    bot.history.add = seen.append
    monkeypatch.setattr(bot, '_get_cap', lambda c: 2e12)
    monkeypatch.setattr(bot, '_build_msg', lambda *a: f'<b>[{corp}]</b>\n<b>자사주 1,588주 소각, 392만원</b>')
    assert bot._process_item({'rcept_no': '20261224000013', 'corp_name': corp, 'report_nm': '주식소각결정', 'stock_code': code}) == got
    assert seen == ['20261224000013'] and bool(bot.sent) == (got == 'sent')      # 다시 보지 않게 적어 둔다


def test_rooms_of_the_watched_companies_do_not_change(bot, monkeypatch):
    """모니터링 종목의 방 규칙(decide_targets)은 그대로다 — 시설투자는 시총이 커도 메인 방에 가지 않는다"""
    rooms = []
    monkeypatch.setattr(bot.main.stock_api, 'send_telegram', lambda chat, msg, *a, **k: rooms.append(chat) or True)
    monkeypatch.setattr(bot, '_get_cap', lambda code: 2e12)
    assert bot._process_item({'rcept_no': '20261224000012', 'corp_name': '가나다', 'report_nm': '신규시설투자등', 'stock_code': '000000'}) == 'sent'
    assert rooms and bot.main.DEFAULT_CHAT_ID not in rooms


# ── 지주사가 다시 낸 자회사 공시 ─────────────────────────────────────────────

BURN = '자사주 50,000주 소각, 69.8억원 (발행주식의 1.00%)'


def test_same_event_is_recognised_by_its_conclusion():
    own = dart_rules.twin_of('주식소각결정', '바람케미칼', BURN)
    again = dart_rules.twin_of('주식소각결정(자회사의 주요경영사항)', '바람홀딩스', '자회사 바람케미칼, 자사주 50,000주 소각, 69.8억원 (발행주식의 0.31%)')
    assert set(own[0]) & set(again[0]) and dart_rules.is_twin(own[1], again[1]) and dart_rules.is_twin(again[1], own[1])
    assert not dart_rules.is_twin(own[1], own[1])                             # 같은 공시가 다시 온 것은 이 규칙의 일이 아니다


def test_a_company_name_in_roman_letters_is_the_same_company():
    a = dart_rules.twin_of('주요사항보고서(전환사채권발행결정)', 'CJ CGV', '700억원 전환사채 발행 (시총의 8.7%), 전환가액 5,460원')
    b = dart_rules.twin_of('전환사채권발행결정(자회사의 주요경영사항)', 'CJ', '자회사 씨제이씨지브이, 700억원 전환사채 발행, 전환가액 5,460원')
    assert set(a[0]) & set(b[0]) and dart_rules.is_twin(a[1], b[1])
    assert dart_rules._sound('F&F') == dart_rules._sound('에프앤에프') and dart_rules._sound('LG유플러스') == dart_rules._sound('엘지유플러스')


@pytest.mark.parametrize('nm, corp, head, why', [
    ('주식소각결정', '구름전자', BURN, '둘 다 자기 공시다'),
    ('주식소각결정(자회사의 주요경영사항)', '구름홀딩스', '자회사 구름전자, ' + BURN, '다른 회사의 일이다'),
])
def test_the_same_words_from_another_company_are_not_the_same_event(nm, corp, head, why):
    """한화솔루션과 DL케미칼은 같은 날 여천NCC 주식을 같은 금액에 샀다 — 두 회사의 두 가지 일이다(2026-12-10)"""
    a, b = dart_rules.twin_of('주식소각결정', '바람케미칼', BURN), dart_rules.twin_of(nm, corp, head)
    assert set(a[0]) & set(b[0]) and not dart_rules.is_twin(a[1], b[1]), why


@pytest.mark.parametrize('head', ['회사합병 결정 철회', '배당 기준일 2026-12-31', '', '계약 해지'])
def test_plain_conclusions_are_not_compared(head):
    assert dart_rules.twin_of('시험 공시', '바람케미칼', head)[0] == []


def test_the_holding_company_does_not_repeat_it_in_the_shared_rooms(bot, monkeypatch):
    rooms, heads = [], {'20261224000021': BURN, '20261224000022': f'자회사 가나다, {BURN}', '20261224000023': f'자회사 라마바, {BURN}'}
    monkeypatch.setattr(bot.main.stock_api, 'send_telegram', lambda chat, msg, *a, **k: rooms.append(chat) or True)
    monkeypatch.setattr(bot, '_get_cap', lambda code: 2e12)
    monkeypatch.setattr(bot, '_build_msg', lambda corp, nm, no, *a: f'<b>[{corp}]</b>\n<b>{heads[no]}</b>\n시세')
    def came(no, corp, nm):
        rooms.clear()
        bot._process_item({'rcept_no': no, 'corp_name': corp, 'report_nm': nm, 'stock_code': '999999' if corp != '가나다' else '000000'})
        return bot.main.DEFAULT_CHAT_ID in rooms
    assert came('20261224000021', '가나다', '주식소각결정')
    assert not came('20261224000022', '바람지주', '주식소각결정(자회사의 주요경영사항)')      # 같은 일
    assert came('20261224000023', '구름지주', '주식소각결정(자회사의 주요경영사항)')          # 숫자만 같은 남의 일


def test_same_notice_from_the_holding_company_is_one_event():
    """지주사는 자회사의 투자판단 공시를 제목까지 그대로 다시 낸다 — 정정은 새 소식이라 따로 센다"""
    own = dart_rules.event_fingerprint('투자판단 관련 주요경영사항', '📌 잠실 복합공간 민간투자사업 실시협약 체결\n내용')
    assert own and own == dart_rules.event_fingerprint('투자판단 관련 주요경영사항(자회사의 주요경영사항)', '📌 잠실 복합공간 민간투자사업 실시협약 체결')
    assert own != dart_rules.event_fingerprint('[기재정정]투자판단 관련 주요경영사항', '📌 잠실 복합공간 민간투자사업 실시협약 체결')
    assert dart_rules.event_fingerprint('투자판단 관련 주요경영사항', '📌 안내') is None and dart_rules.event_fingerprint('투자판단 관련 주요경영사항', '') is None


# ── 지난 공시 ────────────────────────────────────────────────────────────

def test_past_filings_come_with_the_message(bot, monkeypatch):
    """dart_past가 만든 줄이 본문에 실리고, 링크 줄에서 그 회사의 지난 공시 목록이 열린다"""
    import dart_past
    asked = []
    monkeypatch.setattr(dart_past, 'add', lambda body, item: asked.append(item['corp_code']) or f'{body}\n\n{dart_layout.B}지난 1년 공급계약 공시{dart_layout.E} 3건, 합계 900억원')
    bot.docs['20261224000031'] = doc(SUPPLY)
    bot._process_item({'rcept_no': '20261224000031', 'corp_name': '가나다', 'report_nm': '단일판매ㆍ공급계약체결', 'stock_code': '000000', 'corp_code': '00100001'})
    msg = bot.sent[0]
    assert asked == ['00100001'] and '<b>지난 1년 공급계약 공시</b> 3건, 합계 900억원' in msg.split('<blockquote')[0]      # 접지 않는다
    links = re.findall(r"<a href='([^']+)'>([^<]+)</a>", msg.split('\n')[-1])
    assert [t for _, t in links] == ['공시 원문', '지난 공시', '네이버'] and links[1][0].endswith('?textCrpNM=000000')


# ── 15초마다 묻기 · 1분 뒤 다시 보내기 · 10분 못 받으면 알리기 ─────────────────────────

def test_one_round_reads_the_list_sends_and_waits(bot, monkeypatch):
    """run()을 한 바퀴 돌린다 — 목록을 읽고, 보내고, 15초 쉰다"""
    import datetime
    class Stop(BaseException): pass
    waits, asked = [], []

    def sleep(sec):
        waits.append(sec)
        if sec >= 10:
            raise Stop
    item = {'rcept_no': '20261224000011', 'corp_name': '가나다', 'report_nm': '주식소각결정', 'stock_code': '000000'}
    page = types.SimpleNamespace(status_code=200, json=lambda: {'status': '000', 'list': [item], 'total_page': 1})
    monkeypatch.setattr(bot.main.time, 'sleep', sleep)
    monkeypatch.setattr(bot.main.market_timer, 'get_now', lambda *a: datetime.datetime(2026, 12, 28, 9, 0))
    monkeypatch.setattr(bot.main.market_timer, 'is_weekday', lambda *a: True)
    bot.base_url, bot.session = 'list', types.SimpleNamespace(get=lambda url, params=None, timeout=None: asked.append(params) or page)
    bot._swept, bot._api_fail_since, bot._api_fail_told = False, 5.0, True
    bot._day_stats = {'date': '', 'reported': False, 'sent': 0, 'filtered': 0, 'fail': 0, 'err': 0, 'by_level': {}}
    with pytest.raises(Stop):
        bot.run()
    assert waits[-1] == bot._POLL_SEC == 15 and len(asked) == 1 and '<b>[가나다]</b>' in bot.sent[0]
    assert bot._day_stats['sent'] == 1 and not bot._day_stats['err'] and bot._api_fail_since is None and not bot._api_fail_told


def test_failed_rooms_are_tried_again_a_minute_apart(bot, monkeypatch):
    now, tries = [1000.0], []
    monkeypatch.setattr(bot.main.time, 'time', lambda: now[0])
    monkeypatch.setattr(bot.main.stock_api, 'send_telegram', lambda chat, msg, *a, **k: tries.append(now[0]) and False)
    assert bot._process_item({'rcept_no': '20261224000010', 'corp_name': '가나다', 'report_nm': '주식소각결정', 'stock_code': '000000'}) == 'fail'
    del tries[:]
    for _ in range(20):                          # 15초마다 다섯 번 돌아도 재시도는 1분에 한 번, 세 번까지
        now[0] += bot._POLL_SEC
        bot._flush_retries()
    rooms = len([t for t in tries if t == tries[0]])
    assert bot._POLL_SEC == 15 and sorted(set(tries)) == [1060.0, 1120.0, 1180.0] and len(tries) == 3 * rooms and not bot._pending


def test_admin_is_told_once_after_ten_minutes_without_a_list(bot, monkeypatch):
    import telegram_utils
    now = [1000.0]
    monkeypatch.setattr(bot.main.time, 'time', lambda: now[0])
    monkeypatch.setattr(telegram_utils, 'get_admin_chat_id', lambda *a, **k: 'admin')
    bot._api_fail_since, bot._api_fail_told = None, False
    for _ in range(80):                          # 20분
        bot._note_api_failure('status=020 한도 초과')
        now[0] += 15
        assert bool(bot.sent) == (now[0] - 15 >= 1600)
    assert len(bot.sent) == 1 and '10분 연속 실패' in bot.sent[0]


# ── 하루 요약(관리자 방) ─────────────────────────────────────────────────────

def test_daily_summary_counts_layouts_apart(bot, monkeypatch):
    import telegram_utils
    monkeypatch.setattr(telegram_utils, 'get_admin_chat_id', lambda *a, **k: 'admin')
    bot._day_stats = {'date': '2026-12-24', 'sent': 3, 'filtered': 0, 'fail': 0, 'err': 0, 'by_level': {'major': 3}}
    dart_parser.PARSER_STATS.clear()
    dart_parser.PARSER_STATS.update({'layout': 2, 'layout_fail': 1, 'parse_supply': 3})
    bot._report_daily()
    assert '전용 3 ' in bot.sent[0] and '본문 배치 2 · 옛 글로 대신 1' in bot.sent[0]
