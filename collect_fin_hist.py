"""전 종목 분기 · 연간 손익(2017년~) — 매출 · 영업이익 · 지배주주 순이익 (2026-12-30)

[까닭] 원본 「포트폴리오 관리샘플」의 'ALL' · 'Universe' 시트는 2017년 2분기부터의 분기 손익과 '순이익(지배)'를 쓴다.
  우리 financials 표는 2021년부터이고 순이익이 비지배 몫까지 더한 전체 순이익이라, 그것으로는 같은 값이 나오지 않는다.
  지배주주 순이익은 DART의 묶음 조회(다중회사)에 없어 회사마다 재무제표 전체(fnlttSinglAcntAll)를 받아야 한다.
[방법] 보고서 한 통에 여러 기간이 들어 있다 → 한 통을 읽어 모두 적는다.
  분기 · 반기보고서 = 그 분기 + 전년 같은 분기(저마다 석 달치와 연초부터 누적),  사업보고서 = 그해 + 앞 두 해.
  원본(2026-09-28)과 30종목 660칸씩 견주면 '다음 해 보고서에 적힌 전년 값 → 없으면 그 보고서 값' 차례가 가장 잘 맞는다
  (매출 88.8 · 영업이익 88.3 · 순이익 88.5%, 그 보고서 값만 쓰면 84.5 · 80.0 · 83.2%). 4분기 = 연간 − 3분기 누적(세 분기 합으로 빼는 것보다 6%p 잘 맞는다).
  결산월이 12월이 아닌 회사는 달력 분기마다 그 보고서를 찾아 읽는다(fiscal_year).
[예산] 공시 알림과 같은 키라 하루 2만 건 한도를 나눠 쓴다. 한 번에 max_calls까지만, '020'이 오면 바로 멈춘다.
  어느 회사가 어느 보고서를 냈는지는 묶음 조회(100곳에 1건)로 먼저 안다 → 없는 보고서를 부르지 않는다.
  차례: 올해 보고서 → 두 해 걸러 사업보고서(연도별 칸) → 최대주주 · 직원 · 배당 → 한 해 걸러 하나씩(이것으로 모든 분기가 찬다) → 나머지(원본에 더 가까운 값으로 바뀐다). 저마다 시가총액 큰 순서.
[저장] 서버 data/fin_hist.db (sqlite, 만드는 재료) — 화면이 읽는 표는 collect_all_stocks.py가 만든다.
  val: 달력 (y, q)로 끝나는 기간의 손익. span Q 석 달 · C 연초부터 누적 · A 한 해. src 0 그 보고서 · 1 다음 해 보고서 · 2 그다음 해 보고서.

실행: python3 collect_fin_hist.py [--max-calls 8500] [--codes 005930,000660] [--status]
"""
import argparse
import json
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from dotenv import load_dotenv

load_dotenv()

import requests

import fiscal_year
from collect_financials import INCOME_COLS, _df_currency, _pick_accounts, _pick_parent_equity, _to_krw, _ytd_in_quarter, parse_amount
from logger_config import get_logger

log = get_logger(__name__)

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'fin_hist.db')
API = 'https://opendart.fss.or.kr/api/'
FIRST = 2018                # 이해 보고서부터 읽는다 — 전년 칸에 2017년이 들어 있다
ANNUAL_STEP = (2025, 2022, 2019)   # 사업보고서에는 세 해가 들어 있다
RC = {1: '11013', 2: '11012', 3: '11014', 4: '11011'}
LATE = 150                  # 기간이 끝나고 이날까지는 늦게 내는 회사가 있어 목록을 다시 본다(일)
EXTRA = {'own': 'hyslrSttus', 'emp': 'empSttus', 'div': 'alotMatter'}
COLS = ('revenue', 'operating_profit', 'net_income')
_PARENT_IDS = ('ifrs-full_ProfitLossAttributableToOwnersOfParent', 'ifrs_ProfitLossAttributableToOwnersOfParent')
_NCI_IDS = ('ifrs-full_ProfitLossAttributableToNoncontrollingInterests', 'ifrs_ProfitLossAttributableToNoncontrollingInterests')


class Stop(Exception):
    """예산을 다 썼거나 DART가 한도 초과를 알린 것."""


class Budget:
    def __init__(self, n):
        self.left, self.used, self.lock, self.why = n, 0, threading.Lock(), ''

    def take(self):
        with self.lock:
            if self.why or self.used >= self.left:
                self.why = self.why or '예산'
                raise Stop(self.why)
            self.used += 1

    def halt(self, why):
        with self.lock:
            self.why = why


