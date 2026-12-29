"""경기선행지수(OECD) · 국내 지수의 계절성 → market_snapshot(kind='cycle')

[원본] 「일정 및 수주잔고」 엑셀의 'OECD YOY' · 'OECD.Stat export' · '계절성분석' 시트.
  · 경기선행지수 = OECD 진폭조정 CLI(월). 그래프 = G7 · G20 · 미국 · 한국의 전년비(이달 ÷ 12달 전 − 1), 표에는 미국 · 한국의 전월비도 있다.
    원본은 엑셀 애드인이 끊겨 2025년 3월분에서 멈췄다. 여기서는 OECD 공개 자료(SDMX, 열쇠 없음)에서 바로 받는다.
    ⚠ OECD는 지난 달 값도 매달 조금씩 고친다 → 저장된 옛 숫자와 소수 둘째 자리쯤 다른 것이 정상이다.
  · 계절성 = 국내 지수 9개의 ① 달마다 오른 해의 비율 ② 달마다 평균 수익률 ③ 분기마다 오른 해의 비율 ④ 분기마다 평균 수익률.
    월말 종가 ÷ 앞 월말 종가 − 1, 2000년부터 지난달까지(지수가 뒤에 생겼으면 그때부터). 아직 안 끝난 달 · 분기는 넣지 않는다.

[원본 대조 — 2026-12-29] 원본 시트엔 그래프 36개에 찍힌 값만 있고 재료가 없다.
  2000~2024년으로 끊어 다시 계산하면 3월(2000~2023년)과 1분기(2000~2024년)는 지수 9개 모두 비율 · 평균이 같다.
  나머지 달은 표본 수(25년 안팎)는 같은데 평균이 조금 다르다 — 우리 월말 값은 야후 일별 종가와 361달 가운데 1998년 앞 8달(토요일장)만 달랐다.
  원본 쪽 재료가 없어 까닭은 확인하지 못했다. 식 · 기간의 시작은 원본대로 두고 해마다 이어 간다.

[저장] 하루 한 줄. 한쪽을 못 받으면 앞 회차 것을 그대로 싣고 잡은 실패로 남긴다. 계절성은 달이 바뀐 뒤 한 번만 새로 받는다.

실행: python3 collect_cycle.py [--dry] [--dump 경로]
"""
import argparse
import csv
import io
import json
import time
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'cycle', 10
START = 2000
CLI_START = '2017-01'          # 원본 'OECD YOY' 시트의 첫 달
CLI_URL = ('https://sdmx.oecd.org/public/rest/data/OECD.SDD.STES,DSD_STES@DF_CLI,/.M.LI...AA...H'
           f'?startPeriod={CLI_START}&dimensionAtObservation=AllDimensions&format=csvfile')
# 원본 시트의 열 차례
AREAS = [('AUS', '호주'), ('CAN', '캐나다'), ('FRA', '프랑스'), ('DEU', '독일'), ('ITA', '이탈리아'), ('JPN', '일본'), ('KOR', '한국'),
         ('MEX', '멕시코'), ('ESP', '스페인'), ('TUR', '튀르키예'), ('GBR', '영국'), ('USA', '미국'), ('G4E', '유럽 4개국'), ('G7', 'G7'),
         ('G20', 'G20'), ('BRA', '브라질'), ('CHN', '중국'), ('IND', '인도'), ('IDN', '인도네시아'), ('ZAF', '남아프리카공화국'),
         ('A5M', '아시아 5개국'), ('NAFTA', '북미 3개국')]
YOY, MOM = ('G7', 'G20', 'USA', 'KOR'), ('USA', 'KOR')
INDEXES = [('0001', '코스피'), ('0002', '코스피 대형주'), ('0003', '코스피 중형주'), ('0004', '코스피 소형주'), ('2001', '코스피200'),
           ('1001', '코스닥'), ('3003', '코스닥150'), ('1003', '코스닥 중형주'), ('1004', '코스닥 소형주')]


# ── 경기선행지수 ─────────────────────────────────────────────────────────
def change(v: list, lag: int) -> list:
    """[이달 ÷ lag달 전 − 1] — 어느 한쪽이 비면 None."""
    return [round(v[i] / v[i - lag] - 1, 6) if i >= lag and v[i] and v[i - lag] else None for i in range(len(v))]


def build_cli(rows) -> dict:
    """rows: [(나라 코드, 'YYYY-MM', 값)] → 달 목록 · 나라별 지수 · 전년비 · 전월비."""
    got = {}
    for area, m, v in rows:
        got.setdefault(area, {})[m] = v
    miss = [a for a in (*YOY, *MOM) if a not in got]
    if miss:
        raise RuntimeError(f'OECD 경기선행지수에 {miss}가 없습니다')
    first, last = min(m for d in got.values() for m in d), max(m for a in YOY for m in got[a])
    months, y, m = [], int(first[:4]), int(first[5:7])
    while f'{y}-{m:02d}' <= last:
        months.append(f'{y}-{m:02d}')
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    lv = {a: [got[a].get(k) for k in months] for a, _ in AREAS if a in got}
    return {'months': months, 'areas': [[a, n] for a, n in AREAS if a in lv],
            'level': {a: [None if x is None else round(x, 3) for x in v] for a, v in lv.items()},
            'yoy': {a: change(lv[a], 12) for a in YOY}, 'mom': {a: change(lv[a], 1) for a in MOM}}


