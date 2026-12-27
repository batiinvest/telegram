"""업종 쏠림지수 · 업종 상관관계 · 업종 브레드스 국면 — FnGuide 업종지수 26개 (시장 전체 지표, 날짜당 1행)

원본 (태린이아빠, 20260918.zip) — 묶음 · 식 · 재료를 그대로 옮겼다. 바꾸면 정답지 시험(tests/test_original_answers.py)을 돌릴 것.
  「특정업종 쏠림지수 국내(매일).xlsx」
    롱숏   = 등락률 1~5위 업종의 등락률 합 ÷ 26 − 나머지 업종의 합 ÷ 26   (최종!E, 5위가 동점이면 함께 센다)
    지수화 = 전일 + (1 + 롱숏), 2021-11-03에 1000에서 시작
    업종쏠림지수 = 지수화의 MACD(EMA12 − EMA26) − 시그널(EMA9)            (최종!K, 차트의 붉은 선)
             세 지수평균 모두 첫 값은 앞 12 · 26 · 9칸의 단순평균이다(G26 · H40 · J48)
    상관관계 = 업종끼리 짝지은 하루 수익률 상관계수(30거래일)의 평균       (코스피30일!AI = AVERAGE(AJ:MT))
             26개의 짝은 325개인데 원본 시트는 마지막 두 짝이 빠진 323개다 → 원본 숫자와 맞추려 그대로 뺀다(SKIP_PAIRS)
    원저자 설명: 쏠림지수가 오르면 특정 업종으로 자금이 쏠림 / 내리면 여러 업종이 순환하며 오르는 장.
    시장이 빠지는데 일부 업종만 버텨도 오른다 — 주도 업종 위주 상승인지, 하락 위험인지를 같이 본다.
  「업종지수 활용한 추세 및 비추세 전략 v2.1」 — 120일선 위 업종 비율(Breadth)로 국면
    추세 ≥ 60% · 비추세 40~60% · 회복 30~40% · 역추세 < 30%

12-27까지는 WICS 중분류 28개로 재고 있었다. 그때 "원본 상관관계 식은 기준열이 밀린 오류"라고 적었던 것은
첫 칸만 보고 한 말로, 원본은 처음부터 업종끼리의 상관이다.

재료 = wiseindex GridData. 등락률은 종가로 다시 나누지 않고 지수 회사가 따로 주는 값(둘째 자리)을 쓴다 — 5위 동점이 원본과 같아진다.
원본 1,199일과 대조: 쏠림지수가 전날보다 오르고 내린 방향 1,165일 모두 같음, 최근 300일 값 차이 0.0004 이내,
상관관계 0.0001 이내, 120일선 위 업종 수 400일 모두 같음.

  wics_index_daily    — WICS 중분류 28개 지수 종가(주도 업종 표의 '등락' · 모멘텀이 쓴다. 이 파일은 쌓기만 한다)
  sector_market_daily — 날짜별 롱숏 · 지수 · MACD · 시그널 · 쏠림지수 · 상관관계 · 브레드스 · 국면

실행: 평일 19:55 · 21:30 잡 run() — 지수 회사가 당일 값을 19:30 무렵 올린다 / 전 기간 다시 python3 collect_sector_market.py --backfill
"""

import logging
import math
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from operator import mul

import requests

from db_client import get_supabase_client

log = logging.getLogger(__name__)

IDX = 'wics_index_daily'
MKT = 'sector_market_daily'
WISE_URL = 'https://www.wiseindex.com/Index/GetIndexPerformanceChart'
GRID_URL = 'https://www.wiseindex.com/DataCenter/GridData'
WISE_HDR = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://www.wiseindex.com/Index/Index',
            'X-Requested-With': 'XMLHttpRequest'}
KST = timezone(timedelta(hours=9))

