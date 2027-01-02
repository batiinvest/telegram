"""시장 점검 네 가지 → market_snapshot(kind='mcheck')

[원본] 낱개 코드 다섯 — 티커가 정해져 있거나 지수를 보는 것만 자동으로 돌린다. 식 · 기준 숫자는 원본 그대로.
  heat   과열도 0~10 — HYG/IEF · HYG/LQD · RSP/SPY · SPY와 QQQ의 200일선 이격을 1년 표준점수로 바꿔 1.2 · 1.0 · 0.8 · 0.8 · 0.8로 섞고 10일 평균.
         SPY가 200일선 위이고 그 선이 20일 전보다 높으면 바닥 2.5. 기준선 7.5 · 2.0. 충격 = VIX 사흘 +30% 이상 또는 HYG/LQD 닷새 −2% 이하.
         야후가 미국 휴장일에 VIX만 있는 줄을 주면 이동평균이 1년 남짓 끊겨 0.0이 된다. 원본이 그렇다 — 그 줄을 빼지 말 것(12-30 사용자 결정).
  cop    코포크(월) — 느린 것 (14달 + 11달 수익률)의 지수평균 10, 빠른 것 (4달 + 6달)의 3달 평균. 지수 넷.
         RSI · 스토캐스틱 창은 느린 것 14 · 14, 빠른 것 3 · 6. 원본은 월말 줄에 '오늘' 줄을 한 번 더 넣어 이번 달이 두 줄이 된다. 그대로 둔다.
  mfg    월간 심리 — S&P500 · 나스닥의 125달 평균 이격 · RSI(10) · 10년−5년 금리 · VIX(거꾸로) · HYG/IEF를 0~1로 늘여 20%씩, 그 MACD(6·19·6).
         0~1로 늘이는 기준이 받은 기간 전체의 최저 · 최고라 새 달이 들어오면 지난 값도 조금 바뀐다.
  semi   반도체 41종목의 힘 — 20 · 60 · 200일선 위 비율과 60일 수익 플러스 비율을 20 · 35 · 25 · 20으로 섞은 점수(5일 평균)와 단계.
         원본이 내는 것을 모두 싣는다 — 기간별 오름 · 내림 수, 현재값 12줄, 그림 다섯(받은 3년 전부), 최근 30거래일 표(01-02).
  floor  바닥 확인 셋 — ① 열흘 평균 '오른 종목 비율'이 0.4 아래에서 0.615 위로 ② VIX 20 아래 ③ 하이일드 스프레드 3.5 아래.
         선행 PER은 원본처럼 화면에서 손으로 넣는다. 원본의 창(어제까지 60일)은 코랩 시계가 뉴욕보다 빨라 한국 저녁에 돌리면 마지막 장까지 들어간다 → 마지막 장까지 60일로 둔다.

[시세] 야후 일봉. 마지막으로 끝난 미국 장까지만 쓴다(한국 · 일본의 그다음 날 장중 값이 섞이지 않게).

실행: python3 collect_market_check.py [--dry] [--dump 경로]
"""
import argparse
import json
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'mcheck', 4
HEAT = ['SPY', 'QQQ', 'RSP', '^VIX', 'HYG', 'IEF', 'LQD']
HEAT_W = {'risk': 1.2, 'credit': 1.0, 'style': .8, 'spy': .8, 'qqq': .8}
MFG = ['^GSPC', '^IXIC', '^VIX', '^TNX', '^FVX', 'HYG', 'IEF']
COP = [('^KS11', '코스피'), ('^KQ11', '코스닥'), ('^GSPC', 'S&P500'), ('^IXIC', '나스닥')]
SEMI = [('NVDA', '엔비디아'), ('AVGO', '브로드컴'), ('AMD', 'AMD'), ('TSM', 'TSMC'), ('ASML', 'ASML'), ('MU', '마이크론'), ('ARM', 'ARM'), ('QCOM', '퀄컴'),
        ('MRVL', '마벨'), ('LRCX', '램리서치'), ('AMAT', '어플라이드'), ('KLAC', 'KLA'), ('CDNS', '케이던스'), ('SNPS', '시놉시스'), ('ANET', '아리스타'),
        ('TXN', '텍사스인스트루먼트'), ('ON', '온세미'), ('DELL', '델'), ('SNDK', '샌디스크'), ('INTC', '인텔'), ('AMKR', '앰코'), ('WDC', '웨스턴디지털'),
        ('STX', '씨게이트'), ('LITE', '루멘텀'), ('GLW', '코닝'), ('ALAB', '아스테라랩스'), ('005930.KS', '삼성전자'), ('000660.KS', 'SK하이닉스'),
        ('009150.KS', '삼성전기'), ('8035.T', '도쿄일렉트론'), ('6857.T', '어드반테스트'), ('6146.T', '디스코'), ('6920.T', '레이저텍'), ('7735.T', '스크린'),
        ('6526.T', '소시오넥스트'), ('6981.T', '무라타'), ('285A.T', '키옥시아'), ('UMC', 'UMC'), ('ASX', 'ASE'), ('HIMX', '하이맥스'), ('SIMO', '실리콘모션')]
