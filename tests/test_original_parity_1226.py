# -*- coding: utf-8 -*-
"""원본과 달랐던 세 가지 (2026-12-26 · 27) — 쏠림지수(업종지수 26개) · 새 종목 첫 며칠 · 시가총액 상위 1,400 범위. DB · KIS는 가짜."""
import datetime as dt
import math

import pytest

import cap_universe as cu
import collect_flow_empty as fe
import collect_sector_market as sm
import collect_utils as utils
import fill_new_listings as fn


# ── 쏠림지수 ───────────────────────────────────────────────────────────
def _closes(n, k):
    d0, out = dt.date(2026, 1, 1), {}
    for s in range(k):
        px = 1000.0
        for i in range(n):
            px *= 1 + math.sin(i * (s + 2) / 5) / 100
            out.setdefault(f'S{s}', {})[(d0 + dt.timedelta(days=i)).isoformat()] = px
    return out


def _rets(closes):
    out = {}
    for s, v in closes.items():
        d = sorted(v)
        out[s] = {b: round((v[b] / v[a] - 1) * 100, 2) for a, b in zip(d, d[1:])}
    return out


def test_averages_start_from_simple_mean():
    """원본 G26 = AVERAGE(12칸) · H40 = AVERAGE(26칸) · J48 = AVERAGE(9칸), 다음 칸부터 지수평균"""
    c = _closes(90, 8)
    out = sm.compute(c, _rets(c))
    idx = [r['spread_idx'] for r in out]

    def ema(x, n):
        e = [None] * (n - 1) + [sum(x[:n]) / n]
        for v in x[n:]:
            e.append(v * (2 / (n + 1)) + e[-1] * (1 - 2 / (n + 1)))
        return e
    a, b = ema(idx, 12), ema(idx, 26)
    macd = [x - y for x, y in zip(a[25:], b[25:])]
    sig = ema(macd, 9)
    assert [r['macd'] for r in out[:25]] == [None] * 25 and [r['osc'] for r in out[:33]] == [None] * 33
    for r, m, s in zip(out[25:], macd, sig):
        assert r['macd'] == pytest.approx(m, abs=1e-3)
        if s is not None:
            assert r['osc'] == pytest.approx(m - s, abs=1e-3)


def test_fifth_place_tie_counts_both():
    r = [3.3, 2.99, 2.86, 2.5, 2.3, 2.3, 1.0, -1.0]
    assert sm._spread(r) == pytest.approx((sum(r[:6]) - sum(r[6:])) / 8)


def test_pair_correlation_skips_the_two_missing_pairs():
    import random
    rnd = random.Random(1)
    cols = {c: [rnd.gauss(0, 1) for _ in range(30)] for c in sm.WI26}
    import statistics as st
    ks = list(sm.WI26)
    want = [st.correlation(cols[a], cols[b]) for i, a in enumerate(ks) for b in ks[i + 1:] if (a, b) not in sm.SKIP_PAIRS]
    assert len(want) == 323 and sm._pair_corr(cols) == pytest.approx(sum(want) / 323)


def test_missing_returns():
    c = _closes(60, 8)
    r = _rets(c)
    days = sorted(c['S0'])
    del r['S3'][days[-1]]                                   # 마지막 날 등락률이 아직 안 올라옴 → 그날은 뺀다
    assert sm.compute(c, r)[-1]['base_date'] == days[-2]
    del r['S3'][days[30]]                                   # 가운데가 비면 이어지는 값이 다 틀어지므로 멈춘다
    with pytest.raises(ValueError):
        sm.compute(c, r)


def test_since_only_trims_output():
    c = _closes(150, 8)
    r = _rets(c)
    full = sm.compute(c, r)
    day = full[-10]['base_date']
    assert sm.compute(c, r, day) == full[-10:]
    assert 'regime' not in full[-1]                         # 날마다 매기는 국면은 원본에 없다 — 국면은 collect_kr_monthly


