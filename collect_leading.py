"""태린이아빠 국내 전략 — 주도 업종 · RS · 후보 조건 (수급빈집 판정 직후, 18:50 잡)

원본: 2026-09-19 영상 「1년간 미장에서 52주 신고가 전략, 다음을 위해 전략 업그레이드」 1:30~7:00
  ① 주도 업종 = [6개월 수익률 ÷ 하방 표준편차 순위] ∩ [장 마감 후 기관·외국인 수급을 쪼개 보아 꾸준히 매수가
     들어오는 섹터] — '매수'는 2024-10 영상 방식("이때 매수만 본다": 사모·투신·연금·외국인 매수 순위)
     '두 가지의 교집합을 주도 업종'이라고 했다 — 업종 상대강도는 조건이 아니다(아래 구현 참고)
     (11일선·20일선·10주선 위 여부도 같이 본다)
  ② 그 안에서 수급 오실레이터 빈집
  ③ 확률 높이기 — 거래대금 상위 · 컨센 상향 · 250일 신고가 중 하나
  매일 보는 목록 — RS 70 이상이면서 그날 기관·외국인 매수 150위 안이고 수급이 빈 종목(후보 B)
  + 군집 현상(같은 색깔 종목들이 무리 지어 신고가)

구현 — 12-27에 원본 코드 · 저장 숫자와 다시 맞췄다(docs/original_logic.md에 근거와 대조 결과)
  - 업종 = WICS 중분류 28개. 지수는 FnGuide 공식 WICS 지수(wiseindex GetIndexPerformanceChart, term=3)를
    쌓아 둔 wics_index_daily에 이어 붙여 꼭 126거래일로 잰다.
  - 모멘텀 순위 = 원본 업종 코드의 Sortino 그대로: 일간수익률 평균 × 252 ÷ (내린 날 수익률만의 표준편차 × √252).
    (12-24까지는 6개월 수익률 ÷ √평균(min(r,0)²) — 상위 10은 평균 9.8개 같지만 순위가 조금 달랐다)
  - 매수 순위 = 원본 매수 목록 셋(기관 시총대비 평균 등수 · 기관 금액 평균 등수 · 외국인 금액)의 상위 50종목에
    든 종목 수를 업종별로 최근 5거래일 더한 순서. 기관 = 사모 · 투신 · 연기금, 평균 등수 = 세 등수의 평균.
    (12-24까지는 7개 지표를 업종 합계로 20거래일 더한 백분위 — 재료는 같지만 원본에 없는 셈이었다)
    ⚠ 목록과 50위는 원본, '종목 수를 5거래일 더하기'는 원작자가 눈으로 하는 일을 숫자로 옮긴 것이다.
  - RS = 원저자가 매일 쓰는 코드(2026-08 판) 그대로: ln(종목 ÷ 코스피)가 자기 60 · 120 · 250거래일 평균보다
    얼마나 위인지 셋을 평균, 0~100 눈금 = 100 ÷ (1 + e^(−x ÷ 12)), 70 이상이 강한 종목. 코스닥 종목도 코스피와
    견준다. 250일이 안 된 종목은 잴 수 있는 기간만 평균하고, 60일이 안 되면 비운다(원본과 같게).
    ⚠ 12-24 판정까지는 같은 원저자의 옛 판(52거래일 하나)을 썼다 — 원본 10-28 · 12-23 목록과 견주니 새 판만
    종목 수 · 순서까지 같았다. 그 앞 행은 IBD 방식(rsm이 없다).
  - 후보 B의 150위 = 위 매수 목록 셋의 150위(원본 상대강도 파일이 담는 150종목). 순매수 순위가 아니다.
  - 업종 상대강도 70은 조건이 아니다(12-27 사용자 "원본만 동일해야" → 12-26에 넣었던 것을 뺐다). 원본 업종 코드는
    상대강도 70 이상을 모멘텀과 따로 된 목록으로 보여 줄 뿐이고, 원저자가 반도체 · 데이터센터를 주도 업종이라고
    말한 2026-09-18에 원본 자료로 잰 값은 KODEX 반도체 52 · AI전력핵심설비 40이다.
  ⚠ 주도 업종 기준(모멘텀 · 매수 각 상위 10)은 원본에 수치가 없어 정한 값이다.

출력
  - leading_sectors: 판정일별 중분류 28개 보드
  - market_data.lead_flags(판정일 행): {lead, mid, rs, rsm, bl, tv, tvu, nb, cons, nh, cl}
    rs = 상대강도 0~100, rsm = 눈금으로 바꾸기 전 값(코스피와 견준 힘이 60 · 120 · 250일 평균보다 몇 % 위인지)
    bl = 든 매수 목록 — c 기관 시총대비 · a 기관 금액 · f 외국인 금액 150위(없으면 빈 글자). 후보 B의 조건
    tvu = 오른 종목 중 거래대금 상위 100, tv · nb = 거래대금 · 순매수 150위(12-24 판정까지의 후보 B, 지금은 참고)
    br = 매수 목록 셋의 상위 50 안 순위 {d 날짜, c, a, f}, tvr = tvu 안 순위(1~100) — 든 종목에만 있다. 화면 '많이 산 종목'
    cl = 소분류 신고가 군집(09-19 회원 영상 — 후보 A의 OR 조건)
    sv = 원저자 '일관성' 시트 매도 규칙 옆에 보여줄 사실(sell_facts — KIS 일봉·주봉, 판정 없음). 10-03 추가
    후보 판정(빈집·후보A·후보B)은 화면이 수급 위치·칸(flow_gauge)과 합쳐 계산한다(config.js flowIsEmpty·taerinEval).
"""

import logging
import math
import statistics
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import requests

from db_client import get_supabase_client
from db_utils import fetch_all_pages

log = logging.getLogger(__name__)

WISE_URL = 'https://www.wiseindex.com/Index/GetIndexPerformanceChart'
WISE_HDR = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://www.wiseindex.com/Index/Index',
            'X-Requested-With': 'XMLHttpRequest'}

