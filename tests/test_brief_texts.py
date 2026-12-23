# -*- coding: utf-8 -*-
"""마감 브리핑 두 글·주간 랭킹·공매도 급증의 문구(2026-12-24 가독성 점검)."""
import re

import pytest

import brief_texts as bt

KOSPI, KOSDAQ = {'price': 5223.44, 'rate': 0.97}, {'price': 740.53, 'rate': -0.5}
EOK = 100_000_000
INV = {'day': '12/23',
       '코스피': {'개인': -9950 * EOK, '외국인': 128 * EOK, '기관': 9548 * EOK},
       '코스닥': {'개인': 1236 * EOK, '외국인': -849 * EOK, '기관': -492 * EOK}}
SECTORS = [('신재생', 2.12), ('소비재', 1.91), ('뷰티', 1.10), ('엔터', -0.02), ('바이오', -1.11), ('로봇', -1.34)]
FLOW = {'day': '12/23', 'both': [('삼성E&A', 4096 * EOK)], 'f_buy': [('셀트리온', 145 * EOK)], 'i_buy': [],
        'f_sell': [('삼성물산', -367 * EOK)], 'i_sell': [('삼성SDI', -12000 * EOK)], 'note': ''}


def test_market_text_starts_with_the_conclusion():
    t = bt.market_close_text('12/23', KOSPI, KOSDAQ, {'day': '12/23', 'up': 1341, 'down': 1008, 'flat': 225,
                                                      'value': 16.8e12}, INV, SECTORS,
                             {'note': '최근 5일은 바이오가 올랐습니다.', 'watch': ['반도체. 볼 때입니다.']}, FLOW)
    assert t.startswith('🏁 <b>코스피 +1.0%, 기관이 9,548억 샀습니다</b> 12/23\n'
                        '코스닥은 0.5% 내렸습니다. 최근 5일은 바이오가 올랐습니다.\n\n'
                        '🔴 <b>오른 섹터:</b> 신재생 +2.1% · 소비재 +1.9%\n🔵 <b>내린 섹터:</b> 로봇 -1.3% · 바이오 -1.1%\n')
    assert '<b>내일 볼 것:</b> 반도체. 볼 때입니다.' in t
    assert '외국인·기관 모두: 삼성E&amp;A +4,096억\n그 밖에 외국인: 셀트리온 +145억\n' in t      # 기관 줄은 비어 빠진다
    assert '기관: 삼성SDI -1.2조' in t and t.count('12/23') == 1                               # 날짜는 한 번


@pytest.mark.parametrize('rate, rows, tail', [
    (-2.2, {'개인': 9000 * EOK, '외국인': -12000 * EOK, '기관': 3000 * EOK}, ', 외국인이 1.2조 팔았습니다'),
    (1.0, {'개인': 500 * EOK, '외국인': -300 * EOK, '기관': -200 * EOK}, ', 개인이 500억 샀습니다'),
    (0.02, {'개인': 500 * EOK, '외국인': -300 * EOK, '기관': -200 * EOK}, ''),                 # 제자리면 누구 때문인지 말하지 않는다
])
def test_headline_names_the_side_that_moved_with_the_index(rate, rows, tail):
    t = bt.market_close_text('12/23', {'price': 5000, 'rate': rate}, KOSDAQ, investors={'day': '12/23', '코스피': rows})
    assert t.splitlines()[0] == f'🏁 <b>코스피 {bt.pct(rate)}{tail}</b> 12/23'


def test_old_numbers_are_dated_and_kept_out_of_the_headline():
    t = bt.market_close_text('12/23', KOSPI, KOSDAQ, investors={**INV, 'day': '12/22'}, flow={**FLOW, 'day': '12/22'})
    assert t.startswith('🏁 <b>코스피 +1.0%</b> 12/23\n')
    assert '<b>누가 샀나</b> (12/22)' in t and '<b>많이 산 종목</b> (12/22)' in t


def test_market_text_survives_missing_parts():
    assert bt.market_close_text('12/23 18:31 기준', None, None) == '🏁 <b>마감 시황</b> 12/23 18:31 기준'
    t = bt.market_close_text('12/23', KOSPI, KOSDAQ, None, None, [], None, None)
    assert '내일 볼 것' not in t and 'None' not in t


