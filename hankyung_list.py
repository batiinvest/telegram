"""한국경제 페이지에서 뽑는 미국 종목 명단 — 원본의 '거래대금 분석' · '52주 신고가 업종별' 코드가 쓰는 명단

[원본] 구성종목 표를 읽지 않는다. 페이지 글에서 티커처럼 생긴 낱말을 골라낸다(식은 세 코드가 모두 같다).
  ① 한글이 든 글 조각의 '(티커)'   ② 한글이 든 링크의 영문 대문자 낱말(메뉴 낱말 BLACK은 뺀다)   ③ 야후에 최근 닷새 시세가 있는 것만
  그래서 진짜 S&P500과 다르다 — 이름이 영문뿐인 종목(AMD · IBM · KLAC 등 27개 안팎)이 빠지고, 이름 조각이 우연히 티커인 것(M · TE · WW 등)이 들어온다.
  ⚠ 원본이 그렇다. 진짜 구성종목으로 고치지 말 것(2027-01-02 사용자 결정 '작은 차이부터').
[쓰는 곳] collect_us_rank의 거래대금 급증(종목) · collect_us_high. 상대강도 · 흔들림 대비 상승은 원본에 위키백과 명단을 쓰는 판이 따로 있어 그대로 둔다.
[저장] us_high의 payload.lists — 페이지를 못 열거나 모양이 바뀌면 지난 명단을 쓴다.
"""
import re
from datetime import timedelta

from logger_config import get_logger

log = get_logger(__name__)

PAGES = {'sp': ('sp500', 500, 400), 'nd': ('nasdaq100', 120, 80)}          # 페이지, 원본이 자르는 수, 이보다 적으면 모양이 바뀐 것
BLACK = set('USA US USD S P SP SNP CPI PPI EPS PE YOY QOQ ETF AI EV GDP FOMC FED ECB BOJ SEC IRS NY EU BOOK POLL MAP TESAT AT DR WR SBA CH JM AO JB BF RSS'.split())
HANGUL, PAIR = re.compile('[가-힣]'), re.compile(r'\(([A-Z]{1,6}(?:-[A-Z]{1,2})?)\)')
WORD, SHAPE = re.compile(r'\b[A-Z]{1,5}(?:-[A-Z]{1,2})?\b'), re.compile(r'[A-Z\-]{1,8}')


def extract(html: str) -> list:
    """페이지 글 → 티커 후보(나온 차례, 겹침 없이). 시세가 있는지는 load가 가린다."""
    from bs4 import BeautifulSoup

    soup, found = BeautifulSoup(html, 'lxml'), []
    for s in soup.find_all(string=True):
        if HANGUL.search(s):
            found += PAIR.findall(s)
    for a in soup.find_all('a'):
        s = a.get_text(' ', strip=True)
        if s and len(s) <= 300 and HANGUL.search(s):
            found += [w for w in WORD.findall(s) if w not in BLACK]
    return [t for t in dict.fromkeys(found) if SHAPE.fullmatch(t)]


def fetch() -> dict:
    import requests

    from collect_us_flow import HANKYUNG

    out = {}
    for key, (page, _, least) in PAGES.items():
        r = requests.get(HANKYUNG + page, headers={'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36'}, timeout=(5, 30))
        r.raise_for_status()
        r.encoding = 'utf-8'
        if len(got := extract(r.text)) < least:
            raise RuntimeError(f'{page} 페이지에서 {len(got)}개만 찾았습니다')
        out[key] = got
    return out


def _last(sb) -> dict:
    r = sb.table('market_snapshot').select('lists:payload->lists').eq('kind', 'us_high').order('base_date', desc=True).limit(1).execute().data
    return (r[0]['lists'] if r else None) or {}


def add_prices(px: dict, tickers) -> dict:
    """px에 없는 종목의 종가 · 거래량 · 배당 반영 종가를 같은 날짜로 붙인다. 시세가 없는 낱말은 그냥 빠진다."""
    import pandas as pd
    import yfinance as yf

    cols = {'Close': 'Close', 'Volume': 'Volume', 'Adj': 'Adj Close'}
    days, more = px['Close'].index, sorted({t for t in tickers if t not in px['Close'].columns})
    if not more:
        return {c: px[c] for c in cols}
    raw = yf.download(more, start=(days[-1] - timedelta(days=380)).strftime('%Y-%m-%d'), interval='1d', auto_adjust=False, progress=False, threads=False, group_by='column')
    if raw is None or raw.empty:
        raise RuntimeError(f'야후 일봉을 받지 못했습니다({", ".join(more)})')
    out = {}
    for c, y in cols.items():
        d = raw[y].dropna(axis=1, how='all')
        d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
        out[c] = pd.concat([px[c], d.reindex(days)], axis=1)
    return out


def load(sb, px: dict) -> dict:
    """{'sp': 티커들, 'nd': 티커들, 'px': 그 시세, 'raw': 저장할 명단}. px = collect_us_flow.fetch_prices의 결과."""
    try:
        raw = fetch()
    except Exception as e:
        raw = _last(sb)
        if not raw:
            raise
        log.warning(f'[미국명단] 한국경제 페이지를 읽지 못해 지난 명단을 씁니다: {type(e).__name__} {str(e)[:120]}')
    px = add_prices(px, raw['sp'] + raw['nd'])
    live = set(px['Close'].columns[px['Close'].iloc[-5:].notna().any()])
    return {'px': px, 'raw': raw, **{k: [t for t in raw[k] if t in live][:cut] for k, (_, cut, _) in PAGES.items()}}
