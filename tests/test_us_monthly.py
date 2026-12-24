"""collect_us_monthly — 월별 업종 순위(payload.monthly).

지키려는 것(2026-12-24 원본 「미국_ETF_월간주도업종」과 맞춘 것):
  · 2026-10까지는 옛 57개로 매긴 순위를 그대로 두고(us_monthly_hist), 2026-11부터 새 53개로 매긴다 — 섞이면 지난달 순위가 바뀐다.
  · 순위에만 쓰는 XLC · XLV · XLY가 전략 계산(Breadth · 신호)에 들어가지 않는다."""
import pytest

pd = pytest.importorskip('pandas')
np = pytest.importorskip('numpy')

import collect_us_monthly as um
import us_monthly_hist as hist


def test_hist_table():
    """옛 순위표 — 2020-12 ~ 2026-10, 빠진 달 없이. SEA는 2022-01 상장이라 2022-02부터."""
    rows = dict(hist.rows())
    assert list(rows) == [p.strftime('%Y-%m') for p in pd.period_range('2020-12', hist.ASOF, freq='M')] and hist.ASOF == '2026-10'
    assert len(hist.COLS) == len(set(hist.COLS)) == 57
    blank = {(ym, c) for ym, v in rows.items() for c, x in zip(hist.COLS, v) if x is None}
    assert blank == {(ym, 'SEA') for ym in rows if ym <= '2022-01'}


def test_monthly_returns():
    idx = pd.to_datetime(['2026-09-30', '2026-10-30', '2026-11-02', '2026-11-30', '2026-12-23'])
    px = pd.DataFrame(100.0, index=idx, columns=um.ETFS + um.RANK_EXTRA)
    px['XLC'] = [100, 100, 500, 110, 99]
    px['XLV'] = np.nan                                     # 그날 못 받은 ETF는 순위에서만 빠진다
    m = um.monthly_returns(px)
    assert len(um.RANK_ETFS) == len(set(um.RANK_ETFS)) == 53 and not {'SPY', 'QQQ'} & set(m['n'])
    assert m['m'][-3:] == ['2026-10', '2026-11', '2026-12'] and m['old'] == '2026-10'
    col = {n: [r[i] for r in m['r'][-3:]] for i, n in enumerate(m['n'])}
    assert col['XLC'][1:] == [0.1, -0.1] and col['XLC'][0] == dict(zip(hist.COLS, dict(hist.rows())['2026-10']))['XLC']
    assert col['XLK'][0] is not None and col['XLK'][1:] == [None, None]     # 옛 목록에만
    assert col['IYW'] == [None, 0.0, 0.0]                                   # 새 목록에만
    assert col['XLV'][1:] == [None, None]


def test_rank_only_etfs_stay_out_of_strategy():
    idx = pd.bdate_range('2025-01-02', '2026-12-23')
    rng = np.random.default_rng(7)
    px = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, .01, (len(idx), len(um.ETFS))), axis=0)), index=idx, columns=um.ETFS)
    a = um.compute(px)
    b = um.compute(px.assign(XLC=1.0, XLV=1e6, XLY=np.nan))
    assert a == b and a['n_etf'] == 52