SEMI_TABLE, MONTHS_FROM = 30, '2000-01'


def _r(v, nd=2):
    return None if v is None or v != v else round(float(v), nd)


def _list(s, nd=2):
    return [_r(v, nd) for v in s]


# ── 과열도 ───────────────────────────────────────────────────────────────
def heat(px) -> dict:
    """px: 배당 반영 종가(HEAT 일곱). 2015년부터 — 일곱 가운데 하나라도 값이 있는 날은 모두 한 줄이다(휴장일의 VIX만 있는 줄도).

    gap: 지금 값을 못 내게 만든 빈 줄의 날짜. 화면이 '식어서 0'과 '셈하지 못해 0'을 갈라 적는 데 쓴다.
    """
    import numpy as np
    import pandas as pd

    if px[HEAT].notna().sum().min() < 252:
        raise RuntimeError('일곱 가운데 받지 못한 시세가 있습니다')
    z = lambda s: (s - s.rolling(252).mean()) / s.rolling(252).std(ddof=0)
    norm = lambda s, lo, hi: ((s - lo) / (hi - lo)).clip(0, 1)
    ext = lambda s: s / s.rolling(200).mean() - 1
    c = pd.DataFrame({
        'risk': norm(z(px['HYG'] / px['IEF']), 0, 2), 'credit': norm(z(px['HYG'] / px['LQD']), 0, 2),
        'style': ((0 - z(px['RSP'] / px['SPY'])) / 2).clip(0, 1),
        'spy': norm(z(ext(px['SPY'])), .5, 2), 'qqq': norm(z(ext(px['QQQ'])), .5, 2)})
    w = pd.Series(HEAT_W)
    have = c.notna().astype(float)
    den = (have * w).sum(axis=1)
    raw = ((c * w).sum(axis=1) / den).where(den > 0)
    level = (raw * 10).rolling(10).mean()
    ma = px['SPY'].rolling(200).mean()
    slope = ma.diff(20)
    trend = (px['SPY'] > ma) & (slope > 0)
    final = pd.concat([level, pd.Series(np.where(trend, 2.5, 0.), index=px.index)], axis=1).max(axis=1)
    chg = lambda s, n: s.ffill().pct_change(n, fill_method=None)                  # 판다스 기본값(빈 날은 앞날 값)과 같다
    vix3, cr5 = chg(px['^VIX'], 3), chg(px['HYG'] / px['LQD'], 5)
    shock = (vix3 >= .30) | (cr5 <= -.02)
    day = lambda ix: [d.strftime('%Y-%m-%d') for d in ix]
    first = lambda t: _list(px[t] / px[t].dropna().iloc[0] * 100, 1)
    cut = c.iloc[-1].isna().any() or level.isna().iloc[-1] or slope.isna().iloc[-1]
    late = px[HEAT].iloc[-(200 + 252 + 10):]
    return {'d': day(px.index), 'heat': _list(final), 'spy': first('SPY'), 'qqq': first('QQQ'), 'shock': day(shock.index[shock]),
            'gap': day(late.index[late.isna().any(axis=1)]) if cut else [], 'trend': bool(trend.iloc[-1]), 'on': bool(shock.iloc[-1]),
            'last': float(final.iloc[-1]), 'parts': {k: _r(v * 10, 1) for k, v in c.iloc[-1].items()}, 'raw': _r(level.iloc[-1]), 'vix3': _r(vix3.iloc[-1] * 100, 1), 'cr5': _r(cr5.iloc[-1] * 100)}


