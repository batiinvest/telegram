"""collect_kr_monthly — 국내 월 리밸런싱의 시세 표(업종 ETF 26개 + 코스피)를 만드는 곳.

지키려는 것(2026-12-22 원본 엑셀과 맞춘 것):
  · 야후에 없는 옛날 날(2022-01-03처럼 통째로 빠진 날 포함)은 KRX 공식 종가표로 채운다 — 하루만 빠져도 '126거래일 전'이 밀린다.
  · KODEX K콘텐츠 · 신재생에너지액티브는 원본처럼 2025-07-23부터만 쓴다 — 앞 기간이 들어가면 누적 9.33배가 7.31배로 바뀐다.
  · ETF 하나라도 시세를 못 받으면 멈춘다 — 25개로 계산한 Breadth가 조용히 저장되면 안 된다."""
import sys
import types
from datetime import datetime, timezone

import pytest

pd = pytest.importorskip('pandas')

import collect_kr_etf_rs as etf
import collect_kr_monthly as km
import kr_monthly_fill as fill

NAMES = [n for _, n in km.SECTORS]
YF = {n: f'{c}.KS' for c, n in km.SECTORS} | {km.BENCH: '^KS11'}
NIGHT = datetime(2026, 12, 24, 11, 50, tzinfo=timezone.utc)      # 20:50 KST


@pytest.fixture
def yahoo(monkeypatch):
    """가짜 야후(ETF 10,000원 · 코스피 3,000) · 가짜 KRX(ASOF 뒤 코스피 5,000). 반환한 dict로 값을 바꿔 쓴다."""
    idx = pd.bdate_range('2021-12-01', '2026-12-24')
    idx = idx[idx != '2022-01-03']                                # 야후에 통째로 없는 거래일
    close = pd.DataFrame(10000.0, index=idx, columns=list(YF.values()))
    close['^KS11'] = 3000.0
    close.loc['2022-02-14', [c for c in close if c != '^KS11']] = float('nan')
    for c, listed in (('449450.KS', '2023-01-05'), ('445290.KS', '2022-11-15')):
        close.loc[close.index < listed, c] = float('nan')
    state = {'close': close, 'splits': close * 0.0, 'index_down': False, 'holes': None}

    def download(tickers, **kw):
        assert kw['auto_adjust'] is False                         # 원본 엑셀 = 분배금 반영 전 종가
        return pd.concat({'Close': state['close'], 'Stock Splits': state['splits']}, axis=1)[
            [(f, t) for f in ('Close', 'Stock Splits') for t in tickers]]

    def bench(px, kst):
        if state['index_down']:
            raise RuntimeError('KIS 응답 없음')
        need = px.index[(px.index > fill.ASOF) & px[km.BENCH].isna()]
        px.loc[need, km.BENCH] = 5000.0
        return px, len(need)

    def fill_holes(px, codes):
        v = px[list(codes)]
        state['holes'] = [str(d.date()) for d in px.index[(v.isna() & v.ffill().notna()).any(axis=1)]]     # 상장 뒤 빈 날
        return 0

    monkeypatch.setitem(sys.modules, 'yfinance', types.SimpleNamespace(download=download))
    monkeypatch.setattr(etf, 'fill_bench', bench)
    monkeypatch.setattr(etf, 'fill_holes', fill_holes)
    return state


def test_fill_table():
    rows = list(fill.rows())
    days = [d for d, _ in rows]
    assert days == sorted(set(days)) and days[-1] <= fill.ASOF
    assert set(fill.COLS) - {km.BENCH} <= {c for c, _ in km.SECTORS}
    assert all(v > 0 for _, r in rows for v in r.values())


def test_columns_follow_the_original_sheet(yahoo):
    px = km.fetch_prices('2021-12-01', NIGHT)
    assert list(px.columns) == NAMES + [km.BENCH] and len(NAMES) == 26


def test_missing_days_come_from_the_official_table(yahoo):
    px = km.fetch_prices('2021-12-01', NIGHT)
    assert px.loc['2022-01-03', 'KODEX 반도체'] == 40005 and px.loc['2022-01-03', km.BENCH] == 2988.77      # 없던 줄이 생김
    assert px.loc['2022-02-14', 'KODEX 은행'] == dict(fill.rows())['2022-02-14']['091170']                   # 빈 칸
    assert px.loc['2022-02-15', 'KODEX 은행'] == 10000                                                       # 있는 값은 그대로
    assert yahoo['holes'] == []                                    # 표로 다 채워져 KRX에 하루씩 묻지 않는다


def test_two_etfs_start_where_the_original_does(yahoo):
    px = km.fetch_prices('2021-12-01', NIGHT)
    for n in km.SINCE:
        assert px[n].first_valid_index() == pd.Timestamp('2025-07-23')


def test_kospi_after_the_table_is_official(yahoo):
    px = km.fetch_prices('2021-12-01', NIGHT)
    assert list(px.loc['2026-12-22':, km.BENCH]) == [3000, 5000, 5000]


def test_index_down_falls_back_to_yahoo(yahoo):
    yahoo['index_down'] = True
    px = km.fetch_prices('2021-12-01', NIGHT)
    assert list(px.loc['2026-12-22':, km.BENCH]) == [3000, 3000, 3000]


def test_todays_bar_is_dropped_before_the_close(yahoo):
    px = km.fetch_prices('2021-12-01', datetime(2026, 12, 24, 6, 30, tzinfo=timezone.utc))                   # 15:30 KST
    assert str(px.index[-1].date()) == '2026-12-23'


def test_split_rescales_the_table(yahoo):
    yahoo['splits'].loc['2026-12-24', '091160.KS'] = 5.0           # 5대 1 분할 → 야후 옛 종가도 1/5로 온다
    px = km.fetch_prices('2021-12-01', NIGHT)
    assert px.loc['2022-01-03', 'KODEX 반도체'] == 8001 and px.loc['2022-01-03', 'KODEX 은행'] == 7575


def test_one_missing_etf_stops_the_run(yahoo):
    yahoo['close']['140710.KS'] = float('nan')
    with pytest.raises(RuntimeError, match='KODEX 운송'):
        km.fetch_prices('2021-12-01', NIGHT)


def test_monthly_returns():
    """월별 업종 순위 = 월말 종가 대 월말 종가. 상장한 달은 비우고, 마지막 달은 자료 끝날까지."""
    idx = pd.to_datetime(['2026-09-29', '2026-09-30', '2026-10-01', '2026-10-30', '2026-11-02', '2026-11-30', '2026-12-01'])
    px = pd.DataFrame({'가': [90, 100, 500, 110, 1, 99, 198], '나': [None, None, None, 50, 60, 55, 44]}, index=idx, dtype=float)
    m = km.monthly_returns(px)
    assert m['n'] == ['가', '나'] and m['m'] == ['2026-10', '2026-11', '2026-12']
    assert m['r'] == [[0.1, None], [-0.1, 0.1], [1.0, -0.2]]