def parent_net(df, amount_of, total):
    """지배주주 순이익 — 표준 계정 → 이름. 비지배 줄이 없으면 전체 순이익이 곧 지배주주 몫."""
    pl = df[df['sj_div'].isin(['IS', 'CIS'])]
    named = nci = None
    for _, r in pl.iterrows():
        aid, nm = str(r.get('account_id', '')), str(r.get('account_nm', '')).replace(' ', '')
        amt = amount_of(r)
        if amt is None:
            continue
        if aid in _PARENT_IDS:
            return amt
        if aid in _NCI_IDS and nci is None:
            nci = amt
        elif named is None and '비지배' not in nm and '포괄' not in nm and '주당' not in nm and '지배' in nm and 'Comprehensive' not in aid:
            named = amt
    if named is not None:
        return named
    return None if total is None else total - (nci or 0)


def read(df, field, annual) -> dict:
    """보고서의 한 기간(금액 칸) → {revenue, operating_profit, net_income(지배)} 원 단위."""
    amount_of = lambda r: parse_amount(str(r.get(field, '')))
    got = {c: a for c, (a, _) in _pick_accounts(df[df['sj_div'].isin(['IS', 'CIS'])], amount_of, set(INCOME_COLS)).items()}
    out = {c: got.get(c) for c in COLS}
    out['net_income'] = parent_net(df, amount_of, got.get('net_income'))
    out['_total'] = got.get('net_income')
    return out


def basic_eps(df, field):
    """보통주 기본주당이익(원) — 표준 계정 → 이름. 지난 연도의 PER에 쓴다."""
    named = None
    for _, r in df[df['sj_div'].isin(['IS', 'CIS'])].iterrows():
        nm = str(r.get('account_nm', '')).replace(' ', '')
        v = parse_amount(str(r.get(field, '')))
        if v is None:
            continue
        if str(r.get('account_id', '')).endswith('_BasicEarningsLossPerShare'):
            return v
        if named is None and '기본주당' in nm and not any(x in nm for x in ('계속', '중단', '우선')):
            named = v
    return named


def report_of(corp, y, q):
    """달력 (y, q)로 끝나는 기간의 보고서 → (사업연도, 보고서 코드, 사업보고서인가, Period 또는 None). DART가 주지 않으면 None."""
    p = fiscal_year.period(corp, str(y), f'Q{q}')
    if p is None:
        return y, RC[q], q == 4, None
    return (p.end.year, p.rc, p.annual, p) if p.reachable else None


def ended(y, q) -> date:
    return date(y + (q == 4), q * 3 % 12 + 1, 1)


def phase(y, annual) -> int:
    """읽는 차례 — 0 올해 것 · 1 두 해 걸러 사업보고서(하룻밤이면 연도별 칸이 다 찬다) · (2 최대주주 · 직원 · 배당) · 3 한 해 걸러 분기 · 4 나머지."""
    if y >= 2026:
        return 0
    return (1 if y in ANNUAL_STEP else 4) if annual else 3 if y % 2 == 0 else 4


def call(session, key, name, params, budget, tries=3):
    """DART 한 번 → list(자료 없음이면 빈 목록)."""
    for k in range(tries):
        budget.take()
        try:
            j = session.get(f'{API}{name}.json', params={'crtfc_key': key, **params}, timeout=25).json()
        except (requests.RequestException, ValueError):
            time.sleep(2 + 3 * k)
            continue
        st = j.get('status')
        if st == '020':
            budget.halt('DART 한도 초과(020)')
            raise Stop(budget.why)
        if st == '000':
            return j.get('list') or []
        if st == '013':
            return []
        raise RuntimeError(f'{name} 상태 {st}')            # 오류 글에는 키가 들어갈 수 있어 상태 번호만 적는다
    raise RuntimeError(f'{name} 응답 없음')


def parse(df, corp, y, q, annual, per, fs='CFS') -> list:
    """보고서 한 통 → [(y, q, span, src, 매출, 영업이익, 지배 순이익, 기말 지배지분, 주당순이익)] 원 단위. 뒤의 둘은 사업보고서만."""
    plan = (((y, 'A', 0, 'thstrm_amount'), (y - 1, 'A', 1, 'frmtrm_amount'), (y - 2, 'A', 2, 'bfefrmtrm_amount')) if annual else
            ((y, 'Q', 0, 'thstrm_amount'), (y, 'C', 0, 'thstrm_add_amount'), (y - 1, 'Q', 1, 'frmtrm_q_amount'), (y - 1, 'C', 1, 'frmtrm_add_amount')))
    first = q == 1 if per is None else per.n == 1
    ytd, ccy, out = not annual and not first and _ytd_in_quarter(df), _df_currency(df), []
    for yy, span, src, field in plan:
        if field not in df.columns:
            continue
        r = {c: v for c, v in read(df, field, annual).items() if c in COLS}
        if all(v is None for v in r.values()):
            continue
        if ccy != 'KRW':
            pp = per and fiscal_year.period(corp, str(yy), f'Q{q}')
            if (per and not pp) or not _to_krw(r, ccy, str(yy), f'Q{q}', cumulative=span == 'C', label=corp, period=pp):
                continue
        if ytd and span == 'Q':                            # 분기 칸에 누적을 적은 보고서 — 누적의 차이로 낸다(collect_all_stocks)
            continue
        eq = eps = None
        if annual and ccy == 'KRW':
            eq, eps = _pick_parent_equity(df.assign(thstrm_amount=df[field]), fs)['parent_equity'], basic_eps(df, field)
        out.append((yy, q, span, src, r['revenue'], r['operating_profit'], r['net_income'], eq, eps))
    return out


