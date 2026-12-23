# -*- coding: utf-8 -*-
"""장이 끝난 뒤 글에 적는 시세 = 공식 종가, 시총 표 = 전 종목이 저장된 날 (2026-12-22).

숫자는 실제 값이다: 12-22 삼성전자 종가 178,900 · 19:35 KIS 현재가 177,800,
12-09 AP위성 종가 +0.21% · 그날 마감 브리핑에 적힌 +13.71%. DB · KIS는 가짜(외부 의존 없음).
"""
import datetime as dt
import types

import pytest

import market_close as mc

DAY = '2026-12-22'
SAMSUNG = {'stock_code': '005930', 'price': 178900, 'price_change': -6700, 'price_change_rate': -3.61,
           'price_change_sign': '5', 'market_cap': 1045899200000000, 'high_price': 185600, 'low_price': 178000,
           'volume': 13555731, 'trading_value': 2450000000000, 'w52_high': 374500, 'w52_low': 109300,
           'per': 27.2, 'pbr': 2.8}


def kis(price='177800', change='-7800', rate='-4.20', base='185600', vol='13994125', **more):
    """그날 저녁 KIS 응답 — 장후 거래를 따라 움직인 값."""
    return {'stck_prpr': price, 'prdy_vrss': change, 'prdy_ctrt': rate, 'prdy_vrss_sign': '5',
            'hts_avls': '10394683', 'stck_sdpr': base, 'acml_vol': vol, 'acml_tr_pbmn': '2530000000000',
            'stck_hgpr': '185600', 'stck_lwpr': '177800', 'per': '27.03', 'pbr': '2.78', **more}


class FakeDB:
    """market_data 흉내 — 날짜별 행 수와 그날 행. 조회 횟수를 센다."""
    def __init__(self, counts, rows):
        self.counts, self.rows, self.calls, self.down = counts, rows, 0, False

    def table(self, name):
        assert name == 'market_data'
        return _Query(self)


class _Query:
    def __init__(self, db): self.db, self.day, self.first = db, None, 0
    def select(self, *a, **k): return self
    def order(self, *a, **k): return self
    def limit(self, n): return self
    def range(self, a, b): self.first = a; return self
    def eq(self, col, val): self.day = val; return self

    def execute(self):
        self.db.calls += 1
        if self.db.down:
            raise RuntimeError('Server disconnected')
        rows = self.db.rows.get(self.day, []) if self.first == 0 else []
        return types.SimpleNamespace(count=self.db.counts.get(self.day, 0), data=rows)


@pytest.fixture
def world(monkeypatch):
    """at('2026-12-22 19:35')로 지금 시각을 정한다. 기본 DB는 12-22 종가까지 저장된 상태."""
    db = FakeDB({DAY: 2574, '2026-12-21': 2574}, {DAY: [SAMSUNG]})
    monkeypatch.setitem(__import__('sys').modules, 'db_client', types.SimpleNamespace(get_supabase_client=lambda: db))
    monkeypatch.setattr(mc, '_cache', {'at': None, 'day': '', 'count': 0, 'rows': {}})
    w = types.SimpleNamespace(db=db, holidays=set(), now=None)

    def at(text):
        w.now = dt.datetime.strptime(text, '%Y-%m-%d %H:%M')
        mc._cache['at'] = None
        return w
    w.at = at
    monkeypatch.setattr(mc, 'market_timer', types.SimpleNamespace(
        get_now=lambda: w.now,
        is_kr_holiday=lambda: w.now.weekday() >= 5 or w.now.date().isoformat() in w.holidays))
    return at('2026-12-22 19:35')


# ── 저녁 ───────────────────────────────────────────────────────────────────

def test_evening_uses_the_official_close(world):
    live = kis()
    out = mc.with_close('005930', live)
    assert (out['stck_prpr'], out['prdy_vrss'], out['prdy_ctrt']) == ('178900', '-6700', '-3.61')
    assert out['hts_avls'] == '10458992'                       # 원 → 억원
    assert out['stck_lwpr'] == '178000'                        # 장후 거래가 만든 '당일 저가'도 되돌린다
    assert out['acml_vol'] == '13994125'                       # 거래량은 장후까지 더한 KIS 누적 그대로
    assert out[mc.CLOSE_DAY] == DAY and mc.tag(out) == '종가'
    assert live == kis()                                       # kis_client 캐시와 같이 쓰는 dict는 안 바뀐다


