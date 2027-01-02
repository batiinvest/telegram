"""12-30에 옮긴 원본 판정 · 그림 · 표 — 유동성 판정 셋, 공포탐욕 추가 그림, ETF 순위 둘, 126일 전략, 52주 신고가 업종별, 반도체 재료 맞추기.

숫자는 PC에서 원본 코드를 그대로 돌려 맞춰 봤다(회원용 코드라 저장소에는 두지 않는다). 여기는 그 뒤로 식이 바뀌지 않는지 지킨다."""
import datetime as dt
import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import collect_cycle_us as Y
import collect_fg_extra as F
import collect_kr_etf_ranks as K
import collect_us_126 as H
import collect_us_high as N
import collect_us_liquidity as L
import hankyung_list as L8

bdays = lambda n, start='2024-01-01': pd.bdate_range(start, periods=n)
months = lambda v, start='2023-01-01': pd.Series(v, index=pd.date_range(start, periods=len(v), freq='MS'), dtype=float)
weeks = lambda v: pd.Series(v, index=pd.date_range('2024-01-06', periods=len(v), freq='W-SAT'), dtype=float)


# ── 유동성 판정 셋 ───────────────────────────────────────────────────────
CALM = dict(sahm=months([0.0] * 20), unrate=months([4.0] * 20), icsa=weeks([200e3] * 80), ccsa=weeks([1.8e6] * 80), payems=months(np.arange(20) * 150 + 158000))


def test_labor_counts_five_signals():
    r = L.labor(**CALM)
    assert r['score'] == 0 and r['regime'] == 'calm' and r['pay_3m'] == 150 and r['icsa'] == 200000 and r['asof']['pay'] == '2024-08-01'
    hot = dict(CALM, unrate=months([4.0] * 14 + [4.1, 4.2, 4.3, 4.4, 4.4, 4.4]), icsa=weeks([200e3] * 70 + [250e3] * 10), ccsa=weeks([1.8e6] * 70 + [2.2e6] * 10))
    r = L.labor(**hot)
    assert r['score'] == 3 and r['regime'] == 'rising' and r['trig'] == {'sahm': False, 'unrate': True, 'icsa': True, 'ccsa': True, 'payroll': False}
    assert L.labor(**dict(hot, sahm=months([0.0] * 19 + [.35])))['regime'] == 'very_high'
    assert L.labor(**dict(CALM, sahm=months([0.0] * 19 + [.5])))['regime'] == 'recession'           # 점수가 1이어도 침체 경고
    weak = np.r_[np.arange(17) * 150., 2400 + np.array([40, 80, 120])]
    assert L.labor(**dict(CALM, payems=months(weak)))['trig']['payroll']
    with pytest.raises(ValueError):
        L.labor(**dict(CALM, icsa=weeks([2e5] * 50)))


def test_easing_quality():
    assert [L.easing(-.1, s) for s in (0, 1, 2, 3)] == ['good', 'good', 'mixed', 'bad']
    assert [L.easing(.0, s) for s in (0, 1, 2, 3)] == ['inflation', 'burden', 'burden', 'dilemma']


def test_shock_levels_and_future_dates():
    d = bdays(60)
    flat = lambda v, ix=d: pd.Series(v, index=ix, dtype=float)
    hy, sofr, iorb, stl = flat(3.0), flat(4.3), flat(4.3), weeks([-.5] * 12)
    today = d[-1].date()
    r = L.shock(hy, sofr, iorb, stl, today)
    assert r['score'] == 0 and r['regime'] == 'calm' and r['lv'] == {'hy': 0, 'repo': 0, 'stl': 0}
    jump = hy.copy()
    jump.iloc[-3:] = 3.6
    r = L.shock(jump, sofr, iorb, stl, today)
    assert r['lv']['hy'] == 2 and r['hy_1w'] == .6 and r['regime'] == 'local'
    r = L.shock(jump, sofr + .11, iorb, stl, today)
    assert r['regime'] == 'spread' and r['repo_3d'] == pytest.approx(11)
    late = pd.concat([hy, pd.Series([9.0], index=[d[-1] + pd.Timedelta(days=3)])])                 # 오늘보다 뒤 날짜는 보지 않는다
    assert L.shock(late, sofr, iorb, stl, today)['hy'] == 3.0
    assert L.shock(hy + 1, sofr + .06, iorb, stl, today)['regime'] == 'early'


def test_extra_leaves_only_the_missing_part_empty():
    r = L.extra(CALM['sahm'], {k: CALM[v] for k, v in (('UNRATE', 'unrate'), ('ICSA', 'icsa'), ('CCSA', 'ccsa'), ('PAYEMS', 'payems'))}, -.2, dt.date(2026, 1, 1))
    assert r['labor']['score'] == 0 and r['easing'] == 'good' and r['shock'] is None