# ── 코포크 ───────────────────────────────────────────────────────────────
def _side(cop, n_rsi, n_sto, spans):
    """코포크를 다시 RSI · 스토캐스틱 · MACD로."""
    d = cop.diff()
    up, dn = d.where(d > 0, 0).rolling(n_rsi).mean(), (-d.where(d < 0, 0)).rolling(n_rsi).mean()
    lo, hi = cop.rolling(n_sto).min(), cop.rolling(n_sto).max()
    a, b, s = spans
    macd = cop.ewm(span=a).mean() - cop.ewm(span=b).mean()
    return 100 - 100 / (1 + up / dn), 100 * (cop - lo) / (hi - lo), macd - macd.ewm(span=s).mean()


def coppock(close) -> dict:
    """close: 한 지수의 일별 종가(2000년~) → 느린 것 · 빠른 것."""
    s = close.dropna()
    x = s.resample('ME').last()
    x.loc[s.index[-1]] = s.iloc[-1]                            # 원본: '오늘' 줄을 하나 더
    x = x.sort_index()
    keep = (x.index >= MONTHS_FROM) & (x.index == x.index.to_period('M').to_timestamp('M'))      # 화면에는 달마다 한 점
    out = {'to': s.index[-1].strftime('%Y-%m-%d')}              # 원본이 찍는 '가장 최신 데이터 날짜'
    for k, wins in (('slow', (14, 14, (12, 26, 9))), ('fast', (3, 6, (6, 12, 6)))):
        if k == 'slow':
            cop = (x.pct_change(14) * 100 + x.pct_change(11) * 100).ewm(span=10, adjust=False).mean()
        else:
            cop = (x.pct_change(4) * 100 + x.pct_change(6) * 100).rolling(3).mean()
        rsi, sto, osc = _side(cop, *wins)
        out[k] = {'m': [d.strftime('%Y-%m') for d in x.index[keep]], 'px': _list(x[keep], 1), 'cop': _list(cop[keep]),
                  'rsi': _list(rsi[keep], 1), 'sto': _list(sto[keep], 1), 'osc': _list(osc[keep])}
    return out


# ── 월간 심리 ─────────────────────────────────────────────────────────────
def monthly_mood(px) -> dict:
    """px: MFG 일곱의 일별 종가(배당 반영)."""
    d = px[MFG].dropna()
    m = d.resample('ME').ffill()
    m['ra'] = m['HYG'] / m['IEF']
    scale = lambda s: (s - s.min()) / (s.max() - s.min())
    out = {}
    for t, k in (('^GSPC', 'spx'), ('^IXIC', 'ndx')):
        p = m[t]
        ma = p.rolling(125).mean()
        dl = p.diff()
        rsi = 100 - 100 / (1 + dl.where(dl > 0, 0).rolling(10).mean() / (-dl.where(dl < 0, 0)).rolling(10).mean())
        f = (scale((p - ma) / ma * 100) + scale(m['ra']) + (1 - scale(m['^VIX'])) + scale(m['^TNX'] - m['^FVX']) + scale(rsi)) * .2
        macd = f.ewm(span=6, adjust=False).mean() - f.ewm(span=19, adjust=False).mean()
        osc = macd - macd.ewm(span=6, adjust=False).mean()
        ok = f.notna()
        out[k] = {'m': [x.strftime('%Y-%m') for x in m.index[ok]], 'px': _list(p[ok], 0), 'f': _list(f[ok] * 100, 1), 'osc': _list(osc[ok] * 100)}
    return out


# ── 반도체 힘 ─────────────────────────────────────────────────────────────
def level(score, s5, s10, div, strong) -> str:
    if score != score or score is None:
        return 'none'
    if strong:
        return 'fade2'
    if div:
        return 'fade1'
    if score >= 70 and s5 == s5:
        return 'strong' if s5 >= 0 else 'peak'
    if score >= 60:
        return 'normal'
    if score >= 50:
        return 'careful' if s5 < 0 else 'neutral'
    if score >= 35:
        return 'risk' if s10 < 0 else 'weak_up'
    return 'dump' if s5 < 0 else 'dump_up' if s5 >= 0 else 'neutral'


