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


def test_fixed_lists_follow_original_and_are_not_asked(monkeypatch):
    assert {k: len(v[1]) for k, v in st.FIXED.items()} == {'로봇': 31, '화장품': 17, '의료AI': 21, '보안': 13}
    assert set(st.FIXED) <= {n for n, _ in st.THEMES} and all(cs == sorted(set(cs)) for _, cs in st.FIXED.values())
    assert '005930' not in st.FIXED['로봇'][1] and '000660' in st.FIXED['로봇'][1] and '053800' in st.FIXED['보안'][1]
    import kis_etf
    import kis_master
    asked = []
    monkeypatch.setattr(kis_master, 'etfs', lambda: {c: kis_master.Row('KOSPI', c, c, 'EF', '0', False, False, 1) for _, c in st.THEMES if c})
    monkeypatch.setattr(kis_etf, 'components', lambda codes: asked.extend(codes) or {
        c: {'n': 1, 'stocks': [{'code': '005930'}]} for c in codes})
    comp, names = st.fetch_comp({})
    assert len(asked) == len(comp) == len(names) == 30 and '445290' not in asked and not set(comp) & set(st.FIXED)


def test_stock_codes_skips_what_is_not_a_stock_and_keeps_names_beyond_the_top_30():
    got = {'n': 3, 'stocks': [{'code': c} for c in ('005930', '0126Z0', 'KRD010010001')]}
    assert st.stock_codes(got) == st.stock_codes(got, ['000660']) == ['005930', '0126Z0']     # 다 받은 ETF는 받은 그대로
    assert st.stock_codes({**got, 'n': 45}, ['000660', '005930']) == ['000660', '005930', '0126Z0']   # 일부만 온 ETF는 앞 목록에 더함


def test_comp_history_keeps_only_changes():
    h = st.add_comp([], '2026-09-01', ['A', 'B'])
    h = st.add_comp(h, '2026-09-02', ['A', 'B'])
    assert h == [['2026-09-01', ['A', 'B']]]
    h = st.add_comp(h, '2026-09-11', ['B', 'C'])
    assert h[-1] == ['2026-09-11', ['B', 'C']] and len(h) == 2
    assert st.add_comp(h, '2026-09-11', ['C']) == [['2026-09-01', ['A', 'B']], ['2026-09-11', ['C']]]   # 같은 날 다시 — 덮어씀
    assert st.add_comp(h, '2026-09-12', []) == h               # 받지 못한 날


def test_load_reads_week_by_week_without_gaps(monkeypatch):
    import collect_flow_empty as fe
    w = st._weeks('2026-12-01', '2026-12-17')
    assert w == [('2026-12-01', '2026-12-08'), ('2026-12-08', '2026-12-15'), ('2026-12-15', None)]
    assert st._weeks('2026-12-17', '2026-12-17') == [('2026-12-17', None)]

    class Q:
        def __init__(self): self.a = self.b = self.codes = None
        def table(self, _): return Q()
        def select(self, _): return self
        def in_(self, _, codes): self.codes = codes; return self
        def gte(self, _, a): self.a = a; return self
        def lt(self, _, b): self.b = b; return self
        def order(self, _): return self
    monkeypatch.setattr(fe, '_thread_client', Q)
    data = [row(c, d) for d in DAYS for c in ('A', 'B')]
    monkeypatch.setattr(st, 'fetch_all_pages', lambda q: [r for r in data if r['stock_code'] in q.codes and r['base_date'] >= q.a and (not q.b or r['base_date'] < q.b)])
    got = st._load(['A', 'B'], '2026-09-05')
    assert got == [r for r in data if r['base_date'] >= '2026-09-05']              # 빠짐도 겹침도 없이 날짜 순서대로


def test_aggregate_uses_one_composition_for_every_day():
    days = ['2026-09-10', '2026-09-11']
    rows = [row(c, d, f=10, i=-4) for d in days for c in 'ABC']
    out = st.aggregate(rows, {'은행': ['A', 'B', 'X']}, days)['은행']
    assert out == {d: [1200, 2_000 * st.EOK, 2_000 * st.EOK] for d in days}


def test_aggregate_separates_stocks_without_flow_and_partial_days():
    rows = [row(c, '2026-09-10') for c in 'ABCDEFGHIJ'] + [row('A', '2026-09-11')]     # 11일은 한 종목만 저장된 날
    rows[1] = row('B', '2026-09-10', f=None, i=None)
    assert st.full_days(rows) == ['2026-09-10']
    out = st.aggregate(rows, {'은행': ['A', 'B']}, st.full_days(rows))['은행']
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
    monkeypatch.setattr(st, '_load', lambda codes, since: [row(c, d, f=5) for d in DAYS if d >= since for c in codes])
    monkeypatch.setattr(st, '_older', lambda shares, first, until: {
        c: {d: (7 * st.EOK, 300 * st.EOK) for d in DAYS if first <= d < until} for c in shares})
    return sb