def test_grid_pages_and_halves(monkeypatch):
    calls = []

    def page(codes, item, start, n):
        calls.append((len(codes), item, n))
        ms = 1766588400000 - (n - 1) * 86400000
        return [{'TOT_ROW': 600, 'TRD_DT': f'/Date({ms})/', **{f'IDX{k}_VAL1': k + n for k in range(1, len(codes) + 1)}}]
    monkeypatch.setattr(sm, '_grid_page', page)
    g = sm.fetch_grid(2)
    assert calls == [(13, 2, 1), (13, 2, 2)] * 2 and len(g) == 26
    assert g['WI800'] == {'2025-12-25': 14.0, '2025-12-24': 15.0}
    monkeypatch.setattr(sm, '_grid_page', lambda *a: [])
    with pytest.raises(RuntimeError):
        sm.fetch_grid(1)


# ── 새 종목 첫 며칠 ───────────────────────────────────────────────────────────
def _bar(d, px, chg, vol=100, tv=1000):
    return {'stck_bsop_date': d, 'stck_clpr': str(px), 'prdy_vrss': str(chg), 'prdy_vrss_sign': '2',
            'stck_hgpr': str(px + 5), 'stck_lwpr': str(px - 5), 'acml_vol': str(vol), 'acml_tr_pbmn': str(tv)}


CO = {'code': '0012G0', 'name': '다비오', 'market': 'KOSDAQ'}


def test_build_rows_only_missing_days():
    chart = [_bar('20261224', 80, -20), _bar('20261223', 100, 25), _bar('20261222', 75, -5), _bar('20261221', 80, 0, vol=0, tv=0), {}]
    flows = {'2026-12-23': {'frgn_ntby_qty': '-7', 'orgn_ntby_qty': '3', 'pe_fund_shnu_tr_pbmn': '11',
                            'ivtr_shnu_tr_pbmn': '', 'fund_shnu_tr_pbmn': '0', 'frgn_reg_bidp_pbmn': '9', 'frgn_shnu_tr_pbmn': '10'}}
    rows = fn.build_rows(CO, chart, flows, {'2026-12-22'}, 10, '2026-12-23')
    assert [r['base_date'] for r in rows] == ['2026-12-23']        # 있는 날 · 오늘 · 거래 없는 날은 넣지 않는다
    r = rows[0]
    assert (r['price'], r['price_change'], r['price_change_rate'], r['market_cap']) == (100, 25, 33.33, 1000)
    assert (r['foreign_net_buy'], r['institution_net_buy'], r['pef_buy_amt'], r['pension_buy_amt']) == (-7, 3, 11, 0)
    assert r['trust_buy_amt'] is None                              # 빈칸을 0으로 바꾸지 않는다


class Q:
    def __init__(self, rows): self.rows = rows
    def __getattr__(self, _): return lambda *a, **k: self


@pytest.fixture
def fill(monkeypatch):
    w = {'cos': [CO], 'md': [{'stock_code': '0012G0', 'base_date': '2026-12-24', 'listing_shares': 10}],
         'chart': {'0012G0': [_bar('20261223', 100, 25)]}, 'flow_calls': [], 'put': []}
    monkeypatch.setattr(fn, 'get_supabase_client',
                        lambda: type('SB', (), {'table': lambda s, t: Q(w['cos'] if t == 'companies' else w['md'])})())
    monkeypatch.setattr(fn, 'fetch_all_pages', lambda q: list(q.rows))

    class D(dt.date):
        @classmethod
        def today(cls): return cls(2026, 12, 26)
    monkeypatch.setattr(fn, 'date', D)

    def chart(code, s, e):
        if code not in w['chart']:
            raise RuntimeError('응답 없음')
        return w['chart'][code]
    monkeypatch.setattr(fn, 'fetch_chart', chart)
    monkeypatch.setattr(fn, 'listed_on', lambda code, market: w.get('listed', '2026-12-18'))
    monkeypatch.setattr(fe, '_fetch_daily_raw', lambda code, ymd: w['flow_calls'].append((code, ymd)) or {})
    monkeypatch.setattr(utils, 'batch_upsert', lambda sb, t, rows, key, **k: w['put'].append((t, rows, key, k)) or len(rows))
    return w


def test_run_fills_and_never_overwrites(fill):
    assert len(fn.run()) == 1
    t, rows, key, k = fill['put'][0]
    assert (t, key, k['ignore_duplicates'], k['raise_on_error']) == ('market_data', 'stock_code,base_date', True, True)
    assert fill['flow_calls'] == [('0012G0', '20261223')]


def test_run_nothing_missing_writes_nothing(fill):
    fill['md'].append({'stock_code': '0012G0', 'base_date': '2026-12-23', 'listing_shares': 10})
    assert fn.run() == [] and fill['put'] == [] and fill['flow_calls'] == []


