"""자산배분 전략의 '이번 달 담을 것' → market_snapshot(kind='alloc')

[원본] 자산배분 코드 12벌. 종목 목록 · 비중 · 고르는 식을 그대로 옮겼다(미국 상장 7 · 한국 상장 5).
  미국  haa        TIP 평균(1·3·6·12달)이 양수면 15개 전체에서 상위 4, 아니면 안전 9개 상위 3 가운데 BIL보다 나은 것
        srs        SPY 월말 > 앞 10달 월말 평균이면 업종 9개 평균(1·3·6·9·12달) 상위 3, 아니면 현금
        acc        SPY · SCZ 가운데 평균(1·3·6달)이 높은 것, 둘 다 마이너스면 TLT · TIP 가운데 지난 한 달이 나은 것
        dual       SPY 12달이 0 이상이면 SPY · EFA 가운데 12달이 나은 것, 아니면 안전 8개 6달 상위 3(BIL보다 못하면 BIL)
        mix2       고정 40% + TIP 평균이 양수면 16개 상위 4, 아니면 안전 8개 상위 3 가운데 BIL보다 나은 것에 60%
        mix3       고정 20% + QQQ · TIP 평균이 둘 다 양수면 19개 상위 4, 아니면 안전 10개 상위 3에 80%(21·63·126·252거래일)
        top2       나스닥100 ∪ S&P100 점수(12달×4 + 6달×3 + 3달×2) 상위 2 — QQQ · SPMO가 10·20일선 가운데 하나라도 위인지로 비중
  한국  haa_kr · acc_kr · dual_kr · mix_kr · irp
  식이 이상해 보이는 곳도 원본대로 둔다(원본 로직은 고치지 않는다 — docs/original_logic.md):
    · haa 공격 때 공격 목록이 아니라 전체 목록에서 고른다(mix2 · mix3 · haa_kr도).
    · haa_kr · mix_kr의 방어 기준(단기자금)은 달이 아니라 1·3·6·12'일' 평균이다.
    · irp는 고정 30 + 변동 65 = 95 → 남는 5를 가장 큰 종목에 더한다.
  검토 기록: 12-24(자산배분 네 묶음).

[담을 것] cur = 지난달 마지막 종가로 정한 이번 달 것, now = 마지막 종가로 다시 셈한 것(달이 끝나기 전엔 바뀔 수 있다) — 원본 '추천' 코드.
[지난 성과] bt = 원본 '테스트' 코드의 표 · 연평균 성장률 · 최대 낙폭 그대로 — alloc_backtest.py. 12-29 저녁까지는 우리가 고친 셈
  (모두 신호 다음 달 수익, 최근 12달, S&P500 · 코스피200과 견줌, top2는 지난 기록 없음)이었다가 사용자 결정 "원본처럼 바꾸기"로 바꿨다.

실행: python3 collect_alloc.py [--dry] [--dump 경로]
"""
import argparse
import io
import json
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'alloc', 10
YEARS = 11                                                     # 지난 성과 10년 + 앞뒤 여유
CASH = 'CASH'

