# -*- coding: utf-8 -*-
"""관리자 알림이 공개방으로 새지 않는지 (2026-12-22).

DB가 끊긴 순간 관리자 방 조회가 실패하면 호출부가 준 예비 값(종합방)으로 가서, '[잡 실패]' 글이 종합방에
다섯 번 올라갔다. 외부 의존 없음(DB·텔레그램은 가짜).
"""
import logging
import sys
import types

import pytest

import telegram_utils as tu

ADMIN, PUBLIC = '-1009999999999', '@BatiInvestChat'


class _Bridge:
    """답(문자열) 또는 예외를 돌려주는 가짜 DB 연결."""
    def __init__(self): self.answer = ADMIN
    def get_admin_chat_id(self, fallback=''):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer or fallback


@pytest.fixture
def bridge(monkeypatch):
    b = _Bridge()
    monkeypatch.setitem(sys.modules, 'supabase_bridge', types.SimpleNamespace(bridge=b))
    monkeypatch.setattr(tu, '_last_admin', '')
    monkeypatch.delenv('ADMIN_CHAT_ID', raising=False)
    return b


def test_reads_db_first(bridge):
    assert tu.get_admin_chat_id() == ADMIN


@pytest.mark.parametrize('broken', ['', RuntimeError('Server disconnected')])
def test_db_down_uses_the_last_known_room(bridge, broken):
    tu.get_admin_chat_id()
    bridge.answer = broken
    assert tu.get_admin_chat_id(fallback=PUBLIC) == ADMIN


def test_db_down_right_after_restart_uses_env(bridge, monkeypatch):
    bridge.answer = ''
    monkeypatch.setenv('ADMIN_CHAT_ID', ' -100123 ')
    assert tu.get_admin_chat_id(fallback=PUBLIC) == '-100123'


def test_public_room_is_never_returned(bridge, monkeypatch, caplog):
    bridge.answer = '@batiinvest'                        # app_config의 예비 값이 공개 채널이어도
    monkeypatch.setenv('ADMIN_CHAT_ID', '@BatiInvestChat')
    with caplog.at_level(logging.WARNING, logger='telegram_utils'):
        assert tu.get_admin_chat_id(fallback=PUBLIC) == ''
    assert '찾지 못함' in caplog.text


def test_private_fallback_still_works(bridge):
    bridge.answer = ''
    assert tu.get_admin_chat_id(fallback='12345') == '12345'


# ── 호출부 ─────────────────────────────────────────────────────────────────

@pytest.fixture
def infra(monkeypatch):
    try:
        import job_infra
    except ImportError as e:      # 로컬에 schedule 등이 없으면 건너뜀(서버에서 돈다)
        pytest.skip(str(e))
    sent = []
    monkeypatch.setattr(job_infra.stock_api, 'send_telegram', lambda cid, text, *a, **k: sent.append((cid, text)))
    monkeypatch.setattr(job_infra, '_FAIL_ALERTED', set())
    return job_infra, sent


def test_job_failure_goes_only_to_admin(infra, monkeypatch):
    ji, sent = infra
    monkeypatch.setattr(ji, '_get_admin_chat_id', lambda *a, **k: ADMIN)
    ji._notify_job_failure('job_sector_summary', '<ConnectionTerminated error_code:9>')
    assert sent == [(ADMIN, '❌ <b>[잡 실패] job_sector_summary</b>\n&lt;ConnectionTerminated error_code:9&gt;')]


def test_job_failure_is_not_sent_without_admin_room(infra, monkeypatch):
    ji, sent = infra
    monkeypatch.setattr(ji, '_get_admin_chat_id', lambda *a, **k: '')
    ji._notify_job_failure('job_sector_summary', 'Server disconnected')
    assert sent == []
