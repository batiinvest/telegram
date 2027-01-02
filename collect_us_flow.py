"""
collect_us_flow.py — 미국 종목 '가격의 압력' 오실레이터(US Flow Oscillator) → market_snapshot(kind='us_flow')

[원본] 태린이아빠 코랩 코드 '미장 자체개발 오실레이터(미장 플레이 이제는 이방식을 최종 허들로 사용할 계획)'(2026-09-23)
  미국은 투자자별 순매수가 공개되지 않아, 가격이 하루 동안 어느 쪽으로 눌렸는지와 거래량으로 수급을 짐작한다.
  ① 하루 안의 압력 = ((종가 − 저가) − (고가 − 종가)) ÷ (고가 − 저가)      고가 = 저가면 0
  ② 전일 대비 압력 = 전일 대비 등락률을 ±10%로 자른 값 ÷ 10%
  ③ 압력 = 0.6 × ① + 0.4 × ②
  ④ 회전율 = 거래량 ÷ 유통주식수(없으면 발행주식수). 둘 다 모르면 거래량 ÷ 60일 평균 거래량
  ⑤ 흐름 = 압력 × 회전율 × 100 → 5거래일 합
  ⑥ 오실레이터 = MACD(EMA12 − EMA26) − 시그널(EMA10). 선 하나 더 = 오실레이터의 EMA3
  ⑦ 위치 = 최근 252거래일 가운데 오늘 값 이하인 날의 비율(%)
  원본 판정: 위치 ≤10 아주 빔 · ≤25 빔 · ≥75 참 · ≥90 아주 참, 방향 = 전 거래일보다 오름 · 내림,
  위치 ≤25 이면서 오르면 'EMPTY-HOUSE REVERSAL CANDIDATE'(빈집에서 돌아섬).
  자료 = 야후 일봉 730일, 배당을 반영하지 않은 값(auto_adjust=False). 최근 126거래일을 그린다.
  주식수는 모든 날에 같은 값을 나누므로 오실레이터의 크기만 바꾸고 위치 · 방향 · 판정은 바꾸지 않는다 → 30일에 한 번만 다시 받는다.
[종목] 원본은 그때그때 티커를 적는다(예시 7종목). 여기서는 원저자의 미국 상대강도 · 52주 신고가 코드가 쓰는 두 목록
  S&P500 ∪ 나스닥100(약 518종목, 예시 7종목 모두 포함). 구성 · 업종은 위키백과, 한글 이름은 한경(원저자 코드의 출처). 7일에 한 번 다시 받는다.
[함께 담는 사실] 원저자 '생각하는 투자방법론'의 미장 조건에 있는 것만 — 52주 신고가, 거래대금.
  신고가는 원본 코드 둘의 정의대로: 오늘 종가 = 최근 1년 최고 종가. 다만 S&P500 코드는 배당을 반영하지 않은 종가로, 나스닥100 코드는 반영한 종가로 본다.
  hs = S&P500 목록에서 신고가, hn = 나스닥100 목록에서 신고가, nh = 둘 중 하나. 업종별 목록은 collect_us_high.py가 이어서 만든다.
[야후가 하루를 빠뜨린 날] us_gap으로 그날 종가를 채워 다음 날 '전일 대비'를 맞춘다. 고가 · 저가 · 거래량은 알 수 없어 그날 자체는 뺀다.
[저장] 하루 한 줄. payload.items = 표, payload.series[k] = 그래프(p 종가 · o 오실레이터 · q 위치 · e0 EMA3 첫 값, payload.dates와 뒤를 맞춤).
  한 줄이 1.5MB 안팎이라 화면은 payload->series->k 로 고른 종목 것만 받는다. 지난 줄은 5일만 남긴다.

실행: python3 collect_us_flow.py [--dry] [--dump 경로] [--shares N(주식수를 최대 몇 종목 새로 받나)] [--tickers NVDA,AMD]
"""
import argparse
import io
import json
import math
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

