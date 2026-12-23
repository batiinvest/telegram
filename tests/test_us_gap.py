"""us_gap — 야후 일봉에서 통째로 빠진 미국 거래일 채우기 + 그것을 쓰는 곳.

지키려는 것(2026-12-24 아침 사고: 12-22 종가가 전 종목 null → 12-21 다음이 12-23):
  · 빠진 날을 야후의 '직전 거래일 종가'로 채우고, 수정 종가 표에는 그 뒤 배당 · 분할을 맞춰 넣는다.
  · 지어내지 않는다 — 휴장일 · 마지막 날 · 상장 전 · 미국 밖 종목은 건드리지 않고, 못 믿을 값은 버리고 알린다.
  · 이미 저장된 종가를 빈 값으로 덮어쓰지 않는다."""
import datetime as dt
import sys
import types

import pytest

pd = pytest.importorskip('pandas')
np = pytest.importorskip('numpy')

import us_calendar
import us_gap

D = dt.date
HOLE = D(2026, 12, 22)
# 실제 값(야후, 배당 전 종가)
SPY = {'2026-12-17': 719.14, '2026-12-18': 727.39, '2026-12-21': 731.48, '2026-12-22': 728.70, '2026-12-23': 734.44}


class Yahoo:
    """차트 API 흉내 — truth: {티커: {날짜: 종가}} · div: {(티커, 날짜): 배당}. null_days의 봉은 비어 있다."""

    def __init__(self, truth, div=None, null_days=(), stale=(), fail=()):
        self.truth, self.div, self.null, self.stale, self.fail, self.calls = truth, div or {}, set(null_days), set(stale), set(fail), []

    def adj(self, t, day):
        f = 1.0
        for (x, d), v in self.div.items():
            if x == t and d > day:
                f *= 1 - v / self.truth[t][max(k for k in self.truth[t] if k < d)]
        return self.truth[t][day] * f

    def get(self, url, params=None, timeout=None):
        t = url.rsplit('/', 1)[1].replace('%5E', '^')
        day = dt.datetime.fromtimestamp(params['period1'], us_calendar.NY).date().isoformat()
        self.calls.append((t, day))
        if t in self.fail:
            raise OSError('끊김')
        px = self.truth[t]
        before = [k for k in sorted(px) if k < day and (k not in self.null or t not in self.stale)]
        has = day in px and day not in self.null
        ev = {'dividends': {'1': {'amount': self.div[(t, day)], 'date': 1}}} if (t, day) in self.div else None
        body = {'chart': {'result': [{
            'meta': {'chartPreviousClose': round(px[before[-1]], 3)},
            'indicators': {'quote': [{'close': [px[day]]} if has else {}], 'adjclose': [{'adjclose': [self.adj(t, day)]}] if has else [{}]},
            **({'events': ev} if ev else {})}]}}
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)


def frame(y, drop=(), adjusted=True, cols=None):
    cols = cols or list(y.truth)
    days = sorted({k for t in cols for k in y.truth[t]})
    f = pd.DataFrame({t: [(y.adj(t, d) if adjusted else y.truth[t][d]) if d in y.truth[t] else np.nan for d in days] for t in cols},
                     index=pd.to_datetime(days))
    return f.drop(index=pd.to_datetime(list(drop)))


def many(n=5, days=None, seed=3):
    """n종목 · 12월 거래일 종가(서로 다른 값)."""
    days = days or [d.date().isoformat() for d in pd.bdate_range('2026-12-01', '2026-12-23')]
    rng = np.random.default_rng(seed)
    return {f'T{i}': dict(zip(days, (100 + i * 10) * np.exp(np.cumsum(rng.normal(0, .01, len(days)))))) for i in range(n)}


# ── 채우기 ────────────────────────────────────────────────────────────

def test_fills_missing_day_with_official_close():
    truth = {'SPY': SPY, **{k: v for k, v in many().items()}}
    y = Yahoo(truth, null_days=['2026-12-22'])
    f = frame(y, drop=['2026-12-22'])
    out = us_gap.fill(f, http=y)
    assert list(out.index) == sorted(out.index) and pd.Timestamp(HOLE) in out.index
    assert out.loc['2026-12-22', 'SPY'] == pytest.approx(728.70)
    pd.testing.assert_frame_equal(out, frame(y), check_freq=False, atol=6e-4, rtol=0)
    assert pd.Timestamp(HOLE) not in f.index                     # 받은 표는 바꾸지 않는다
    assert {c[1] for c in y.calls} == {'2026-12-23'}             # '다음 거래일부터' 한 번씩만 묻는다


def test_no_hole_means_no_request():
    y = Yahoo(many())
    f = frame(y)
    assert us_gap.fill(f, http=y) is f and y.calls == []