HAA = ['SPY', 'IWM', 'VEA', 'VWO', 'VNQ', 'DBC', 'IEF', 'TLT', 'TIP', 'BIL', 'HYG', 'LQD', 'EMB', 'BNDX', 'BWX']
HAA_SAFE = ['BIL', 'TLT', 'HYG', 'LQD', 'IEF', 'EMB', 'TIP', 'BNDX', 'BWX']
SRS = ['XLE', 'XLB', 'XLI', 'XLY', 'XLP', 'XLV', 'XLF', 'XLK', 'XLU']
DUAL_SAFE = ['SHY', 'IEF', 'TLT', 'TIP', 'LQD', 'HYG', 'BWX', 'EMB']
MIX2 = ['SSO', 'QLD', 'IWM', 'VEA', 'VWO', 'VNQ', 'DBC', 'IEF', 'TLT', 'TIP', 'BIL', 'HYG', 'LQD', 'EMB', 'BNDX', 'BWX']
MIX2_SAFE = ['BIL', 'TLT', 'IEF', 'HYG', 'LQD', 'EMB', 'BNDX', 'BWX']
MIX2_FIX = {'SPY': 10, 'QLD': 10, 'GLD': 7.5, 'PDBC': 7.5, 'BIL': 5}
MIX3 = ['SPXL', 'TQQQ', 'UWM', 'EFO', 'EET', 'DRN', 'PDBC', 'UST', 'TMF', 'TIP', 'BIL', 'HYG', 'LQD', 'EMB', 'BNDX', 'BWX', 'GLD', 'QYLD', 'QQQ']
MIX3_SAFE = ['BIL', 'TMF', 'HYG', 'LQD', 'UST', 'EMB', 'TIP', 'BNDX', 'BWX', 'GLD']
MIX3_FIX = {'QYLD': 10, 'GLD': 5, 'PDBC': 5}
TOP2_ETF = ['QQQ', 'SPY', 'PSQ', 'IAU', 'BIL', 'SPMO']

SHORT = '130730.KS'                                            # 단기자금
HAA_KR = ['133690.KS', '143850.KS', '280930.KS', '195980.KS', '251350.KS', '261220.KS', '182480.KS', '102110.KS']
HAA_KR_SAFE = ['304660.KS', '305080.KS', '148070.KS', '261240.KS', SHORT]
MIX_KR = ['418660.KS', '225040.KS', '280930.KS', '241180.KS', '251350.KS', '261220.KS', '182480.KS', '229200.KS', '069500.KS']
MIX_KR_FIX = {'225040.KS': 10, '418660.KS': 10, '411060.KS': 5, '261220.KS': 10}
IRP = ['133690.KS', '448290.KS', '458730.KS', '101280.KS', '251350.KS', '474800.KS', '182480.KS', '229200.KS', '069500.KS']
IRP_SAFE = ['476760.KS', '302190.KS', '148070.KS', '329750.KS', SHORT, '411060.KS']
IRP_FIX = {'448290.KS': 10, '133690.KS': 10, '411060.KS': 5, '474800.KS': 5}
DUAL_KR = ['133690.KS', '143850.KS']
ACC_KR_SAFE = ['305080.KS', '148070.KS']
DUAL_KR_SAFE = ['305080.KS', '148070.KS', '261240.KS', '214980.KS']

US_NAMES = {
    'SPY': '미국 S&P500', 'IWM': '미국 러셀2000', 'VEA': '선진국(미국 뺀)', 'VWO': '신흥국', 'VNQ': '미국 리츠', 'DBC': '원자재', 'IEF': '미국채 7~10년',
    'TLT': '미국채 20년 이상', 'TIP': '미국 물가연동채', 'BIL': '미국 단기채(1~3개월)', 'HYG': '미국 하이일드 회사채', 'LQD': '미국 우량 회사채',
    'EMB': '신흥국 달러 국채', 'BNDX': '해외 채권(환헤지)', 'BWX': '해외 국채', 'XLE': '에너지', 'XLB': '소재', 'XLI': '산업재', 'XLY': '경기소비재',
    'XLP': '필수소비재', 'XLV': '건강관리', 'XLF': '금융', 'XLK': '정보기술', 'XLU': '유틸리티', 'SCZ': '선진국 소형주(미국 뺀)', 'EFA': '선진국(미국·캐나다 뺀)',
    'SHY': '미국채 1~3년', 'SSO': 'S&P500 2배', 'QLD': '나스닥100 2배', 'GLD': '금', 'PDBC': '원자재(PDBC)', 'SPXL': 'S&P500 3배', 'TQQQ': '나스닥100 3배',
    'UWM': '러셀2000 2배', 'EFO': '선진국 2배', 'EET': '신흥국 2배', 'DRN': '미국 리츠 3배', 'UST': '미국채 7~10년 2배', 'TMF': '미국채 20년 이상 3배',
    'QYLD': '나스닥100 커버드콜', 'QQQ': '나스닥100', 'PSQ': '나스닥100 거꾸로 1배', 'IAU': '금', 'SPMO': 'S&P500 모멘텀', CASH: '현금'}
