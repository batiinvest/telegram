# -*- coding: utf-8 -*-
"""종목 상대강도 = 원저자 한국 종목 코드와 같은 식 (2026-12-24) — 코스피와 견준 힘의 60 · 120 · 250거래일 평균, 0~100 눈금.
12-27에 원저자의 새 판(2026-08)으로 바꿨다 — 원본 10-28 · 12-23 목록과 종목 수 · 순서까지 같은 식은 이쪽이다.

기준값은 원저자 코드의 식을 여기 그대로 옮겨(ln · rolling 60/120/250 · scale 12) 계산한다. DB · KIS는 가짜(외부 의존 없음).
"""
import datetime as dt
import math

import pytest

import collect_leading as cl

T = '2026-12-23'


def dates(n):
    """T부터 거꾸로 평일 n일 — 최근 → 과거."""
    d, out = dt.date.fromisoformat(T), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime('%Y%m%d'))
        d -= dt.timedelta(days=1)
    return out


def bars(closes):
    return [{'d': d, 'o': c, 'h': c, 'l': c, 'c': c} for d, c in zip(dates(len(closes)), closes)]


def wave(n, base, amp, k):
    return [base * (1 + amp * math.sin(i / k)) for i in range(n)]


def closes_of(closes):
    return dict(zip(dates(len(closes)), closes))


def original(px, ks):
    """원본(2026-08 판) 식 그대로 — 과거 → 최근 판다스 시리즈로"""
    pd = pytest.importorskip('pandas')
    rel = (pd.Series(px[::-1]) / pd.Series(ks[::-1])).map(math.log)
    vals = []
    for win in (60, 120, 250):
        if len(rel) >= win:
            vals.append(round(float(((rel - rel.rolling(window=win, min_periods=win).mean()) * 100).iloc[-1]), 2))
    raw = round(sum(vals) / len(vals), 2)
    return round(100 * (1 / (1 + math.exp(-raw / 12))), 2), raw


@pytest.mark.parametrize('n', [300, 251, 250, 249, 130, 119, 63])          # 짧으면 잴 수 있는 기간만 평균한다
def test_same_as_original_formula(n):
    px, ks = wave(n, 50000, .2, 9), wave(n, 5200, .05, 14)
    assert cl.stock_rs(closes_of(px), closes_of(ks), T) == original(px, ks)


def test_moves_with_kospi_is_50():
    ks = wave(260, 5200, .1, 7)
    assert cl.stock_rs(closes_of([v * 10 for v in ks]), closes_of(ks), T) == (50.0, 0.0)
    assert round(12 * math.log(70 / 30), 1) == 10.2


def test_needs_63_days_traded_together():
    kospi = closes_of([5000.0] * 80)
    assert cl.stock_rs(closes_of([1000.0] * 62), kospi, T) is None         # 새로 상장한 종목
    assert cl.stock_rs(closes_of([1000.0] * 63), kospi, T) == (50.0, 0.0)
    del kospi[dates(80)[5]]                                                # 코스피가 없는 날은 빼고 센다
    assert cl.stock_rs(closes_of([1000.0] * 63), kospi, T) is None
    assert cl.stock_rs(closes_of([1000.0] * 64), kospi, T) == (50.0, 0.0)


def test_official_close_replaces_only_that_day_and_later_days_ignored():
    kospi = closes_of([5000.0] * 80)
    px = closes_of([1300.0] + [1000.0] * 70)                               # 당일 값에 시간외가 섞였다
    assert cl.stock_rs(px, kospi, T, 1000) == (50.0, 0.0)
    assert cl.stock_rs(dict(px, **{'20261224': 9999.0}), dict(kospi, **{'20261224': 5000.0}), T, 1000) == (50.0, 0.0)
    del px[dates(1)[0]]
    assert cl.stock_rs(px, kospi, T, 1000) is None                         # 판정일 값이 없으면 비운다