def test_row_exists_but_empty():
    """날짜 줄은 있는데 값만 빈 경우(미국 월간 · AI 하드웨어) — 다른 나라 값은 그대로."""
    y = Yahoo(many(), null_days=['2026-12-22'])
    f = frame(y)
    f['7203.T'] = np.arange(len(f), dtype=float) + 3000
    f.loc['2026-12-21', '7203.T'] = np.nan
    f.loc['2026-12-22', list(y.truth)] = np.nan
    out = us_gap.fill(f, http=y)
    assert out[list(y.truth)].notna().all().all()
    assert np.isnan(out.loc['2026-12-21', '7203.T']) and out.loc['2026-12-22', '7203.T'] == f.loc['2026-12-22', '7203.T']


@pytest.mark.parametrize('exday', ['2026-12-21', '2026-12-22', '2026-12-23'])
def test_dividend_next_to_the_hole(exday):
    """배당락이 빠진 날의 앞 · 그날 · 다음 날 어디에 있어도 야후가 나중에 채울 수정 종가와 같다."""
    y = Yahoo(many(), div={('T1', exday): 1.2, ('T3', exday): 0.4}, null_days=['2026-12-22'])
    out = us_gap.fill(frame(y, drop=['2026-12-22']), http=y)
    pd.testing.assert_frame_equal(out, frame(y), check_freq=False, atol=6e-4, rtol=0)


def test_two_days_in_a_row_with_dividends():
    y = Yahoo(many(), div={('T0', '2026-12-22'): 0.9, ('T2', '2026-12-23'): 0.7}, null_days=['2026-12-21', '2026-12-22'])
    out = us_gap.fill(frame(y, drop=['2026-12-21', '2026-12-22']), http=y)
    pd.testing.assert_frame_equal(out, frame(y), check_freq=False, atol=2e-3, rtol=0)


def test_plain_close_ignores_dividends():
    y = Yahoo(many(), div={('T1', '2026-12-23'): 1.2}, null_days=['2026-12-22'])
    out = us_gap.fill(frame(y, drop=['2026-12-22'], adjusted=False), adjusted=False, http=y)
    pd.testing.assert_frame_equal(out, frame(y, adjusted=False), check_freq=False, atol=6e-4, rtol=0)


# ── 건드리지 않는 것 ──────────────────────────────────────────────────

def test_holiday_weekend_last_day_and_unlisted_are_not_holes():
    days = [d.date().isoformat() for d in pd.bdate_range('2026-11-16', '2026-12-08') if us_calendar.is_trading_day(d.date())]
    f = frame(Yahoo(many(days=days)))                            # 11-26 추수감사절이 끼어 있다
    f['NEW'] = np.nan
    f.loc[f.index[-3]:, 'NEW'] = 50.0                            # 사흘 전 상장
    f['LATE'] = 20.0
    f.loc[f.index[-1], 'LATE'] = np.nan                          # 야후가 늦은 마지막 날
    f['GONE'] = 30.0
    f.loc[f.index[-4]:, 'GONE'] = np.nan                         # 거래가 끝난 종목
    assert us_gap.find_holes(f) == {}


def test_only_recent_sessions():
    days = [d.date().isoformat() for d in pd.bdate_range('2026-11-02', '2026-12-23')]
    f = frame(Yahoo(many(days=days)), drop=['2026-11-10', '2026-12-15'])
    assert list(us_gap.find_holes(f)) == [D(2026, 12, 15)]


def test_next_session_skips_weekend_and_holiday():
    assert us_gap.next_session(D(2026, 12, 24)) == D(2026, 12, 28)      # 성탄절 · 주말
    assert us_gap.next_session(D(2026, 12, 22)) == D(2026, 12, 23)


def test_skip_known_days():
    y = Yahoo(many(), null_days=['2026-12-22'])
    f = frame(y, drop=['2026-12-22'])
    assert us_gap.fill(f, skip=['2026-12-22'], http=y) is f and y.calls == []


# ── 못 믿을 값 · 알림 ────────────────────────────────────────────────

@pytest.fixture
def failed(monkeypatch):
    out = []
    monkeypatch.setitem(sys.modules, 'job_infra', types.SimpleNamespace(mark_failed=out.append))
    return out


def test_yahoo_returns_older_close_is_rejected(failed):
    """야후가 그날을 아예 몰라 그 전날 종가를 주면(임시 휴장도 같다) 채우지 않고 알린다."""
    t = many()
    y = Yahoo(t, null_days=['2026-12-22'], stale=list(t))
    out = us_gap.fill(frame(y, drop=['2026-12-22']), http=y)
    assert pd.Timestamp(HOLE) not in out.index
    assert len(failed) == 1 and '2026-12-22' in failed[0] and 'SPECIAL_CLOSURES' in failed[0]


