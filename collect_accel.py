"""가속화모멘텀 — 다섯 지수마다 점수가 낮은 30종목, 24달치 → market_snapshot(kind='accel')

[원본] 「가속화모멘텀」 엑셀(다섯 지수 상위 30 · 월별 상위 30 이력 · 계산기준)
  점수 = Σ (k달 수익률 × 가중치),  k = 1 ~ 12
  가중치 1 · 0.6 · 0.3 · 0.15 · −0.05 · −0.34 · −0.37 · −0.4 · −0.43 · −0.47 · −0.5 · −1
  k달 수익률 = 이달 마지막 종가 ÷ k달 전 마지막 종가 − 1. 이달은 지금까지의 마지막 종가.
  점수가 낮은 순서(여섯 달 ~ 열두 달 전보다 많이 올라 있고 최근 한두 달은 덜 오른 종목이 앞).
  열세 달 종가 가운데 하나라도 없으면 뺀다. 지난 달들도 지금의 구성종목으로 셈한다.
  ⚠ 수정하지 않은 종가를 쓴다 — 병합 · 감자를 한 종목은 실제로 오르지 않았는데 점수가 크게 나온다. 원본 그대로 두고
    원본처럼 한 달 사이 크게 뛴 종목에 표시를 단다(표시 기준은 원본에 적혀 있지 않다. 원본 150줄에서 +148%까지는 없고
    +156%부터 있어 150%로 잡았다).
[원본 대조] 월별 이력 2025-01 ~ 2026-11 다섯 지수 × 23달 — 고른 30종목과 차례가 모두 같다(KRX300은 원본이 쓴 명단을 넣었을 때.
  지금 KIS 명단과는 코스닥 7 · 코스피 2종목 이상이 다르다). 월말 종가 1,800칸, 점수 3,447줄(시세를 받은 종목 전부)도 같다.
  맞추며 알아낸 것 둘: 거래가 한 번도 없던 달과, 코스닥에 오르기 전(코넥스) 달은 종가가 없는 달로 친다.

[자료] 지난달까지의 월말 종가는 KIS 월봉(수정하지 않은 값, 약 2,050종목)을 한 달에 한 번 받아 data/accel_px.json.gz에 둔다(약 2분 30초).
  이달 종가는 market_data의 공식 종가. 그 표에 없는 종목(스팩 · 우선주)은 KIS 월봉에서.
[저장] 하루 한 줄, 4일만 남긴다.

실행: python3 collect_accel.py [--dry] [--dump 경로]
"""
import argparse
import gzip
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

import kis_master
from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'accel', 4
WEIGHTS = (1, .6, .3, .15, -.05, -.34, -.37, -.4, -.43, -.47, -.5, -1)
TOP, HIST_MONTHS, JUMP = 30, 24, 1.5
GROUPS = ('k200', 'kq150', 'klarge', 'krx300', 'kosdaq')
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'accel_px.json.gz')


# ── 계산 ────────────────────────────────────────────────────────────────
def back(month: str, k: int) -> str:
    """'202612', 1 → '202611'."""
    n = int(month[:4]) * 12 + int(month[4:]) - 1 - k
    return f'{n // 12}{n % 12 + 1:02d}'


def returns(px: dict, month: str):
    """px: {'YYYYMM': 종가} → 1 ~ 12달 수익률 열둘. 열세 달 가운데 하나라도 없으면 None."""
    now = px.get(month)
    past = [px.get(back(month, k)) for k in range(1, 13)]
    return [now / p - 1 for p in past] if now and all(past) else None


def score(rets: list) -> float:
    return sum(w * r for w, r in zip(WEIGHTS, rets))


def jumped(px: dict, month: str) -> bool:
    """열세 달 안에 한 달 사이 150% 넘게 오른 적이 있나 — 병합 · 감자일 수 있다."""
    s = [px[back(month, k)] for k in range(13)]
    return any(a / b - 1 >= JUMP for a, b in zip(s, s[1:]))


def top(px: dict, members, month: str, n: int = TOP) -> list:
    """[(점수, 코드, 수익률 열둘)] 점수가 낮은 순서."""
    rows = []
    for c in members:
        r = returns(px.get(c) or {}, month)
        if r:
            rows.append((score(r), c, r))
    rows.sort(key=lambda x: (x[0], x[1]))
    return rows[:n]