LEAD_MOM_TOP = 10    # 모멘텀 순위 상위 N개 중분류(28개 중 약 1/3)
LEAD_BUY_TOP = 10    # 매수 순위 상위 N개 중분류
FLOW_DAYS = 20       # 수급 꾸준함을 보는 거래일
FLOW_POS_MIN = 12    # 그중 기관+외국인 순매수가 플러스인 날이 이 이상(60%)이고 누적도 플러스
NH_DAYS = 5          # 신고가 군집을 세는 거래일
RANK_TOP = 150       # 매수 목록 · 거래대금 · 순매수 상위 기준(원본 "150등 이내")
TV_UP_TOP = 100      # 오른 종목 중 거래대금 상위 — 원본 '당일 거래대금 상위 + 상승' 목록이 늘 100종목
LIST_TOP = 50        # 업종을 볼 때 매수 목록의 깊이 — 원본 목록 50종목 · 색칠도 50위까지
LIST_DAYS = 5        # 매수가 꾸준한지 보는 거래일 — 원본 파일이 하루 한 장씩 남겨 두는 날 수
CLUSTER_MIN = 3      # 신고가 군집 = 같은 WICS 소분류에서 최근 NH_DAYS일 52주 신고가 종목이 이 이상
                     # (원본에 수치 없음 — "같은 색깔 종목들이 무리 지어 신고가", 09-19 회원 영상)
CONS_DAYS = 30       # 컨센 상향으로 보는 최근 기간(달력일)
RS_WORKERS = 8
RS_WINS = (60, 120, 250)   # 상대강도 평균 기간(거래일) · RS_MIN = 최소 거래일 · RS_SCALE = 0~100 눈금의 기울기 — 원저자 코드 값
RS_MIN = 60     # 원본 코드에는 63일로 적혀 있지만 상장 전을 0으로 채운 표라 그 줄은 늘 지나간다 — 60일 평균만 나오면 값이 있다
RS_SCALE = 12
MOM_DAYS = 126       # 업종 모멘텀 기간(거래일) — 원저자 업종 ETF 코드 값
KOSPI_BACK = 490     # 코스피를 거슬러 받는 달력일 — close_history가 들고 있는 320거래일보다 넉넉하게
WICS_BACK = 230      # 업종 지수를 거슬러 읽는 달력일 — 126거래일(긴 연휴 포함)보다 넉넉하게


def _thread_client():
    from collect_flow_empty import _thread_client as tc
    return tc()


# ══════════════════════════════════════════════════════════════════════════════
#  ① 주도 업종
# ══════════════════════════════════════════════════════════════════════════════

def fetch_mid_series(dt: str, names: dict | None = None) -> dict:
    """WICS 중분류 28개 지수 6개월 일별 → {code: (name, [(date, close)…])}

    names = {중분류코드: companies.wics_mid} — 화면이 이 이름으로 거르므로 DB 표기를 우선한다
    (분류표는 '호텔,레스토랑,레저 등', DB는 '호텔,레스토랑,레저등'처럼 띄어쓰기가 다를 수 있다).
    """
    from collect_wics import WICS_MIDS
    names = names or {}

    def one(code):
        for attempt in range(3):
            try:
                r = requests.get(WISE_URL, params=dict(dt=dt, fromdt='', term='3', sec_cd=code, ceil_yn=0),
                                 headers=WISE_HDR, timeout=15)
                j = r.json()
                pts = [(datetime.utcfromtimestamp(ms / 1000 + 9 * 3600).strftime('%Y-%m-%d'), float(v))
                       for ms, v, *_ in j.get('data') or [] if v is not None]
                name = names.get(code) or WICS_MIDS[code]
                return code, (name, pts)
            except Exception as e:
                err = e
                time.sleep(1 + attempt)
        log.warning(f'[주도업종] {code} 지수 조회 실패: {err}')
        return code, (names.get(code) or WICS_MIDS[code], [])

    with ThreadPoolExecutor(4) as ex:
        return dict(ex.map(one, list(WICS_MIDS)))


def _ma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def sortino(closes: list) -> float | None:
    """원본 업종 코드의 Sortino — 평균 × 252 ÷ (내린 날 수익률의 표본 표준편차 × √252). 내린 날이 5일 미만이면 None."""
    rets = [b / a - 1 for a, b in zip(closes, closes[1:])]
    down = [r for r in rets if r < 0]
    if len(down) < 5:
        return None
    dev = statistics.stdev(down) * math.sqrt(252)
    return statistics.fmean(rets) * 252 / dev if dev else None


def sector_momentum(series: dict) -> dict:
    """최근 126거래일 Sortino 순위 + 이평선 위 여부 → {code: {...}}. 지수가 101일이 안 되면 뺀다(원본과 같게)."""
    out = {}
    for code, (name, pts) in series.items():
        pts = pts[-MOM_DAYS:]
        closes = [v for _, v in pts]
        if len(closes) < MOM_DAYS * 0.8:
            continue
        down = [b / a - 1 for a, b in zip(closes, closes[1:]) if b < a]
        last = closes[-1]
        ma = {n: _ma(closes, n) for n in (11, 20, 50)}
        out[code] = {
            'name': name, 'last_date': pts[-1][0], 'ret_6m': (last / closes[0] - 1) * 100,
            'down_dev': statistics.stdev(down) * 100 if len(down) > 1 else 0.0,
            'score': sortino(closes),
            'above_ma11': ma[11] is not None and last >= ma[11],
            'above_ma20': ma[20] is not None and last >= ma[20],
            'above_ma50': ma[50] is not None and last >= ma[50],
            'ret_1d': (closes[-1] / closes[-2] - 1) * 100,
            # 시황 카드 6개월 추이 — 첫날=1 정규화
            'spark': [round(v / closes[0], 4) for v in closes],
        }
    ranked = sorted((c for c in out if out[c]['score'] is not None), key=lambda c: -out[c]['score'])
    for i, c in enumerate(ranked, 1):
        out[c]['mom_rank'] = i
    for c in out:
        out[c].setdefault('mom_rank', None)
        out[c]['n_sectors'] = len(ranked)
    return out


def join_series(sb, series: dict, target: str) -> dict:
    """방금 받은 6개월 지수를 쌓아 둔 지수(wics_index_daily)에 덮어 이어 붙인다 → {중분류: (이름, [(iso, 지수)…])}

    6개월 자료(term=3)는 때에 따라 118~126개라 126거래일을 재기에 모자라는 날이 있다.
    """
    past = defaultdict(dict)
    try:
        since = (date.fromisoformat(target) - timedelta(days=WICS_BACK)).isoformat()
        for r in fetch_all_pages(sb.table('wics_index_daily').select('base_date,mid_code,close_idx')
                                 .gte('base_date', since).lte('base_date', target)
                                 .order('base_date').order('mid_code')):
            past[r['mid_code']][r['base_date']] = float(r['close_idx'])
    except Exception as e:
        log.warning(f'[주도업종] 쌓아 둔 업종 지수 조회 실패 — 방금 받은 6개월만 씁니다: {e}')
    return {c: (name, sorted({**past.get(c, {}), **{d: v for d, v in pts if d <= target}}.items()))
            for c, (name, pts) in series.items()}