KR_NAMES = {
    '133690.KS': 'TIGER 미국나스닥100', '143850.KS': 'TIGER 미국S&P500선물(H)', '280930.KS': 'KODEX 미국러셀2000(H)', '195980.KS': 'PLUS 신흥국MSCI(합성 H)',
    '251350.KS': 'KODEX 선진국MSCI World', '261220.KS': 'KODEX WTI원유선물(H)', '182480.KS': 'TIGER 미국MSCI리츠(합성 H)', '102110.KS': 'TIGER 200',
    '304660.KS': 'KODEX 미국채울트라30년선물(H)', '305080.KS': 'TIGER 미국채10년선물', '148070.KS': 'KIWOOM 국고채10년', '261240.KS': 'KODEX 미국달러선물',
    SHORT: 'KIWOOM 단기자금', '418660.KS': 'TIGER 미국나스닥100레버리지(합성)', '225040.KS': 'TIGER 미국S&P500레버리지(합성 H)', '241180.KS': 'TIGER 일본니케이225',
    '229200.KS': 'KODEX 코스닥150', '069500.KS': 'KODEX 200', '411060.KS': 'ACE KRX금현물', '448290.KS': 'TIGER 미국S&P500(H)', '458730.KS': 'TIGER 미국배당다우존스',
    '101280.KS': 'KODEX 일본TOPIX100', '474800.KS': 'KIWOOM 미국원유에너지기업', '476760.KS': 'ACE 미국30년국채액티브', '302190.KS': 'TIGER 중장기국채',
    '329750.KS': 'TIGER 미국달러단기채권액티브', '214980.KS': 'KODEX 단기채권PLUS', '360750.KS': 'TIGER 미국S&P500'}


# ── 셈 ───────────────────────────────────────────────────────────────────
def mom(df, lags):
    """수익률 평균 — 원본 calculate_momentum: 빈 날은 앞 값으로 잇고(pct_change 기본), 아직 없는 기간은 빼고 평균."""
    f = df.ffill()
    return sum_mean([f / f.shift(n) - 1 for n in lags])


def sum_mean(parts):
    import pandas as pd
    return pd.concat(parts, keys=range(len(parts))).groupby(level=1).mean()


def monthly(df):
    """달마다 마지막 값(월말 이름표) — resample('M').last()"""
    return df.resample('ME').last()


def month_rows(df):
    """모든 종목 값이 있는 날만 남겨 달마다 마지막 거래일 — get_rebal_date"""
    d = df.dropna()
    return d.groupby([d.index.year, d.index.month]).tail(1)


def top(row, n) -> list:
    return row.nlargest(n).index.tolist()


def beat(row, names, n, floor, fallback) -> list:
    """안전 자산 상위 n 가운데 floor보다 나은 것, 없으면 fallback 하나."""
    s = row[names].nlargest(n)
    return [a for a in s.index if s[a] > floor] or [fallback]


def beat_kr(row, names, n, floor) -> list:
    got = beat(row, names, n, floor, SHORT)
    return (got if SHORT in got else got + [SHORT])[:n]


def even(names) -> dict:
    return {a: 100 / len(names) for a in names}


def fixed(fix: dict, names, share) -> dict:
    out = dict(fix)
    for a in names:
        out[a] = out.get(a, 0) + share / len(names)
    return out


def whole(w: dict) -> dict:
    """정수 비중 — 합이 100이 되게 가장 큰 것에 차이를 더한다."""
    r = {k: round(v) for k, v in w.items()}
    if diff := 100 - sum(r.values()):
        r[max(r, key=r.get)] += diff
    return r


def s_haa(px):
    m = mom(monthly(px[HAA]), (1, 3, 6, 12)).iloc[-1]
    on = m['TIP'] > 0
    return on, even(top(m, 4) if on else beat(m, HAA_SAFE, 3, m['BIL'], 'BIL'))