def semi(prices) -> dict:
    import numpy as np

    p = prices.sort_index().ffill(limit=5)
    p = p[[c for c in p.columns if p[c].notna().sum() >= 220]]
    cnt = []
    for lab, n in (('1달', 21), ('2달', 42), ('3달', 63), ('6달', 126)):
        r = p.pct_change(n, fill_method=None).iloc[-1].dropna()
        cnt.append([lab, int((r > 0).sum()), int((r < 0).sum()), int((r == 0).sum()), int(len(r))])

    def above(n, least):
        ma = p.rolling(n, min_periods=least).mean()
        ok = p.notna() & ma.notna()
        return ((p > ma) & ok).sum(axis=1) / ok.sum(axis=1).replace(0, np.nan) * 100

    a20, a60, a200 = above(20, 15), above(60, 45), above(200, 160)
    r60 = p.pct_change(60, fill_method=None)
    pos = (r60 > 0).sum(axis=1) / r60.notna().sum(axis=1).replace(0, np.nan) * 100
    score = a20 * .20 + a60 * .35 + a200 * .25 + pos * .20
    ma5 = score.rolling(5, min_periods=3).mean()
    diff, s3, s5, s10 = score - ma5, ma5 - ma5.shift(3), ma5 - ma5.shift(5), ma5 - ma5.shift(10)
    falls = ma5.diff().lt(0).rolling(10).sum()
    idx = (p / p.apply(lambda c: c.dropna().iloc[0]) * 100).mean(axis=1)
    near = idx >= idx.rolling(20).max() * .99
    off = ma5 - ma5.rolling(20).max()
    div, strong = near & (off <= -10) & (s5 < 0), near & (off <= -20) & (s10 < 0)
    name = dict(SEMI)
    last = p.iloc[-1]
    ma = {n: p.rolling(n, min_periods=k).mean().iloc[-1] for n, k in ((20, 15), (60, 45), (200, 160))}
    r1 = {n: p.pct_change(n, fill_method=None).iloc[-1] for n in (21, 63, 126)}
    items = [[t, name.get(t, t), _r(r1[21][t] * 100, 1), _r(r1[63][t] * 100, 1), _r(r1[126][t] * 100, 1),
              *[None if ma[n][t] != ma[n][t] else int(last[t] > ma[n][t]) for n in (20, 60, 200)]] for t in p.columns]
    day = [x.strftime('%Y-%m-%d') for x in p.index]
    lv = [level(*x) for x in zip(ma5, s5, s10, div, strong)]
    recent = [[day[i], *(_r(c.iloc[i], 1) for c in (a20, a60, a200, pos, ma5, diff, s5, s10, off)), bool(div.iloc[i]), bool(strong.iloc[i]), lv[i]]
              for i in range(max(len(p) - SEMI_TABLE, 0), len(p))]
    return {'n': int(p.shape[1]), 'cnt': cnt, 'd': day, 'idx': _list(idx, 1),
            'ma': {'20': _list(a20, 1), '60': _list(a60, 1), '200': _list(a200, 1)}, 'day': _list(score, 1), 'score': _list(ma5, 1),
            'sl5': _list(s5, 1), 'sl10': _list(s10, 1), 'strong': [x for x, y in zip(day, strong) if y],
            'now': [_r(c.iloc[-1], 1) for c in (a20, a60, a200, pos, score, ma5, diff, s3, s5, s10, falls, off)],       # 원본 latest_summary의 차례
            'lv': lv[-1], 'div': [bool(div.iloc[-1]), bool(strong.iloc[-1])], 'recent': recent,
            'items': sorted(items, key=lambda x: -(x[2] if x[2] is not None else -999))}


# ── 바닥 확인 ─────────────────────────────────────────────────────────────
def floor_check(stocks, vix, spread, spx=None) -> dict:
    """stocks: 나스닥100 ∪ S&P100 종가(최근 60일치) — 하루라도 빠진 종목은 뺀다.

    선행 PER은 원본처럼 화면에서 손으로 넣는다. 판정(20 이상 · 17 미만)도 화면이 한다."""
    d = stocks.dropna(axis=1, how='any')
    z = ((d.pct_change() > 0).sum(axis=1) / d.shape[1]).rolling(10).mean()
    now, low, line = float(z.iloc[-1]), float(z.iloc[-10:-1].min()), z.dropna()
    return {'n': int(d.shape[1]), 'z': _r(now, 3), 'low': _r(low, 3), 'zbt': bool(now > .615 and low < .4),
            'spx': None if spx is None else _r(spx), 'd': [x.strftime('%Y-%m-%d') for x in line.index], 's': [_r(float(v), 3) for v in line],
            'vix': _r(vix), 'vix_ok': bool(vix < 20), 'hy': _r(spread[1]), 'hy_d': spread[0], 'hy_ok': bool(spread[1] < 3.5)}