def is_leading(mom_rank, buy_rank) -> bool:
    """주도 업종 = 모멘텀 상위 10 ∩ 매수 상위 10. 원저자가 말한 두 가지뿐이다 — 다른 조건을 더하지 말 것"""
    return bool(mom_rank and mom_rank <= LEAD_MOM_TOP and buy_rank and buy_rank <= LEAD_BUY_TOP)


def _load_window(companies: list, since: str) -> list:
    """최근 구간 market_data — 업종 수급·신고가 군집·거래대금/순매수 순위용."""
    codes = [c['code'] for c in companies]

    def page(chunk):
        return fetch_all_pages(
            _thread_client().table('market_data')
              .select('stock_code,base_date,price,high_price,low_price,market_cap,trading_value,volume,'
                      'foreign_net_buy,institution_net_buy,hgpr_cls,price_change_rate,'
                      'pef_buy_amt,trust_buy_amt,pension_buy_amt,foreign_buy_amt')
              .in_('stock_code', chunk).gte('base_date', since)
              .order('base_date').order('stock_code'))
    rows = []
    with ThreadPoolExecutor(4) as ex:
        for part in ex.map(page, [codes[i:i + 200] for i in range(0, len(codes), 200)]):
            rows += part
    return rows


BUY3 = ('pef_buy_amt', 'trust_buy_amt', 'pension_buy_amt')   # 사모·투신·연기금 매수대금(백만원)


def sector_interest(rows: list, mid_of: dict, target: str) -> dict:
    """업종 관심도 — 원본 「외국인기관수급오실레이터 (업종)」 업종비중 시트.

    rows에는 스팩 · 리츠도 들어온다 — 원본 업종 거래대금이 센다. mid_of는 판정일의 업종 하나를 20일 모두에 쓴다(원본과 같음).
    값이 여러 묶음이면(튜플) 그 묶음마다 더한다 — sector_tv.py가 대 · 중 · 소분류와 업종지수를 한 번에 셈한다.
    둘 다 장부(original_basis.py)에서 온다. 지난 날 거래대금은 확정값, 판정일은 장 마감 값이다(collect_flow_empty.sync_buy).
    거래대금: 판정일 합, 최근 5·20거래일 평균(판정일 포함 — DataGuide 5일평균거래대금과 같게).
      원본은 '최근일 − 5일평균', '최근일 − 20일평균'(억원)을 본다.
    연기금·사모·투신 매수대금('1일 유동성 투여'): 늘 판정일 **앞** 거래일의 합. 원본 식이 판정일 열을 건너뛰고
      그 앞 열부터 읽는다 — 다음 날 아침 판정일 값이 들어온 뒤에 다시 계산해도 하루 전 것을 쓴다.
      buy3_avg5 = 세 투자자 × 5거래일 15칸의 평균. 하루 합의 평균보다 3분의 1이지만 원본 식 그대로다('최근일 − 5일 평균').
      2026-09-28~12-27에는 하루 합의 5일 평균으로 바꿔 계산했다가 사용자 결정으로 되돌렸다 — 다시 '고치지' 말 것.
    """
    days = sorted({r['base_date'] for r in rows if r['base_date'] <= target})
    tv = defaultdict(lambda: defaultdict(float))
    buy = defaultdict(lambda: defaultdict(float))
    buy_rows = defaultdict(int)
    for r in rows:
        mids = mid_of.get(r['stock_code'])
        if not mids or r['base_date'] > target:
            continue
        mids = (mids,) if isinstance(mids, str) else mids
        if r['trading_value']:
            for mid in mids:
                tv[mid][r['base_date']] += r['trading_value']
        vals = [r.get(k) for k in BUY3]
        if any(v is not None for v in vals):
            for mid in mids:
                buy[mid][r['base_date']] += sum(v or 0 for v in vals) * 1e6
            buy_rows[r['base_date']] += 1
    # 매수대금이 '대부분 종목'에 있는 날만 — 일부만 채워진 날(수집 도중·당일)은 합이 작게 나온다
    top = max(buy_rows.values(), default=0)
    buy_days = [d for d in days if d < target and buy_rows.get(d, 0) >= top * 0.9] if top else []
    tv_days = days[-20:]
    out = {}
    for mid in set(tv) | set(buy):
        t = tv[mid]
        o = {'tv_now': t.get(target)}
        for n in (5, 20):
            w = [t.get(d, 0.0) for d in tv_days[-n:]]          # 거래가 한 건도 없던 날은 0(작은 묶음에만 있다)
            o[f'tv_avg{n}'] = sum(w) / len(w) if len(w) == n else None
        if buy_days:
            b = buy[mid]
            bd = buy_days[-1]
            w = [b.get(d, 0.0) for d in buy_days[-5:]]
            o.update(buy_date=bd, buy3_now=b.get(bd, 0.0),
                     buy3_avg5=sum(w) / (5 * len(BUY3)) if len(w) == 5 else None)
        out[mid] = o
    return out


def nh_clusters(rows: list, ind_of: dict, target: str) -> dict:
    """WICS 소분류별 최근 NH_DAYS거래일 52주 신고가 종목 수 → {소분류: 수} (CLUSTER_MIN 이상만).

    원본 09-19 회원 영상: '어떤 섹터가 군집 현상이 있는데 그 군집 현상에 있는 것 중에서 빈집'이
    후보 A의 확률 높이기(OR) 조건 중 하나. 중분류(newhigh_5d)는 너무 넓어 소분류로 센다.
    """
    days = sorted({r['base_date'] for r in rows if r['base_date'] <= target})[-NH_DAYS:]
    hit = defaultdict(set)
    for r in rows:
        if r['base_date'] in days and r.get('hgpr_cls') == '신고가':
            ind = ind_of.get(r['stock_code'])
            if ind:
                hit[ind].add(r['stock_code'])
    return {ind: len(c) for ind, c in hit.items() if len(c) >= CLUSTER_MIN}