def s_srs(px):
    d = month_rows(px[SRS + ['SPY']])
    on = d['SPY'].iloc[-1] > d['SPY'].iloc[-11:-1].mean()
    m = sum(d[SRS].iloc[-1] / d[SRS].iloc[-1 - n] - 1 for n in (1, 3, 6, 9, 12)) / 5
    return on, even(sorted(SRS, key=lambda t: m[t], reverse=True)[:3]) if on else {CASH: 100}


def _acc(px, agg, safe):
    d = month_rows(px[agg + safe])
    m = {t: sum(d[t].iloc[-1] / d[t].iloc[-1 - n] - 1 for n in (1, 3, 6)) / 3 for t in agg}
    best = max(m, key=m.get)
    if m[best] > 0:
        return True, {best: 100}
    r = {t: d[t].iloc[-1] / d[t].iloc[-2] - 1 for t in safe}
    return False, {max(r, key=r.get): 100}


def _dual(px, agg, safe, cash):
    d = month_rows(px[list(dict.fromkeys(agg + safe + [cash]))])
    m12 = d[agg].iloc[-1] / d[agg].iloc[-13] - 1
    if m12[agg[0]] < 0:
        m6 = d.iloc[-1] / d.iloc[-7] - 1
        out = {}
        for t in top(m6[safe], 3):
            t = cash if m6[t] <= m6[cash] else t
            out[t] = out.get(t, 0) + 100 / 3
        return False, out
    return True, {top(m12, 1)[0]: 100}


def s_mix2(px):
    m = mom(monthly(px[MIX2]), (1, 3, 6, 12)).iloc[-1]
    on = m['TIP'] > 0
    return on, fixed(MIX2_FIX, top(m, 4) if on else beat(m, MIX2_SAFE, 3, m['BIL'], 'BIL'), 60)


def s_mix3(px):
    m = mom(px[MIX3], (21, 63, 126, 252)).iloc[-1]
    on = m['QQQ'] > 0 and m['TIP'] > 0
    return on, fixed(MIX3_FIX, top(m, 4) if on else beat(m, MIX3_SAFE, 3, m['BIL'], 'BIL'), 80)


def s_haa_kr(px):
    d = px[HAA_KR + HAA_KR_SAFE + ['TIP']].dropna(how='all')
    m = mom(monthly(d), (1, 3, 6, 12)).iloc[-1]
    on = m['TIP'] > 0
    return on, even(top(m, 4) if on else beat_kr(m, HAA_KR_SAFE, 2, mom(d[[SHORT]], (1, 3, 6, 12)).iloc[-1][SHORT]))


def s_mix_kr(px):
    d = px[list(dict.fromkeys(MIX_KR + HAA_KR_SAFE + ['TIP', '411060.KS']))].dropna(how='all')
    m = mom(monthly(d), (1, 3, 6, 12)).iloc[-1]
    on = m['TIP'] > 0
    got = top(m[MIX_KR], 4) if on else beat_kr(m, HAA_KR_SAFE, 2, mom(d[[SHORT]], (1, 3, 6, 12)).iloc[-1][SHORT])
    return on, whole(fixed(MIX_KR_FIX, got, 65))


def s_irp(px):
    m = mom(px[list(dict.fromkeys(IRP + IRP_SAFE + ['TIP', 'QQQ']))].dropna(how='all'), (21, 63, 126, 252)).iloc[-1]
    on = m['TIP'] > 0 and m['QQQ'] > 0
    return on, whole(fixed(IRP_FIX, top(m[IRP], 4) if on else beat_kr(m, IRP_SAFE, 4, m[SHORT]), 65))