def test_watchlist_text_counts_and_groups():
    rates = [(f'{i:06d}', f'종목{i}', r) for i, r in enumerate([13.78, 7.0, 6.0, 5.0, 4.0, 3.0, 0.0, -25.76])]
    t = bt.watchlist_close_text('12/23', rates, {'000000': '거래량 22.9배'}, SECTORS,
                                {'day': '12/23', 'rows': [('토모큐브', 45.59), ('새내기', None)]},
                                {**FLOW, 'excluded': True})
    assert t.startswith('🎯 <b>관심종목 8개 중 6개가 올랐습니다</b> 12/23\n')
    assert '<b>종목0</b> +13.8% · 거래량 22.9배\n' in t and '종목5' not in t                   # 다섯 종목까지
    assert '🔵 <b>많이 내린 종목</b>\n<b>종목7</b> -25.8%\n' in t                              # 오른 종목으로 채우지 않는다
    assert '➖ <b>제자리 섹터:</b> 엔터' in t and '토모큐브(+45.6%) · 새내기' in t
    assert '시황 글에 나온 종목은 뺐습니다' in t and '유니버스' not in t


def test_weekly_text_uses_the_last_trading_day():
    stocks = [{'name': '알지노믹스', 'rate': 33.5, 'r_1w': '+33.5%', 'r_1m': '+73.7%', 'r_3m': '+35.8%'},
              {'name': '퓨쳐켐', 'rate': -11.9, 'r_1w': '-11.9%', 'r_1m': '+6.4%', 'r_3m': '-'}]
    t = bt.weekly_text('🏆', '이번 주', '섹터', '20261218', [('로봇', -2.15), ('반도체', 9.26)], stocks)
    assert t.startswith('🏆 <b>이번 주 1위 섹터는 반도체 +9.3%</b>\n12/18(금) 종가까지 1주일 등락률입니다.\n')
    assert '<b>알지노믹스</b> +33.5% · 1달 +73.7% · 3달 +35.8%' in t


def test_investors_all_zero_means_not_ready(monkeypatch):
    api = pytest.importorskip('stock_api')
    row = {'stck_bsop_date': '20261224', 'prsn_ntby_tr_pbmn': '0', 'frgn_ntby_tr_pbmn': '0', 'orgn_ntby_tr_pbmn': '0'}
    monkeypatch.setattr(api, '_call_kis_api', lambda **k: {'output': [row]})
    assert api.get_market_investors() == {}                      # 장 시작 전 — '+0.0백만'을 싣지 않는다
    row['frgn_ntby_tr_pbmn'] = '12800'
    assert api.get_market_investors()['코스피'] == {'개인': 0, '외국인': 128 * EOK, '기관': 0}


# ── 공매도 급증 ─────────────────────────────────────────────

class _Q:
    def __init__(self, rows): self.rows = rows
    def __getattr__(self, _): return lambda *a, **k: self
    def execute(self): return type('R', (), {'data': self.rows})()


@pytest.fixture
def short(monkeypatch):
    cs = pytest.importorskip('collect_short')
    days = ['2026-12-23', '2026-12-22', '2026-12-21', '2026-12-18', '2026-12-17', '2026-12-16']
    hist = {'A': ([20, 4, 4, 4, 4, 4], 1_000), 'B': ([10, 5, 5, 5, 5, 5], 100_000), 'C': ([6, 4, 4, 4, 4, 4], 900_000)}
    rows = [{'stock_code': c, 'base_date': d, 'short_ratio': r, 'short_volume': v}
            for c, (rs, v) in hist.items() for d, r in zip(days, rs)]
    names = [{'stock_code': c, 'corp_name': n, 'price': 100_000} for c, n in (('A', '작은곳'), ('B', '큰곳'), ('C', '덜는곳'))]
    monkeypatch.setattr(cs, 'fetch_all_pages', lambda q: q.rows)
    db = type('DB', (), {'table': lambda self, t: _Q(rows if t == 'short_selling_history' else names)})()
    return cs, db, names


def test_short_surge_needs_a_real_amount(short):
    cs, db, _ = short
    s = cs.check_surge(db)
    assert [x['corp_name'] for x in s] == ['큰곳']              # A는 5배지만 1억원, C는 2배가 안 된다
    assert cs.format_surge_msg(s).splitlines() == [
        '📉 <b>공매도가 갑자기 늘어난 관심종목</b> 12/23',
        '거래 중 공매도 비중이 평소(5일 평균)의 2배 이상, 10억원 이상만', '',
        '<b>큰곳</b> 100억 · 비중 5.0% → 10.0%']


def test_short_surge_says_how_many_are_left_out(short):
    cs, db, _ = short
    t = cs.format_surge_msg(cs.check_surge(db) * 13)
    assert t.count('<b>큰곳</b>') == 10 and t.endswith('이 밖에 3종목')