def sector_flows(rows: list, mid_of: dict, target: str):
    """업종별 최근 FLOW_DAYS일 기관+외국인 순매수 꾸준함 + 최근 NH_DAYS일 신고가 군집."""
    days = sorted({r['base_date'] for r in rows if r['base_date'] <= target})
    flow_days = [d for d in days
                 if sum(1 for r in rows if r['base_date'] == d and r['foreign_net_buy'] is not None) > 0][-FLOW_DAYS:]
    nh_days = set(days[-NH_DAYS:])
    fset = set(flow_days)

    daily = defaultdict(float)                 # (mid, date) → 순매수(원)
    cap = defaultdict(float)                   # mid → 판정일 시총
    nstk = defaultdict(set)
    nh = defaultdict(set)
    for r in rows:
        mid = mid_of.get(r['stock_code'])
        if not mid:
            continue
        d = r['base_date']
        if d in fset and r['price'] and (r['foreign_net_buy'] is not None or r['institution_net_buy'] is not None):
            daily[(mid, d)] += ((r['foreign_net_buy'] or 0) + (r['institution_net_buy'] or 0)) * r['price']
        if d == target:
            cap[mid] += r['market_cap'] or 0
            nstk[mid].add(r['stock_code'])
        if d in nh_days and r.get('hgpr_cls') == '신고가':
            nh[mid].add(r['stock_code'])

    out = {}
    for mid in set(m for m, _ in daily) | set(cap):
        vals = [daily.get((mid, d), 0.0) for d in flow_days]
        cum = sum(vals)
        out[mid] = {
            'flow_pos_days': sum(1 for v in vals if v > 0), 'flow_days': len(flow_days),
            'flow_cum': int(cum), 'flow_cum_ratio': (cum / cap[mid] * 100) if cap[mid] else None,
            'newhigh_5d': len(nh[mid]), 'n_stocks': len(nstk[mid]),
        }
    return out, flow_days


# ══════════════════════════════════════════════════════════════════════════════
#  RS — 코스피 대비 맨스필드 (KIS 일봉, 수정주가) + 종목 매도 조건 재료 (KIS 일봉·주봉)
# ══════════════════════════════════════════════════════════════════════════════

def _chart(code: str, start: str, end: str, div: str) -> list:
    """KIS 기간별 시세(수정주가) — 최근→과거 [{d, o, h, l, c}].
    div: 'D' 일봉(한 번에 최대 100개) · 'W' 주봉(날짜 = 그 주 월요일, 이번 주는 진행 중인 봉)."""
    from managers import kis_auth
    d = kis_auth.call_api(tr_id='FHKST03010100', path='quotations/inquire-daily-itemchartprice', code=code,
                          extra_params={'FID_INPUT_DATE_1': start, 'FID_INPUT_DATE_2': end,
                                        'FID_PERIOD_DIV_CODE': div, 'FID_ORG_ADJ_PRC': '0'})
    out = []
    for r in (d or {}).get('output2') or []:
        try:
            o, h, l, c = (float(r.get(k) or 0) for k in ('stck_oprc', 'stck_hgpr', 'stck_lwpr', 'stck_clpr'))
        except ValueError:
            continue
        if r.get('stck_bsop_date') and c > 0:
            # 거래 없는 날(정지)은 시가·고가·저가가 0 — 종가 하나짜리 봉으로 본다(양봉·음봉 아님)
            out.append({'d': r['stck_bsop_date'], 'o': o or c, 'h': h or c, 'l': l or c, 'c': c})
    return out


def sell_facts(day: list, wk: list, target: str, krx: tuple | None = None) -> dict | None:
    """원저자 '일관성' 시트(외국인기관수급오실레이터 700) 매도 규칙 옆에 보여줄 사실 — 판정일 기준.
    판정은 하지 않는다: 원본은 글로 적은 규칙이라 수치 기준이 없다(10-03 사용자 결정 '원본 문장 + 사실만').
    화면(investment.js 내 종목 현황 '매매 규칙')이 원문과 함께 보여준다. 판정일 일봉이 없으면 None.

      d_o·d_c·d_pc       판정일 시가·종가 · 전날 종가                 m5·m10  5일선·10일선(종가 평균)
      w_d·w_o·w_c·w_pc   이번 주(그 주 월요일)·시가·종가 · 지난주 종가   w10     10주선(주봉 종가 10개 평균)
      yb {d, o, c}       이번 주 앞에서 가장 가까운 주봉 양봉 — '주봉상 직전 양봉'
      hi·hi_d·hi_w       52주(이번 주 포함 주봉 52개) 최고가와 그날. 일봉(100거래일)에 없으면 그 주 월요일, hi_w=True

    krx = 판정일 market_data (종가, 고가, 저가). KIS 일봉의 당일 봉 종가는 정규장 종가와 다르다(10-03 실측:
    10-02 원익IPS 일봉 239,500 · 네이버 239,500 vs 정규장 237,000 — 시간외·대체거래소가 섞인 값). 지난 날 종가와
    시가는 정규장과 같아(5종목 4일 대조) 당일 봉의 종가·고가·저가와 이번 주 종가만 정규장 값으로 맞춘다.
    """
    t = target.replace('-', '')
    if len(day) < 2 or day[0]['d'] != t or len(wk) < 2:
        return None
    if krx and krx[0]:
        c, h, l = krx
        day = [dict(day[0], c=c, h=h or day[0]['h'], l=l or day[0]['l'])] + day[1:]
        if wk[0]['d'] <= t:
            wk = [dict(wk[0], c=c, h=max(wk[0]['h'], h or 0))] + wk[1:]
    iv = lambda v: None if v is None else int(round(v))
    closes = [b['c'] for b in day]
    ma = lambda n: sum(closes[:n]) / n if len(closes) >= n else None
    hi = max(b['h'] for b in wk[:52])
    hd = next((b['d'] for b in day if b['h'] >= hi), None)            # 최근 쪽부터 — 같은 값이면 가까운 날
    hw = None if hd else next((b['d'] for b in wk[:52] if b['h'] >= hi), None)
    yb = next((b for b in wk[1:] if b['c'] > b['o']), None)            # 직전 양봉(범위 제한 없음)
    return {
        'd_o': iv(day[0]['o']), 'd_c': iv(day[0]['c']), 'd_pc': iv(day[1]['c']),
        'm5': iv(ma(5)), 'm10': iv(ma(10)),
        'w_d': wk[0]['d'], 'w_o': iv(wk[0]['o']), 'w_c': iv(wk[0]['c']), 'w_pc': iv(wk[1]['c']),
        'w10': iv(sum(b['c'] for b in wk[:10]) / 10) if len(wk) >= 10 else None,
        'yb': {'d': yb['d'], 'o': iv(yb['o']), 'c': iv(yb['c'])} if yb else None,
        'hi': iv(hi), 'hi_d': hd or hw, 'hi_w': bool(hw),
    }


