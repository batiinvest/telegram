"""업종 수급 34개(collect_sector_theme) — 구성종목 읽기 · 날짜별 구성 · 합계 · 저장 모양 이어받기."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import collect_sector_theme as st   # noqa: E402

DAYS = [f'2026-{m:02d}-{d:02d}' for m in (7, 8, 9, 10, 11, 12) for d in range(1, 21)]      # 120거래일로 친다


def row(code, day, price=100, cap=1_000 * st.EOK, f=0, i=0):
    return {'stock_code': code, 'base_date': day, 'price': price, 'market_cap': cap, 'foreign_net_buy': f, 'institution_net_buy': i}


def test_themes_follow_original_order_and_have_unique_etfs():
    names = [n for n, _ in st.THEMES]
    assert len(names) == len(set(names)) == 34 and len({c for _, c in st.THEMES}) == 34
    assert names[:3] == ['은행', '보험', '증권'] and names[-2:] == ['코스닥바이오', '보안']


def test_fixed_lists_follow_original_and_skip_krx(monkeypatch):
    assert {k: len(v[1]) for k, v in st.FIXED.items()} == {'로봇': 31, '화장품': 17, '의료AI': 21, '보안': 13}
    assert set(st.FIXED) <= {n for n, _ in st.THEMES} and all(cs == sorted(set(cs)) for _, cs in st.FIXED.values())
    assert '005930' not in st.FIXED['로봇'][1] and '000660' in st.FIXED['로봇'][1] and '053800' in st.FIXED['보안'][1]
    asked = []

    class Krx:
        def login(self): pass
        def etf_list(self): return {c: {'isin': c, 'name': c} for _, c in st.THEMES if c}
        def pdf(self, isin, day):
            asked.append(isin)
            return [{'COMPST_ISU_CD': '005930'}]
    monkeypatch.setitem(sys.modules, 'collect_active_etf', type(sys)('collect_active_etf'))
    sys.modules['collect_active_etf'].Krx = Krx
    comp, _ = st.fetch_comp('2026-12-22')
    assert len(asked) == len(comp) == 30 and '445290' not in asked and not set(comp) & set(st.FIXED)


def test_stock_codes_skips_cash_and_futures():
    pdf = [{'COMPST_ISU_CD': '005930'}, {'COMPST_ISU_CD': 'KR7000660001'}, {'COMPST_ISU_CD': 'KRD010010001'},
           {'COMPST_ISU_CD': '', 'COMPST_ISU_CD2': '0126Z0'}, {'COMPST_ISU_CD': None}, {'COMPST_ISU_CD': '005930'}]
    assert st.stock_codes(pdf) == ['000660', '005930', '0126Z0']


def test_comp_history_keeps_only_changes():
    h = st.add_comp([], '2026-09-01', ['A', 'B'])
    h = st.add_comp(h, '2026-09-02', ['A', 'B'])
    assert h == [['2026-09-01', ['A', 'B']]]
    h = st.add_comp(h, '2026-09-11', ['B', 'C'])
    assert st.comp_at(h, '2026-08-01') == ['A', 'B']          # 이력보다 앞 — 첫 구성
    assert st.comp_at(h, '2026-09-10') == ['A', 'B'] and st.comp_at(h, '2026-09-11') == ['B', 'C']
    assert st.add_comp(h, '2026-09-11', ['C']) == [['2026-09-01', ['A', 'B']], ['2026-09-11', ['C']]]   # 같은 날 다시 — 덮어씀
    assert st.add_comp(h, '2026-09-12', []) == h               # 받지 못한 날


def test_aggregate_uses_composition_of_each_day():
    rows = [row(c, d, f=10, i=-4) for d in ('2026-09-10', '2026-09-11') for c in 'ABC']
    out = st.aggregate(rows, {'은행': [['2026-09-01', ['A']], ['2026-09-11', ['A', 'B', 'C', 'X']]]})
    assert out['은행']['2026-09-10'] == [600, 1_000 * st.EOK, 1_000 * st.EOK]
    assert out['은행']['2026-09-11'] == [1800, 3_000 * st.EOK, 3_000 * st.EOK]


def test_aggregate_separates_stocks_without_flow_and_partial_days():
    rows = [row(c, '2026-09-10') for c in 'ABCDEFGHIJ'] + [row('A', '2026-09-11')]     # 11일은 한 종목만 저장된 날
    rows[1] = row('B', '2026-09-10', f=None, i=None)
    out = st.aggregate(rows, {'은행': [['2026-09-01', ['A', 'B']]]})['은행']
    assert list(out) == ['2026-09-10'] and out['2026-09-10'][1:] == [1_000 * st.EOK, 2_000 * st.EOK]


def _days(sign=1):
    return {d: [sign * (i % 7 - 3) * st.EOK * 10, 5_000 * st.EOK, 5_000 * st.EOK] for i, d in enumerate(DAYS)}


def test_build_matches_wics_oscillator_functions():
    from collect_flow_empty import _osc_window
    from collect_sector_flow import _x_series
    p = st.build({'은행': _days(), '보험': _days(-1)}, {'은행': [['2026-01-01', ['A', 'Z']]], '보험': [['2026-01-01', ['B']]]},
                 {'은행': 'KODEX 은행'}, {'A': ('가', 3_000 * st.EOK), 'B': ('나', 5_000 * st.EOK)})
    t = p['themes'][0]
    assert p['asof'] == DAYS[-1] and p['n'] == 2 and t['name'] == '은행' and t['etf_name'] == 'KODEX 은행'
    want = _osc_window(_x_series(_days(), DAYS), DAYS)[-1][1]
    assert t['osc'][-1] == pytest.approx(want, abs=1e-6) and t['osc'][0] is None
    assert t['osc'][-1] == pytest.approx(-p['themes'][1]['osc'][-1], abs=1e-6)
    assert t['stocks'] == [['A', '가', 3000]] and t['n'] == 1          # 시세가 없는 Z는 목록에서 빠짐
    assert t['gauge'] and t['stage'] and len(t['net']) == len(t['cap']) == len(t['osc']) == len(DAYS)


def test_next_day_continues_from_saved_payload():
    days = _days()
    days[DAYS[5]] = [st.EOK, 4_800 * st.EOK, 5_000 * st.EOK]            # 수급 없는 종목이 낀 날
    hist = {'은행': [['2026-01-01', ['A']], ['2026-12-10', ['A', 'B']]]}
    p = st.build({'은행': days}, hist, {'은행': 'KODEX 은행'}, {'A': ('가', st.EOK)})
    back, h, names = st.unpack(p)
    assert back['은행'] == days and h == hist and names == {'은행': 'KODEX 은행'}
    again = st.build(back, h, names, {'A': ('가', st.EOK)})
    assert again == p


def test_old_composition_changes_are_dropped_but_current_kept():
    hist = {'은행': [['2026-01-01', ['A']], ['2026-08-01', ['B']], ['2026-12-10', ['C']]]}
    p = st.build({'은행': _days()}, hist, {}, {})
    assert p['themes'][0]['hist'] == hist['은행'][1:]                    # 다시 더하는 범위 앞의 마지막 구성까지만


def test_build_without_days_fails_and_missing_last_day_is_left_out():
    with pytest.raises(RuntimeError):
        st.build({}, {}, {}, {})
    short = {d: v for d, v in _days().items() if d != DAYS[-1]}
    p = st.build({'은행': _days(), '보험': short}, {'은행': [['2026-01-01', ['A']]], '보험': [['2026-01-01', ['B']]]}, {}, {})
    assert [t['name'] for t in p['themes']] == ['은행']


class FakeSb:
    """market_snapshot · fear_greed_daily · companies만 흉내 낸다."""

    def __init__(self, prev):
        self.prev, self.saved, self.name = prev, [], None

    def table(self, name):
        self.name = name
        return self

    def upsert(self, r, **_):
        self.saved.append(r)
        self.name = None
        return self

    def __getattr__(self, _):
        return lambda *a, **k: self

    def execute(self):
        data = {'market_snapshot': [{'payload': self.prev}] if self.prev else [],
                'fear_greed_daily': [{'base_date': DAYS[-1]}]}.get(self.name, [])
        return type('R', (), {'data': data})()


@pytest.fixture
def world(monkeypatch):
    prev = st.build({'은행': {d: v for d, v in _days().items() if d < DAYS[-1]}}, {'은행': [['2026-01-01', ['A']]]}, {'은행': 'KODEX 은행'}, {})
    prev['comp_day'] = DAYS[-2]
    sb = FakeSb(prev)
    monkeypatch.setattr(st, 'get_supabase_client', lambda: sb)
    monkeypatch.setattr(st, 'fetch_all_pages', lambda q: [{'code': 'A', 'name': '가'}])
    monkeypatch.setattr(st, '_load', lambda codes, since: [row(c, DAYS[-1], f=5) for c in codes])
    return sb


def test_run_adds_today_with_new_composition(world, monkeypatch):
    monkeypatch.setattr(st, 'fetch_comp', lambda day: ({'은행': ['A', 'B']}, {'은행': 'KODEX 은행'}))
    p = st.run()['payload']
    assert p['asof'] == DAYS[-1] == p['comp_day'] and p['themes'][0]['hist'][-1] == [DAYS[-1], ['A', 'B']]
    assert p['themes'][0]['cap'][-1] == 2000 and [t['name'] for t in p['themes'] if t['fixed']] == ['로봇', '화장품', '의료AI', '보안'] and p['themes'][0]['cap'][-2] == 5000 and len(world.saved) == 1


def test_run_keeps_going_with_last_composition_when_krx_fails(world, monkeypatch):
    def boom(day):
        raise RuntimeError('KRX 로그인 실패')
    monkeypatch.setattr(st, 'fetch_comp', boom)
    p = st.run()['payload']
    assert p['asof'] == DAYS[-1] and p['comp_day'] == DAYS[-2] and p['themes'][0]['hist'] == [['2026-01-01', ['A']]]
    world.prev['comp_day'] = '2026-11-20'                                # 오래 못 받으면 저장은 하고 실패로 알린다
    with pytest.raises(RuntimeError, match='구성종목'):
        st.run()
    assert len(world.saved) == 2


def test_run_without_any_composition_fails(world, monkeypatch):
    world.prev = None
    monkeypatch.setattr(st, 'fetch_comp', lambda day: ({}, {}))
    with pytest.raises(RuntimeError):
        st.run()
    assert not world.saved