def test_short_surge_without_prices_is_an_error_not_silence(short, caplog):
    cs, db, names = short
    for n in names:
        n['price'] = None
    assert cs.check_surge(db) == [] and '종가가 없어' in caplog.text


# ── 내일 볼 것 ─────────────────────────────────────────────

def _analyze(monkeypatch, us, kr, kospi=0.5):
    g = pytest.importorskip('market_summary_generator')
    monkeypatch.setattr(g, 'KR_INDUSTRIES', list(us))
    macro = {'kospi_chg': kospi, 'kosdaq_chg': kospi, 'sp500_chg': 0.1, 'nasdaq_chg': 0.1, 'vix': 15,
             'us10y': 4.0, 'usd_krw': 1300, 'base_date': '2026-12-23'}
    return g.analyze(macro, [], {k: {'d1': a, 'd5': b} for k, (a, b) in us.items()},
                     {k: {'d1': a, 'd5': b, 'd5x': b - a} for k, (a, b) in kr.items()}, [])


def test_same_sentence_is_not_repeated_per_industry(monkeypatch):
    p = _analyze(monkeypatch, {'반도체': (-4.7, 9.3), '2차전지': (-1.1, 5.0)}, {'반도체': (-1.1, -2.0), '2차전지': (-0.4, -3.0)})
    assert p['watch_events'] == ['반도체·2차전지. 최근 5일은 미국이 9.3%·5.0% 올랐지만, 직전 거래일에는 4.7%·1.1% 내렸습니다.']


def test_five_day_trend_always_says_five_days(monkeypatch):
    p = _analyze(monkeypatch, {'바이오': (0.1, 3.0), '우주': (0.1, 4.0)}, {'바이오': (-1.1, 2.0), '우주': (-0.4, 5.0)})
    assert p['flow_summary']['note'] == '최근 5일은 바이오·우주가 미국과 같이 올랐습니다.'
    assert '최근 5일' in p['one_line_summary'] and p['watch_events'] == []
    p = _analyze(monkeypatch, {'로봇': (0.1, 6.6)}, {'로봇': (0.1, -1.6)})
    assert re.match(r'로봇\. 최근 5일은 미국이 6\.6% 올랐지만 국내는 1\.6% 내렸습니다', p['watch_events'][0])
    assert p['flow_summary']['note'] == ''                       # '내일 볼 것'이 말한 것을 둘째 줄에서 되풀이하지 않는다


# ── 마감 잡 ────────────────────────────────────────────────

def test_closing_job_still_sends_when_one_part_fails(monkeypatch):
    jb = pytest.importorskip('jobs_briefing')
    api, sent, failed = jb.stock_api, [], []
    prices = {'005930': {'prdy_ctrt': '1.06'}}
    monkeypatch.setattr(api, 'COMPANY_CODES', {'삼성전자': '005930'})
    monkeypatch.setattr(api, 'INDUSTRY_HIERARCHY', {'반도체': {'메모리': ['삼성전자']}})
    monkeypatch.setattr(api, 'get_universe_price_map', lambda: prices)
    monkeypatch.setattr(api, 'brief_day', lambda p: '12/23')
    monkeypatch.setattr(api, 'get_index_status', lambda m: KOSPI if m == '0001' else KOSDAQ)
    for name in ('get_flow_map', 'get_catalyst_tags', 'get_market_breadth', 'get_market_outlook', 'get_leading_stocks'):
        monkeypatch.setattr(api, name, lambda sb: {})
    monkeypatch.setattr(api, 'get_market_investors', lambda: INV)

    def broken(*a, **k):
        raise RuntimeError('수급 조회 실패')
    monkeypatch.setattr(api, 'get_daily_flow', broken)
    monkeypatch.setattr(jb._bridge, '_get_client', lambda: object())
    monkeypatch.setattr(jb, '_send_logged', lambda room, label, msg, **k: sent.append((label, msg)))
    monkeypatch.setattr(jb, '_broadcast_to_industries', lambda *a, **k: sent.append(('산업방', a[1])))
    monkeypatch.setattr(jb, 'mark_failed', lambda e: failed.append(str(e)))
    job = jb.job_daily_closing
    while hasattr(job, '__wrapped__'):
        job = job.__wrapped__
    job()
    assert [x[0] for x in sent] == ['마감 브리핑 ①시황', '마감 브리핑 ②관심종목', '산업방']
    assert '기관이 9,548억 샀습니다' in sent[0][1] and '1개 중 1개가 올랐습니다' in sent[1][1]
    assert failed == ['수급 조회 실패'] * 2                       # 글은 나가되 잡은 실패로 남는다