def usable(bars: dict, listed: str) -> dict:
    """{'YYYYMM': [종가, 거래량]} → {'YYYYMM': 종가} — 거래가 없던 달과 지금 시장에 오르기 전 달은 뺀다."""
    since = listed[:6] if listed.isdigit() else ''
    return {m: v[0] for m, v in bars.items() if v[1] > 0 and v[0] and m >= since}


def members(rows: dict) -> dict:
    """{지수: [코드]} — 주권만. 코스닥은 우선주 · 스팩까지(원본과 같다)."""
    out = dict(kis_master.index_members(rows))
    out['krx300'] = sorted(c for c, r in rows.items() if r.krx300)
    out['kosdaq'] = sorted(c for c, r in rows.items() if r.market == 'KOSDAQ' and r.group == 'ST')
    if abs(len(out['krx300']) - 300) > kis_master.SLACK or len(out['kosdaq']) < 1500:
        raise RuntimeError(f"KIS 종목 마스터의 종목 수가 이상합니다(KRX300 {len(out['krx300'])} · 코스닥 {len(out['kosdaq'])})")
    return {g: out[g] for g in GROUPS}


def missing(px: dict, month: str) -> list:
    """열세 달 가운데 종가가 없는 달, 최근부터 — 원본 '제외종목' 시트의 누락월."""
    return [m for m in (back(month, k) for k in range(13)) if not px.get(m)]


def compute(px: dict, groups: dict, names: dict, month: str, asof: str, kosdaq=()) -> dict:
    """px: {코드: {'YYYYMM': 종가}} → 화면에 쓸 모양. out = 원본 '제외종목'(지수 · 코드 · 누락월), kq = 이름표 가운데 코스닥 종목."""
    p = {'asof': asof, 'month': month, 'groups': {}, 'hist': {}, 'names': {},
         'out': [[g, c, m] for g, codes in groups.items() for c in codes if (m := missing(px.get(c) or {}, month))]}
    for g, codes in groups.items():
        now = top(px, codes, month)
        p['groups'][g] = {'n': len(codes), 'ok': sum(returns(px.get(c) or {}, month) is not None for c in codes),
                          'top': [[c, round(s, 4), px[c][month], [round(x, 6) for x in r], int(jumped(px[c], month))] for s, c, r in now]}
        for k in range(1, HIST_MONTHS):
            m = back(month, k)
            p['hist'].setdefault(m, {})[g] = [[c, round(s, 4), px[c][m]] for s, c, _ in top(px, codes, m)]
    used = {r[0] for g in p['groups'].values() for r in g['top']} | {r[0] for h in p['hist'].values() for L in h.values() for r in L} | {r[1] for r in p['out']}
    p['names'] = {c: names[c] for c in sorted(used)}
    p['kq'] = sorted(used & set(kosdaq))
    return p


# ── 자료 받기 ────────────────────────────────────────────────────────────
def month_bars(code: str, first: str, last: str):
    """KIS 월봉(수정하지 않은 값) → {'YYYYMM': [종가, 거래량]}. 못 받으면 None."""
    from managers import kis_auth
    for _ in range(3):
        d = kis_auth.call_api(tr_id='FHKST03010100', path='quotations/inquire-daily-itemchartprice', code=code,
                              extra_params={'FID_INPUT_DATE_1': first, 'FID_INPUT_DATE_2': last,
                                            'FID_PERIOD_DIV_CODE': 'M', 'FID_ORG_ADJ_PRC': '1'})
        if d:
            return {r['stck_bsop_date'][:6]: [float(r['stck_clpr']), int(float(r.get('acml_vol') or 0))]
                    for r in d.get('output2') or [] if r.get('stck_bsop_date')}
        time.sleep(.5)
    return None


def many(codes: list, first: str, last: str) -> dict:
    with ThreadPoolExecutor(3) as ex:
        got = dict(zip(codes, ex.map(lambda c: month_bars(c, first, last), codes)))
    bad = [c for c, v in got.items() if v is None]
    if len(bad) > max(5, len(codes) * 0.01):
        raise RuntimeError(f'KIS 월봉을 {len(bad)}/{len(codes)}종목이나 받지 못했습니다')
    if bad:
        log.warning(f'[가속화모멘텀] 월봉을 받지 못한 종목 {bad}')
    return {c: v for c, v in got.items() if v is not None}