def test_one_unchanged_price_is_kept_among_many(failed):
    t = many()
    t['T2']['2026-12-22'] = t['T2']['2026-12-21']                # 정말로 값이 안 변한 종목
    y = Yahoo(t, null_days=['2026-12-22'])
    out = us_gap.fill(frame(y, drop=['2026-12-22']), http=y)
    assert out.loc['2026-12-22'].notna().all() and failed == []


def test_unit_mismatch_is_rejected(failed):
    t = many()
    y = Yahoo(t, null_days=['2026-12-22'])
    f = frame(y, drop=['2026-12-22'])
    f['T4'] = f['T4'] / 3                                        # 분할 단위가 다른 표
    out = us_gap.fill(f, http=y)
    assert np.isnan(out.loc['2026-12-22', 'T4']) and out.loc['2026-12-22', 'T0'] > 0
    assert failed == []                                          # 5종목 중 하나(20%)는 알리지 않는다


def test_network_down_stops_early_and_alerts(failed):
    t = many(20)
    y = Yahoo(t, null_days=['2026-12-22'], fail=list(t))
    f = frame(y, drop=['2026-12-22'])
    out = us_gap.fill(f, http=y)
    assert len(y.calls) == us_gap.GIVE_UP and len(out) == len(f) and len(failed) == 1
    us_gap.fill(f, http=Yahoo(t, null_days=['2026-12-22'], fail=list(t)), alert=False)
    assert len(failed) == 1


# ── 쓰는 곳 ───────────────────────────────────────────────────────────

def _fake_yf(monkeypatch, close):
    monkeypatch.setitem(sys.modules, 'yfinance', types.SimpleNamespace(
        download=lambda *a, **k: pd.concat({'Close': close}, axis=1)))


NOW = dt.datetime(2026, 12, 23, 22, 25, tzinfo=dt.timezone.utc)      # 한국 12-24 07:25


@pytest.mark.parametrize('mod,names', [
    ('collect_us_52w', 'ALL_TICKERS'), ('collect_us_etf_rs', None), ('collect_us_monthly', 'ETFS'), ('collect_us_inverse', 'REQUIRED')])
def test_collectors_get_the_day_back(monkeypatch, mod, names):
    m = pytest.importorskip(mod)
    cols = list(dict.fromkeys(getattr(m, names) if names else [m.BENCH] + m.ETFS))
    y = Yahoo({c: v for c, v in zip(cols, many(len(cols)).values())}, null_days=['2026-12-22'])
    _fake_yf(monkeypatch, frame(y, drop=['2026-12-22']))
    monkeypatch.setattr(us_gap, '_session', lambda: y)
    px = m.fetch_prices(now_utc=NOW)
    assert px.index[-2:].strftime('%m-%d').tolist() == ['12-22', '12-23']
    assert px.loc['2026-12-22'].notna().all()


def test_ai_hw_fills_only_us(monkeypatch):
    m = pytest.importorskip('collect_ai_hw')
    cols = [t for _, t, _ in m.STOCKS]
    y = Yahoo({c: v for c, v in zip(cols, many(len(cols)).values())}, null_days=['2026-12-22'])
    f = frame(y)
    f.loc['2026-12-22', [c for c in cols if '.' not in c]] = np.nan
    f.loc['2026-12-21', [c for c in cols if c.endswith('.T')]] = np.nan     # 일본 휴장일로 치고
    _fake_yf(monkeypatch, f)
    monkeypatch.setattr(us_gap, '_session', lambda: y)
    px = m.fetch_prices(now_utc=NOW)
    names = {t: n for n, t, _ in m.STOCKS}
    assert px.loc['2026-12-22'].notna().all()
    assert px.loc['2026-12-21', [names[c] for c in cols if c.endswith('.T')]].isna().all()
    assert all('.' not in t for t, _ in y.calls)


def test_us_index_keeps_stored_values(monkeypatch):
    cui = pytest.importorskip('collect_us_index')
    row = {'base_date': '2026-12-22', **{c: None for c in cui.SYMS}, 'vix': 17.4}
    have = {'2026-12-22': {'base_date': '2026-12-22', **{c: 1.0 for c in cui.SYMS}}}
    kept = cui.keep_stored([row], have)[0]
    assert kept['spx'] == 1.0 and kept['vix'] == 17.4            # 빈 칸만 저장값, 새 값은 새 값
    assert cui.keep_stored([row], {})[0]['spx'] is None


def test_us_etf_change_is_one_day_again(monkeypatch):
    m = pytest.importorskip('collect_us_etf')
    y = Yahoo({'SPY': SPY, **many(4)}, null_days=['2026-12-22'])
    f = us_gap.fill(frame(y, drop=['2026-12-22']), http=y)
    ch = m.daily_changes(f['SPY'])
    assert ch['2026-12-22'] == (728.7, pytest.approx(-0.3801, abs=1e-3))
    assert ch['2026-12-23'][1] == pytest.approx(0.7877, abs=1e-3)        # 빠진 채면 12-21 대비 +0.40
