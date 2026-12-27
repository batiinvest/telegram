# -*- coding: utf-8 -*-
"""원본 로직 고정 (2026-12-27) — 새 원본을 더 받지 않으므로 여기 적은 식이 기준이다.

바꾸려면 docs/original_logic.md의 근거부터 고칠 것. 기준값은 원본 코드 · 엑셀 식을 시험 안에 따로 옮겨 계산한다.
숫자는 모두 지어낸 시험용이다(원본 자료는 저장소에 두지 않는다).
"""
import math
import random

import pytest

import close_history as ch
import collect_leading as cl


# ── 업종 모멘텀 = 원본 Sortino, 126거래일 ─────────────────────────────────────
def walk(n, seed):
    r, v, out = random.Random(seed), 1000.0, []
    for _ in range(n):
        v *= 1 + r.gauss(.001, .02)
        out.append(v)
    return out


def test_sortino_same_as_original_code():
    np, pd = pytest.importorskip('numpy'), pytest.importorskip('pandas')
    px = walk(126, 1)
    ret = pd.Series(px).pct_change(fill_method=None).dropna()
    down = ret[ret < 0]
    want = ret.mean() * 252 / (down.std(ddof=1) * np.sqrt(252))
    assert cl.sortino(px) == pytest.approx(float(want), rel=1e-12)
    assert cl.sortino([1, 2, 3, 4, 5, 6, 7]) is None                       # 내린 날 5일 미만은 원본도 빈칸


def test_momentum_ranks_last_126_days_only():
    a, b = walk(126, 2), walk(126, 3)
    day = [f'd{i:03d}' for i in range(200)]
    long_a = [1e6] * 74 + a                                                # 126일보다 앞은 보지 않는다
    s = {'A': ('가', list(zip(day, long_a))), 'B': ('나', list(zip(day[74:], b))), 'C': ('다', list(zip(day, a[:100])))}
    m = cl.sector_momentum(s)
    assert set(m) == {'A', 'B'}                                            # 101일이 안 되면 뺀다
    assert m['A']['score'] == cl.sortino(a) and len(m['A']['spark']) == 126
    first = 'A' if cl.sortino(a) > cl.sortino(b) else 'B'
    assert m[first]['mom_rank'] == 1


# ── 매수 목록 셋 ────────────────────────────────────────────────────────────
def row(code, cap, pef, trust, pension, foreign, d='2026-12-24'):
    return {'stock_code': code, 'market_cap': cap, 'pef_buy_amt': pef, 'trust_buy_amt': trust,
            'pension_buy_amt': pension, 'foreign_buy_amt': foreign, 'base_date': d}


def test_rank_same_as_excel():
    assert cl._rank_desc({'a': 5, 'b': 9, 'c': 5, 'd': 1}) == {'b': 1, 'a': 2, 'c': 2, 'd': 4}


def test_lists_average_three_ranks_not_amounts():
    """사모 혼자 크게 산 종목보다 셋이 고르게 산 종목이 앞 — 금액 합이 아니라 등수의 평균이다."""
    rows = [row('쏠림', 100, 900, 0, 0, 5), row('고름', 100, 50, 60, 70, 1), row('작음', 10, 20, 30, 40, 9),
            row('빈칸', 100, None, 1, 1, 99)]
    got = cl.buy_lists(rows)
    assert got['a'] == ['고름', '쏠림', '작음']                            # 평균 등수 4/3 · 7/3 · 7/3(같으면 코드순)
    assert got['c'][0] == '작음'                                           # 시가총액에 견주면 작은 종목이 1위
    assert got['f'] == ['작음', '쏠림', '고름']                            # 외국인은 금액 하나, 빈칸 종목은 뺀다


def test_sector_rank_counts_names_in_top50_over_five_days():
    lists = {f'2026-12-{d}': {'c': [f'x{i}' for i in range(150)], 'a': ['y0'], 'f': ['y0']} for d in (17, 18, 21, 22, 23)}
    mid = {**{f'x{i}': '반' for i in range(49)}, 'x49': '은', 'x50': '밖', 'y0': '은'}
    got = cl.buy_ranks(lists, mid)
    assert got == {'반': (1, 245), '은': (2, 15)}                          # 51위 '밖'은 세지 않고 순위도 없다


def test_lists_use_recent_full_days_up_to_target():
    def day(d, n):
        return [row(f'{i:03d}', 100, i, i, i, i, d) for i in range(n)]
    rows = [r for d in ('14', '15', '16', '17', '18', '21') for r in day(f'2026-12-{d}', 100)]
    rows += day('2026-12-22', 30) + day('2026-12-28', 100)                 # 수집 도중인 날 · 판정일 뒤
    rows += [dict(row('000', 100, None, None, None, None, '2026-12-23'))]  # 아직 안 나온 날
    assert list(cl.buy_lists_by_day(rows, '2026-12-23')) == [f'2026-12-{d}' for d in (15, 16, 17, 18, 21)]


