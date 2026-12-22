# -*- coding: utf-8 -*-
"""'/제보' 승인 요청은 관리자 방으로만 — 공개 채널(@batiinvest)에 보낸이 이름과 함께 올라갔다(2026-12-23)."""
import types

import pytest
import requests

ra = pytest.importorskip('realtime_alert')
import telegram_utils

ADMIN, ROOM = '-1009999999999', -100123


class _Session:
    """보낸 요청을 모으는 가짜 세션."""
    def __init__(self): self.sent, self.status, self.error = [], 200, None

    def post(self, url, json=None, **_k):
        self.sent.append((url.rsplit('/', 1)[1], json))
        if self.error and 'sendMessage' in url:
            raise self.error
        return types.SimpleNamespace(status_code=self.status, text='')

    def of(self, method): return [j for m, j in self.sent if m == method]


@pytest.fixture
def bot(monkeypatch):
    b = ra.KisMyStockScanner.__new__(ra.KisMyStockScanner)
    b.listener_session, b.pending_reports, b.input_wait_list = _Session(), {}, {}
    b.told = []
    monkeypatch.setattr(ra.stock_api, 'send_telegram', lambda c, m, **k: b.told.append((c, m)))
    monkeypatch.setattr(telegram_utils, 'get_admin_chat_id', lambda *a, **k: ADMIN)
    return b


def test_report_goes_only_to_the_admin_room(bot):
    bot.process_report(ROOM, 7, '홍길동', '/제보 삼성전자 3/20 주주총회')
    sent = bot.listener_session.of('sendMessage')
    assert [j['chat_id'] for j in sent] == [ADMIN]
    assert '삼성전자 3/20 주주총회' in sent[0]['text'] and len(bot.pending_reports) == 1
    assert bot.listener_session.of('deleteMessage') == [{'chat_id': ROOM, 'message_id': 7}] and not bot.told


@pytest.mark.parametrize('broken', ['no_admin', 'http', 'network'])
def test_failed_report_is_told_to_the_writer_not_posted_in_public(bot, monkeypatch, broken):
    if broken == 'no_admin':
        monkeypatch.setattr(telegram_utils, 'get_admin_chat_id', lambda *a, **k: '')
    elif broken == 'http':
        bot.listener_session.status = 403
    else:
        bot.listener_session.error = requests.ConnectionError('끊김')
    bot.process_report(ROOM, 7, '홍길동', '/제보 현대차 실적')
    assert all(j['chat_id'] == ADMIN for j in bot.listener_session.of('sendMessage'))
    assert [c for c, _ in bot.told] == [ROOM] and '전달하지 못했습니다' in bot.told[0][1]
    assert not bot.pending_reports


def test_angle_brackets_do_not_break_the_message(bot):
    """꺾쇠가 그대로 들어가면 텔레그램이 400으로 거절해 제보가 사라진다."""
    bot.process_report(ROOM, 7, '<b>', '/제보 매출 <100억 & 적자')
    text = bot.listener_session.of('sendMessage')[0]['text']
    assert '매출 &lt;100억 &amp; 적자' in text and '보낸이: &lt;b&gt;' in text
    (rid, rep), = bot.pending_reports.items()
    assert rep['content'] == '매출 <100억 & 적자'                     # 시트에 넣을 원문은 그대로


def test_buttons_work_inside_the_admin_room(bot):
    bot.process_report(ROOM, 7, '홍길동', '/제보 삼성전자 주총')
    rid = next(iter(bot.pending_reports))
    bot.handle_callback({'id': '1', 'data': f'REP|SCH|{rid}', 'from': {'id': 1},
                         'message': {'chat': {'id': int(ADMIN)}, 'message_id': 55}})
    assert bot.input_wait_list[int(ADMIN)]['tab'] == '일정'
    assert bot.listener_session.of('editMessageText')[0]['chat_id'] == int(ADMIN)
