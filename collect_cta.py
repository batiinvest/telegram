"""
collect_cta.py — CTA(추세추종 펀드) 포지션 추정 점수 V3 → market_snapshot(kind='cta_kr' · 'cta_us')

[원본] 태린이아빠 회원 자료 'CTA 추세추종 포지션 추정'(코랩 도구, 2026-11-23판 — 원본 사이트에는 없는 메뉴)
  종가만 보고 추세추종 펀드가 얼마나 사거나 팔아 두었을지 짐작한 점수(−100 ~ +100).
  실제 CTA 선물 포지션도, MacroCharts 자료도 아니다(원본 설명).
  · 합성 = 25% × tanh( ln(20일선 ÷ 120일선) ÷ (63일 일간 변동성 × √120 × 0.28) )
         + 가격채널 20일 25% · 60일 20% · 125일 15% · 250일 10% · 500일 5%
    가격채널(n) = 2 × (종가 − n일 최저 종가) ÷ (n일 최고 − 최저) − 1
  · 이력이 짧으면 계산되는 항목끼리 비중을 다시 나눈다. 그 비중이 70%에 못 미치면(119거래일까지) 빈칸.
  · 합성 × 100 → EMA(2) → ±100에서 자름.
  · 원본 그래프 = 최근 6년 종가와 점수, ±70 기준선. 원본은 '극단 숏 · 롱' 같은 상태 이름을 일부러 적지 않는다 → 화면도 점수만.
[검산] QQQ 수정 종가로 2026-11-20 = −78.69886 — 원본에 적힌 기준값과 같다(배당을 빼지 않은 종가면 −79.02). tests/test_cta.py
[자료] 원본이 넣으라고 한 두 엑셀과 같은 종목 · 같은 종류의 종가
  · 국장 = 국내 월 리밸런싱의 코스피 + 업종 ETF 26개(collect_kr_monthly.fetch_prices — 분배금 반영 전, 2015-12-30부터)
  · 미장 = 원본 그래프 파일(「미장 CTA V3 전체 종목 그래프」 2026-12-22)의 57개, 차례도 그대로(US_ETFS).
    수정 종가, 2018-12-07부터(collect_us_monthly.fetch_prices). 12-27까지는 52주 전략의 59개를 써서 목록이 달랐다.
    분할 단위가 섞였거나 하루 50% 넘게 튄 ETF는 52주 전략과 같은 검사로 뺀다(남겨 두면 채널이 500일 동안 틀어진다).
[저장] 시장마다 하루 한 줄. payload.items = 표(지금 · 1 · 5 · 21거래일 전 점수), payload.series[k] = 그래프(최근 6년 종가 p · 점수 s, payload.dates와 같은 길이).
  한 줄이 1MB 안팎이라 화면은 payload->series->k 로 고른 종목 것만 받는다. 지난 줄은 5일만 남긴다.
[돌리는 때] 국장 평일 17:00 · 20:55, 미장 매일 07:25 · 08:35. 같은 기준일은 덮어쓴다.

실행: python3 collect_cta.py kr|us [--dry] [--dump 경로]
"""
import argparse
import json
import math
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE = 'market_snapshot'
KEEP_DAYS = 5
SHOW_YEARS = 6                 # 원본 '최근_표시_연수'
FAST_MA, SLOW_MA, VOL_DAYS, CROSS_SCALE, CROSS_WEIGHT = 20, 120, 63, 0.28, 0.25
CHANNELS = ((20, 0.25), (60, 0.20), (125, 0.15), (250, 0.10), (500, 0.05))
MIN_WEIGHT = 0.70
LAGS = (1, 5, 21)              # 표에 함께 보이는 지난 점수(거래일)
# 미장 목록 — 원본 차례. 이름은 우리가 붙인 짧은 설명(화면 js/us-monthly.js KMU_NAME과 같게)
US_ETFS = {
    'SPY': 'S&P500', 'SOXX': '반도체', 'IGV': '소프트웨어', 'XME': '금속 · 광업', 'FDN': '인터넷', 'GDX': '금광', 'IYZ': '통신',
    'FINX': '핀테크', 'KCE': '증권 · 자산운용', 'XLE': '에너지', 'KIE': '보험', 'XLI': '산업재', 'IHI': '의료기기', 'IHF': '헬스케어 서비스',
    'IYT': '운송', 'ITA': '항공우주 · 방산', 'XLB': '소재', 'BOAT': '해운', 'PICK': '광업(세계)', 'PPH': '제약', 'PPA': '항공우주 · 방산',
    'OIH': '석유 서비스', 'PEJ': '레저 · 엔터', 'PHO': '물', 'XHB': '주택건설', 'IYR': '부동산', 'PBJ': '음식료', 'XLP': '필수소비재',
    'CARZ': '자동차', 'QQQ': '나스닥100', 'KRE': '지역은행', 'KBWB': '은행', 'IYF': '금융', 'IBB': '바이오', 'IYW': '기술', 'SIL': '은광',
    'FCG': '천연가스', 'XOP': '석유 · 가스 탐사', 'MLPX': '미드스트림', 'XLU': '유틸리티', 'URA': '우라늄', 'GRID': '전력망', 'TAN': '태양광',
    'COPX': '구리 광업', 'SLX': '철강', 'REMX': '희토류', 'MOO': '농업', 'WOOD': '목재', 'AIRR': '산업 리쇼어링', 'XBI': '바이오(동일가중)',
    'SKYY': '클라우드', 'LIT': '리튬 · 배터리', 'XLV': '헬스케어', 'XLY': '임의소비재', 'XLC': '커뮤니케이션', 'IWM': '미국 소형주',
    'RSP': 'S&P500 동일가중',
}