# ── 1년치 종가 이어 붙이기 ──────────────────────────────────────────────────
def bars(ds, px):
    return [{'d': d, 'c': c} for d, c in zip(ds[::-1], px[::-1])]


DS = [f'{20250000 + i}' for i in range(400)]


class Kis:
    """앞 구간을 100개씩 주는 가짜 일봉"""
    def __init__(self, ds, px, fail=False):
        self.m, self.n, self.fail = dict(zip(ds, px)), 0, fail

    def __call__(self, start, end):
        self.n += 1
        return [] if self.fail else [{'d': d, 'c': self.m[d]} for d in sorted(self.m, reverse=True) if d <= end][:100]


@pytest.fixture(autouse=True)
def plain_days(monkeypatch):
    monkeypatch.setattr(ch, '_back', lambda d, n: str(int(d) - n))         # 시험용 날짜는 그냥 이어진 수


def test_first_time_fetches_until_need_then_no_more_calls():
    px = walk(400, 4)
    kis = Kis(DS, px)
    h = ch.extend(None, bars(DS[299:399], px[299:399]), kis)
    assert list(h) == DS[399 - ch.NEED:399] and list(h.values()) == px[399 - ch.NEED:399] and kis.n == 2
    h2 = ch.extend(h, bars(DS[300:400], px[300:400]), kis)
    assert kis.n == 2 and list(h2) == DS[399 - ch.NEED:400] and h2[DS[399]] == px[399]


def test_split_rescales_old_closes():
    px = walk(400, 5)
    h = ch.extend(None, bars(DS[299:399], px[299:399]), Kis(DS, px))
    half = [p / 5 for p in px]                                             # 5 대 1 분할 — 받는 값이 모두 1/5
    h2 = ch.extend(h, bars(DS[300:400], half[300:400]), Kis(DS, half))
    assert list(h2.values()) == pytest.approx(half[399 - ch.NEED:400])


def test_broken_fetch_is_filled_next_day_and_new_listing_stops():
    px = walk(400, 6)
    short = ch.extend(None, bars(DS[299:399], px[299:399]), Kis(DS, px, fail=True))
    assert len(short) == 100
    assert len(ch.extend(short, bars(DS[300:400], px[300:400]), Kis(DS, px))) == ch.NEED + 1 <= ch.KEEP
    kis = Kis(DS, px)
    assert len(ch.extend(None, bars(DS[350:400], px[350:400]), kis)) == 50 and kis.n == 0
    assert ch.extend(short, [], kis) == short                              # 오늘 봉을 못 받으면 지난 것을 둔다


def test_save_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(ch, 'PATH', str(tmp_path / 'data' / 'c.json.gz'))
    assert len(ch.load()) == 0
    h = ch.CloseHistory()
    h.put('000001', {'20261223': 10.5, '20261224': 11.0})
    h.put('000002', {})
    ch.save(h)
    got = ch.load()
    assert got.codes() == ['000001'] and got.get('000001') == {'20261223': 10.5, '20261224': 11.0} and got.get('9') is None
    (tmp_path / 'data' / 'c.json.gz').write_bytes(b'x')
    assert len(ch.load()) == 0                                             # 깨진 파일은 그날 새로 채운다


# ── 실적 전망 상향 = 영업이익만 ─────────────────────────────────────────────
def test_cons_up_is_operating_profit_only(monkeypatch):
    class Q:
        def __getattr__(self, _):
            return lambda *a, **k: self
    monkeypatch.setattr(cl, 'fetch_all_pages', lambda q: [
        {'stock_code': '1', 'op_profit_change_pct': 3}, {'stock_code': '2', 'op_profit_change_pct': None},
        {'stock_code': '3', 'op_profit_change_pct': -1}])
    assert cl.cons_up_codes(Q(), '2026-12-24') == {'1'}


def test_list_ranks_top50_of_newest_day():
    """'많이 산 종목' 화면의 차례 = 가장 최근 날 매수 목록 셋의 1~50위. 51위부터는 넣지 않는다."""
    codes = [f'{i:06d}' for i in range(1, 151)]
    lists = {'2026-12-23': {'c': codes[::-1], 'a': [], 'f': []},
             '2026-12-24': {'c': codes, 'a': codes[1:], 'f': ['000200']}}
    r = cl.list_ranks(lists)
    assert r['000001'] == {'d': '2026-12-24', 'c': 1}
    assert r['000050'] == {'d': '2026-12-24', 'c': 50, 'a': 49}
    assert r['000051'] == {'d': '2026-12-24', 'a': 50} and '000052' not in r
    assert r['000200'] == {'d': '2026-12-24', 'f': 1} and cl.list_ranks({}) == {}