def kospi_closes(sb, start: str, target: str) -> dict:
    """코스피 일별 종가 {YYYYMMDD: 값} — KIS 지수. 못 받으면 피어앤그리드 표에 쌓인 값으로 대신한다."""
    from collect_fear_greed import _fetch_index
    t = target.replace('-', '')
    try:
        out = _fetch_index('0001', start, t)
    except Exception as e:
        log.warning(f'[RS] 코스피 지수 조회 오류: {e}')
        out = {}
    if target not in out:
        since = f'{start[:4]}-{start[4:6]}-{start[6:]}'
        rows = fetch_all_pages(sb.table('fear_greed_daily').select('base_date,kospi')
                               .gte('base_date', since).lte('base_date', target).order('base_date'))
        out = {**{r['base_date']: float(r['kospi']) for r in rows if r.get('kospi')}, **out}
    return {d.replace('-', ''): v for d, v in out.items()}


def stock_rs(closes: dict, kospi: dict, target: str, price: float | None = None) -> tuple | None:
    """원저자 상대강도 → (0~100 눈금, 눈금 전 %). 코스피와 함께 거래된 날이 60일이 안 되거나 판정일 값이 없으면 None.

    closes = {YYYYMMDD: 수정종가} 약 1년치, price = 판정일 정규장 종가 — KIS 당일 봉은 시간외가 섞여 바꿔 넣는다.
    ln(종목 ÷ 코스피)가 자기 60 · 120 · 250거래일 평균보다 얼마나 위인지(×100)를 평균한다. 반올림도 원본 순서대로.
    """
    t = target.replace('-', '')
    days = sorted((d for d in closes if d <= t and closes[d] > 0 and kospi.get(d)), reverse=True)
    if len(days) < RS_MIN or days[0] != t:
        return None
    rel = [math.log((price if price and d == t else closes[d]) / kospi[d]) for d in days[:max(RS_WINS)]]
    vals = [round((rel[0] - sum(rel[:n]) / n) * 100, 2) for n in RS_WINS if len(rel) >= n]
    raw = round(sum(vals) / len(vals), 2)
    return round(100 / (1 + math.exp(-raw / RS_SCALE)), 2), raw


def rs_and_sell(codes: list, price_now: dict, target: str, krx_now: dict | None = None,
                kospi: dict | None = None, hist=None) -> tuple:
    """종목마다 KIS 주봉(1년) + 일봉(100거래일) 한 번씩 — 1년치 종가는 close_history가 이어 붙인다(hist를 고쳐 쓴다).
    → (상대강도 {코드: (rs, rsm)} — stock_rs, 매도 규칙 사실 {코드: sell_facts})"""
    from close_history import CloseHistory, extend
    end = date.today().strftime('%Y%m%d')
    w_start = (date.today() - timedelta(days=400)).strftime('%Y%m%d')
    d_start = (date.today() - timedelta(days=160)).strftime('%Y%m%d')
    hist = CloseHistory() if hist is None else hist
    if not (kospi or {}).get(target.replace('-', '')):
        log.error(f'[RS] {target} 코스피 종가가 없어 상대강도를 비워 둡니다')
        kospi = {}

    def one(code):
        try:
            day = _chart(code, d_start, end, 'D')
        except Exception:
            day = []
        try:
            wk = _chart(code, w_start, end, 'W')
        except Exception:
            wk = []
        sv = sell_facts(day, wk, target, (krx_now or {}).get(code)) if wk else None
        closes = extend(hist.get(code), day, lambda s, e: _chart(code, s, e, 'D')) if day else None
        return code, closes, sv

    rs, sell = {}, {}
    t0 = time.time()
    with ThreadPoolExecutor(RS_WORKERS) as ex:
        for code, closes, sv in ex.map(one, codes):
            if closes:
                hist.put(code, closes)
                v = stock_rs(closes, kospi, target, price_now.get(code))
                if v is not None:
                    rs[code] = v
            if sv:
                sell[code] = sv
    log.info(f'[RS·매도규칙] {len(codes)}종목 주봉·일봉 조회 {time.time() - t0:.0f}초 → RS {len(rs)}종목 · 매도 규칙 사실 {len(sell)}종목')
    return rs, sell


def cons_up_codes(sb, target: str) -> set:
    """판정일까지 CONS_DAYS일(원본 '1개월 컨센') 안에 영업이익 추정치가 상향된 종목.
    오늘이 아니라 판정일부터 센다 — 주말에 다시 계산하면 창이 밀려 상향 종목이 빠졌다(12-26, 12-24 판정 16 → 9종목)."""
    since = (date.fromisoformat(target) - timedelta(days=CONS_DAYS)).isoformat()
    rows = fetch_all_pages(sb.table('estimate_revisions')
                           .select('stock_code,new_est_date,op_profit_change_pct')
                           .gte('new_est_date', since).lte('new_est_date', target).order('new_est_date').order('stock_code'))
    return {r['stock_code'] for r in rows if (r['op_profit_change_pct'] or 0) > 0}


# ══════════════════════════════════════════════════════════════════════════════
#  실행
# ══════════════════════════════════════════════════════════════════════════════

def _has_board_ext(sb) -> bool:
    """sql/sector_board.sql 실행 여부 — 없으면 오늘 등락·관심도 컬럼만 빼고 기록한다."""
    try:
        sb.table('leading_sectors').select('tv_now').limit(1).execute()
        return True
    except Exception:
        return False


def _has_schema(sb) -> bool:
    try:
        sb.table('market_data').select('lead_flags').limit(1).execute()
        sb.table('leading_sectors').select('mid_code').limit(1).execute()
        return True
    except Exception:
        return False


def _rank_desc(vals: dict) -> dict:
    """엑셀 RANK와 같은 등수 — 큰 값이 1위, 같은 값은 같은 등수"""
    first = {}
    for i, v in enumerate(sorted(vals.values(), reverse=True), 1):
        first.setdefault(v, i)
    return {k: first[v] for k, v in vals.items()}