# 원본 '업종수익률' 시트의 차례와 이름 그대로
WI26 = {'WI100': '에너지', 'WI110': '화학', 'WI200': '비철,목재등', 'WI210': '철강', 'WI220': '건설,건축관련', 'WI230': '기계',
        'WI240': '조선', 'WI250': '상사,자본재', 'WI260': '운송', 'WI300': '자동차', 'WI310': '화장품,의류,완구',
        'WI320': '호텔,레저서비스', 'WI330': '미디어,교육', 'WI340': '소매(유통)', 'WI400': '필수소비재', 'WI410': '건강관리',
        'WI500': '은행', 'WI510': '증권', 'WI520': '보험', 'WI600': '소프트웨어', 'WI610': 'IT하드웨어', 'WI620': '반도체',
        'WI630': 'IT가전', 'WI640': '디스플레이', 'WI700': '통신서비스', 'WI800': '유틸리티'}
SKIP_PAIRS = {('WI640', 'WI700'), ('WI700', 'WI800')}     # 원본 시트에 없는 두 짝

DATA_START = '2021-01-01'    # 120일선을 재려고 쏠림지수보다 먼저 받는다
CROWD_START = '2021-11-03'   # 원본 지수화의 첫날 — 바꾸면 값이 달라진다
TOP_K = 5                    # 원본 RANK < 6
FAST, SLOW, SIG = 12, 26, 9
CORR_N = 30
BREADTH_MA = 120
REGIMES = ((0.60, 'trend'), (0.40, 'range'), (0.30, 'recover'), (0.0, 'contra'))
WRITE_DAYS = 60              # 매일 다시 쓰는 범위(달력일)
GRID_CODES, GRID_ROWS = 13, 500   # 한 번에 부를 수 있는 크기 — 26개를 한꺼번에 부르면 오류 페이지로 돌려보낸다


# ── 원자료 ────────────────────────────────────────────────────────────────────

def fetch_wise(code: str, fromdt: str, dt: str | None = None) -> list:
    """wiseindex 일별 종가 [(YYYY-MM-DD, close)] — term=0 + fromdt(YYYYMMDD)로 원하는 날부터."""
    dt = dt or datetime.now(KST).strftime('%Y%m%d')
    err = None
    for attempt in range(3):
        try:
            r = requests.get(WISE_URL, params=dict(dt=dt, fromdt=fromdt, term='0', sec_cd=code, ceil_yn=0),
                             headers=WISE_HDR, timeout=20)
            return [(datetime.fromtimestamp(ms / 1000, KST).strftime('%Y-%m-%d'), float(v))
                    for ms, v, *_ in r.json().get('data') or [] if v is not None]
        except Exception as e:
            err = e
            time.sleep(1 + attempt)
    log.warning(f'[업종쏠림] {code} 지수 조회 실패: {err}')
    return []


def _grid_page(codes, item: int, start: str, page: int) -> list:
    err = None
    for attempt in range(3):
        try:
            r = requests.get(GRID_URL, headers=WISE_HDR, timeout=20, params=dict(
                currentPage=page, perPage=GRID_ROWS, fromDT=start, endDT=datetime.now(KST).strftime('%Y-%m-%d'),
                index_ids=','.join(codes), isEnd=1, itemType=item, term=1))
            return r.json()
        except Exception as e:
            err = e
            time.sleep(2 + 2 * attempt)
    raise RuntimeError(f'업종지수 조회 실패({codes[0]}~ {page}쪽): {err}')