def score(px):
    """빈칸을 뺀 종가 Series → 같은 날짜의 점수 Series(아직 계산할 수 없는 앞부분은 NaN)."""
    import numpy as np

    vol = np.log(px).diff().rolling(VOL_DAYS).std()
    trend = np.log(px.rolling(FAST_MA).mean() / px.rolling(SLOW_MA).mean())
    legs = [(CROSS_WEIGHT, np.tanh(trend / (vol.clip(lower=1e-9) * SLOW_MA ** 0.5 * CROSS_SCALE)))]
    for n, w in CHANNELS:
        lo, hi = px.rolling(n).min(), px.rolling(n).max()
        legs.append((w, (2 * (px - lo) / (hi - lo).clip(lower=1e-6) - 1).clip(-1, 1)))
    total = sum(w * leg.fillna(0) for w, leg in legs)
    weight = sum(w * leg.notna() for w, leg in legs)
    base = (100 * total / weight).where(weight >= MIN_WEIGHT - 1e-10)
    return base.ewm(span=2, adjust=False).mean().clip(-100, 100)


def _num(v, nd):
    v = float(v)
    if math.isnan(v):
        return None
    v = round(v, nd)
    return int(v) if v.is_integer() else v


def compute(prices, names) -> dict:
    """prices: 날짜 × 종목 종가 · names: {종목: (키, 덧붙일 이름)}. 키는 글자로 시작해야 한다 — 화면이 payload->series->키 로 꺼낸다."""
    asof = prices.index[-1]
    dates = prices.index[prices.index >= asof - timedelta(days=int(365.25 * SHOW_YEARS))]
    items, series = [], {}
    for name, (key, sub) in names.items():
        px = prices[name].dropna()
        full = score(px)
        s = full.dropna()
        if s.empty:                                             # 120거래일이 안 된 종목 — 원본도 점수를 내지 않는다
            continue
        items.append({'k': key, 't': name, 'n': sub, 's': _num(s.iloc[-1], 1), 'c': _num(px.iloc[-1], 2),
                      **{f's{d}': _num(s.iloc[-1 - d], 1) if len(s) > d else None for d in LAGS},
                      'days': len(px), 'd': px.index[-1].date().isoformat()})
        series[key] = {'p': [_num(v, 2) for v in px.reindex(dates)], 's': [_num(v, 1) for v in full.reindex(dates)]}
    return {'asof': asof.date().isoformat(), 'years': SHOW_YEARS, 'n': len(items),
            'dates': [d.date().isoformat() for d in dates], 'items': items, 'series': series}


def _fetch_kr():
    import collect_kr_monthly as km

    return km.fetch_prices(), {km.BENCH: ('KOSPI', '')} | {n: (f'A{c}', c) for c, n in km.SECTORS}, {}


def _fetch_us():
    import collect_us_52w as us
    import collect_us_monthly as um

    px, _, blocked = us.repair_declared_splits(um.fetch_prices(tickers=US_ETFS).dropna(how='all'))
    blocked = us.audit_all_etf_prices(px, blocked)
    blocked.update({t: '시세 없음' for t in US_ETFS if t not in px.columns})
    if {'SPY', 'QQQ'} & set(blocked) or len(blocked) > len(US_ETFS) * 0.2:
        raise RuntimeError(f'미국 ETF 시세 이상 — {blocked}')
    return px, {t: (t, n) for t, n in US_ETFS.items() if t not in blocked}, blocked


MARKETS = {'kr': ('국장', _fetch_kr), 'us': ('미장', _fetch_us)}


def run(market: str, dry: bool = False) -> dict:
    label, fetch = MARKETS[market]
    prices, names, skipped = fetch()
    p = {'market': market, **compute(prices, names), 'skipped': skipped}
    if not dry:
        sb, kind = get_supabase_client(), f'cta_{market}'
        sb.table(TABLE).upsert({'kind': kind, 'base_date': p['asof'], 'payload': p,
                                'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()   # 저장한 1.2MB를 되돌려 받지 않게
        prune_snapshot(sb, TABLE, kind, (datetime.fromisoformat(p['asof']) - timedelta(days=KEEP_DAYS)).date().isoformat())
    s = [x['s'] for x in p['items']]
    log.info(f"[CTA {label}] {'dry-run ' if dry else ''}{p['asof']} {p['items'][0]['t']} {s[0]:+.1f} · {p['n']}종목 중 0 위 {sum(v > 0 for v in s)}"
             f" · −70 이하 {sum(v <= -70 for v in s)} · +70 이상 {sum(v >= 70 for v in s)}{' · 뺀 종목 ' + ', '.join(skipped) if skipped else ''}")
    return {'date': p['asof'], 'n': p['n'], 'payload': p}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('market', choices=MARKETS)
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--dump', help='계산 결과를 이 경로에 JSON으로 저장')
    a = ap.parse_args()
    r = run(a.market, dry=a.dry)
    if a.dump:
        with open(a.dump, 'w', encoding='utf-8') as f:
            json.dump(r['payload'], f, ensure_ascii=False)
    print({k: v for k, v in r.items() if k != 'payload'})