def buy_lists(rows: list) -> dict:
    """하루치 매수 목록 셋 → {'c': 기관 시총대비, 'a': 기관 금액, 'f': 외국인 금액} (각 종목코드, 1위부터 RANK_TOP개)

    원본 「종목피킹」 유동성 컨셉 시트 — 사모 · 투신 · 연기금 매수대금(과 ÷ 시가총액)의 등수를 각각 매겨 셋을 평균한다.
    10-01~10-08 닷새를 원본에 저장된 등수와 견주면 세 목록 상위 50종목 750칸 중 749칸이 같다.
    """
    ok = [r for r in rows if r.get('market_cap') and all(r.get(k) is not None for k in BUY3)]
    if not ok:
        return {}

    def avg_rank(per_cap):
        rk = [_rank_desc({r['stock_code']: r[k] / r['market_cap'] if per_cap else r[k] for r in ok}) for k in BUY3]
        return {r['stock_code']: sum(x[r['stock_code']] for x in rk) for r in ok}
    score = {'c': avg_rank(True), 'a': avg_rank(False),
             'f': _rank_desc({r['stock_code']: r.get('foreign_buy_amt') or 0 for r in ok})}
    return {k: sorted(m, key=lambda c: (m[c], c))[:RANK_TOP] for k, m in score.items()}


def list_ranks(lists: dict) -> dict:
    """{종목코드: {'d': 목록 날짜, 'c'·'a'·'f': 그 목록에서 몇 위}} — 가장 최근 날의 매수 목록 셋에서 상위 LIST_TOP 안만.

    원본은 목록 셋을 50종목씩 나란히 두고 하나씩 수급 차트를 연다 → 화면 taerin-picks.js '많이 산 종목'이 이 차례로 보여 준다.
    """
    if not lists:
        return {}
    d, out = max(lists), {}
    for k, codes in lists[d].items():
        for i, c in enumerate(codes[:LIST_TOP], 1):
            out.setdefault(c, {'d': d})[k] = i
    return out


def buy_lists_by_day(rows: list, target: str) -> dict:
    """{날짜: buy_lists} — 매수대금이 대부분 종목에 있는 최근 LIST_DAYS거래일(판정일까지).

    매수대금은 KIS가 전 거래일까지만 주는 날이 있어, 그런 날은 하루 앞선 날이 최신이 된다.
    """
    by = defaultdict(list)
    for r in rows:
        if r['base_date'] <= target and r.get('pef_buy_amt') is not None:
            by[r['base_date']].append(r)
    top = max(map(len, by.values()), default=0)
    days = sorted(d for d, v in by.items() if len(v) >= top * 0.9)[-LIST_DAYS:]
    return {d: buy_lists(by[d]) for d in days}


def buy_ranks(lists: dict, mid_of: dict) -> dict:
    """업종별 매수 순위 → {mid: (순위, 종목 수 합)} — 매수 목록 셋의 상위 LIST_TOP에 든 종목 수를 날마다 더한다.
    같으면 최근 날에 더 많은 업종이 앞. 하나도 없는 업종은 순위를 매기지 않는다."""
    if len(lists) < LIST_DAYS:
        log.warning(f'[주도업종] 매수대금이 있는 날이 {len(lists)}일뿐 — 있는 날로 매수 순위를 셉니다')
    n, last = defaultdict(int), defaultdict(int)
    newest = max(lists, default=None)
    for d, ls in lists.items():
        for codes in ls.values():
            for c in codes[:LIST_TOP]:
                mid = mid_of.get(c)
                if mid:
                    n[mid] += 1
                    last[mid] += d == newest
    order = sorted(n, key=lambda m: (-n[m], -last[m], m))
    return {m: (i, n[m]) for i, m in enumerate(order, 1)}


EMPTY_MAX_FILL = 2   # 수급 위치가 없는 옛 행의 빈집 = 수급 칸 2개 이하 (config.js FLOW_EMPTY_MAX_FILL과 같게)


def _is_empty(gauge: dict | None, pctl) -> bool:
    """빈집 = 수급 위치 P25 미만(원본 가로바 파란 칸, 10-29 사용자 결정) — config.js flowIsEmpty와 같게.
    위치가 없는 옛 행은 칸 2개 이하, 칸도 없으면 자기 이력 백분위 50 미만."""
    from collect_flow_empty import POS_EMPTY
    if gauge and gauge.get('p') is not None:
        return gauge['p'] < POS_EMPTY
    if gauge and gauge.get('lv') and gauge.get('cur') is not None:
        return sum(1 for v in gauge['lv'] if v is not None and gauge['cur'] >= v) <= EMPTY_MAX_FILL
    return pctl is not None and pctl < 50


def _count_stages(sb, board: dict, mid_of: dict, target: str):
    """중분류별 빈집·'이제 시작'(수급 단계) 종목 수 — 판정일 수급 칸을 읽는다.

    빈집 = 수급 위치 P25 미만(최근 60거래일 하위 25%, 원본 가로바 파란 칸 — 10-29) — 화면 config.js
    flowIsEmpty와 같다(바꾸면 둘 다). 위치가 없는 옛 행은 칸 2개 이하·백분위 50 미만으로 대신한다.
    빈집 판정(collect_flow_empty)이 같은 잡에서 먼저 돈다.
    """
    from collect_flow_empty import _stage
    rows = fetch_all_pages(
        sb.table('market_data').select('stock_code,flow_pctl,flow_gauge')
          .eq('base_date', target).not_.is_('flow_quad', 'null').order('stock_code'))
    n_empty, n_start = defaultdict(int), defaultdict(int)
    for r in rows:
        mid = mid_of.get(r['stock_code'])
        if not mid:
            continue
        if _is_empty(r.get('flow_gauge'), r['flow_pctl']):
            n_empty[mid] += 1
        if _stage(r.get('flow_gauge')) == 'start':
            n_start[mid] += 1
    for c, b in board.items():
        b['n_empty'], b['n_start'] = n_empty[c], n_start[c]
    if not rows:
        log.warning(f'[주도업종] {target} 빈집 판정이 없어 업종별 빈집·이제 시작 수를 0으로 둡니다')


def _stored_rs(sb, target: str) -> tuple:
    """그날 저녁에 적어 둔 상대강도와 매도 조건 재료 → (rs_map, sv_map). 종가가 그대로라 다시 셈해도 같은 값이다."""
    rs_map, sv_map = {}, {}
    for r in fetch_all_pages(sb.table('market_data').select('stock_code,lead_flags').eq('base_date', target)
                             .not_.is_('lead_flags', 'null').order('stock_code')):
        f = r['lead_flags']
        rs_map[r['stock_code']] = (f.get('rs'), f.get('rsm'))
        if f.get('sv') is not None:
            sv_map[r['stock_code']] = f['sv']
    return rs_map, sv_map