def fetch_grid(item: int, start: str = DATA_START, codes=tuple(WI26)) -> dict:
    """{업종지수: {YYYY-MM-DD: 값}} — item 1 = 종가, 2 = 전일 대비 등락률(%). 하나라도 못 받으면 멈춘다."""
    out = {c: {} for c in codes}
    for i in range(0, len(codes), GRID_CODES):
        part, page, total = codes[i:i + GRID_CODES], 1, 1
        while (page - 1) * GRID_ROWS < total:
            rows = _grid_page(part, item, start, page)
            total = rows[0]['TOT_ROW'] if rows else 0
            for x in rows:
                d = datetime.fromtimestamp(int(re.search(r'\d+', x['TRD_DT']).group()) / 1000, KST).strftime('%Y-%m-%d')
                for k, c in enumerate(part, 1):
                    if x.get(f'IDX{k}_VAL1') is not None:
                        out[c][d] = float(x[f'IDX{k}_VAL1'])
            page += 1
    empty = [c for c in codes if not out[c]]
    if empty:
        raise RuntimeError(f'업종지수 값이 비어 있음: {empty}')
    return out


# ── 계산 (순수 함수) ──────────────────────────────────────────────────────────

class _Ema:
    """원본 시트의 지수평균 — 첫 n칸은 비우고 n번째 칸이 단순평균, 다음부터 x × 2/(n+1) + 앞값 × (1 − 2/(n+1))"""

    def __init__(self, n):
        self.n, self.seed, self.v = n, [], None

    def push(self, x):
        if x is None:
            return None
        if self.v is None:
            self.seed.append(x)
            if len(self.seed) == self.n:
                self.v = sum(self.seed) / self.n
        else:
            self.v = x * (2 / (self.n + 1)) + self.v * (1 - 2 / (self.n + 1))
        return self.v


def _spread(r: list) -> float:
    """등락률 1~5위 합 ÷ n − 나머지 합 ÷ n. RANK와 같이 동점은 같은 순위라 5위가 둘이면 여섯이 들어간다."""
    top = sum(v for v in r if sum(1 for x in r if x > v) < TOP_K)
    return (top - (sum(r) - top)) / len(r)


def _pair_corr(cols: dict) -> float | None:
    """{업종: [하루 수익률 …]} → 모든 짝의 상관계수 평균"""
    z = {}
    for c, v in cols.items():
        m = sum(v) / len(v)
        s = math.sqrt(sum((x - m) ** 2 for x in v))
        if s:
            z[c] = [(x - m) / s for x in v]
    ks = list(z)
    cs = [sum(map(mul, z[a], z[b])) for i, a in enumerate(ks) for b in ks[i + 1:] if (a, b) not in SKIP_PAIRS]
    return sum(cs) / len(cs) if cs else None


def compute(closes: dict, rets: dict, since: str = '') -> list:
    """closes · rets {업종: {date: 값}} → 날짜별 지표 [{...}] (오름차순). since보다 앞선 날은 이어 계산만 하고 돌려주지 않는다.

    날짜 = 모든 업종에 종가가 있는 날. 등락률이 아직 안 올라온 마지막 날은 빼고, 중간이 비면 멈춘다(이어지는 값이 다 틀어진다)."""
    secs = list(closes)
    n = len(secs)
    days = sorted(set.intersection(*(set(closes[s]) for s in secs)))
    lack = [d for d in days[1:] if d >= CROWD_START and any(d not in rets[s] for s in secs)]
    if lack:
        if lack != days[-len(lack):]:
            raise ValueError(f'업종 등락률이 비어 있는 날: {lack[:5]}')
        days = days[:-len(lack)]
    out, idx = [], 1000.0
    e12, e26, e9 = _Ema(FAST), _Ema(SLOW), _Ema(SIG)
    for i, d in enumerate(days[1:], 1):
        spread = macd = sig = None
        top5 = None
        if d >= CROWD_START:
            r = [rets[s][d] for s in secs]
            spread = _spread(r)
            idx += 1 + spread
            a, b = e12.push(idx), e26.push(idx)
            macd = a - b if b is not None else None
            sig = e9.push(macd)
            top5 = [WI26.get(s, s) for s in sorted(secs, key=lambda s: -rets[s][d])[:TOP_K]]
        if d < since:
            continue
        corr = None
        if i >= CORR_N:
            w = days[i - CORR_N:i + 1]
            corr = _pair_corr({s: [closes[s][y] / closes[s][x] - 1 for x, y in zip(w, w[1:])] for s in secs})
        above = None
        if i + 1 >= BREADTH_MA:
            w = days[i + 1 - BREADTH_MA:i + 1]
            above = sum(closes[s][d] > sum(closes[s][x] for x in w) / BREADTH_MA for s in secs)
        breadth = None if above is None else above / n
        out.append({'base_date': d,
                    'spread': None if spread is None else round(spread, 6),
                    'spread_idx': None if spread is None else round(idx, 4),
                    'macd': None if macd is None else round(macd, 6),
                    'sig': None if sig is None else round(sig, 6),
                    'osc': None if sig is None else round(macd - sig, 6),
                    'corr30': None if corr is None else round(corr, 4),
                    'breadth': None if breadth is None else round(breadth, 4),
                    'n_above': above, 'n_sectors': n, 'top5': top5,
                    'regime': None if breadth is None else next(k for th, k in REGIMES if breadth >= th)})
    return out