def test_changed_composition_redraws_whole_history(world, monkeypatch):
    monkeypatch.setattr(st, 'fetch_comp', lambda last: ({'은행': ['A', 'B']}, {'은행': 'KODEX 은행'}))
    p = st.run()['payload']
    t = p['themes'][0]
    assert p['asof'] == DAYS[-1] == p['comp_day'] and t['hist'][-1] == [DAYS[-1], ['A', 'B']] and len(world.saved) == 1
    assert [x['name'] for x in p['themes'] if x['fixed']] == ['로봇', '화장품', '의료AI', '보안']
    since = (st.date.fromisoformat(DAYS[-1]) - st.timedelta(days=st.LONG_DAYS)).isoformat()
    old = [i for i, d in enumerate(p['dates']) if d < since]
    assert old and all(t['cap'][i] == 5300 for i in old)                 # DB에 없는 앞날 — 새 종목 몫만 더함
    assert set(t['cap'][len(old):]) == {2000}                            # DB에 있는 날 — 두 종목으로 새로 더함(바뀐 날에 꺾이지 않음)
    assert t['net'][old[0]] == pytest.approx(_days()[p['dates'][old[0]]][0] / st.EOK + 7)


def test_rebase_adds_and_removes_only_moved_stocks(monkeypatch):
    asked = {}
    monkeypatch.setattr(st, '_load', lambda codes, since: [row(c, d) for d in DAYS if d >= since for c in codes
                                                          if c != 'N' or d >= DAYS[-10]])      # N은 열흘 전에 상장
    monkeypatch.setattr(st, '_older', lambda shares, first, until: asked.update(shares) or {
        'B': {DAYS[0]: (3, 200)}, 'C': {DAYS[0]: (None, 50), DAYS[1]: (4, 999)}})
    past = {'은행': {d: [10, 1000, 1000] for d in DAYS[:-1]}}
    past['은행'][DAYS[1]] = [10, 900, 900]
    out = st.rebase(past, {'은행': ['A', 'B']}, {'은행': ['A', 'C', 'N']}, DAYS[-1])['은행']
    assert set(asked) == {'B', 'C'} and asked['B'] == 1_000 * st.EOK / 100     # 그 무렵 상장주식수 · 새로 상장한 N은 묻지 않음
    assert out[DAYS[0]] == [7, 800, 850]                                  # B를 빼고 C(수급 없음)를 더함
    assert out[DAYS[1]] == [14, 1899, 1899] and out[DAYS[2]] == [10, 1000, 1000]
    assert set(out) == set(past['은행']) and out[DAYS[-2]][2] == 3_000 * st.EOK


def test_older_walks_back_by_kis_pages(monkeypatch):
    import collect_flow_empty as fe
    days = [f'2026-05-{d:02d}' for d in range(1, 29)]
    seen = []

    def page(code, ymd, strict=False):
        assert strict
        seen.append(ymd)
        got = [d for d in days if d.replace('-', '') <= ymd][-10:]
        return {d: {'stck_clpr': '0' if d < '2026-05-05' else '100', 'frgn_ntby_qty': '3', 'orgn_ntby_qty': '-1'} for d in got}
    monkeypatch.setattr(fe, '_fetch_daily_raw', page)
    out = st._older({'A': 7}, '2026-05-03', '2026-05-28')['A']
    assert min(out) == '2026-05-05' and max(out) == '2026-05-27' and out['2026-05-10'] == (200, 700)   # 상장 전(종가 0)은 비움
    assert seen == ['20260527', '20260517', '20260507']


def test_failed_rebase_keeps_previous_list_and_reports(world, monkeypatch):
    monkeypatch.setattr(st, 'fetch_comp', lambda last: ({'은행': ['A', 'B']}, {}))
    monkeypatch.setattr(st, '_older', lambda *a: (_ for _ in ()).throw(RuntimeError('KIS 응답 없음')))
    with pytest.raises(RuntimeError, match='은행'):
        st.run()
    p = world.saved[0]['payload']
    t = p['themes'][0]
    assert t['hist'] == [['2026-01-01', ['A']]] and t['cap'][-1] == 1000 and p['comp_day'] == DAYS[-2]   # 앞 구성 그대로 — 다음 실행이 이어서 고침


def test_unchanged_composition_does_not_rebase(world, monkeypatch):
    monkeypatch.setattr(st, 'fetch_comp', lambda last: ({'은행': ['A']}, {}))
    monkeypatch.setattr(st, 'rebase', lambda *a: pytest.fail('구성이 그대로인데 다시 더함'))
    assert st.run()['payload']['themes'][0]['cap'][0] == 5000


def test_run_keeps_going_with_last_composition_when_kis_fails(world, monkeypatch):
    def boom(last):
        raise RuntimeError('KIS 응답 없음')
    monkeypatch.setattr(st, 'fetch_comp', boom)
    p = st.run()['payload']
    assert p['asof'] == DAYS[-1] and p['comp_day'] == DAYS[-2] and p['themes'][0]['hist'] == [['2026-01-01', ['A']]]
    world.prev['comp_day'] = '2026-11-20'                                # 오래 못 받으면 저장은 하고 실패로 알린다
    with pytest.raises(RuntimeError, match='구성종목'):
        st.run()
    assert len(world.saved) == 2


def test_run_without_any_composition_fails(world, monkeypatch):
    world.prev = None
    monkeypatch.setattr(st, 'fetch_comp', lambda last: ({}, {}))
    with pytest.raises(RuntimeError):
        st.run()
    assert not world.saved
