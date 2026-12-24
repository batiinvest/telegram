# -*- coding: utf-8 -*-
"""공시 한 건이 방으로 나가기까지 (2026-12-24) — 원문·DB·발송은 모두 가짜(외부 의존 없음).

본문의 모양은 test_dart_layout이 본다. 여기서는 그 본문이 제대로 실려 나가는지를 본다:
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
    return all(ln.count('<b>') == ln.count('</b>') and ln.count('<a ') == ln.count('</a>') for ln in text.split('\n'))


# ── 글 한 통의 모양 ─────────────────────────────────────────────────────────

def test_whole_message(bot):
    msg = bot.message('[기재정정]단일판매ㆍ공급계약체결', doc(SUPPLY))
    head, rest = msg.split('\n\n', 1)
    assert head.split('\n') == ['📌 <b>[주요]</b> <b>[가나다]</b>', '<b>12/22 종가 71,200원 (🔴 +1.42%)</b>', '[기재정정] 단일판매ㆍ공급계약체결']
    assert re.search(r'^<b>계약금액</b> \S', rest, re.M) and rest.split('\n\n')[-1].startswith("🔗 <a href='http://dart.fss.or.kr/")
    assert balanced(msg) and dart_layout.B not in msg and dart_layout.E not in msg
    assert bot.asked == ['20261224000001']      # 원문은 한 번만 받는다(같은 사건 판정과 본문이 돌려 쓴다)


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
    assert msg.split('\n\n')[0].endswith('[기재정정] 증권신고서(합병)') and msg.split('\n\n')[1].startswith('🔗 ')


def test_same_event_check_still_reads_the_old_text(bot, monkeypatch):
    """dart_rules.event_fingerprint와 저녁 요약이 '계약금액: …' 줄을 읽는다 — 새 배치를 넘기면 같은 사건을 못 알아본다"""
    seen = []
    monkeypatch.setattr(bot, '_trim_broadcast', lambda targets, corp, code, nm, detail, *a: seen.append(detail) or targets, raising=False)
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
    monkeypatch.setattr(bot.main, 'get_audit_opinion', lambda no: opinion)
    msg = bot.message('감사보고서제출', None)
    assert msg.startswith('🚨 <b>[긴급]</b> ') == urgent
    assert ('<b>감사의견</b> 의견거절' in msg) == urgent


# ── 실적 공시에 붙는 지난 분기 · 증권사 예상 ────────────────────────────────

def test_past_quarters_follow_the_announced_one(bot, monkeypatch):
    use_db(bot, monkeypatch, PAST)
    msg = bot.message('영업(잠정)실적(공정공시)', doc(QUARTER))
    block = next(b for b in msg.split('\n\n') if b.startswith('<b>최근 분기 실적'))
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
    assert msg.split('\n\n')[1] == want


# ── 정기보고서 — 실적 요약 ──────────────────────────────────────────────────

def test_periodic_report_shows_results_for_the_period(bot, monkeypatch):
    use_db(bot, monkeypatch, [fin(2026, 3, 40e8, 5e8, 4e8, debt_ratio=45.4, current_ratio=210.0, roe=8.23)] + PAST)
    body = bot.message('분기보고서 (2026.09)', None).split('\n\n')
    assert body[1].split('\n') == ['<b>2026년 3분기 누적 실적 (별도)</b>',
                                   '• 매출액 116.7억원 (전년 104.6억원, 🔴 +11.6%)', '• 영업이익 -4.6억원 (전년 -22억원, 적자 79.1% 줄어듦)',
                                   '• 순이익 -15.9억원 (전년 -32억원, 적자 50.3% 줄어듦)']
    assert body[2].split('\n') == ['<b>재무 상태</b>', '• 부채비율 45%', '• 유동비율 210%', '• ROE 8.2%']


def test_periodic_report_falls_back_to_the_latest_quarter(bot, monkeypatch):
    use_db(bot, monkeypatch, PAST)
    assert '<b>가장 최근 실적 2026년 2분기 (별도)</b>' in bot.message('분기보고서 (2026.09)', None)
    use_db(bot, monkeypatch, [])
    assert bot.message('분기보고서 (2026.09)', None).split('\n\n')[1].startswith('🔗 ')      # 자료가 없으면 제목만


# ── 하루 요약(관리자 방) ─────────────────────────────────────────────────────

def test_daily_summary_counts_layouts_apart(bot, monkeypatch):
    import telegram_utils
    monkeypatch.setattr(telegram_utils, 'get_admin_chat_id', lambda *a, **k: 'admin')
    bot._day_stats = {'date': '2026-12-24', 'sent': 3, 'filtered': 0, 'fail': 0, 'err': 0, 'by_level': {'major': 3}}
    dart_parser.PARSER_STATS.clear()
    dart_parser.PARSER_STATS.update({'layout': 2, 'layout_fail': 1, 'parse_supply': 3})
    bot._report_daily()
    assert '전용 3 ' in bot.sent[0] and '본문 배치 2 · 옛 글로 대신 1' in bot.sent[0]