# ── DB ────────────────────────────────────────────────────────────────────────

def sync_index(sb, start: str | None = None) -> int:
    """WICS 중분류 28개 지수 종가 — 저장된 마지막 날 15일 전부터(또는 start부터) 다시 받는다."""
    from collect_wics import WICS_MIDS
    if not start:
        last = sb.table(IDX).select('base_date').order('base_date', desc=True).limit(1).execute().data
        start = ((date.fromisoformat(last[0]['base_date']) - timedelta(days=15)).isoformat()
                 if last else DATA_START)
    fromdt = start.replace('-', '')
    with ThreadPoolExecutor(4) as ex:
        got = dict(zip(WICS_MIDS, ex.map(lambda c: fetch_wise(c, fromdt), list(WICS_MIDS))))
    rows = [{'base_date': d, 'mid_code': c, 'close_idx': v} for c, pts in got.items() for d, v in pts]
    for i in range(0, len(rows), 1000):
        sb.table(IDX).upsert(rows[i:i + 1000], on_conflict='base_date,mid_code').execute()
    empty = [c for c, pts in got.items() if not pts]
    log.info(f"[업종쏠림] WICS 지수 {len(rows)}행 ({start}~)" + (f" · 조회 실패 {empty}" if empty else ''))
    return len(rows)


def saved_day(sb) -> str:
    r = sb.table(MKT).select('base_date').order('base_date', desc=True).limit(1).execute().data
    return r[0]['base_date'] if r else ''


def run(write_days: int | None = WRITE_DAYS, dry: bool = False) -> dict:
    """전 기간을 받아 처음부터 다시 계산하고 최근 write_days일(None이면 전부)을 적는다 → {'date', 'days', 'last'}"""
    sb = get_supabase_client()
    if not dry:
        sync_index(sb)
    since = '' if write_days is None else (date.today() - timedelta(days=write_days)).isoformat()
    out = compute(fetch_grid(1), fetch_grid(2), since)
    if not out:
        raise RuntimeError('업종지수로 계산한 날이 없음')
    if not dry:
        for i in range(0, len(out), 500):
            sb.table(MKT).upsert(out[i:i + 500], on_conflict='base_date').execute()
    last = out[-1]
    log.info(f"[업종쏠림] {len(out)}일 {'계산(적지 않음)' if dry else '기록'} — 최신 {last['base_date']} 쏠림 {last['osc']} · "
             f"상관 {last['corr30']} · 120일선 위 {last['n_above']}/{last['n_sectors']} ({last['regime']})")
    return {'date': last['base_date'], 'days': len(out), 'last': last}


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    for _n in ('httpx', 'httpcore', 'hpack', 'urllib3'):
        logging.getLogger(_n).setLevel(logging.WARNING)
    run(None if '--backfill' in sys.argv else WRITE_DAYS, dry='--dry' in sys.argv)