STRATS = [
    ('haa', 'us', s_haa), ('srs', 'us', s_srs), ('acc', 'us', lambda p: _acc(p, ['SPY', 'SCZ'], ['TLT', 'TIP'])),
    ('dual', 'us', lambda p: _dual(p, ['SPY', 'EFA'], DUAL_SAFE, 'BIL')), ('mix2', 'us', s_mix2), ('mix3', 'us', s_mix3),
    ('haa_kr', 'kr', s_haa_kr), ('acc_kr', 'kr', lambda p: _acc(p, DUAL_KR, ACC_KR_SAFE)),
    ('dual_kr', 'kr', lambda p: _dual(p, DUAL_KR, DUAL_KR_SAFE, '214980.KS')), ('mix_kr', 'kr', s_mix_kr), ('irp', 'kr', s_irp)]


def top2(raw, stocks) -> dict:
    """raw: ETF 종가(배당 안 뺀 것) · stocks: 종목 종가 — 비중과 점수 상위 10."""
    last = {}
    for t in ('QQQ', 'SPMO'):
        s = raw[t]
        last[t] = bool(s.iloc[-1] > s.rolling(10).mean().iloc[-1] or s.iloc[-1] > s.rolling(20).mean().iloc[-1])
    f = stocks.ffill()
    sc = ((f / f.shift(252) - 1) * 4 + (f / f.shift(126) - 1) * 3 + (f / f.shift(63) - 1) * 2).iloc[-1].dropna().sort_values(ascending=False)
    best = sc.index[:2].tolist()
    if last['QQQ'] and last['SPMO']:
        on, w = True, {best[0]: 35, best[1]: 35, 'SPY': 10, 'IAU': 10, 'BIL': 10}
    elif last['QQQ']:
        on, w = None, {'QQQ': 70, 'SPY': 10, 'IAU': 10, 'BIL': 10}
    else:
        on, w = False, {'PSQ': 50, best[0]: 15, best[1]: 15, 'IAU': 10, 'BIL': 10}
    return {'on': on, 'w': pack(w), 'score': [[t, round(float(v), 2)] for t, v in sc.head(10).items()], 'n': int(len(sc))}


def pack(w: dict) -> list:
    return [[t, round(float(v), 1)] for t, v in sorted(w.items(), key=lambda x: -x[1])]


def compute(us, kr, raw) -> dict:
    """us · kr: 배당 반영 종가(날짜 × 티커, kr에는 TIP · QQQ도) · raw: QQQ · TIP 등 그냥 종가."""
    import pandas as pd

    import alloc_backtest as B

    asof = {'us': us['SPY'].dropna().index[-1], 'kr': kr['069500.KS'].dropna().index[-1]}
    past = {'haa': lambda: B.haa(us, HAA, HAA_SAFE), 'srs': lambda: B.srs(us, SRS), 'acc': lambda: B.acc(us, 'acc', ['SPY', 'SCZ'], ['TLT', 'TIP']),
            'dual': lambda: B.dual(us, 'dual', ['SPY', 'EFA'], DUAL_SAFE, 'BIL'), 'mix2': lambda: B.mix2(us, MIX2, MIX2_SAFE, MIX2_FIX),
            'mix3': lambda: B.mix3(us, MIX3_FIX), 'haa_kr': lambda: B.haa_kr(kr, HAA_KR, HAA_KR_SAFE, SHORT),
            'acc_kr': lambda: B.acc(kr, 'acc_kr', DUAL_KR, ACC_KR_SAFE), 'dual_kr': lambda: B.dual(kr, 'dual_kr', DUAL_KR, DUAL_KR_SAFE, '214980.KS'),
            'mix_kr': lambda: B.fixed_kr(kr, 'mix_kr', MIX_KR, HAA_KR_SAFE, MIX_KR_FIX, SHORT, whole),
            'irp': lambda: B.fixed_kr(kr, 'irp', B.IRP, IRP_SAFE, B.IRP_FIX, SHORT, whole, ('TIP', 'QQQ'))}
    out = []
    for sid, grp, fn in STRATS:
        px = us if grp == 'us' else kr
        first = pd.Timestamp(asof[grp].year, asof[grp].month, 1)
        cur, now = (dict(zip(('on', 'w'), (bool(on), pack(w)))) for on, w in (fn(px.loc[:first - pd.Timedelta(days=1)]), fn(px)))
        out.append({'id': sid, 'g': grp, 'cur': {'m': first.strftime('%Y-%m'), **cur}, 'now': now, 'bt': past[sid]()})
    c = raw[['QQQ', 'TIP']].dropna()
    canary = {t: {**{k: round(float(c[t].iloc[-1] / c[t].iloc[-1 - n] - 1) * 100, 2) for k, n in (('m1', 21), ('m3', 63), ('m6', 126), ('m12', 252))}} for t in c}
    for v in canary.values():
        v['avg'] = round(sum(v[k] for k in ('m1', 'm3', 'm6', 'm12')) / 4, 2)
    used = {t for s in out for h in (s['cur'], s['now']) for t, _ in h['w']}
    used |= {x if isinstance(x, str) else x[0] for s in out for r in s['bt']['rows'] for x in r[1]}
    return {'us': asof['us'].strftime('%Y-%m-%d'), 'kr': asof['kr'].strftime('%Y-%m-%d'), 'canary': canary, 'strats': out,
            'names': {t: (US_NAMES.get(t) or KR_NAMES.get(t) or t) for t in sorted(used)}}