def test_no_kospi_leaves_rs_empty_but_keeps_sell_facts(monkeypatch, caplog):
    monkeypatch.setattr(cl, '_chart', lambda code, s, e, div: bars([1000.0] * 70))
    rs, sell = cl.rs_and_sell(['000001'], {'000001': 1000}, T, None, {})
    assert rs == {} and '000001' in sell and '코스피' in caplog.text
    rs, _ = cl.rs_and_sell(['000001'], {'000001': 1000}, T, None, dict(zip(dates(80), [5000.0] * 80)))
    assert rs == {'000001': (50.0, 0.0)}


def test_kospi_falls_back_to_saved_table(monkeypatch):
    import collect_fear_greed as fg
    monkeypatch.setattr(cl, 'fetch_all_pages', lambda q: [{'base_date': '2026-12-22', 'kospi': '5173.41'},
                                                          {'base_date': T, 'kospi': '5223.44'}])

    class Q:
        def __getattr__(self, _):
            return lambda *a, **k: self
    monkeypatch.setattr(fg, '_fetch_index', lambda *a: {})
    assert cl.kospi_closes(Q(), '20260901', T) == {'20261222': 5173.41, '20261223': 5223.44}
    monkeypatch.setattr(fg, '_fetch_index', lambda *a: {T: 1.0})
    assert cl.kospi_closes(Q(), '20260901', T) == {'20261223': 1.0}


# ── 업종 상대강도 (12-26) — 같은 식, 평균만 126거래일 ─────────────────────────
def iso(d):
    return f'{d[:4]}-{d[4:6]}-{d[6:]}'


class NoDb:
    def __getattr__(self, _):
        return lambda *a, **k: self


def test_sector_rs_same_as_original_formula():
    pd = pytest.importorskip('pandas')
    px, ks = wave(140, 30000, .2, 9), wave(140, 5200, .05, 14)
    kospi = dict(zip(dates(140), ks))
    rel = pd.Series(px[::-1]) / pd.Series(ks[::-1])
    raw = float((((rel / rel.rolling(window=126).mean()) - 1) * 100).iloc[-1])
    assert cl.sector_rs({iso(d): v for d, v in zip(dates(140), px)}, kospi) == round(100 / (1 + math.exp(-raw / 12)), 2)


def test_sector_rs_fills_short_six_months_from_saved_index(monkeypatch, caplog):
    """6개월 지수가 118일뿐인 때에도 쌓아 둔 표로 126일을 채운다. 겹치는 날은 방금 받은 값."""
    ds = [iso(d) for d in dates(130)]
    kospi = dict(zip(dates(130), [5000.0] * 130))
    series = {'G1': ('가', [(d, 100.0) for d in reversed(ds[:118])])}
    monkeypatch.setattr(cl, 'fetch_all_pages', lambda q: [
        {'mid_code': 'G1', 'base_date': d, 'close_idx': '100' if i >= 118 else '1'} for i, d in enumerate(ds)])
    assert cl.sector_rs_all(cl.join_series(NoDb(), series, T), kospi) == {'G1': 50.0}
    monkeypatch.setattr(cl, 'fetch_all_pages', lambda q: [])
    assert cl.sector_rs_all(cl.join_series(NoDb(), series, T), kospi) == {'G1': None} and '가' in caplog.text

    def boom(q):
        raise RuntimeError('끊김')
    monkeypatch.setattr(cl, 'fetch_all_pages', boom)                      # 표를 못 읽어도 잡은 멈추지 않는다
    assert cl.sector_rs_all(cl.join_series(NoDb(), series, T), kospi) == {'G1': None}


def test_leading_needs_all_three():
    assert cl.is_leading(10, 10, 70.0) and not cl.is_leading(10, 10, 69.99)
    assert not cl.is_leading(11, 1, 99) and not cl.is_leading(1, 11, 99) and not cl.is_leading(None, 1, 99)
    assert cl.is_leading(3, 3, None)                                      # 못 쟀으면 앞의 두 조건만