# ── 공포 · 탐욕 추가 그림 ─────────────────────────────────────────────────
def test_super_ma_impulse_and_td():
    p = pd.Series(np.r_[np.linspace(100, 160, 240), np.linspace(159, 130, 20)], index=bdays(260))
    s, g = F.super_ma(p)
    want = np.mean([p.iloc[-w:].mean() for w in (20, 60, 120, 200)])
    assert s.iloc[-1] == pytest.approx(want) and g.iloc[-1] == pytest.approx((130 / want - 1) * 100) and s.iloc[198] != s.iloc[198]
    sell, buy = F.td(p)
    assert sell[239] == 236 and buy[:240] == [0] * 240                       # 넷째 날 전보다 높음 — 5일째부터 센다
    assert sell[-1] == 0 and buy[-1] == 20                                    # 이틀 전보다 낮음
    v = F.view(p, 6, True)
    assert F.view(p.iloc[:245], 6, True)['imp'][-1] == -1 and v['imp'][0] is None and len(v['d']) == len(v['sma']) == len(v['buy'])


def test_individual_capitulation_takes_the_latest_run():
    ix = bdays(12, '2026-03-02')
    c = pd.Series([100, 99, 98, 99, 98, 99, 98, 97, 98, 99, 98, 99.], index=ix)
    y = pd.Series([0, -1, -1, 1, -1, 1, -1, -1.2, 1, 1, -1, 1.], index=ix)
    r = F.capitulation(c, y)
    assert [r['d'][i] for i in r['run']] == [ix[6].date().isoformat(), ix[7].date().isoformat()] and r['streak'] == 0 and r['lim'] == [5.0, 2.0]
    assert F.capitulation(c.iloc[:8], y.iloc[:8])['streak'] == 2


# ── ETF 순위 ─────────────────────────────────────────────────────────────
def test_etf_lists():
    assert len(K.OVER) == 38 and len(K.ALL) == 99
    rng = np.random.default_rng(5)
    px = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(.0003, .012, (244, 20)), axis=0)), index=bdays(244), columns=[f'E{i}' for i in range(20)])
    top = K.rank_over(px)
    assert len(top) == 10 and all(len(v) == 15 for v in top.values())
    s = sum((r := px.iloc[-w:].pct_change().dropna()).mean() / r.std() for w in (63, 126, 252)) / 3
    assert top[px.index[-1]] == s.nlargest(15).index.tolist()
    r = px.iloc[-200:].pct_change().dropna()
    assert K.rank_all(px)[px.index[-1]] == (((1 + r).prod() - 1) / r.std()).sort_values(ascending=False).index.tolist()
    old = px.copy()
    old.iloc[-20:, 0] = np.nan                                                 # 멈춘 ETF는 빼고 적어 둔다
    old.columns = [*list(K.OVER)[:10], *list(K.ALL)[:10]]
    p = K.compute(old)
    assert list(K.OVER)[0] in p['missing'] and all(list(K.OVER)[0] not in x for x in p['over']['ranks'])


# ── 126일 전략 ───────────────────────────────────────────────────────────
def test_hold_126_days_and_group_limit():
    rng = np.random.default_rng(11)
    n = 1000
    noise = np.cumsum(rng.normal(.0004, .011, (n, len(H.ETFS))), axis=0) + .06 * np.sin(np.arange(n)[:, None] / rng.uniform(20, 60, len(H.ETFS)))
    px = pd.DataFrame(100 * np.exp(noise), index=bdays(n, '2022-01-03'), columns=list(H.ETFS))
    p = H.compute(px)
    assert p['n'] == 54 and p['regime']['full'] + p['regime']['rot'] == len(p['curve']['d']) and p['curve']['mine'][0] == 1
    sells = [t for t in p['trades'] if t['a'] == 'SELL']
    assert sells and all(t['days'] == 126 for t in sells) and len(p['hold']) <= 4 and len(p['pool']) == 10
    g = [H.GROUP_MAP[x['t']] for x in p['hold']]
    assert len(set(g)) == len(g) and not {x['t'] for x in p['pool']} & {x['t'] for x in p['hold']}


# ── 52주 신고가 업종별 ────────────────────────────────────────────────────
def test_new_highs_are_grouped_by_yahoo_sector():
    p = N.build('2026-12-29', ['B', 'A', 'D'], ['A'], {'A': ['에이', 'A co'], 'B': ['비', 'B co']},
                {'A': ['Technology', 'en a', '한글 가', 'x'], 'B': ['Energy', 'en b', '', 'x'], 'D': ['Energy', 'en d', '디', 'x', 'D co']})
    assert p['sp'] == [['Energy', ['B', 'D']], ['Technology', ['A']]] and p['nd'] == [['Technology', ['A']]]       # 업종은 이름 순, 안은 명단 차례
    assert p['info'] == {'B': ['비', 'B co', 'en b'], 'A': ['에이', 'A co', '한글 가'], 'D': ['D co', 'D co', '디']}   # 우리 명단에 없는 종목은 야후 이름


