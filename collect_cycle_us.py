"""미국 대통령 임기 · 반도체 사이클 · 생산자 물가 → market_snapshot(kind='cycle_us')

[원본] 낱개 코드 셋. 식 · 비중은 원본 그대로.
  term  나스닥(FRED NASDAQCOM, 1971년~)의 해마다 누적 수익 곡선을 252칸으로 맞춰 임기 1~4년차별로 평균. 거래일 200일이 넘은 해만.
        끝자리가 올해 · 내년과 같은 해의 평균도 낸다. 취임 해 = 1961, 1965 …
  semi  반도체 사이클 지수 = 50 + 10 × 표준점수 묶음, 석 달 평균, 20~80으로 자름. 표준점수는 지난 120달(최소 36달).
        재료(전년비): 미국 제조업 신규 주문 · 산업생산 · 필라델피아 반도체 · 구리, 거꾸로: 하이일드 스프레드(값 그대로) · 원달러.
        원본은 재료를 한 표에 차례로 넣는다 → 날짜가 첫 재료 것으로 정해진다: 산업생산 · 하이일드는 신규 주문의 날짜(매달 1일)에,
        구리 · 원달러 · 하이닉스는 필라델피아 반도체의 날짜에 있는 값만 남는다(together). 1일이 휴장이면 그달 하이일드는 비고, 신규 주문이 안 나온 달은 셋 다 빈다.
        표 넷(01-02): 최근 24개월 · 최종 결과의 최근 12달 · 재료의 최근 다섯 달(받은 값 · 바꾼 값 · 표준점수) — 원본이 화면에 내는 것 그대로.
        ⚠ 하이일드 스프레드는 FRED가 최근 3년치만 준다 → 표준점수가 최근 몇 달만 나오고 그 앞은 나머지 재료로 비중을 다시 나눈다(원본 코드도 지금 돌리면 같다).
  ppi   업종 생산자 물가(FRED) — 최근 달과 앞 달의 변화. 원본 열 가지 가운데 승용차(PCU336111336111)는 FRED에서 없어져 뺀다.

실행: python3 collect_cycle_us.py [--dry] [--dump 경로]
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

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'cycle_us', 10
DAYS = 252
PPI = [('PCU334413334413', '반도체'), ('CUSR0000SETA01', '새 차(소비자 물가)'), ('WPU1176', '1차 전지'), ('PCU331110331110', '철강 · 합금철'),
       ('PCU335311335311P', '전력 · 특수 변압기'), ('WPU117409', '전력 · 배전 변압기'), ('WPU117411', '그 밖의 변압기 · 부품'), ('WPU1174', '변압기 · 전압 조정기'),
       ('PCU334220334220', '통신 장비')]
SEMI = [('orders', '미국 제조업 신규 주문', .20), ('indpro', '미국 산업생산', .15), ('hy', '하이일드 스프레드', .15), ('sox', '필라델피아 반도체', .25),
        ('copper', '구리', .15), ('krw', '원달러', .10)]
MACRO = {'orders': .25, 'indpro': .20, 'hy': .20, 'copper': .20, 'krw': .15}


def _r(v, nd=2):
    return None if v is None or v != v else round(float(v), nd)


# ── 대통령 임기 ───────────────────────────────────────────────────────────
def cycle_year(y: int) -> int:
    return (y - 1961) % 4 + 1


def term(close) -> dict:
    """close: 나스닥 일별 종가."""
    import numpy as np

    s = close.dropna()
    by, curves = {}, {}
    for y, g in s.groupby(s.index.year):
        c = ((1 + g.pct_change().fillna(0)).cumprod() - 1).values
        by[int(y)] = c
        if len(c) >= 200:
            curves[int(y)] = np.interp(np.linspace(0, len(c) - 1, DAYS), np.arange(len(c)), c)
    now = max(by)
    mean = lambda ys: [_r(v * 100, 1) for v in np.mean([curves[y] for y in ys], axis=0)] if ys else []
    group = {k: [y for y in curves if cycle_year(y) == k] for k in (1, 2, 3, 4)}
    digit = {d: [y for y in curves if y % 10 == d] for d in (now % 10, (now + 1) % 10)}
    return {'to': s.index[-1].strftime('%Y-%m-%d'), 'from': min(curves), 'year': now, 'k': cycle_year(now),
            'cyc': [{'k': k, 'n': len(v), 'up': sum(1 for y in v if curves[y][-1] > 0), 'c': mean(v)} for k, v in group.items()],
            'digit': [{'d': d, 'n': len(v), 'up': sum(1 for y in v if curves[y][-1] > 0), 'c': mean(v)} for d, v in digit.items()],
            'ytd': [_r(v * 100, 1) for v in by[now]]}


# ── 반도체 사이클 ──────────────────────────────────────────────────────────
def together(cols: dict):
    """{이름: 날짜별 값} → 월말 표. 원본처럼 첫 재료의 날짜에 있는 값만 남긴 뒤 달마다 마지막 값."""
    import pandas as pd

    d = pd.DataFrame()
    for k, s in cols.items():
        d[k] = s                                               # 빈 표에 처음 넣은 것이 날짜를 정하고, 다음부터는 그 날짜에 맞춰진다
    return d.resample('ME').last().sort_index()


def semi(fred, px) -> dict:
    """fred: 월말 값(orders · indpro · hy) · px: 월말 값(sox · copper · krw · hynix)."""
    import pandas as pd

    ix = fred.index.union(px.index)
    f, q = fred.reindex(ix), px.reindex(ix)
    raw = pd.DataFrame({k: (fred[k].pct_change(12) * 100).reindex(ix) for k in ('orders', 'indpro')})
    raw['hy'] = f['hy']
    for k in ('sox', 'copper', 'krw'):
        raw[k] = (px[k].pct_change(12) * 100).reindex(ix)
    z = (raw - raw.rolling(120, min_periods=36).mean()) / raw.rolling(120, min_periods=36).std().replace(0, float('nan'))
    z['hy'], z['krw'] = -z['hy'], -z['krw']

    def mix(w):
        w = pd.Series(w)
        have = z[w.index].notna().astype(float)
        return (50 + (z[w.index].fillna(0) * w).sum(axis=1) / (have * w).sum(axis=1).replace(0, float('nan')) * 10).rolling(3).mean().clip(20, 80)

    a, b = mix(MACRO), mix({k: w for k, _, w in SEMI})
    ok = a.notna() | b.notna()
    t = ix[ok]
    hyn = q['hynix']
    res = pd.DataFrame({'macro': a, 'semi': b, **{k: q[k] for k in ('hynix', 'sox', 'copper', 'krw')}})[ok]
    res['norm'] = res['hynix'] / res['hynix'].dropna().iloc[0] * 100
    res['yoy'] = res['hynix'].pct_change(12) * 100
    rows = lambda d, n, nd=6: [[x.strftime('%Y-%m'), *(_r(v, nd) for v in d.loc[x])] for x in d.index[-n:]]      # 원본이 반올림 없이 내는 표는 판다스가 보이는 여섯 자리까지
    parts = {'got': [[c, rows(d, 5)] for c, d in (('fred', fred), ('px', px))], 'raw': rows(raw, 5), 'z': rows(z, 5)}
    src = {k: (fred if k in fred else px)[k].last_valid_index() for k, _, _ in SEMI}            # 재료가 실제로 있는 마지막 달
    lastz = {k: (_r(z[k].dropna().iloc[-1]) if z[k].notna().any() else None, src[k].strftime('%Y-%m')) for k, _, _ in SEMI}
    return {'m': [d.strftime('%Y-%m') for d in t], 'macro': [_r(v, 1) for v in a[ok]], 'semi': [_r(v, 1) for v in b[ok]],
            'hynix': [_r(v, 0) for v in hyn[ok]], 'yoy': [_r(v, 1) for v in (px['hynix'].pct_change(12) * 100).reindex(ix)[ok]],
            'z': [[n, w, *lastz[k]] for k, n, w in SEMI], 'last24': rows(res[['macro', 'semi', 'hynix', 'yoy']], 24, 2),
            'last12': rows(res[['macro', 'semi', 'hynix', 'sox', 'copper', 'krw', 'norm', 'yoy']], 12), 'parts': parts}


def ppi(series: dict) -> list:
    out = []
    for code, name in PPI:
        s = series.get(code)
        if s is None or len(s := s.dropna()) < 2:
            continue
        out.append({'c': code, 'n': name, 'm': s.index[-1].strftime('%Y-%m'), 'p': s.index[-2].strftime('%Y-%m'), 'v': _r(s.iloc[-1]), 'pv': _r(s.iloc[-2]),
                    'ch': _r((s.iloc[-1] / s.iloc[-2] - 1) * 100), 'from': s.index[0].strftime('%Y-%m'), 's': [_r(v, 1) for v in s]})
    return out


# ── 받기 ─────────────────────────────────────────────────────────────────
def run(dry: bool = False) -> dict:
    import collect_market_check as C
    from collect_us_liquidity import fetch_fred

    sb = get_supabase_client()
    old = sb.table(TABLE).select('payload').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    p, bad = dict(old[0]['payload']) if old else {}, []

    def part(key, fn):
        try:
            p[key] = fn()
        except Exception as e:
            bad.append(key)
            log.error(f'[경기미국] {key} 실패: {type(e).__name__} {str(e)[:160]}')

    def _semi():
        f = {k: fetch_fred(c, start='2001-01-01') for k, c in (('orders', 'AMTMNO'), ('indpro', 'INDPRO'), ('hy', 'BAMLH0A0HYM2'))}
        q = C.fetch(['^SOX', 'HG=F', 'KRW=X', '000660.KS'], '2001-01-01')
        sox = q['^SOX'].dropna()
        if len(sox) < 6000 or (q.index[-1] - sox.index[-1]).days > 7:                 # 야후가 가끔 2016년에서 끊어 준다 — 날짜 기준이라 끊기면 전부 틀린다
            raise RuntimeError(f'필라델피아 반도체 지수가 {len(sox)}일치({sox.index[-1].date()}까지)만 왔습니다')
        return semi(together(f), together({'sox': sox, 'copper': q['HG=F'].dropna(), 'krw': q['KRW=X'].dropna(), 'hynix': q['000660.KS'].dropna()}))

    def _ppi():
        got = {}
        for code, name in PPI:
            try:
                got[code] = fetch_fred(code, start='2000-01-01')
            except Exception as e:
                log.warning(f'[경기미국] {name}({code})를 받지 못함: {type(e).__name__}')
        if len(got) < len(PPI) - 2:
            raise RuntimeError(f'생산자 물가 {len(got)}/{len(PPI)}만 받음')
        return ppi(got)

    part('term', lambda: term(fetch_fred('NASDAQCOM', start='1971-01-01')))
    part('semi', _semi)
    part('ppi', _ppi)
    if len(bad) == 3:
        raise RuntimeError('셋 모두 받지 못했습니다')
    day = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': day, 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (datetime.fromisoformat(day) - timedelta(days=KEEP_DAYS)).date().isoformat())
    log.info(f"[경기미국] {'dry-run ' if dry else ''}임기 {p['term']['to']} · 반도체 사이클 {p['semi']['semi'][-1]} · 생산자 물가 {p['ppi'][0]['m']} {len(p['ppi'])}개")
    if bad:
        raise RuntimeError(f'{bad}를 받지 못해 앞 회차 것을 실었습니다')
    return {'date': day, 'n': 3, 'payload': p}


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