import us_calendar
import us_gap
from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'us_flow', 5
LOOKBACK_DAYS = 730
PLOT_DAYS = 126
MA_DAYS = 49                   # 50일선을 그래프 첫날부터 그리려고 종가만 더 담는 날 수
FLOW_ACC, FAST_EMA, SLOW_EMA, SIGNAL_EMA = 5, 12, 26, 10
W_INTRADAY, W_INTERDAY, RETURN_CLIP = 0.60, 0.40, 0.10
PCTL_WINDOW, PCTL_MIN = 252, 60
EMPTY = 25                     # 원본의 빈집 기준(이하)
CHUNK = 60
NY_CLOSE = (16, 15)
UNIVERSE_DAYS, SHARE_DAYS, SHARE_LIMIT = 7, 30, 60

WIKI = 'https://en.wikipedia.org/wiki/'
HANKYUNG = 'https://www.hankyung.com/globalmarket/usa-stock-'
SECTORS = {
    'Information Technology': '정보기술', 'Technology': '정보기술',
    'Communication Services': '커뮤니케이션', 'Telecommunications': '커뮤니케이션',
    'Consumer Discretionary': '경기소비재', 'Consumer Staples': '필수소비재',
    'Health Care': '건강관리', 'Financials': '금융', 'Industrials': '산업재',
    'Materials': '소재', 'Basic Materials': '소재', 'Energy': '에너지', 'Utilities': '유틸리티', 'Real Estate': '부동산',
}


# ── 계산 (원본 build_us_flow) ────────────────────────────────────────────
def build(df, shares=None, prev_close=None):
    """df: 빈칸 없는 High · Low · Close · Volume(날짜순) → Osc · OscEMA3 · Pct를 붙인 표.

    prev_close: 전 거래일 종가(없으면 df에서 바로 앞줄) — 야후가 빠뜨린 날을 채운 값을 넘길 때만 쓴다."""
    import numpy as np

    out = df.copy()
    prev = out['Close'].shift(1) if prev_close is None else prev_close.reindex(out.index)
    rng = out['High'] - out['Low']
    mfm = (((out['Close'] - out['Low']) - (out['High'] - out['Close'])) / rng.where(rng != 0)).fillna(0)
    inter = (out['Close'] / prev - 1).clip(-RETURN_CLIP, RETURN_CLIP) / RETURN_CLIP
    vol = out['Volume'].astype(float)
    turnover = vol / shares if shares else vol / vol.rolling(60, min_periods=20).mean()
    flow = ((W_INTRADAY * mfm + W_INTERDAY * inter) * turnover * 100).rolling(FLOW_ACC, min_periods=FLOW_ACC).sum()
    ema = lambda s, n: s.ewm(span=n, adjust=False).mean()
    macd = ema(flow, FAST_EMA) - ema(flow, SLOW_EMA)
    out['Osc'] = macd - ema(macd, SIGNAL_EMA)
    out['OscEMA3'] = ema(out['Osc'], 3)
    out['Pct'] = out['Osc'].rolling(PCTL_WINDOW, min_periods=PCTL_MIN).apply(lambda x: np.sum(x <= x[-1]) / len(x) * 100, raw=True)
    return out


def _num(v, nd=2):
    if v is None or math.isnan(v):
        return None
    v = round(float(v), nd)
    return int(v) if v.is_integer() else v


def _sig(v):
    return None if v is None or math.isnan(v) else float(f'{v:.5g}')