# ── 받기 ─────────────────────────────────────────────────────────────────
def fetch(tickers, now_utc=None):
    """야후 일봉 11년 → (배당 반영 종가, 그냥 종가). 미국 장중 · 한국 장중의 오늘 봉은 버린다."""
    import pandas as pd
    import yfinance as yf
    from zoneinfo import ZoneInfo

    import us_gap

    now = now_utc or datetime.now(timezone.utc)
    start = (now - timedelta(days=366 * YEARS)).strftime('%Y-%m-%d')
    raw = yf.download(tickers, start=start, interval='1d', auto_adjust=False, progress=False, threads=False, group_by='column')
    if raw is None or raw.empty:
        raise RuntimeError('야후 일봉을 받지 못했습니다')
    adj, close = raw['Adj Close'].copy(), raw['Close'].copy()
    out = []
    for d, is_adj in ((adj, True), (close, False)):
        d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
        for tz, hm, cols in (('America/New_York', (16, 15), [c for c in d if not c.endswith('.KS')]),
                             ('Asia/Seoul', (15, 50), [c for c in d if c.endswith('.KS')])):
            t = now.astimezone(ZoneInfo(tz))
            if cols and pd.Timestamp(t.date()) in d.index and (t.hour, t.minute) < hm:
                d.loc[pd.Timestamp(t.date()), cols] = float('nan')
        us = [c for c in d if not c.endswith('.KS')]
        filled = us_gap.fill(d[us].dropna(how='all'), adjusted=is_adj, label='자산배분 시세')
        d = pd.concat([filled, d.drop(columns=us)], axis=1).sort_index()
        out.append(d.dropna(how='all'))
    miss = [t for t in tickers if out[0].get(t) is None or out[0][t].notna().sum() < 260]
    if miss:
        raise RuntimeError(f'야후 일봉이 모자랍니다: {miss}')
    return out


def fetch_sp100() -> list:
    import pandas as pd
    import requests

    r = requests.get('https://en.wikipedia.org/wiki/S%26P_100', timeout=20,
                     headers={'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36'})
    r.raise_for_status()
    for d in pd.read_html(io.StringIO(r.text)):
        if 'Symbol' in [str(c) for c in d.columns] and len(d) >= 95:
            return sorted(str(t).strip().replace('.', '-') for t in d['Symbol'])
    raise RuntimeError('S&P100 구성 종목 표를 찾지 못했습니다')


def kr_names() -> dict:
    """한국 상장 ETF의 지금 이름(운용사가 이름을 바꾸는 일이 잦다). 못 받으면 적어 둔 이름을 쓴다."""
    try:
        import kis_master
        rows = kis_master.load()
        return {t: rows[t[:6]].name if t[:6] in rows else n for t, n in KR_NAMES.items()}
    except Exception as e:
        log.warning(f'[자산배분] ETF 이름을 받지 못함: {type(e).__name__}')
        return dict(KR_NAMES)