def test_code_suffix_is_ignored(world):
    assert mc.with_close('005930.KS', kis())['stck_prpr'] == '178900'


def test_during_the_session_nothing_changes(world):
    world.at('2026-12-22 12:00')
    live = kis()
    assert mc.with_close('005930', live) is live
    assert world.db.calls == 0 and mc.tag(live) == ''


def test_right_after_the_close_kis_value_is_the_close(world):
    """15:40~16:00 — 마감 수집이 아직 도는 중이라 저장된 값은 어제 것. KIS 값이 곧 종가다."""
    world.at('2026-12-22 15:45')
    out = mc.with_close('005930', kis(price='178900', rate='-3.61'))
    assert out['stck_prpr'] == '178900' and mc.tag(out) == '종가' and world.db.calls == 0
    world.at('2026-12-22 15:33')                               # 동시호가 체결이 반영되기 전엔 종가라고 하지 않는다
    assert mc.tag(mc.with_close('005930', kis())) == ''


def test_csat_day_closes_an_hour_later(world):
    """수능일(16:30 마감) — 15:45는 장중이다. 종가는 16:40부터, 장후 가격은 17:00부터 섞인다."""
    day = '2027-11-18'
    world.db.counts = {day: 311}
    live = kis()
    for hhmm in ('10:30', '15:45', '16:29'):
        world.at(f'{day} {hhmm}')
        out = mc.with_close('005930', live)
        assert out is live and mc.tag(out) == '' and mc.bar_closes('005930', BARS) == [177800, 185600]
    world.at(f'{day} 16:45')
    assert mc.tag(mc.with_close('005930', live)) == '종가'
    world.db.counts, world.db.rows = {day: 2574}, {day: [SAMSUNG]}
    world.at(f'{day} 17:05')
    out = mc.with_close('005930', live)
    assert out['stck_prpr'] == '178900' and mc.tag(out) == '종가'
    world.at('2027-11-17 15:45')                               # 다른 날은 그대로
    assert mc.tag(mc.with_close('005930', live)) == '종가'


def test_missing_closing_run_is_not_labelled_as_close(world):
    """2026-11-26처럼 마감 수집이 늦은 저녁 — 정오에 저장된 관리종목 311개를 종가로 쓰면 안 된다."""
    world.db.counts[DAY] = 311
    live = kis()
    out = mc.with_close('005930', live)
    assert out is live and mc.tag(out) == '' and mc.basis({'005930': out}) == ''


def test_stock_without_a_saved_close_stays_as_is(world):
    live = kis()
    assert mc.with_close('999999', live) is live
    assert mc.with_close('005930', None) is None


# ── 다음 날 아침 · 주말 · 휴장일 ────────────────────────────────────────────

def test_next_morning_before_and_after_the_reset(world):
    world.at('2026-12-23 06:30')                               # 초기화 전 — 어제 저녁 값 그대로
    out = mc.with_close('005930', kis())
    assert out['stck_prpr'] == '178900' and mc.tag(out) == '12/22 종가'

    world.at('2026-12-23 08:10')                               # 초기화 뒤 — 등락률 0%, 거래량 0
    out = mc.with_close('005930', kis(price='178900', change='0', rate='0.00', base='178900', vol='0'))
    assert out['prdy_ctrt'] == '-3.61' and out['acml_vol'] == '13555731' and mc.tag(out) == '12/22 종가'


def test_weekend_and_holiday(world):
    world.db.counts['2026-12-24'] = 2574
    world.db.rows['2026-12-24'] = [SAMSUNG]
    for when in ('2026-12-25 14:00', '2026-12-26 11:00'):      # 성탄절(금) · 토요일
        world.holidays = {'2026-12-25'}
        world.at(when)
        assert mc.tag(mc.with_close('005930', kis())) == '12/24 종가'


def test_older_close_is_not_used_when_the_last_one_is_missing(world):
    """12-22 마감 수집이 실패했다면 12-23 아침 KIS 기준가는 12-22 종가 — 저장된 12-21 값과 맞지 않아 쓰지 않는다."""
    world.db.counts[DAY] = 311
    world.db.rows['2026-12-21'] = [{**SAMSUNG, 'price': 185600, 'price_change': 5100, 'price_change_rate': 2.83}]
    world.at('2026-12-23 08:10')
    live = kis(price='178900', change='0', rate='0.00', base='178900', vol='0')
    assert mc.with_close('005930', live) is live