def test_new_high_is_the_top_close_of_one_year():
    d = pd.bdate_range('2025-01-01', periods=400)
    c = pd.DataFrame({'UP': np.arange(400.), 'OLD': np.r_[500., np.arange(399.)], 'DOWN': np.arange(400.)[::-1], 'GAP': np.r_[np.arange(399.), np.nan]}, index=d)
    assert N.highs(c, ['OLD', 'DOWN', 'GAP', 'NONE', 'UP']) == ['OLD', 'GAP', 'UP']                 # 1년 넘은 고점은 안 본다 · 빈 마지막 날은 그 앞 날로 · 시세 없는 낱말은 빠진다


def test_profiles_are_fetched_once(monkeypatch):
    asked = []
    monkeypatch.setattr(N, 'fetch_info', lambda t: asked.append(list(t)) or {x: ['Energy', f'about {x}', f'{x} Inc'] for x in t})
    monkeypatch.setattr(N, 'translate', lambda d: {t: f'{t} 소개' for t in d})
    day = dt.date(2026, 12, 30)
    c = N.refresh({'A': ['Energy', 'a', '가', '2026-12-01']}, ['A', 'B'], day)
    assert asked == [['B']] and c['B'] == ['Energy', 'about B', 'B 소개', '2026-12-30', 'B Inc'] and c['A'][2] == '가'
    assert N.refresh(c, ['A', 'B'], day) == c and asked[-1] == []


# ── 한국경제 페이지에서 뽑는 명단 ──────────────────────────────────────────
PAGE = """<html><body><p>엔비디아 (NVDA) 급등</p><p>Plain English (ZZZZ)</p><a href="#">버크셔 BRK-B</a><a href="#">미국 ETF 뉴스</a>
<a href="#">ADVANCED MICRO DEVICES</a><a href="#">엔비디아 NVDA</a><a href="#"><span>메이시스</span> M</a><script>var 한글="(JS)"</script></body></html>"""


def test_words_are_picked_like_the_original():
    assert L8.extract(PAGE) == ['NVDA', 'JS', 'BRK-B', 'M']           # 한글이 든 글만 · 겹친 것은 한 번 · 메뉴 낱말(ETF)과 영문뿐인 이름은 빠진다


class _Saved:
    """지난 us_high 한 줄만 돌려주는 가짜 DB"""
    def __init__(self, rows): self.rows = rows
    def __getattr__(self, _): return lambda *a, **k: self
    def execute(self): return type('R', (), {'data': self.rows})


def _prices():
    d = pd.bdate_range('2026-12-01', periods=10)
    c = pd.DataFrame({'NVDA': np.arange(10.), 'OLD': np.r_[np.arange(4.), [np.nan] * 6]}, index=d)
    return {'Close': c, 'Volume': c, 'Adj': c}


def test_list_keeps_only_words_with_recent_prices(monkeypatch):
    monkeypatch.setattr(L8, 'fetch', lambda: {'sp': ['OLD', 'NVDA', 'WORD'], 'nd': ['NVDA']})
    monkeypatch.setattr(L8, 'add_prices', lambda px, t: px)
    r = L8.load(_Saved([]), _prices())
    assert r['sp'] == r['nd'] == ['NVDA'] and r['raw']['sp'] == ['OLD', 'NVDA', 'WORD']                                 # 저장은 뽑은 그대로


def test_list_falls_back_to_the_last_one(monkeypatch):
    def boom(): raise RuntimeError('막힘')
    monkeypatch.setattr(L8, 'fetch', boom)
    monkeypatch.setattr(L8, 'add_prices', lambda px, t: px)
    assert L8.load(_Saved([{'lists': {'sp': ['NVDA'], 'nd': ['NVDA']}}]), _prices())['sp'] == ['NVDA']
    with pytest.raises(RuntimeError):
        L8.load(_Saved([]), _prices())


def test_short_page_is_refused(monkeypatch):
    import requests
    monkeypatch.setattr(requests, 'get', lambda *a, **k: type('R', (), {'text': PAGE, 'raise_for_status': lambda s: None})())
    with pytest.raises(RuntimeError, match='4개만'):
        L8.fetch()


# ── 반도체 사이클 재료 ─────────────────────────────────────────────────────
def test_later_series_follow_the_dates_of_the_first():
    a = pd.Series([1., 2.], index=pd.to_datetime(['2026-09-01', '2026-10-01']))
    b = pd.Series([5., 6., 7.], index=pd.to_datetime(['2026-09-01', '2026-10-01', '2026-11-01']))
    m = Y.together({'a': a, 'b': b})
    assert m.index[-1].strftime('%Y-%m') == '2026-10' and m['b'].iloc[-1] == 6                      # 첫 재료에 없는 11월은 들어오지 않는다
