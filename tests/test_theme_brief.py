# -*- coding: utf-8 -*-
"""산업방 테마 글 줄이기 · 비상장사 0원 · 주간 글 기호(2026-12-23)."""
import pytest

stock_api = pytest.importorskip('stock_api')


def _room(monkeypatch, sizes, rates, signs=None):
    """테마 크기 목록으로 방 하나를 만든다. 종목 이름은 'T0S1' 꼴, 코드는 순번."""
    subs, codes, prices, n = {}, {}, {}, 0
    for t, size in enumerate(sizes):
        subs[f'테마{t}'] = []
        for s in range(size):
            name, code = f'T{t}S{s}', f'{n:06d}'
            subs[f'테마{t}'].append(name)
            codes[name] = code
            prices[code] = {'stck_prpr': '1000', 'hts_avls': '500', 'prdy_ctrt': str(rates(t, s)),
                            'prdy_vrss_sign': (signs or {}).get(name, '3')}
            n += 1
    monkeypatch.setattr(stock_api, 'INDUSTRY_HIERARCHY', {'방': subs})
    monkeypatch.setattr(stock_api, 'COMPANY_CODES', codes)
    monkeypatch.setattr(stock_api, '_get_industry_targets', lambda n: (n, list(codes), codes))
    monkeypatch.setattr(stock_api, '_price_time', lambda *a, **k: '12/23 종가 기준')
    return codes, prices


def test_big_room_is_short_and_counts_the_rest(monkeypatch):
    codes, prices = _room(monkeypatch, [12] * 7, lambda t, s: s - 5)       # 84종목, -5% ~ +6%
    t = stock_api.get_industry_theme_ranking('방', prices, brief=True)
    assert t.count('\n') + 1 <= 30 and '└' not in t
    # 오른 종목이든 내린 종목이든 많이 움직인 순서로 셋, 나머지는 수로
    assert '  T0S11 🔴+6.00% · T0S10 🔴+5.00% · T0S0 🔵-5.00% · 외 9\n' in t


def test_command_and_small_room_keep_every_stock(monkeypatch):
    codes, prices = _room(monkeypatch, [12] * 7, lambda t, s: s)
    assert stock_api.get_industry_theme_ranking('방', prices).count('└') == 84
    codes, prices = _room(monkeypatch, [10, 10], lambda t, s: s)
    assert stock_api.get_industry_theme_ranking('방', prices, brief=True).count('└') == 20


def test_limit_moves_are_never_hidden(monkeypatch):
    up = {f'T0S{i}': '1' for i in range(5)}
    codes, prices = _room(monkeypatch, [30], lambda t, s: 29.9 if s < 5 else 1, up)
    t = stock_api.get_industry_theme_ranking('방', prices, brief=True)
    assert t.count(' 상한가') == 5 and '외 25' in t


def test_flow_is_one_block_at_the_bottom(monkeypatch):
    codes, prices = _room(monkeypatch, [30], lambda t, s: 1)
    flow = {codes['T0S0']: {'f': 84, 'i': 88, 'text': ''}, codes['T0S1']: {'f': -48, 'i': -1, 'text': ''},
            codes['T0S2']: {'f': 30, 'i': -28, 'text': ''}}                 # 합쳐 2억 → 뺀다
    t = stock_api.get_industry_theme_ranking('방', prices, flow, brief=True)
    assert '• 순매수: T0S0 +172억\n• 순매도: T0S1 -49억\n' in t and 'T0S2 +2억' not in t
    assert '수급' not in stock_api.get_industry_theme_ranking('방', prices, brief=True)      # 점심엔 수급이 없다


def test_unlisted_company_has_no_price_line(monkeypatch):
    monkeypatch.setattr(stock_api, '_message_price', lambda c: {'stck_prpr': '0', 'prdy_ctrt': '0.00', 'hts_avls': '0'})
    assert stock_api.get_stock_price('013720') is None


def test_weekly_marks_only_say_up_or_down(monkeypatch):
    codes, _ = _room(monkeypatch, [6, 6], lambda t, s: 0)
    rows = [{'name': n, 'rate': (3.0 if n.startswith('T0') else -2.0), 'r_1w': '1%', 'r_1m': '2%', 'r_3m': '3%', 'day': '20261218'}
            for n in codes]
    monkeypatch.setattr(stock_api, '_fetch_weekly_stats_batch', lambda c: list(rows))
    for t in (stock_api.get_industry_weekly_ranking('방'), stock_api.get_weekly_universe_ranking()):
        assert not set('🥇🔥💧') & set(t) and ' 1% · 1달 2% · 3달 3%' in t
        assert '12/18(금) 종가까지' in t                       # 보낸 토요일이 아니라 마지막 거래일
    t = stock_api.get_industry_weekly_ranking('방')
    assert t.startswith('🏭 <b>방 이번 주 1위 테마는 테마0 +3.0%</b>')
    assert '🔴 <b>오른 테마:</b> 테마0 +3.0%\n🔵 <b>내린 테마:</b> 테마1 -2.0%\n' in t