def compute(px, universe, shares) -> dict:
    """px: {'High' · 'Low' · 'Close' · 'Volume' · 'Prev': 날짜 × 티커}. universe: [[티커, 한글 이름, 영문 이름, 업종, 지수]]."""
    import numpy as np
    import pandas as pd

    close = px['Close']
    dates = close.index[-(PLOT_DAYS + MA_DAYS):]
    asof, plot = close.index[-1], close.index[-PLOT_DAYS:]
    items, series, skipped = [], {}, []
    for t, ko, en, sec, idx in universe:
        if t not in close.columns:
            skipped.append(t)
            continue
        d = pd.DataFrame({c: px[c][t] for c in ('High', 'Low', 'Close', 'Volume')}).dropna()
        sh = (shares.get(t) or [None])[0]
        if len(d) < 2:
            skipped.append(t)
            continue
        f = build(d, sh, px['Prev'][t])
        ok = f.dropna(subset=['Osc', 'Pct'])
        if len(ok) < 2:                                        # 원본도 자료가 모자라면 건너뛴다(상장 두 달 반 안팎까지)
            skipped.append(t)
            continue
        last, before = ok.iloc[-1], ok.iloc[-2]
        year = d['Close'][d.index > d.index[-1] - pd.DateOffset(years=1)]
        adj = px['Adj'][t].reindex(year.index).dropna() if 'Adj' in px and t in px['Adj'] else year
        hs = 'S' in idx and bool(np.isclose(last['Close'], year.max()))
        hn = 'N' in idx and len(adj) > 0 and bool(np.isclose(adj.iloc[-1], adj.max()))
        prev = px['Prev'][t].get(d.index[-1], float('nan'))
        up = int(np.sign(last['Osc'] - before['Osc']))
        key = t.replace('-', '_')
        items.append({
            'k': key, 't': t, 'n': ko or en, 'en': en, 'sec': sec, 'idx': idx,
            'c': _num(last['Close']), 'chg': _num((last['Close'] / prev - 1) * 100),
            'q': _num(last['Pct'], 1), 'q1': _num(before['Pct'], 1), 'q5': _num(ok['Pct'].iloc[-6], 1) if len(ok) > 5 else None,
            'o': _num(last['Osc'], 6), 'up': up, 'rev': bool(last['Pct'] <= EMPTY and up > 0),
            'nh': hs or hn, **({'hs': 1} if hs else {}), **({'hn': 1} if hn else {}), 'h52': _num((last['Close'] / year.max() - 1) * 100, 1),
            'dv': _num(last['Close'] * last['Volume'] / 1e6, 0), 'days': len(ok), 'd': ok.index[-1].date().isoformat(),
            **({} if sh else {'rel': 1}),
        })
        g = f.reindex(plot)
        e = g['OscEMA3'].dropna()
        series[key] = {'p': [_num(v) for v in d['Close'].reindex(dates)], 'o': [_sig(v) for v in g['Osc']],
                       'q': [_num(v, 1) for v in g['Pct']], 'e0': _sig(e.iloc[0]) if len(e) else None}
    return {'asof': asof.date().isoformat(), 'plot': PLOT_DAYS, 'n': len(items), 'dates': [d.date().isoformat() for d in dates],
            'items': items, 'series': series, 'skipped': skipped}


# ── 자료 받기 ────────────────────────────────────────────────────────────
def fetch_universe() -> list:
    """S&P500 ∪ 나스닥100 — [[야후 티커, 한글 이름, 영문 이름, 업종, 지수('S' · 'N' · 'SN')]] 티커순."""
    import pandas as pd
    import requests

    http = requests.Session()
    http.headers['User-Agent'] = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36'

    def get(url):
        r = http.get(url, timeout=(5, 20))
        r.raise_for_status()
        return r.text

    def table(page, sym, name, sector, least):
        for d in pd.read_html(io.StringIO(get(WIKI + page))):
            cols = [str(c) for c in d.columns]
            sec = next((c for c in cols if c.startswith(sector)), None)
            if sym in cols and sec and len(d) >= least:
                d.columns = cols
                return [(str(a).strip().replace('.', '-'), str(b).strip(), SECTORS.get(re.sub(r'\[.*', '', str(c)).strip(), '기타'))
                        for a, b, c in zip(d[sym], d[name], d[sec])]
        raise RuntimeError(f'{page}에서 구성 종목 표를 찾지 못했습니다')

    sp = table('List_of_S%26P_500_companies', 'Symbol', 'Security', 'GICS Sector', 480)
    nd = table('List_of_NASDAQ-100_companies', 'Ticker', 'Company', 'ICB Industry', 95)
    out = {t: [t, '', en, sec, 'S'] for t, en, sec in sp}
    for t, en, sec in nd:
        if t in out:
            out[t][4] = 'SN'
        else:
            out[t] = [t, '', en, sec, 'N']
    try:
        pat = re.compile(r'<div class="stock-name">\s*([^<]+?)\s*</div>\s*<div class="symbol txt-en">\s*([^<]+?)\s*</div>')
        for page in ('sp500', 'nasdaq100'):
            for ko, t in pat.findall(get(HANKYUNG + page)):
                if (t := t.replace('.', '-')) in out:
                    out[t][1] = ko.replace('&amp;', '&')
    except Exception as e:                                     # 이름은 없어도 된다 — 영문 이름으로 보인다
        log.warning(f'[미국압력] 한글 이름을 받지 못함: {e}')
    return [out[t] for t in sorted(out)]


