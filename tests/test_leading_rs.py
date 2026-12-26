# -*- coding: utf-8 -*-
"""종목 상대강도 = 원저자 한국 종목 코드와 같은 식 (2026-12-24) — 코스피 대비 52거래일 맨스필드, 0~100 눈금.

기준값은 원저자 코드의 식을 여기 그대로 옮겨(rolling 52 · scale 12) 계산한다. DB · KIS는 가짜(외부 의존 없음).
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


def test_same_as_original_formula():
    pd = pytest.importorskip('pandas')
    px, ks = wave(90, 50000, .2, 9), wave(90, 5200, .05, 14)
    kospi = dict(zip(dates(90), ks))
    rel = pd.Series(px[::-1]) / pd.Series(ks[::-1])                       # 원본: 과거 → 최근
    raw = float((((rel / rel.rolling(window=52).mean()) - 1) * 100).iloc[-1])
    assert cl.mansfield_rs(bars(px), kospi, T) == (round(100 * (1 / (1 + math.exp(-raw / 12))), 2), round(raw, 2))


def test_moves_with_kospi_is_50_and_70_means_ten_percent_above():
    ks = wave(60, 5200, .1, 7)
    kospi = dict(zip(dates(60), ks))
    assert cl.mansfield_rs(bars([v * 10 for v in ks]), kospi, T) == (50.0, 0.0)
    assert round(12 * math.log(70 / 30), 1) == 10.2


def test_needs_52_days_traded_together():
    kospi = dict(zip(dates(80), [5000.0] * 80))
    assert cl.mansfield_rs(bars([1000.0] * 51), kospi, T) is None         # 새로 상장한 종목
    assert cl.mansfield_rs(bars([1000.0] * 52), kospi, T) == (50.0, 0.0)
    del kospi[dates(80)[5]]                                               # 코스피가 없는 날은 빼고 센다
    assert cl.mansfield_rs(bars([1000.0] * 52), kospi, T) is None
    assert cl.mansfield_rs(bars([1000.0] * 53), kospi, T) == (50.0, 0.0)


def test_official_close_replaces_only_that_day_and_later_bars_ignored():
    kospi = dict(zip(dates(80), [5000.0] * 80))
    day = bars([1300.0] + [1000.0] * 60)                                  # 당일 봉에 시간외 값이 섞였다
    assert cl.mansfield_rs(day, kospi, T, 1000) == (50.0, 0.0)
    later = [{'d': '20261224', 'o': 1, 'h': 1, 'l': 1, 'c': 9999.0}] + day
    assert cl.mansfield_rs(later, dict(kospi, **{'20261224': 5000.0}), T, 1000) == (50.0, 0.0)
    assert cl.mansfield_rs(day[1:], kospi, T, 1000) is None               # 판정일 봉이 없으면 비운다


def test_no_kospi_leaves_rs_empty_but_keeps_sell_facts(monkeypatch, caplog):
    monkeypatch.setattr(cl, '_chart', lambda code, s, e, div: bars([1000.0] * 60))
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
    assert cl.sector_rs_all(NoDb(), series, kospi, T) == {'G1': 50.0}
    monkeypatch.setattr(cl, 'fetch_all_pages', lambda q: [])
    assert cl.sector_rs_all(NoDb(), series, kospi, T) == {'G1': None} and '가' in caplog.text

    def boom(q):
        raise RuntimeError('끊김')
    monkeypatch.setattr(cl, 'fetch_all_pages', boom)                      # 표를 못 읽어도 잡은 멈추지 않는다
    assert cl.sector_rs_all(NoDb(), series, kospi, T) == {'G1': None}


def test_leading_needs_all_three():
    assert cl.is_leading(10, 10, 70.0) and not cl.is_leading(10, 10, 69.99)
    assert not cl.is_leading(11, 1, 99) and not cl.is_leading(1, 11, 99) and not cl.is_leading(None, 1, 99)
    assert cl.is_leading(3, 3, None)                                      # 못 쟀으면 앞의 두 조건만