def test_adjusted_base_price_is_not_overwritten(world):
    """액면분할 · 권리락 날 아침 — 기준가가 조정돼 어제 종가를 그대로 적으면 틀린다."""
    world.at('2026-12-23 08:10')
    live = kis(price='35780', change='0', rate='0.00', base='35780', vol='0')
    assert mc.with_close('005930', live) is live


# ── DB가 안 될 때 ──────────────────────────────────────────────────────────

def test_db_down_falls_back_without_hammering(world):
    world.db.down = True
    live = kis()
    assert mc.with_close('005930', live) is live
    calls = world.db.calls
    for _ in range(5):
        mc.with_close('005930', live)
    assert world.db.calls == calls                             # 글마다 끊긴 DB를 기다리지 않는다

    world.db.down = False
    world.now += dt.timedelta(minutes=11)
    assert mc.with_close('005930', live)['stck_prpr'] == '178900'


def test_db_down_keeps_what_was_loaded(world):
    assert mc.with_close('005930', kis())['stck_prpr'] == '178900'
    world.db.down = True
    world.now += dt.timedelta(minutes=11)
    assert mc.with_close('005930', kis())['stck_prpr'] == '178900'


def test_rows_are_read_once_a_day(world):
    mc.with_close('005930', kis())
    first = world.db.calls
    world.now += dt.timedelta(minutes=11)
    mc.with_close('005930', kis())
    assert world.db.calls == first + 1                         # 날짜만 다시 확인


# ── 일봉 · 묶음 문구 ───────────────────────────────────────────────────────

BARS = [{'stck_bsop_date': '20261222', 'stck_clpr': '177800'}, {'stck_bsop_date': '20261221', 'stck_clpr': '185600'}]


def test_only_todays_bar_is_replaced(world):
    assert mc.bar_closes('005930', BARS) == [178900, 185600]
    world.at('2026-12-22 11:00')
    assert mc.bar_closes('005930', BARS) == [177800, 185600]   # 장중엔 지금 값
    world.at('2026-12-23 08:10')
    assert mc.bar_closes('005930', BARS) == [178900, 185600]
    assert mc.bar_closes('005930', BARS[1:]) == [185600]       # 날짜가 다르면 그대로
    assert mc.bar_closes('005930', []) == []


def test_basis_needs_a_majority(world):
    fixed, live = mc.with_close('005930', kis()), kis()
    assert mc.basis({'a': fixed, 'b': fixed, 'c': live}) == '12/22 종가'
    assert mc.basis({'a': fixed, 'b': live}) == ''
    assert mc.basis({}) == mc.basis(None) == ''


# ── 글 ─────────────────────────────────────────────────────────────────────

@pytest.fixture
def api(world, monkeypatch):
    try:
        import stock_api
    except ImportError as e:
        pytest.skip(str(e))
    ap = {**SAMSUNG, 'stock_code': '211270', 'price': 14430, 'price_change': 30, 'price_change_rate': 0.21,
          'price_change_sign': '2', 'market_cap': 217600000000}
    world.db.rows[DAY] = [SAMSUNG, ap]
    quotes = {'005930': kis(), '211270': kis(price='16370', change='1970', rate='13.71', base='14400')}
    monkeypatch.setattr(stock_api, 'get_raw_price', lambda code, *a, **k: quotes.get(code))
    monkeypatch.setattr(stock_api, 'get_index_status', lambda m: None)
    monkeypatch.setattr(stock_api, 'COMPANY_CODES', {'삼성전자': '005930', 'AP위성': '211270'})
    monkeypatch.setattr(stock_api, 'INDUSTRY_HIERARCHY', {'우주': {'위성': ['AP위성']}, '반도체': {'메모리': ['삼성전자']}})
    import managers
    monkeypatch.setattr(managers.market_timer, 'is_market_open', lambda: False)
    return stock_api


def test_one_line_price(api, world):
    assert api.get_stock_price('211270') == '종가 14,430원 (🔴0.21%) | 시총 2,176억'
    world.at('2026-12-23 06:30')
    assert api.get_stock_price('211270').startswith('12/22 종가 14,430원')
    world.at('2026-12-22 11:00')
    assert api.get_stock_price('211270').startswith('16,370원 (🔴13.71%)')