def test_run_dry_and_not_collected_yet(fill):
    assert len(fn.run(dry=True)) == 1 and fill['put'] == []
    fill['md'].clear()                       # 평소 수집이 아직 안 된 종목은 기다린다
    assert fn.run() == [] and fill['put'] == []


def test_days_on_another_market_are_not_filled(fill):
    fill['chart']['0012G0'] += [_bar('20261222', 75, -5), _bar('20261221', 80, 1)]
    fill['listed'] = '2026-12-22'            # 그 전날까지는 코넥스에서 거래
    assert [r['base_date'] for r in fn.run()] == ['2026-12-23', '2026-12-22']
    fill['listed'] = '2026-12-24'
    fill['put'].clear()
    assert fn.run() == [] and fill['put'] == []


def test_listed_on_reads_current_market(monkeypatch):
    import managers
    out = {'scts_mket_lstg_dt': '', 'kosdaq_mket_lstg_dt': '20261015'}
    monkeypatch.setattr(managers.kis_auth, 'call_api', lambda **k: {'output': out})
    assert fn.listed_on('250030', 'KOSDAQ') == '2026-10-15'
    with pytest.raises(RuntimeError):
        fn.listed_on('250030', 'KOSPI')


def test_one_failure_does_not_stop_others(fill):
    fill['cos'].insert(0, {'code': '999990', 'name': '실패', 'market': 'KOSPI'})
    fill['md'].append({'stock_code': '999990', 'base_date': '2026-12-24', 'listing_shares': 5})
    assert [r['stock_code'] for r in fn.run()] == ['0012G0']


# ── 시가총액 상위 1,400 ───────────────────────────────────────────────────────
def _line(code, name, group, cap, tail):
    return f'{code:<9}KR7{code}003{name}' + (group + '0' * (tail - 2 - 15) + f'{cap:09d}' + '000000')


def test_parse_master():
    t = 221
    txt = '\n'.join([_line('005935', '삼성전자우', 'ST', 1242070, t), _line('069500', 'KODEX 200', 'EF', 99999, t),
                     _line('330590', '롯데리츠', 'RT', 9680, t), '짧은 줄'])
    assert cu.parse_master(txt, t) == {'005935': 1242070 * 10 ** 8, '330590': 9680 * 10 ** 8}


def test_universe_counts_preferred_shares(monkeypatch):
    m = {f'{i:06d}': (5000 - i) * 10 ** 8 for i in range(2500)}
    monkeypatch.setattr(cu, 'master_caps', lambda: dict(m))
    u = cu.cap_universe({'001399': m['001399'], '001400': m['001400'], '002000': 9 * 10 ** 15, '000001': None})
    assert len(u) == 1400 and '002000' in u and '001399' not in u and '000001' in u    # 우리 값이 있으면 그 값으로


def test_universe_falls_back_to_our_stocks(monkeypatch):
    def boom(): raise RuntimeError('마스터 없음')
    monkeypatch.setattr(cu, 'master_caps', boom)
    assert cu.cap_universe({'A': 3, 'B': 1, 'C': None}) == {'A', 'B'}


# ── 실적 전망 상향 — 판정일 기준 ──────────────────────────────────────────────
def test_consensus_window_follows_judgement_day(monkeypatch):
    import collect_leading as cl
    seen = {}

    class E(Q):
        def gte(self, k, v): seen['from'] = v; return self
        def lte(self, k, v): seen['to'] = v; return self
    rows = [{'stock_code': 'A', 'op_profit_change_pct': 3, 'revenue_change_pct': None},
            {'stock_code': 'B', 'op_profit_change_pct': -1, 'revenue_change_pct': 9},
            {'stock_code': 'C', 'op_profit_change_pct': None, 'revenue_change_pct': 1}]
    monkeypatch.setattr(cl, 'fetch_all_pages', lambda q: list(q.rows))
    got = cl.cons_up_codes(type('SB', (), {'table': lambda s, t: E(rows)})(), '2026-12-24')
    assert got == {'A'} and seen['to'] == '2026-12-24'
    assert seen['from'] == (dt.date(2026, 12, 24) - dt.timedelta(days=cl.CONS_DAYS)).isoformat()