def fetch_cli() -> list:
    import requests

    for i in range(3):
        try:
            r = requests.get(CLI_URL, timeout=(10, 60), headers={'User-Agent': 'Mozilla/5.0'})
            r.raise_for_status()
            rows = [(x['REF_AREA'], x['TIME_PERIOD'], float(x['OBS_VALUE'])) for x in csv.DictReader(io.StringIO(r.text)) if x.get('OBS_VALUE')]
            if len(rows) < 1000:
                raise RuntimeError(f'OECD 응답이 {len(rows)}줄뿐입니다')
            return rows
        except Exception:
            if i == 2:
                raise
            time.sleep(5)


# ── 계절성 ──────────────────────────────────────────────────────────────
def season(px: dict, last: str, start: int = START) -> dict:
    """px: {'YYYY-MM': 월말 종가}. last: 끝난 마지막 달. → {'m': {...12칸}, 'q': {...4칸}} (up 오른 해 · n 해 수 · avg 평균 수익률)."""
    def table(step, months):
        up, n, avg = [], [], []
        for m in months:
            r = []
            for y in range(start, int(last[:4]) + 1):
                a = f'{y}-{m:02d}'
                b = f'{y - 1}-12' if m == step else f'{y}-{m - step:02d}'
                if a <= last and px.get(a) and px.get(b):
                    r.append(px[a] / px[b] - 1)
            up.append(sum(x > 0 for x in r))
            n.append(len(r))
            avg.append(round(sum(r) / len(r), 6) if r else None)
        return {'up': up, 'n': n, 'avg': avg}
    return {'m': table(1, range(1, 13)), 'q': table(3, (3, 6, 9, 12))}


def fetch_month_ends(code: str, last: str) -> dict:
    """지수 월말 종가 {'YYYY-MM': 값} — KIS 업종 기간별 시세(월)."""
    from managers import kis_auth

    out, end = {}, f'{last[:4]}{last[5:7]}31'
    while True:
        b = kis_auth.kis_get('FHKUP03500100', 'quotations/inquire-daily-indexchartprice',
                             {'FID_COND_MRKT_DIV_CODE': 'U', 'FID_INPUT_ISCD': code, 'FID_INPUT_DATE_1': f'{START - 1}1201',
                              'FID_INPUT_DATE_2': end, 'FID_PERIOD_DIV_CODE': 'M'})
        got = {f"{r['stck_bsop_date'][:4]}-{r['stck_bsop_date'][4:6]}": float(r['bstp_nmix_prpr'])
               for r in (b or {}).get('output2') or [] if r.get('stck_bsop_date') and float(r.get('bstp_nmix_prpr') or 0) > 0}
        new = {k: v for k, v in got.items() if k not in out}
        out.update(new)
        if not new or min(got) <= f'{START - 1}-12':
            break
        y, m = int(min(got)[:4]), int(min(got)[5:7])
        end = f'{y - 1}1231' if m == 1 else f'{y}{m - 1:02d}31'
        time.sleep(0.1)
    out = {k: v for k, v in out.items() if k <= last}
    ks = sorted(out)
    if not ks or ks[-1] != last:
        raise RuntimeError(f'지수 {code}의 {last} 월말 값이 없습니다')
    span = (int(last[:4]) - int(ks[0][:4])) * 12 + int(last[5:7]) - int(ks[0][5:7]) + 1
    if len(ks) != span:
        raise RuntimeError(f'지수 {code}의 월말 값에 빠진 달이 있습니다({len(ks)}/{span})')
    return out


def last_month(today) -> str:
    """끝난 마지막 달."""
    return (today.replace(day=1) - timedelta(days=1)).strftime('%Y-%m')


def fetch_season(last: str) -> dict:
    items = []
    for code, name in INDEXES:
        px = fetch_month_ends(code, last)
        items.append({'n': name, 'from': max(min(px), f'{START - 1}-12'), **season(px, last)})
    return {'to': last, 'items': items}


# ── 실행 ────────────────────────────────────────────────────────────────
def run(dry: bool = False) -> dict:
    sb = get_supabase_client()
    today = (datetime.now(timezone.utc) + timedelta(hours=9)).date()
    old = sb.table(TABLE).select('payload').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    p, err = dict(old[0]['payload']) if old else {}, []
    try:
        p['cli'] = build_cli(fetch_cli())
    except Exception as e:
        err.append(f'경기선행지수 {e}')
    last = last_month(today)
    if (p.get('season') or {}).get('to') != last:
        try:
            p['season'] = fetch_season(last)
        except Exception as e:
            err.append(f'계절성 {e}')
    if not dry and p:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': today.isoformat(), 'payload': p,
                                'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (today - timedelta(days=KEEP_DAYS)).isoformat())
    cli = (p.get('cli') or {}).get('months') or ['없음']
    log.info(f"[경기계절] {'dry-run ' if dry else ''}경기선행지수 {cli[-1]} · 계절성 {(p.get('season') or {}).get('to')}"
             f"{' · 못 받은 것: ' + ' / '.join(err) if err else ''}")
    if err:
        raise RuntimeError(' / '.join(err))
    return {'date': today.isoformat(), 'cli': cli[-1], 'season': last, 'payload': p}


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