def past_bars(codes: list, month: str) -> dict:
    """지난달까지의 월봉 — 파일에 있으면 그대로, 달이 바뀌었으면 전부, 새 종목은 그것만 받는다."""
    first, last = back(month, HIST_MONTHS + 11), back(month, 1)
    old = {}
    try:
        with gzip.open(CACHE, 'rt', encoding='utf-8') as f:
            old = json.load(f)
    except (OSError, ValueError):
        pass
    have = old.get('px', {}) if old.get('to') == last else {}
    need = [c for c in codes if c not in have]
    if need:
        log.info(f'[가속화모멘텀] 월말 종가 {len(need)}종목을 받습니다({first} ~ {last})')
        have = {**have, **many(need, first + '01', last + '31')}
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        with gzip.open(CACHE + '.tmp', 'wt', encoding='utf-8') as f:
            json.dump({'to': last, 'px': have}, f)
        os.replace(CACHE + '.tmp', CACHE)
    return have


def month_now(sb, codes: list, day: str) -> dict:
    """이달 {코드: [종가, 거래량]} — 시세 표의 마지막 날 종가. 이달 거래가 한 번도 없었으면 거래량 0."""
    rows = {r['stock_code']: r for r in fetch_all_pages(
        sb.table('market_data').select('stock_code,price,volume').eq('base_date', day).order('stock_code'))}
    want = set(codes)
    idle = [c for c, r in rows.items() if c in want and not r['volume']]
    moved = set()
    for i in range(0, len(idle), 100):
        moved |= {r['stock_code'] for r in fetch_all_pages(
            sb.table('market_data').select('stock_code,base_date').in_('stock_code', idle[i:i + 100])
            .gte('base_date', day[:8] + '01').gt('volume', 0).order('stock_code').order('base_date'))}
    out = {c: [float(r['price'] or 0), 0 if c in idle and c not in moved else 1] for c, r in rows.items() if c in want}
    rest, m = [c for c in codes if c not in out], day[:7].replace('-', '')
    if rest:                                                   # 스팩 · 우선주
        out.update({c: b[m] for c, b in many(rest, m + '01', day.replace('-', '')).items() if m in b})
    return out


# ── 실행 ────────────────────────────────────────────────────────────────
def run(dry: bool = False) -> dict:
    from market_close import latest_full_day

    sb = get_supabase_client()
    day, _ = latest_full_day(sb)
    if not day:
        raise RuntimeError('전 종목 시세가 저장된 날을 찾지 못했습니다')
    month = day[:7].replace('-', '')
    rows = kis_master.load()
    groups = members(rows)
    codes = sorted({c for g in groups.values() for c in g})
    past, now = past_bars(codes, month), month_now(sb, codes, day)
    px = {c: usable({**past.get(c, {}), **({month: now[c]} if c in now else {})}, rows[c].listed) for c in codes}
    p = compute(px, groups, {c: rows[c].name for c in codes}, month, day, [c for c in codes if rows[c].market == 'KOSDAQ'])
    if any(len(g['top']) < TOP for g in p['groups'].values()):
        raise RuntimeError(f"30종목을 채우지 못한 지수가 있습니다: { {k: len(g['top']) for k, g in p['groups'].items()} }")
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': day, 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (date.fromisoformat(day) - timedelta(days=KEEP_DAYS)).isoformat())
    log.info(f"[가속화모멘텀] {'dry-run ' if dry else ''}{day} " + ' · '.join(
        f"{k} {g['ok']}/{g['n']} 1위 {p['names'][g['top'][0][0]]} {g['top'][0][1]}" for k, g in p['groups'].items()))
    return {'date': day, 'n': sum(g['ok'] for g in p['groups'].values()), 'payload': p}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='DB에 쓰지 않고 계산만(월말 종가 파일은 만든다)')
    ap.add_argument('--dump', help='계산 결과를 이 경로에 JSON으로 저장')
    a = ap.parse_args()
    r = run(dry=a.dry)
    if a.dump:
        with open(a.dump, 'w', encoding='utf-8') as f:
            json.dump(r['payload'], f, ensure_ascii=False)
    print({k: v for k, v in r.items() if k != 'payload'})