def fetch_prices(tickers, now_utc=None) -> dict:
    """야후 일봉 730일(분할만 반영) — {'High','Low','Close','Volume','Prev','Adj'(배당도 반영한 종가): 날짜 × 티커}. 미국 장중이면 오늘 봉은 버린다."""
    import pandas as pd
    import yfinance as yf

    now = now_utc or datetime.now(timezone.utc)
    start = (now - timedelta(days=LOOKBACK_DAYS)).strftime('%Y-%m-%d')
    cols = {'High': 'High', 'Low': 'Low', 'Close': 'Close', 'Volume': 'Volume', 'Adj': 'Adj Close'}
    parts = {c: [] for c in cols}
    for i in range(0, len(tickers), CHUNK):
        raw = yf.download(tickers[i:i + CHUNK], start=start, interval='1d', auto_adjust=False, progress=False, threads=False, group_by='column')
        if raw is None or raw.empty:
            continue
        for c in cols:
            parts[c].append(raw[cols[c]].dropna(axis=1, how='all'))
    if not parts['Close']:
        raise RuntimeError('야후 일봉을 받지 못했습니다')
    px = {}
    for c in cols:
        d = pd.concat(parts[c], axis=1).sort_index()
        d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
        px[c] = d.loc[:, ~d.columns.duplicated()]
    close = px['Close']
    if close.shape[1] < len(tickers) * 0.9:
        raise RuntimeError(f'야후 일봉이 {close.shape[1]}/{len(tickers)}종목만 왔습니다')
    ny = now.astimezone(ZoneInfo('America/New_York'))
    n = close.notna().sum(axis=1)
    keep = [d for d in close.index if us_calendar.is_trading_day(d.date())
            and not (d.date() == ny.date() and (ny.hour, ny.minute) < NY_CLOSE)]
    while keep and n[keep[-1]] < close.shape[1] * 0.5:         # 몇 종목만 먼저 올라온 날은 아직 그날로 치지 않는다
        keep.pop()
    px = {c: d.reindex(index=keep, columns=close.columns) for c, d in px.items()}
    filled = us_gap.fill(px['Close'], adjusted=False, label='미국압력 시세')
    px['Prev'] = filled.ffill().shift(1)                       # 하루가 통째로 빠져도 '전일 대비'는 진짜 전 거래일과
    return px