def run(dry: bool = False, rs: bool = True, keep_rs: bool = False) -> dict:
    """keep_rs = 저녁에 셈한 상대강도를 이어 쓴다(다음 날 아침 매수대금만 새로 들어온 때 — 종목별 KIS 조회 없음)."""
    sb = get_supabase_client()
    log.info('=== [주도업종] 태린이아빠 전략 조건 계산 시작 ===')
    if not dry and not _has_schema(sb):
        log.warning('[주도업종] sql/leading_sectors.sql 미실행 — 건너뜀')
        return {}

    latest = sb.table('market_data').select('base_date').order('base_date', desc=True).limit(1).execute().data
    target = latest[0]['base_date']
    companies = fetch_all_pages(sb.table('companies').select('code,name,market,wics_code,wics_mid')
                                .eq('active', True).order('code'))
    mid_of = {c['code']: (c['wics_code'] or '')[:5] for c in companies if c.get('wics_code')}
    ind_of = {c['code']: c['wics_code'] for c in companies if c.get('wics_code')}   # 소분류 7자리
    mid_name = {}
    for c in companies:
        if c.get('wics_code') and c.get('wics_mid'):
            mid_name.setdefault(c['wics_code'][:5], c['wics_mid'])

    # ① 업종 모멘텀 (FnGuide WICS 지수)
    series = join_series(sb, fetch_mid_series(target.replace('-', ''), mid_name), target)
    mom = sector_momentum(series)
    idx_last = max((m['last_date'] for m in mom.values()), default=None)
    if idx_last != target:
        log.warning(f'[주도업종] WICS 지수 최신일 {idx_last} ≠ 판정일 {target} — 지수 기준일로 계산')

    # 등록이 상장보다 늦은 종목의 첫 며칠을 채운다 — 비어 있으면 업종 거래대금 5일 · 20일 평균이 작아진다
    if not dry:
        try:
            import fill_new_listings
            fill_new_listings.run()
        except Exception as e:
            log.warning(f'[주도업종] 새 종목 채우기 실패 — 있는 자료로 계산합니다: {e}')

    # ② 업종 수급 꾸준함 + 신고가 군집
    since = (date.fromisoformat(target) - timedelta(days=45)).isoformat()
    rows = _load_window(companies, since)
    flows, flow_days = sector_flows(rows, mid_of, target)
    # 업종 거래대금은 원본처럼 상장 종목 전부로 — 스팩 · 리츠와 그날 업종은 장부에서 읽는다. 종목 조건에는 넣지 않는다
    basis, out_rows, mid_all = None, [], mid_of
    try:
        import original_basis
        basis = original_basis.sync(sb, {c['code'] for c in companies}, sorted({r['base_date'] for r in rows if r['base_date'] <= target}), dry)
        out_rows, mid_all = basis.market_rows({r['base_date'] for r in rows}), basis.mid_of(target, mid_of)
    except Exception as e:
        log.warning(f'[주도업종] 원본 기준 장부를 못 맞춰 우리 명단만으로 업종 거래대금을 계산합니다: {e}')
    interest = sector_interest(rows + out_rows, mid_all, target)
    # 종목별 거래대금 변화(원본 '거래비중') — 같은 행으로 셈한다. 스팩 · 리츠는 원본 종목 목록에 없어 넣지 않는다
    try:
        import trading_change
        trading_change.run(sb, rows, target, dry)
    except Exception as e:
        log.warning(f'[주도업종] 거래대금 변화 표를 적지 못했습니다: {e}')
    # 업종별 거래대금 변화(원본 '업종비중' 세 장) — 장부가 있어야 셈한다
    try:
        import sector_tv
        sector_tv.run(sb, rows + out_rows, basis, ind_of, {c['code']: c['market'] for c in companies}, target, dry)
    except Exception as e:
        log.warning(f'[주도업종] 업종별 거래대금 변화 표를 적지 못했습니다: {e}')
    lists = buy_lists_by_day(rows, target)
    buys = buy_ranks(lists, mid_of)
    kospi = kospi_closes(sb, (date.today() - timedelta(days=KOSPI_BACK)).strftime('%Y%m%d'), target)

    board = {}
    for code, m in mom.items():
        f = flows.get(code, {})
        br, bs = buys.get(code, (None, None))
        board[code] = dict(m, **f, **interest.get(code, {}), buy_rank=br, buy_score=bs,
                           leading=is_leading(m['mom_rank'], br))
    leads = [c for c in board if board[c]['leading']]
    _count_stages(sb, board, mid_of, target)
    log.info(f"[주도업종] 매수·순매수 {flow_days[0] if flow_days else '-'}~{flow_days[-1] if flow_days else '-'}"
             f"({len(flow_days)}일) · 주도 업종 {len(leads)}/{len(board)}: "
             + ' · '.join(f"{board[c]['name']}(모멘텀 {board[c]['mom_rank']}위·매수 {board[c]['buy_rank']}위)"
                          for c in sorted(leads, key=lambda c: board[c]['mom_rank'])))

    # ③ 종목 조건 — 판정일 행 기준
    today = [r for r in rows if r['base_date'] == target]
    tv_top = {r['stock_code'] for r in sorted((r for r in today if r['trading_value']),
                                              key=lambda r: -r['trading_value'])[:RANK_TOP]}
    nb_val = {r['stock_code']: ((r['foreign_net_buy'] or 0) + (r['institution_net_buy'] or 0)) * (r['price'] or 0)
              for r in today if r['foreign_net_buy'] is not None or r['institution_net_buy'] is not None}
    nb_top = {c for c, v in sorted(nb_val.items(), key=lambda kv: -kv[1])[:RANK_TOP] if v > 0}
    nh_today = {r['stock_code'] for r in today if r.get('hgpr_cls') == '신고가'}
    # 원본 09-19 회원 영상: "아침마다 거래대금이 상위이면서 주가가 플러스인 것들 리스트를 본다"
    tv_up = {r['stock_code']: i for i, r in enumerate(sorted(
        (r for r in today if r['trading_value'] and (r.get('price_change_rate') or 0) > 0),
        key=lambda r: -r['trading_value'])[:TV_UP_TOP], 1)}
    # 후보 B — "그날 150등 안에서 기관이나 외국인이 많이 산 것"
    in_list = defaultdict(str)
    for k, codes in (lists[max(lists)] if lists else {}).items():
        for c in codes:
            in_list[c] += k
    in_top = list_ranks(lists)
    clusters = nh_clusters(rows, ind_of, target)
    cons = cons_up_codes(sb, target)
    # 원본 1400종목 파일이 보는 범위 — 화면 config.js taerinEval이 이 밖의 종목을 후보에서 뺀다
    from cap_universe import cap_universe
    uni = cap_universe({r['stock_code']: r.get('market_cap') for r in today})
    price_now = {r['stock_code']: r['price'] for r in today if r['price']}
    krx_now = {r['stock_code']: (r['price'], r.get('high_price'), r.get('low_price')) for r in today if r['price']}
    rs_map, sv_map = _stored_rs(sb, target) if keep_rs else ({}, {})
    import close_history
    hist = close_history.load()
    if rs and not rs_map:
        rs_map, sv_map = rs_and_sell([c['code'] for c in companies], price_now, target, krx_now, kospi, hist)
        if not dry:
            close_history.save(hist)
    # 매수 목록 셋 안에서 고르는 표 다섯(원본 종목 코드 — 꾸준히 오른 · 눌림 뒤 반등 · 정배열 · 한 주 변동 · 짝 괴리) — 아침에 매수 목록이 바뀌면 다시 매긴다
    try:
        import stock_momentum
        import stock_tables
        stock_momentum.run(sb, lists, hist, price_now, kospi, target, dry, {c: v[0] for c, v in rs_map.items()},
                           stock_tables.week_range(rows, target, hist.get))
    except Exception as e:
        log.warning(f'[주도업종] 꾸준히 오른 종목을 매기지 못했습니다: {e}')
    del hist

    flags = {}
    for c in companies:
        code = c['code']
        if code not in price_now:
            continue
        mid = mid_of.get(code)
        flags[code] = {'lead': bool(mid and board.get(mid, {}).get('leading')), 'mid': mid,
                       'rs': rs_map.get(code, (None, None))[0], 'rsm': rs_map.get(code, (None, None))[1],
                       'bl': in_list.get(code, ''), 'tv': code in tv_top, 'nb': code in nb_top, 'tvu': code in tv_up,
                       'cl': ind_of.get(code) in clusters,
                       'cons': code in cons, 'nh': code in nh_today, 'u14': code in uni}
        if code in in_top:
            flags[code]['br'] = in_top[code]   # 매수 목록 셋의 상위 50 안 순위 — 화면 '많이 산 종목'
        if code in tv_up:
            flags[code]['tvr'] = tv_up[code]   # 오른 종목 중 거래대금 순위(상위 100)
        if code in sv_map:
            flags[code]['sv'] = sv_map[code]   # 매도 규칙 옆 사실(sell_facts) — 내 종목 현황 '매매 규칙'
    info = {'target': target, 'leads': [board[c]['name'] for c in leads], 'flags': len(flags),
            'lead_stocks': sum(1 for f in flags.values() if f['lead']),
            'rs70': sum(1 for f in flags.values() if (f['rs'] or 0) >= 70),
            'bl': len(in_list), 'bl_date': max(lists, default=None), 'tv': len(tv_top), 'tvu': len(tv_up),
            'nb': len(nb_top), 'cons': len(cons & set(flags)),
            'nh': len(nh_today), 'clusters': len(clusters),
            'cl': sum(1 for f in flags.values() if f['cl'])}
    log.info(f"[주도업종] 종목 조건 {info['flags']}종목 — 주도 업종 소속 {info['lead_stocks']} · RS70+ {info['rs70']}"
             f" · 매수 목록 150위 {info['bl']}({info['bl_date']}) · 거래대금↑ {info['tvu']} · 컨센상향 {info['cons']}"
             f" · 신고가 {info['nh']} · 군집 소분류 {info['clusters']}개({info['cl']}종목)")
    if dry:
        return {'board': board, 'flags': flags, 'info': info}

    # 기록
    from collect_flow_empty import _patch_rows
    written = _patch_rows(sb, [{'stock_code': c, 'base_date': target, 'lead_flags': f} for c, f in flags.items()],
                          '주도업종')
    ext = _has_board_ext(sb)
    iv = lambda v: None if v is None else int(round(v))
    sb.table('leading_sectors').delete().eq('base_date', target).execute()
    sb.table('leading_sectors').insert([{
        'base_date': target, 'mid_code': c, 'name': b['name'],
        'ret_6m': round(b['ret_6m'], 2), 'down_dev': round(b['down_dev'], 3),
        'score': round(b['score'], 2) if b['score'] is not None else None,
        'mom_rank': b['mom_rank'], 'n_sectors': b['n_sectors'],
        'above_ma11': b['above_ma11'], 'above_ma20': b['above_ma20'], 'above_ma50': b['above_ma50'],
        'buy_rank': b.get('buy_rank'), 'buy_score': b.get('buy_score'),
        'flow_pos_days': b.get('flow_pos_days'), 'flow_days': b.get('flow_days'),
        'flow_cum': b.get('flow_cum'),
        'flow_cum_ratio': round(b['flow_cum_ratio'], 3) if b.get('flow_cum_ratio') is not None else None,
        'newhigh_5d': b.get('newhigh_5d'), 'n_stocks': b.get('n_stocks'), 'leading': b['leading'],
        'n_empty': b.get('n_empty'), 'n_start': b.get('n_start'), 'spark': b.get('spark'),
        **({'ret_1d': round(b['ret_1d'], 2) if b.get('ret_1d') is not None else None,
            'tv_now': iv(b.get('tv_now')), 'tv_avg5': iv(b.get('tv_avg5')), 'tv_avg20': iv(b.get('tv_avg20')),
            'buy3_now': iv(b.get('buy3_now')), 'buy3_avg5': iv(b.get('buy3_avg5')),
            'buy_date': b.get('buy_date')} if ext else {}),
    } for c, b in board.items()]).execute()
    log.info(f'[주도업종] {target} 종목 {written}행 · 보드 {len(board)}업종 기록')
    return {'info': info}


if __name__ == '__main__':
    import sys
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    for _n in ('httpx', 'httpcore', 'hpack', 'urllib3'):
        logging.getLogger(_n).setLevel(logging.WARNING)
    run(dry='--dry' in sys.argv)