def open_db(path=PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.executescript('''
        create table if not exists idx(by int, rc text, corp text, fs text, primary key(by, rc, corp));
        create table if not exists idx_at(by int, rc text, at text, primary key(by, rc));
        create table if not exists rep(code text, y int, q int, fs text, at text, primary key(code, y, q));
        create table if not exists val(code text, y int, q int, span text, src int, rev int, op int, ni int, eq int, eps real, primary key(code, y, q, span, src));
        create table if not exists ext(code text, kind text, by int, rc text, body text, at text, primary key(code, kind));''')
    return db


def refresh_index(db, session, key, corps, today, budget, years, workers=3):
    """어느 회사가 어느 보고서를 냈고 연결이 있는지. 끝난 지 오래된 기간은 한 번만. 100곳 한 번에 10초쯤 걸려 몇 개씩 나란히 부른다."""
    done = {(b, r): a for b, r, a in db.execute('select by, rc, at from idx_at')}
    for by in years:
        for n, rc in RC.items():
            end = ended(by, n)
            at = done.get((by, rc))
            if (today - end).days < 20 or (at and (at == str(today) or (date.fromisoformat(at) - end).days > LATE)):
                continue
            got = {}
            ask = lambda part: {(r['corp_code'], r.get('fs_div') or 'OFS') for r in call(
                session, key, 'fnlttMultiAcnt', {'corp_code': ','.join(part), 'bsns_year': by, 'reprt_code': rc}, budget)}
            with ThreadPoolExecutor(workers) as ex:
                for seen in ex.map(ask, [corps[i:i + 100] for i in range(0, len(corps), 100)]):
                    for c, f in seen:
                        if f == 'CFS' or c not in got:
                            got[c] = f
            with db:
                db.executemany('insert or replace into idx values(?,?,?,?)', [(by, rc, c, f) for c, f in got.items()])
                db.execute('insert or replace into idx_at values(?,?,?)', (by, rc, str(today)))


def plan(db, comps, today) -> list:
    """아직 안 읽은 것 → [(차례, 종목 순위, …)] 정렬. comps: [(code, corp)] 시가총액 큰 순서."""
    idx = {(b, r, c): f for b, r, c, f in db.execute('select by, rc, corp, fs from idx')}
    have = {(c, y, q): f for c, y, q, f in db.execute('select code, y, q, fs from rep')}
    ext = {(c, k): (b, r) for c, k, b, r in db.execute('select code, kind, by, rc from ext')}
    out = []
    for i, (code, corp) in enumerate(comps):
        latest, annual_by = None, None
        for y in range(today.year, FIRST - 1, -1):
            for q in (4, 3, 2, 1):
                if ended(y, q) > today:
                    continue
                rep = report_of(corp, y, q)
                fs = rep and idx.get((rep[0], rep[1], corp))
                if not fs:
                    continue
                latest = latest or (rep[1] in (RC[2], RC[4]) and rep[:2]) or None      # 1 · 3분기 보고서는 직원과 지분 칸을 비워 두는 회사가 많다
                annual_by = annual_by or (rep[2] and rep[0]) or None
                if have.get((code, y, q)) != fs:           # 처음이거나, 별도만 있던 때 읽었는데 연결이 나온 것
                    ph = phase(y, rep[2])
                    out.append((ph, i, -(y * 10 + q), 'fin', code, corp, y, q, rep, fs))
        for kind in EXTRA:
            want = (annual_by, RC[4]) if kind == 'div' else latest
            if want and want[0] and ext.get((code, kind)) != tuple(want):
                out.append((2, i, 0, kind, code, corp, *want, None, ''))
    return sorted(out, key=lambda t: t[:3])


def one(job, session, key, budget):
    """작업 하나 → (작업, 결과 또는 예외)."""
    import pandas as pd

    _, _, _, kind, code, corp, a, b, rep, fs = job
    try:
        if kind != 'fin':
            return job, call(session, key, EXTRA[kind], {'corp_code': corp, 'bsns_year': a, 'reprt_code': b}, budget)
        rows = call(session, key, 'fnlttSinglAcntAll', {'corp_code': corp, 'bsns_year': rep[0], 'reprt_code': rep[1], 'fs_div': fs}, budget)
        return job, parse(pd.DataFrame(rows), corp, a, b, rep[2], rep[3], fs) if rows else []
    except Exception as e:
        return job, e


def keep(db, job, got, today):
    _, _, _, kind, code, corp, a, b, rep, fs = job
    with db:
        if kind == 'fin':
            db.execute('insert or replace into rep values(?,?,?,?,?)', (code, a, b, fs, today))
            db.executemany('insert or replace into val values(?,?,?,?,?,?,?,?,?,?)', [(code, *r) for r in got])
        else:
            db.execute('insert or replace into ext values(?,?,?,?,?,?)', (code, kind, a, b, json.dumps(got, ensure_ascii=False), today))


def companies(sb) -> list:
    """상장사 [(종목코드, 고유번호)] 시가총액 큰 순서. 리츠 · 스팩은 원본 표에도 없다."""
    from collect_utils import is_reit
    from db_utils import fetch_all_pages
    from market_close import latest_full_day

    rows = fetch_all_pages(sb.table('companies').select('code,name,corp_code').eq('active', True).order('code'))
    caps = {r['stock_code']: r['market_cap'] or 0 for r in fetch_all_pages(
        sb.table('market_data').select('stock_code,market_cap').eq('base_date', latest_full_day(sb)[0]).order('stock_code'))}
    rows = [r for r in rows if r.get('corp_code') and not is_reit(r['name']) and '스팩' not in r['name']]
    return [(r['code'], r['corp_code']) for r in sorted(rows, key=lambda r: -caps.get(r['code'], 0))]


def run(max_calls: int = 8500, codes=None, workers: int = 8) -> dict:
    from db_client import get_supabase_client

    today, budget, key = date.today(), Budget(max_calls), os.environ['DART_API_KEY']
    comps = companies(get_supabase_client())
    if codes:
        comps = [c for c in comps if c[0] in codes]
    db, session, t0 = open_db(), requests.Session(), time.time()
    n, bad, left = {'fin': 0, 'own': 0, 'emp': 0, 'div': 0}, 0, 0
    y0 = today.year
    scopes = ((range(y0, max(y0 - 2, FIRST - 1), -1), 1), (range(y0 - 2, FIRST - 1, -1), 9))     # 최근 두 해의 목록과 급한 것부터
    try:
        for years, upto in scopes:
            refresh_index(db, session, key, [c for _, c in comps], today, budget, years, workers)
            jobs = [j for j in plan(db, comps, today) if j[0] <= upto]
            left = len(jobs)
            with ThreadPoolExecutor(workers) as ex:
                for i in range(0, len(jobs), 60):          # 작은 묶음으로 — 멈출 때 곧바로 멈추고 메모리를 쓰지 않는다
                    for job, got in ex.map(lambda j: one(j, session, key, budget), jobs[i:i + 60]):
                        if isinstance(got, Stop):
                            continue
                        if isinstance(got, Exception):
                            bad += 1
                            if bad <= 5:
                                log.warning(f'[지난 손익] {job[4]} {job[6]} {job[7]} {job[3]}: {str(got)[:120]}')
                            continue
                        keep(db, job, got, str(today))
                        n[job[3]] += 1
                        left -= 1
                    if budget.why:
                        raise Stop(budget.why)
    except Stop:
        pass
    db.close()
    log.info(f"[지난 손익] 보고서 {n['fin']} · 최대주주 {n['own']} · 직원 {n['emp']} · 배당 {n['div']} · 실패 {bad} · 남은 것 {left} · "
             f"DART {budget.used}건{' · 멈춘 까닭 ' + budget.why if budget.why else ''} · {time.time() - t0:.0f}초")
    return {'done': n, 'left': left, 'bad': bad, 'calls': budget.used, 'why': budget.why}


def status():
    db = open_db()
    print('목록', db.execute('select count(*) from idx_at').fetchone()[0], '보고서', db.execute('select count(*), count(distinct code) from rep').fetchone(),
          '값', db.execute('select count(*) from val').fetchone()[0], '그 밖', dict(db.execute('select kind, count(*) from ext group by kind').fetchall()))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--max-calls', type=int, default=8500)
    ap.add_argument('--codes')
    ap.add_argument('--status', action='store_true')
    a = ap.parse_args()
    status() if a.status else print(run(a.max_calls, a.codes and set(a.codes.split(','))))