def top2_past(old: dict, day: str, etf, tickers) -> dict | None:
    """많이 오른 두 종목의 지난 10년. 같은 날 것이 이미 있으면 그대로 쓴다(종목 170개 10년 치라 1분쯤 걸린다). 못 받으면 앞 회차 것."""
    import alloc_backtest as B

    was = next((s.get('bt') for s in old.get('strats', []) if s['id'] == 'top2'), None)
    if was and old.get('us') == day:
        return was
    try:
        etf = B._since(etf.dropna(how='all'), 10)
        return B.top2(etf, B.month_closes(tickers, etf.index[0].strftime('%Y-%m-%d'), datetime.now(timezone.utc)))
    except Exception as e:
        log.warning(f'[자산배분] 두 종목 10년 성과를 새로 내지 못해 앞 회차 것을 씀: {type(e).__name__}')
        return was


def run(dry: bool = False, px: dict | None = None, universe: list | None = None) -> dict:
    """px · universe: job_us_flow가 받은 종목 시세(있으면 다시 받지 않는다)."""
    import collect_us_flow

    sb = get_supabase_client()
    old = sb.table(TABLE).select('payload').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    old = old[0]['payload'] if old else {}
    us_t = sorted({*HAA, *SRS, 'SCZ', 'EFA', *DUAL_SAFE, *MIX2, *MIX2_FIX, *MIX3, *TOP2_ETF})
    adj, raw = fetch(us_t + sorted(KR_NAMES))
    kr_cols = sorted(KR_NAMES) + ['TIP', 'QQQ']
    p = compute(adj[us_t].dropna(how='all'), adj[kr_cols].dropna(how='all'), raw)
    try:
        sp100 = fetch_sp100()
    except Exception as e:
        sp100 = old.get('sp100') or []
        log.warning(f'[자산배분] S&P100 목록을 받지 못해 지난 목록 {len(sp100)}개를 씀: {type(e).__name__}')
    if px is None or not universe:
        universe = collect_us_flow._last(sb).get('uni') or collect_us_flow.fetch_universe()
        want = [u for u in universe if 'N' in u[4] or u[0] in sp100]
        px = collect_us_flow.fetch_prices([u[0] for u in want])
    pool = [u[0] for u in universe if ('N' in u[4] or u[0] in sp100) and u[0] in px['Close']]
    t2 = top2(raw[TOP2_ETF].dropna(how='all'), px['Close'][pool])
    info = {u[0]: u[1] or u[2] for u in universe}
    bt = top2_past(old, p['us'], raw[TOP2_ETF], [u[0] for u in universe if 'N' in u[4] or u[0] in sp100])
    p['strats'].insert(6, {'id': 'top2', 'g': 'us', 'cur': None, 'now': {'on': t2['on'], 'w': t2['w']}, 'score': t2['score'], 'n': t2['n'], 'bt': bt})
    kr = kr_names()
    p['names'] = {t: kr.get(t) or n for t, n in p['names'].items()}
    p['names'].update({t: US_NAMES.get(t) or info.get(t) or t for t in {*(x[0] for x in t2['w'] + t2['score']), *(t for r in (bt or {}).get('rows', []) for t in r[1])}})
    p['sp100'] = sp100
    day = max(p['us'], p['kr'])
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': day, 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (datetime.fromisoformat(day) - timedelta(days=KEEP_DAYS)).date().isoformat())
    log.info(f"[자산배분] {'dry-run ' if dry else ''}미국 {p['us']} · 한국 {p['kr']} · "
             + ' / '.join(f"{s['id']} {'공격' if s['now']['on'] else '방어'} {s['now']['w'][0][0]}" for s in p['strats']))
    return {'date': day, 'n': len(p['strats']), 'payload': p}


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