def test_closing_messages_use_and_say_the_close(api):
    prices = api.get_universe_price_map()
    ranking = api.get_universe_ranking(shared_prices=prices)
    assert '(12/22 종가 기준)' in ranking and '+0.21%' in ranking and '13.71' not in ranking
    sector = api.get_market_scoreboard(shared_prices=prices)
    assert '(12/22 종가 기준)' in sector and '-3.61%' in sector
    assert api.brief_day(prices) == '12/22'                    # 마감 글 첫 줄 날짜
    assert dict(api.get_sector_rates(prices)) == {'우주': 0.21, '반도체': -3.61}
    assert '(12/22 종가 기준)' in api.get_industry_theme_ranking('우주', prices)
    assert '마감 확정' not in ranking + sector


def test_intraday_header(api, world, monkeypatch):
    import re
    import managers
    monkeypatch.setattr(managers.market_timer, 'is_market_open', lambda: True)
    world.at('2026-12-22 12:00')
    live = api.get_universe_price_map()
    assert re.search(r'\(\d\d:\d\d 장중 추정 기준\)', api.get_market_scoreboard(shared_prices=live))
    assert re.fullmatch(r'\d\d/\d\d \d\d:\d\d 기준', api.brief_day(live))
    assert re.search(r'\(\d\d:\d\d 기준\)', api.get_universe_ranking(shared_prices=live))
    world.at('2026-12-23 08:55')                               # 08:50부터 '장중'으로 치지만 시세는 아직 어제 종가
    early = api.get_universe_price_map()
    assert '(12/22 종가 기준)' in api.get_market_scoreboard(shared_prices=early)


def test_without_saved_close_messages_show_the_time(api, world):
    world.db.counts[DAY] = 311
    mc._cache.update(at=None, day='', count=0, rows={})
    ranking = api.get_universe_ranking(shared_prices=api.get_universe_price_map())
    assert '종가' not in ranking and '13.71%' in ranking


# ── 시총 표 ────────────────────────────────────────────────────────────────

@pytest.fixture
def bot(world, monkeypatch):
    import sys
    if 'main' not in sys.modules:
        try:
            import ai_analyst   # noqa: F401
        except ImportError:     # 로컬에 google-genai가 없을 때만 대역
            monkeypatch.setitem(sys.modules, 'ai_analyst', types.SimpleNamespace(analyze_disclosure_gemini=None))
    try:
        import main
    except ImportError as e:
        pytest.skip(str(e))
    monkeypatch.setattr(main, '_BRIDGE_OK', True)
    monkeypatch.setattr(main, '_bridge', types.SimpleNamespace(_get_client=lambda: world.db), raising=False)
    b = main.DartRoutingBot.__new__(main.DartRoutingBot)
    b._cap_cache, b._cap_loaded = {}, None
    return b


def test_cap_table_skips_the_half_filled_day(bot, world):
    """장중 재시작 — 오늘은 311개뿐이라 어제 표를 읽는다."""
    world.at('2026-12-22 11:00')
    world.db.counts[DAY] = 311
    world.db.rows[DAY] = [{'stock_code': '005930', 'market_cap': 1}]
    world.db.rows['2026-12-21'] = [{'stock_code': '900001', 'market_cap': 9_400_000_000}]
    bot._load_cap_cache()
    assert bot._cap_cache == {'900001': 9_400_000_000}


def test_cap_table_is_kept_when_no_full_day_is_found(bot, world):
    bot._cap_cache = {'005930': 5}
    world.db.counts.clear()
    bot._load_cap_cache()
    assert bot._cap_cache == {'005930': 5}


def test_unknown_company_uses_kis_cap(bot, monkeypatch):
    import main
    asked = []
    quotes = {'379980': {'hts_avls': '29'}, '000000': {'hts_avls': '0'}}
    monkeypatch.setattr(main.stock_api, 'get_raw_price', lambda c, *a, **k: asked.append(c) or quotes.get(c))
    bot._cap_cache = {'005930': 1045899200000000}
    bot._cap_loaded = dt.datetime.now()
    assert bot._get_cap('379980') == 2_900_000_000             # 코넥스 — 1,000억 미만이라 종합방에 안 간다
    assert bot._get_cap('005930.KS') == 1045899200000000 and '005930' not in asked
    assert bot._get_cap('000000') is None and bot._get_cap('111111') is None and bot._get_cap('') is None