# ── 받기 ─────────────────────────────────────────────────────────────────
def fetch(tickers, start, now_utc=None, adjusted=True):
    """야후 일봉 — 마지막으로 끝난 미국 장까지. 지수(^)는 배당이 없어 어느 쪽이든 같다."""
    import pandas as pd
    import yfinance as yf
    from zoneinfo import ZoneInfo

    raw = yf.download(tickers, start=start, interval='1d', auto_adjust=False, progress=False, threads=False, group_by='column')
    if raw is None or raw.empty:
        raise RuntimeError('야후 일봉을 받지 못했습니다')
    d = raw['Adj Close' if adjusted else 'Close'].copy()
    d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
    ny = (now_utc or datetime.now(timezone.utc)).astimezone(ZoneInfo('America/New_York'))
    end = ny.date() if (ny.hour, ny.minute) >= (16, 15) else ny.date() - timedelta(days=1)
    d = d.loc[:pd.Timestamp(end)].dropna(how='all')
    miss = [t for t in tickers if t not in d or d[t].notna().sum() < min(100, len(d) / 2)]      # 며칠만 받을 때(투자노트)는 그 절반
    if miss:
        log.warning(f'[시장점검] 야후 일봉이 비는 종목: {miss}')
    return d.sort_index()


def run(dry: bool = False, px: dict | None = None, universe: list | None = None) -> dict:
    """px · universe: job_us_flow가 받은 종목 시세. 한 묶음을 못 받으면 앞 회차 것을 싣고 실패로 남긴다."""
    import collect_alloc
    import collect_us_flow
    from collect_us_liquidity import fetch_fred

    sb = get_supabase_client()
    old = sb.table(TABLE).select('payload').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    p, bad = dict(old[0]['payload']) if old else {}, []

    def part(key, fn):
        try:
            p[key] = fn()
        except Exception as e:
            bad.append(key)
            log.error(f'[시장점검] {key} 실패: {type(e).__name__} {str(e)[:160]}')

    us = fetch(sorted({*HEAT, *MFG, '^GSPC', '^IXIC'}), '2000-01-01')
    part('heat', lambda: heat(us.loc['2015-01-01':, HEAT].dropna(how='all')))
    part('mfg', lambda: monthly_mood(us))

    def _cop():
        kr = fetch(['^KS11', '^KQ11'], '2000-01-01')
        return [{'t': t, 'n': n, **coppock((kr if t in kr else us)[t])} for t, n in COP]
    part('cop', _cop)
    part('semi', lambda: semi(fetch([t for t, _ in SEMI], (datetime.now(timezone.utc) - timedelta(days=1096)).strftime('%Y-%m-%d'))))

    def _floor():
        nonlocal px, universe
        sp = collect_alloc.fetch_sp100()
        if px is None or not universe:
            universe = collect_us_flow._last(sb).get('uni') or collect_us_flow.fetch_universe()
            px = collect_us_flow.fetch_prices([u[0] for u in universe if 'N' in u[4] or u[0] in sp])
        c = px['Close']
        pool = [u[0] for u in universe if ('N' in u[4] or u[0] in sp) and u[0] in c]
        hy = fetch_fred('BAMLH0A0HYM2').dropna()
        return floor_check(c[pool].loc[c.index[-1] - timedelta(days=59):], float(us['^VIX'].dropna().iloc[-1]), (hy.index[-1].strftime('%Y-%m-%d'), float(hy.iloc[-1])),
                           float(us['^GSPC'].dropna().iloc[-1]))
    part('floor', _floor)

    if len(bad) == 5:
        raise RuntimeError('다섯 가지를 모두 셈하지 못했습니다')
    p['asof'] = us['SPY'].dropna().index[-1].strftime('%Y-%m-%d')
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': p['asof'], 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (datetime.fromisoformat(p['asof']) - timedelta(days=KEEP_DAYS)).date().isoformat())
    log.info(f"[시장점검] {'dry-run ' if dry else ''}{p['asof']} 과열도 {p['heat']['heat'][-1]} · 반도체 {p['semi']['score'][-1]}({p['semi']['lv']})"
             f" · 오른 종목 비율 {p['floor']['z']}")
    if bad:
        raise RuntimeError(f'{bad}를 새로 셈하지 못해 앞 회차 것을 실었습니다')
    return {'date': p['asof'], 'n': 5, 'payload': p}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--dump', help='계산 결과를 이 경로에 JSON으로 저장')
    a = ap.parse_args()
    r = run(dry=a.dry)
    if a.dump:
        with open(a.dump, 'w', encoding='utf-8') as f:
            json.dump(r['payload'], f, ensure_ascii=False)
    print({k: v for k, v in r.items() if k != 'payload'})