def refresh_shares(cache: dict, tickers, limit: int) -> dict:
    """유통주식수(없으면 발행주식수) — {티커: [주식수 또는 None, 받은 날]}. 없는 것 → 오래된 것 순으로 최대 limit종목."""
    import yfinance as yf

    today = datetime.now(timezone.utc).date()
    old = (today - timedelta(days=SHARE_DAYS)).isoformat()
    out = {t: cache[t] for t in tickers if t in cache}
    need = sorted((t for t in tickers if t not in out or out[t][1] < old), key=lambda t: out.get(t, [0, ''])[1])
    fails = 0
    for t in need[:limit]:
        try:
            info = yf.Ticker(t).info or {}
            if not info.get('quoteType'):                      # 빈 응답 — '주식수 없음'으로 굳히지 않는다
                raise ValueError('빈 응답')
            v = next((float(info[k]) for k in ('floatShares', 'sharesOutstanding', 'impliedSharesOutstanding')
                      if isinstance(info.get(k), (int, float)) and info[k] > 0), None)
            out[t] = [v, today.isoformat()]
            fails = 0
        except Exception as e:
            fails += 1
            log.debug(f'[미국압력] {t} 주식수 조회 실패: {e}')
            if fails >= 5:
                log.warning(f'[미국압력] 주식수 조회가 잇달아 실패해 멈춤 — {e}')
                break
    left = sum(t not in out for t in tickers)
    if left:
        log.warning(f'[미국압력] 주식수를 아직 모르는 {left}종목은 평균 거래량으로 나눠 계산')
    return out


# ── 실행 ────────────────────────────────────────────────────────────────
def _last(sb) -> dict:
    r = sb.table(TABLE).select('uni:payload->universe,day:payload->>uni_day,shares:payload->shares').eq('kind', KIND) \
        .order('base_date', desc=True).limit(1).execute().data
    return r[0] if r else {}


def run(dry: bool = False, share_limit: int = SHARE_LIMIT, only=None) -> dict:
    sb = get_supabase_client()
    last = _last(sb)
    today = datetime.now(timezone.utc).date()
    uni, day = last.get('uni') or [], last.get('day') or ''
    if not uni or day <= (today - timedelta(days=UNIVERSE_DAYS)).isoformat():
        try:
            uni, day = fetch_universe(), today.isoformat()
        except Exception as e:
            if not uni:
                raise
            log.warning(f'[미국압력] 종목 목록을 새로 받지 못해 {day} 목록으로 계산: {e}')
    if only:
        uni = [u for u in uni if u[0] in only]
    tickers = [u[0] for u in uni]
    px = fetch_prices(tickers)
    shares = refresh_shares(last.get('shares') or {}, tickers, share_limit)
    p = {**compute(px, uni, shares), 'universe': uni, 'uni_day': day, 'shares': shares}
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': p['asof'], 'payload': p,
                                'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (datetime.fromisoformat(p['asof']) - timedelta(days=KEEP_DAYS)).date().isoformat())
    it = p['items']
    log.info(f"[미국압력] {'dry-run ' if dry else ''}{p['asof']} {p['n']}/{len(uni)}종목 · 위치 25 이하 {sum(x['q'] <= EMPTY for x in it)}"
             f"(돌아섬 {sum(x['rev'] for x in it)}) · 75 이상 {sum(x['q'] >= 75 for x in it)} · 52주 신고가 {sum(x['nh'] for x in it)}"
             f"{' · 뺀 종목 ' + ', '.join(p['skipped'][:10]) if p['skipped'] else ''}")
    return {'date': p['asof'], 'n': p['n'], 'payload': p, 'px': px, 'universe': uni}     # 시세는 collect_us_rank가 이어받는다


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--dump', help='계산 결과를 이 경로에 JSON으로 저장')
    ap.add_argument('--shares', type=int, default=SHARE_LIMIT, help='주식수를 새로 받을 최대 종목 수')
    ap.add_argument('--tickers', help='이 티커만(쉼표로) — 저장하지 않는다')
    a = ap.parse_args()
    only = {t.strip().upper() for t in a.tickers.split(',')} if a.tickers else None
    r = run(dry=a.dry or bool(only), share_limit=a.shares, only=only)
    if a.dump:
        with open(a.dump, 'w', encoding='utf-8') as f:
            json.dump(r['payload'], f, ensure_ascii=False)
    print({k: r[k] for k in ('date', 'n')})
