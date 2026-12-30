"""전 종목 표와 Universe 표 → market_snapshot(kind='all_stocks' · 'all_stocks_q' · 'all_stocks_uni')

[원본] 원저자 「포트폴리오 관리샘플」의 'ALL'(전 종목, 칸 약 215개)과 ' Universe'(손으로 고른 417종목, 칸 81개) 시트. 칸 · 차례 · 식을 그대로 옮긴다.
  원본에 저장된 값(2026-09-28)을 재료로 넣으면 아래 식의 결과가 모든 줄에서 저장된 값과 같다.
[원본 식 가운데 이상해 보여도 그대로 둔 것] 고치지 말 것 — 뜻은 화면에 적는다.
  · PER · ROE · PSR의 'TTM' = 기준 분기보다 한 해 앞의 네 분기 합(202606이 기준이면 202409 ~ 202506).
  · '전년동기' = (기준 분기 − 전년 같은 분기) ÷ 기준 분기보다 아홉 분기 앞.
  · 맨 위 합계 세 줄의 증감 · 누계는 다섯 분기 묵은 분기로 셈하고, 연도별 증감은 한 해씩 밀려 있다(마지막 칸은 두 해 전과 견줌).
  · 합계의 '거래소' · '코스닥' 줄은 시장이 아니라 표의 앞 829줄 · 그 뒤 줄의 합이다(식의 범위가 고정돼 있고 줄은 업종으로 묶여 있다).
  · 'DPS'는 우선주 배당금이라 우선주가 있는 회사만 값이 있다. Universe 맨 위 금액 합계는 앞 115줄만 더한다.
[기준 분기] 원본은 손으로 고친다. 여기서는 회사 열에 일곱이 낸 가장 최근 분기로 넘어간다(칸 사이의 간격은 그대로).
[재료] 손익 = 서버 data/fin_hist.db(collect_fin_hist.py, 지배주주 순이익) · 자산/부채/지배지분 = financials · 주가/주식수/외국인 = market_data
  업종 = 에프앤가이드 업종지수(basis_lists), 목록에 없는 종목은 WICS로 · 2023년 뒤 PER/PBR = 네이버(원본과 같은 값), 그 앞은 연말 주가 ÷ 보고서의 주당순이익
  연말 주가 = KIS 수정주가 12월 29일(휴일이면 그 앞) · 액면가 = KIS 종목 마스터 · 최대주주/직원/우선주 배당 = DART 보고서
  Universe의 올해 · 내년 추정 = KIS 추정실적(약 200종목), 목표PE · 목표PB = 증권사 목표주가 평균으로(투자노트와 같음). 그다음 해 추정은 유료라 비운다.
[줄 차례] 원본 차례(kind='all_stocks_order')대로, 없던 종목은 맨 뒤에.
[저장] 하루 한 줄, 지난 줄은 2일만.

실행: python3 collect_all_stocks.py [--dry] [--no-fetch]
"""
import argparse
import json
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()

import fiscal_year
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KIND_Q, KIND_U, ORDER = 'market_snapshot', 'all_stocks', 'all_stocks_q', 'all_stocks_uni', 'all_stocks_order'
FIRST_YEAR, FIRST_Q = 2017, (2017, 2)       # 연도 · 분기 칸이 시작하는 곳
HEAD = 829                                  # 합계 '거래소' 줄이 더하는 앞 줄 수
UNI_HEAD = 115                              # Universe 맨 위 금액 합계가 더하는 줄 수
FULL = .9                                   # 합계를 내려면 채워져 있어야 하는 비율
DAY = '12-29'                               # 연말 수정주가 칸의 날짜
IND = {'WI620': ('Aa', '반도체'), 'WI640': ('Ab', '디스플레이'), 'WI630': ('Ac', 'IT가전'), 'WI610': ('Ad', 'IT하드웨어'), 'WI600': ('Ae', '소프트웨어'),
       'WI300': ('Ba', '자동차'), 'WI110': ('Ca', '화학'), 'WI100': ('Cb', '에너지'), 'WI200': ('Da', '비철,목재등'), 'WI210': ('Db', '철강'),
       'WI220': ('Ea', '건설,건축관련'), 'WI230': ('Eb', '기계'), 'WI240': ('Ec', '조선'), 'WI250': ('Fa', '상사,자본재'), 'WI260': ('Fb', '운송'),
       'WI340': ('Ga', '소매(유통)'), 'WI320': ('Gb', '호텔,레저서비스'), 'WI330': ('Gc', '미디어,교육'), 'WI310': ('Gd', '화장품,의류,완구'),
       'WI400': ('Ha', '필수소비재'), 'WI410': ('Ia', '건강관리'), 'WI700': ('Ja', '통신서비스'), 'WI800': ('Jb', '유틸리티'),
       'WI500': ('Ka', '은행'), 'WI510': ('Kb', '증권'), 'WI520': ('Kc', '보험')}
M3 = ('rev', 'op', 'ni')


# ── 식 ─────────────────────────────────────────────────────────────────
def div(a, b):
    """엑셀 나눗셈 — 재료가 없거나 0으로 나누면 오류(None)."""
    return a / b if a is not None and b else None


def add(vs):
    """SUM — 하나라도 없으면 None(빈칸을 0으로 세면 반쪽 합이 된다)."""
    vs = list(vs)
    return None if any(v is None for v in vs) else sum(vs)


def turn(a, b):
    """앞 a → 뒤 b의 증감. 부호가 바뀌면 흑전 · 적전 · 적확 · 적축, 앞이 0이면 0."""
    if a is None or b is None:
        return None
    if a < 0 < b:
        return '흑전'
    if b < 0 < a:
        return '적전'
    if a < 0 and b < a:
        return '적확'
    if a < 0 and b > a:
        return '적축'
    return b / a - 1 if a else 0


def quarters(ref) -> list:
    """칸으로 늘어놓는 분기 — 2017년 2분기부터 기준 분기 뒤 셋까지."""
    out, (y, q), last = [], FIRST_Q, ref[0] * 4 + ref[1] + 3
    while y * 4 + q <= last:
        out.append((y, q))
        y, q = (y + 1, 1) if q == 4 else (y, q + 1)
    return out


def ym(q) -> str:
    return f'{q[0]}{q[1] * 3:02d}'


def columns(ref, fy, days) -> list:
    """[(묶음, 이름, 표시, 탭)] — 원본 'ALL' 시트 D열부터 HM열까지의 차례(빈 열은 뺌).
    표시: s 글 · i 정수 · f 소수 한 자리 · x 소수 둘째 자리 · p % · q % 한 자리 · r % 둘째 자리 · g 증감(%·글)."""
    ys, qs = range(FIRST_YEAR, fy + 1), quarters(ref)
    five = [f'{y}AS' for y in range(fy - 4, fy + 1)]
    r, r4 = ym(ref), ym((ref[0] - 1, ref[1]))
    c = [('종목', '코드', 's', 0), ('시장', '', 's', 0), ('산업구분', '코드', 's', 0), ('산업구분', '구분', 's', 0), ('U', '', 's', 0), ('종목명', '', 's', 0),
         ('주요생산제품', '', 's', 0), ('시가총액', '', 'i', 0), ('시총비중', '', 'r', 0)]
    c += [('수정주가', d, 'i', 0) for d in days[:3]] + [('현재가', days[3], 'i', 0)]
    c += [('등락율', f'{str(fy - 1)[2:]}년 말', 'p', 0), ('등락율', f'{str(fy)[2:]}년 말', 'p', 0), ('등락율', 'YTD', 'p', 0)]
    c += [('결산', '', 'i', 0), ('액면', '', 'i', 0), ('주식수(천)', '', 'i', 0), ('외국인지분', '주식수(천)', 'i', 0), ('외국인지분', '%', 'f', 0)]
    c += [('PER', x, 'f', 0) for x in five] + [('PER', 'TTM', 'f', 0)] + [('PBR', x, 'f', 0) for x in five] + [('PBR', r, 'f', 0)]
    c += [('ROE', 'TTM', 'q', 0), ('PSR', 'TTM', 'f', 0)] + [(r, x, 'i', 0) for x in ('자산', '부채', '자본(지배)')]
    c += [(n, f'{y}AS', 'i', 1) for n in ('년도별매출액', '년도별영업익', '년도별순이익') for y in ys]
    c += [('순이익증감률', f'{y}AS', 'g', 1) for y in range(fy - 5, fy + 1)]
    for i, n in enumerate(('매출액', '영업이익', '순이익')):
        c += [(n, ym(q), 'i', 2 + i) for q in qs]
        c += [(n + ' 증감', '전년동기', 'p', 2 + i), (n + ' 증감', '전기대비', 'p', 2 + i), (n + ' 누계', r4, 'i', 2 + i), (n + ' 누계', r, 'i', 2 + i), (n + ' 누계', '증감', 'g', 2 + i)]
    c += [(f'{fy}AS', 'EPS', 'i', 5), ('DPS', '', 'i', 5), ('배당성향', '', 'r', 5), ('시가배당율', str(fy), 'x', 5), ('시가배당율', '현재가', 'x', 5),
          ('최대주주명', '', 's', 5), ('지분율', '', 'x', 5), ('최대주주주식수', '', 'i', 5), ('종업원수', '', 'i', 5)]
    return c


def _tail(v, ref_i, m, kind='row') -> list:
    """분기 묶음 뒤의 다섯 칸(전년동기 · 전기대비 · 누계 둘 · 누계 증감). v 분기 값, ref_i 기준 분기의 자리.
    원본은 줄마다 식이 다르다 — first 맨 윗줄(삼성전자)만 새 분기로 고쳐져 있고, row 나머지 2,489줄과 total 합계 줄은 묵은 분기를 본다."""
    g = lambda k: v[ref_i + k] if 0 <= ref_i + k < len(v) else None
    if kind == 'first':
        yoy, qoq, was, now = (0, -4, -9), (0, -1, -1), range(-7, -3), range(-3, 1)
    else:
        was, now = range(-12, -8), range(-8, -4)
        yoy, qoq = ((1, -3, -9), (1, 0, -6)) if kind == 'row' else ((-1, -5, -5) if m == 'ni' else (-5, -9, -9), (-5, -6, -6))
    rate = lambda t: div(_sub(g(t[0]), g(t[1])), g(t[2]))
    was, now = add(g(k) for k in was), add(g(k) for k in now)
    return [rate(yoy), rate(qoq), was, now, div(_sub(now, was), was) if m == 'rev' else turn(was, now)]


def _sub(a, b):
    return None if a is None or b is None else a - b


def stock_row(s, total_cap, ref, fy, first=False) -> list:
    """한 종목 재료 → 원본 차례의 값. 금액 억원 · 주식수 천 주.
    s: code market ind u name prod price shares foreign px[3] fm par per[5] pbr[5] assets liab eq a{rev,op,ni: 연도별} q{…: 분기별} dps own(이름, %, 주식수) emp"""
    p, sh, cap, eq, ri = s['price'], s['shares'], s['cap'], s['eq'], quarters(ref).index(ref)
    ttm = {m: add(s['q'][m][ri - 7:ri - 3]) for m in M3}
    a, b, c = s['px']
    out = [s['code'], s['market'], *s['ind'], s['u'], s['name'], s['prod'], cap, div(cap, total_cap), a, b, c, p,
           div(_sub(b, a), a), div(_sub(c, b), b), div(_sub(p, c), c), s['fm'], s['par'], sh, s['foreign'], None if s['foreign'] is None or not sh else s['foreign'] / sh * 100,
           *s['per'], div(cap, ttm['ni']), *s['pbr'], div(cap, eq), div(ttm['ni'], eq), div(cap, ttm['rev']), s['assets'], s['liab'], eq]
    for m in M3:
        out += s['a'][m]
    ni = s['a']['ni']
    out += [turn(ni[k - 1], ni[k]) for k in range(len(ni) - 6, len(ni))]
    for m in M3:
        out += s['q'][m] + _tail(s['q'][m], ri, m, 'first' if first else 'row')
    eps = None if ni[-1] is None or not sh else ni[-1] * 100000 / sh
    return out + [eps, s['dps'], div(s['dps'], eps), None if s['dps'] is None or not c else s['dps'] / c * 100, None if s['dps'] is None or not p else s['dps'] / p * 100, *s['own'], s['emp']]


def total_rows(rows, cols, ref, fy, index_px, head=HEAD) -> list:
    """맨 위 세 줄(시총계 · 거래소 · 코스닥) — 원본 식의 범위와 간격 그대로. index_px: [[코스피 넷], [코스닥 넷]].
    head: 앞 829줄 가운데 지금 표에 남은 줄 수. 지난 보고서를 읽는 중이라 열에 하나 넘게 빈 칸은 합계를 내지 않는다(모자란 합을 보이지 않게)."""
    at = {(g, n): i for i, (g, n, *_) in enumerate(cols)}
    cap, ny, r = at[('시가총액', '')], fy - FIRST_YEAR + 1, ym(ref)
    first, end = at[(r, '자산')], at[('순이익증감률', f'{fy - 5}AS')]
    out, whole = [], None
    ahead = {(g, ym(x)) for g in ('매출액', '영업이익', '순이익') for x in quarters(ref) if x > ref}      # 전망은 있는 종목만 더한다

    def total(i):
        v = [x[i] for x in part if isinstance(x[i], (int, float))]
        return sum(v) if v and (cols[i][:2] in ahead or len(v) >= len(part) * FULL) else None

    for k, part in enumerate((rows, rows[:head], rows[head:])):
        t = [None] * len(cols)
        t[at[('종목명', '')]] = ('시총계', '거래소', '코스닥')[k]
        t[at[('산업구분', '구분')]] = len(rows) if k == 1 else None
        t[cap] = total(cap)
        whole = whole or t[cap]
        t[cap + 1] = div(t[cap], whole)
        if k:
            t[cap + 2:cap + 6] = index_px[k - 1]
            for i in range(cap + 6, cap + 9):                # 오른 종목끼리 평균(둘째 줄) · 내린 종목끼리 평균(셋째 줄)
                v = [x[i] for x in part_all(rows, i) if (x[i] > 0 if k == 1 else x[i] < 0)]
                t[i] = sum(v) / len(v) if v else None
        for i in range(first, end):
            t[i] = total(i)
        eq, rev, ni = t[first + 2], t[first + 3 + ny - 1], t[end - ny:end]
        t[at[('PER', 'TTM')]], t[at[('PBR', r)]] = div(t[cap], ni[-1]), div(t[cap], eq)
        t[at[('ROE', 'TTM')]], t[at[('PSR', 'TTM')]] = div(ni[-1], eq), div(t[cap], rev)
        t[end:end + 6] = [turn(ni[j - 2], ni[j - 1]) for j in range(ny - 6, ny - 1)] + [turn(ni[-3], ni[-1])]
        qs, i = quarters(ref), end + 6
        for m in M3:
            v = [total(j) for j in range(i, i + len(qs))]
            t[i:i + len(qs) + 5] = v + _tail(v, qs.index(ref), m, 'total')
            i += len(qs) + 5
        out.append(t)
    return out


def part_all(rows, i):
    return [x for x in rows if isinstance(x[i], (int, float))]


def uni_columns(ref, fy) -> list:
    """원본 ' Universe' 시트 D열부터 CF열까지."""
    A = lambda a, b: [f'{y}AS' for y in range(a, b + 1)]
    c = [('CODE', '', 's', 0), ('시장', '', 's', 0), ('산업구분', '코드', 's', 0), ('산업구분', '구분', 's', 0), ('U', '', 's', 0), ('종목명', '', 's', 0),
         ('업종구분', '코드', 's', 0), ('업종구분', '구분', 's', 0), ('주요생산제품', '', 's', 0), ('시가총액', '', 'i', 0), ('시총비중', '', 'r', 0), ('현재가', '', 'i', 0),
         ('등락율', f'{str(fy - 1)[2:]}년 말', 'p', 0), ('등락율', f'{str(fy)[2:]}년 말', 'p', 0), ('등락율', 'YTD', 'p', 0), ('결산', '', 'i', 0), ('액면가', '', 'i', 0),
         ('발행주수(천주)', '', 'i', 0)]
    c += [('PER', x, 'f', 0) for x in A(fy - 2, fy + 3)] + [('목표PE', '', 'f', 0)] + [('PBR', x, 'f', 0) for x in A(fy - 2, fy)] + [('PBR', ym(ref), 'f', 0), ('목표PB', '', 'f', 0)]
    c += [('추정 목표가', x, 'i', 0) for x in ('평균', 'PE', 'PB')] + [('PER 기준', '수익율', 'p', 0), ('PBR 기준', '수익율', 'p', 0)]
    c += [('영업이익률', x, 'q', 0) for x in A(fy - 2, fy + 2)] + [(ym(ref), x, 'i', 0) for x in ('자산', '부채', '자본')]
    c += [('매출액', x, 'i', 1) for x in A(fy - 4, fy + 3)] + [('수정', '일자', 's', 1)] + [('영업이익', x, 'i', 1) for x in A(fy - 4, fy + 3)]
    c += [('당기순이익(지배)', x, 'i', 1) for x in A(fy - 4, fy + 3)] + [('순이익 증감', x, 'p', 1) for x in A(fy - 3, fy + 1)]
    return c + [('EPS', x, 'i', 1) for x in A(fy - 3, fy + 3)] + [('2년 EPS', '평균', 'i', 1)]


def uni_row(x, cols, est, tpe, tpb, when, ref, fy, late_pe=False, late_eps=False, last_eps=False) -> list:
    """x: stock_row 결과. est {rev,op,ni: [올해, 내년, 그다음 해]} 억원 · tpe/tpb 목표PE/PB.
    late_pe · late_eps: 원저자가 스무 종목쯤에서 한 해 뒤(그다음 해) 추정으로 바꿔 둔 식."""
    v = {(g, n): x[i] for i, (g, n, *_) in enumerate(cols)}
    y = lambda g, a, b: [v[(g, f'{k}AS')] for k in range(a, b + 1)]
    sh, price, eq = v[('주식수(천)', '')], v[('현재가', cols_price(cols))], v[(ym(ref), '자본(지배)')]
    ni = y('년도별순이익', fy - 4, fy) + est['ni']
    eps = [None if n is None or not sh else n / sh * 100000 for n in ni[1:]]
    per = [div(price, e) for e in eps[-3:]]                  # 올해 · 내년 · 그다음 해
    ahead = per[2 if late_pe else 1]
    ak = None if div(tpe, ahead) is None else tpe / ahead - 1
    ai = None if ak is None else price * (1 + ak)
    aj = None if eq is None or not sh or tpb is None else eq * 1e8 / (sh * 1000) * tpb
    ah = None if ai is None or aj is None else ai if aj == 0 else aj if ai == 0 else (ai + aj) / 2
    pbr, two = v[('PBR', ym(ref))], eps[6:7] if last_eps else eps[5:7] if late_eps else eps[4:6]
    rev, op = y('년도별매출액', fy - 4, fy) + est['rev'], y('년도별영업익', fy - 4, fy) + est['op']
    name = [v[k] for k in (('종목', '코드'), ('시장', ''), ('산업구분', '코드'), ('산업구분', '구분'), ('U', ''), ('종목명', ''), ('산업구분', '코드'), ('산업구분', '구분'), ('주요생산제품', ''))]
    return [*name, v[('시가총액', '')], v[('시총비중', '')], price, v[('등락율', f'{str(fy - 1)[2:]}년 말')], v[('등락율', f'{str(fy)[2:]}년 말')], v[('등락율', 'YTD')],
            v[('결산', '')], v[('액면', '')], sh, *y('PER', fy - 2, fy), *per, tpe, *y('PBR', fy - 2, fy), pbr, tpb, ah, ai, aj, ak,
            None if div(tpb, pbr) is None else tpb / pbr - 1, *(div(op[k], rev[k]) for k in range(2, 7)), v[(ym(ref), '자산')], v[(ym(ref), '부채')], eq,
            *rev, when, *op, *ni, *(div(_sub(ni[k], ni[k - 1]), ni[k - 1]) for k in range(1, 6)), *eps, None if None in two else sum(two) / len(two)]


def cols_price(cols):
    return next(n for g, n, *_ in cols if g == '현재가')


def uni_totals(rows, cols, fy, kospi=None, head=UNI_HEAD) -> list:
    """맨 위 두 줄 — 첫 줄: 비중 합 · 오른 종목 평균 · 전년 대비 증감, 둘째 줄: 내린 종목 평균 · 금액 합계(앞 115줄)."""
    a, b = [None] * len(cols), [None] * len(cols)
    num = lambda i, rs: [x[i] for x in rs if isinstance(x[i], (int, float))]
    for i, (g, n, *_) in enumerate(cols):
        if g == '시총비중':
            a[i] = sum(num(i, rows))
        elif g == '등락율':
            up, dn = [x for x in num(i, rows) if x > 0], [x for x in num(i, rows) if x < 0]
            a[i], b[i] = (sum(up) / len(up) if up else None), (sum(dn) / len(dn) if dn else None)
        elif n in ('자산', '부채', '자본') or g in ('매출액', '영업이익', '당기순이익(지배)'):
            v = num(i, rows[:head])
            est = n.endswith('AS') and int(n[:4]) > fy
            b[i] = sum(v) if v and (est or len(v) >= len(rows[:head]) * FULL) else None       # 추정은 원본처럼 있는 종목만 더한다
            if cols[i - 1][0] == g and n not in ('자산', '부채', '자본'):
                a[i] = div(_sub(b[i], b[i - 1]), b[i - 1])
    at = {g: i for i, (g, *_) in enumerate(cols)}
    a[at['시가총액']], a[at['현재가']], b[at['현재가']] = '코스피+ 코스닥', '종합지수', kospi
    return [a, b]


# ── 지난 손익 고르기 (fin_hist.db의 val) ─────────────────────────────────────
PAIRS = ((1, 1), (0, 0), (2, 1), (1, 0), (2, 0), (0, 1))       # 4분기 = 연간(어느 보고서) − 3분기 누적(어느 보고서)


def _best(v, y, q, span, k, srcs):
    """차례대로 처음 있는 값. 두 보고서가 1,000배 · 100만 배로 어긋나면 단위를 잘못 적은 보고서가 있는 것이라 작은 쪽."""
    got = [r[k] for r in (v.get((y, q, span, s)) for s in srcs) if r and r[k] is not None]
    if len(got) > 1 and got[1] and got[0] and not 1 / 500 < abs(got[0] / got[1]) < 500:
        return min(got, key=abs)
    return got[0] if got else None


def quarter_of(v, y, q, k):
    """달력 (y, q) 석 달치 — 다음 해 보고서의 전년 칸 → 그 보고서 → 연간 − 누적 → 누적의 차이. v {(y, q, span, src): (매출, 영업이익, 순이익, …)}."""
    x = _best(v, y, q, 'Q', k, (1, 0))
    if x is not None:
        return x
    p = (y, q - 1) if q > 1 else (y - 1, 4)
    for sa, sc in PAIRS:
        a, c = v.get((y, q, 'A', sa)), v.get((*p, 'C', sc))
        if a and c and a[k] is not None and c[k] is not None:
            return a[k] - c[k]
    for s in (1, 0):
        a, c = v.get((y, q, 'C', s)), v.get((*p, 'C', s))
        if a and c and a[k] is not None and c[k] is not None:
            return a[k] - c[k]
    return None


def year_end(label, fm) -> tuple:
    """'2025AS'의 기말 달력 분기. 2 ~ 5월에 끝나는 해는 앞해 이름을 쓴다(2026년 3월 결산 = 2025AS, 네이버 · 원본 34곳이 모두 그렇다)."""
    return label + (fm <= 5), (fm + 2) // 3


def year_of(v, label, fm, k):
    return _best(v, *year_end(label, fm), 'A', k, (1, 2, 0))


def old_ratio(v, label, fm, months) -> tuple:
    """네이버에 없는 해의 (PER, PBR) = 기말 주가(그때 값) ÷ 보고서의 주당순이익, PER × 순이익 ÷ 지배지분. months {YYYYMM: 월말 종가}."""
    y, q = year_end(label, fm)
    price = months.get(f'{y}{fm:02d}')
    if months and not price and f'{y}{fm:02d}' < min(months):
        return 0, 0                                          # 상장 전 — 원본도 0
    for s in (0, 1, 2):
        r = v.get((y, q, 'A', s))
        if r and r[4] and price:
            per = price / r[4]
            return round(per, 2), round(per * r[2] / r[3], 2) if r[2] is not None and r[3] else None
    return None, None


# ── DART 보고서의 최대주주 · 직원 · 배당 ─────────────────────────────────────
def _n(x):
    t = re.sub(r'[^\d.\-]', '', str(x or ''))
    try:
        return float(t) if t not in ('', '-', '.') else None
    except ValueError:
        return None


def owner(rows) -> list:
    """['삼성생명보험㈜ 외 15인', 지분율 합, 주식수 합] — 보통주(의결권 있는 주식) 줄만."""
    common = [r for r in rows or [] if not re.search('우선|종류|채권|의결권\\s*없', str(r.get('stock_knd') or ''))]
    who = lambda r: str(r.get('nm') or '').replace(' ', '')
    co, pct = (lambda r: _n(r.get('trmend_posesn_stock_co'))), (lambda r: _n(r.get('trmend_posesn_stock_qota_rt')))
    sums = ('계', '합계', '소계', '총계')
    people = [r for r in common if who(r) not in (*sums, '-', '') and co(r)]        # 다 판 사람은 세지 않는다
    if not people:
        return [None, None, None]
    total = [r for r in common if who(r) in sums and co(r)]                         # 뒤에 빈 '계' 줄이 하나 더 붙어 온다
    main = [r for r in people if str(r.get('relate') or '').strip() == '본인' or ('최대주주' in str(r.get('relate') or '') and '특수' not in str(r.get('relate') or ''))]
    head = main[0] if main else max(people, key=co)
    name = str(head['nm']).strip()
    name = name.replace(' ', '') if all(len(x) == 1 for x in name.split()) else name  # '이 재 용'
    n = len({who(r) for r in people}) - 1
    return [name + (f' 외 {n}인' if n else ''), pct(total[-1]) if total else add(pct(r) or 0 for r in people), co(total[-1]) if total else add(co(r) for r in people)]


def staff(rows):
    """종업원 수 — 부문 · 성별 줄의 합계 칸을 더한다. '합계' 줄이 따로 있으면 그것만."""
    rows = rows or []
    tot = [r for r in rows if '합계' in str(r.get('fo_bbm') or '') or '합계' in str(r.get('sexdstn') or '')]
    v = [_n(r.get('sm')) for r in (tot or rows)]
    v = [x for x in v if x]
    return sum(v) if v else None


def pref_dps(rows):
    """우선주 주당 현금배당금(원) — 원본의 'DPS' 칸. 우선주가 없으면 원본처럼 0, 보고서를 아직 못 읽었으면 None."""
    for r in rows or []:
        if '주당' in str(r.get('se')) and '현금배당금' in str(r.get('se')) and '우선' in str(r.get('stock_knd') or ''):
            v = _n(r.get('thstrm'))
            if v:
                return v
    return 0 if rows else None


# ── 밖에서 받아 쌓아 두는 것 (fin_hist.db의 px · nv) ──────────────────────────────
def _bars(code, start, end, period, adjusted) -> list:
    from managers import kis_auth
    d = kis_auth.call_api(tr_id='FHKST03010100', path='quotations/inquire-daily-itemchartprice', code=code,
                          extra_params={'FID_INPUT_DATE_1': start, 'FID_INPUT_DATE_2': end, 'FID_PERIOD_DIV_CODE': period,
                                        'FID_ORG_ADJ_PRC': '0' if adjusted else '1'})
    if d is None:
        raise RuntimeError('KIS 응답 없음')
    return [(r['stck_bsop_date'], float(r['stck_clpr'])) for r in d.get('output2') or [] if r.get('stck_bsop_date') and float(r.get('stck_clpr') or 0) > 0]


def year_px(code, years) -> dict:
    """{연도: 12월 29일(휴일이면 그 앞) 수정 종가}"""
    out = {}
    for y in years:
        b = _bars(code, f'{y}1215', f'{y}1229', 'D', True)
        if b:
            out[str(y)] = max(b)[1]
    return out


@lru_cache(1)
def _session():
    import requests
    return requests.Session()                                 # 부를 때마다 새로 이으면 암호 연결 준비에 CPU를 다 쓴다


def _naver(code, what):
    """네이버 증권 재무표 → (값을 꺼내는 함수, [(YYYYMM, 전망인가)])"""
    f = _session().get(f'https://m.stock.naver.com/api/stock/{code}/finance/{what}', timeout=10,
                       headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://m.stock.naver.com/'}).json().get('financeInfo') or {}
    rows = {r.get('title'): r.get('columns') or {} for r in f.get('rowList') or []}
    return lambda t, k: _n((rows.get(t, {}).get(k) or {}).get('value')), [(t['key'], t.get('isConsensus') == 'Y') for t in f.get('trTitleList') or []]


def naver_annual(code) -> dict:
    """{YYYYMM: [PER, PBR]} — 확정된 해만."""
    val, keys = _naver(code, 'annual')
    return {k: [val('PER', k), val('PBR', k)] for k, ahead in keys if not ahead}


def naver_next(code) -> dict:
    """{'key': 다음 분기, 'v': [매출, 영업이익, 지배주주 순이익] 억원} — 전망이 없으면 {}.
    지배주주 순이익 전망은 비어 있어서, 주당순이익 전망 × 지난 분기의 (지배주주 순이익 ÷ 주당순이익)으로 되돌린다."""
    val, keys = _naver(code, 'quarter')
    k = next((k for k, ahead in keys if ahead), None)
    if not k or (val('매출액', k) is None and val('영업이익', k) is None):
        return {}
    eps, ni = val('EPS', k), None
    base = [(abs(val('지배주주순이익', p)), abs(val('EPS', p))) for p, ahead in keys if not ahead and val('지배주주순이익', p) and val('EPS', p)]
    if eps is not None and base:
        x = max(base[-3:])                                   # 최근 세 분기 가운데 큰 값 — 반올림 오차가 가장 작다
        ni = round(eps * x[0] / x[1], 1)
    return {'key': k, 'v': [val('매출액', k), val('영업이익', k), ni]}


def refresh(db, shares, fy, today, limit=60000, workers=4):
    """새 종목 · 묵은 것만 다시 받는다 — 연말 수정주가(석 달마다, 주식수가 바뀌면 바로) · 지난 월말 주가(한 번) · 네이버 PER/PBR(20일마다) · 다음 분기 전망(있는 종목은 날마다)."""
    db.execute('create table if not exists px(code text, kind text, body text, sh real, at text, primary key(code, kind))')
    have = {(c, k): (sh, at) for c, k, sh, at in db.execute('select code, kind, sh, at from px')}
    covered = {c for c, in db.execute("select code from px where kind = 'nq' and length(body) > 2")}
    old = lambda key, days: key not in have or (today - date.fromisoformat(have[key][1])).days > days
    jobs = []
    for i, (c, sh) in enumerate(shares.items()):
        was = have.get((c, f'y{fy}'))
        if old((c, f'y{fy}'), 80 + i % 20) or (was and was[0] and sh and abs(sh / was[0] - 1) > .02):
            jobs.append((c, f'y{fy}', lambda c=c: year_px(c, range(fy - 2, fy + 1))))
        if old((c, 'nv'), 18 + i % 5):
            jobs.append((c, 'nv', lambda c=c: naver_annual(c)))
        if old((c, 'nq'), 18 + i % 5) or (c in covered and old((c, 'nq'), 0)):          # 전망이 있는 종목은 날마다
            jobs.append((c, 'nq', lambda c=c: naver_next(c)))
        if (c, 'm') not in have:
            jobs.append((c, 'm', lambda c=c: {d[:6]: v for d, v in sorted(_bars(c, '20210101', '20241231', 'M', False))}))

    def one(j):
        try:
            return j[0], j[1], j[2]()
        except Exception as e:
            return j[0], j[1], e

    n = bad = 0
    with ThreadPoolExecutor(workers) as ex:
        for k in range(0, min(len(jobs), limit), 100):
            part = list(ex.map(one, jobs[k:k + 100]))          # 다 받은 뒤 한꺼번에 — 받는 동안 파일을 잠그지 않는다
            good = [(c, kind, json.dumps(got), shares.get(c), str(today)) for c, kind, got in part if not isinstance(got, Exception)]
            n, bad = n + len(good), bad + len(part) - len(good)
            with db:
                db.executemany('insert or replace into px values(?,?,?,?,?)', good)
    log.info(f'[전종목표] 연말 주가 · 지난 주가 · PER/PBR 새로 받음 {n} · 실패 {bad}')


# ── 재료 모으기 ────────────────────────────────────────────────────────────
def industries(lists, wics) -> dict:
    """{종목: 산업구분 (코드, 이름)} — 업종지수 목록이 먼저, 없는 종목은 같은 WICS 소분류(없으면 중분류) 종목이 가장 많이 든 지수로."""
    from collections import Counter
    of = {c: w for w in IND for c in (lists.get(w) or '').split()}
    near = defaultdict(Counter)
    for c, w in of.items():
        for k in {wics.get(c), (wics.get(c) or '')[:5]} - {None, ''}:
            near[k][w] += 1
    out = {}
    for c, code in wics.items():
        w = of.get(c) or next((near[k].most_common(1)[0][0] for k in (code, (code or '')[:5]) if k and near.get(k)), None)
        out[c] = IND.get(w, (None, None))
    return out


def first_quarters(db, corps, today) -> dict:
    """{고유번호: 숫자가 있을 수 있는 첫 분기 (y, q)} — 첫 보고서의 전년 칸까지. 그 앞은 상장 전이라 원본처럼 0으로 둔다.
    회사별 보고서 목록을 끝까지 받기 전에는 빈 dict(모르는 것은 '—')."""
    import collect_fin_hist as H
    done = set(db.execute('select by, rc from idx_at'))
    if any((b, r) not in done for b in range(H.FIRST, today.year) for r in H.RC.values()):
        return {}
    filed, out = defaultdict(set), {}
    for b, r, c in db.execute('select by, rc, corp from idx'):
        filed[c].add((b, r))
    for c in corps:
        t = next(((y, q) for y in range(H.FIRST, today.year + 1) for q in (1, 2, 3, 4)
                  if (rep := H.report_of(c, y, q)) and rep[:2] in filed[c]), None)
        if t:
            out[c] = (t[0] - 1, t[1])
    return out


def ref_quarter(sb, n, today) -> tuple:
    """(기준 분기, {종목: 재무 줄}) — 회사 열에 일곱이 낸 가장 최근 분기."""
    from db_utils import fetch_all_pages
    y, q = today.year, (today.month - 1) // 3
    y, q = (y - 1, 4) if q == 0 else (y, q)
    for _ in range(4):
        rows = fetch_all_pages(sb.table('financials').select('stock_code,fs_div,total_assets,total_liabilities,total_equity,parent_equity')
                               .eq('bsns_year', str(y)).eq('quarter', f'Q{q}').order('stock_code').order('fs_div'))
        by = {}
        for r in rows:
            if r['stock_code'] not in by or r['fs_div'] == 'CFS':
                by[r['stock_code']] = r
        if len(by) >= n * .7:
            return (y, q), by
        y, q = (y - 1, 4) if q == 1 else (y, q - 1)
    raise RuntimeError('재무가 모인 분기를 찾지 못했습니다')


def index_prices(days) -> list:
    """[[코스피 넷], [코스닥 넷]] — 그날(휴일이면 그 앞) 종가."""
    import yfinance as yf
    out = []
    for t in ('^KS11', '^KQ11'):
        c = yf.download(t, start=f'{days[0][:4]}-12-01', progress=False, auto_adjust=False)['Close'].squeeze().dropna()
        out.append([round(float(c.loc[:d].iloc[-1]), 2) if len(c.loc[:d]) else None for d in days])
    return out


FMT = {'i': lambda v: round(v) if abs(v) >= 100 else round(v, 1), 'f': lambda v: round(v, 2), 'x': lambda v: round(v, 2), 'p': lambda v: round(v, 4),
       'q': lambda v: round(v, 4), 'r': lambda v: round(v, 5), 'g': lambda v: round(v, 4), 's': lambda v: v}


def slim(rows, cols) -> list:
    return [[v if v is None or isinstance(v, str) else FMT[c[2]](v) for v, c in zip(r, cols)] for r in rows]


def estimates(sb, codes, fy) -> dict:
    """KIS 추정실적 {종목: {'rev'|'op'|'ni': [올해, 내년, 그다음 해], 'eps': [...], 'when': 추정일}} — 연도마다 가장 최근 것."""
    out = {}
    for i in range(0, len(codes), 100):
        rows = sb.table('consensus_estimates').select('stock_code,fiscal_period,revenue,op_profit,net_profit,eps,est_date,collected_at') \
            .in_('stock_code', codes[i:i + 100]).eq('is_estimate', True).gte('fiscal_period', str(fy + 1)).order('collected_at', desc=True).limit(1000).execute().data or []
        for r in rows:
            k = int(str(r['fiscal_period'])[:4]) - fy - 1
            e = out.setdefault(r['stock_code'], {'rev': [None] * 3, 'op': [None] * 3, 'ni': [None] * 3, 'eps': [None] * 3, 'when': r['est_date']})
            if 0 <= k < 3 and e['ni'][k] is None and e['rev'][k] is None:
                e['rev'][k], e['op'][k], e['ni'][k], e['eps'][k] = r['revenue'], r['op_profit'], r['net_profit'], r['eps']
    return out


def target_prices(sb, codes, today, days=90) -> dict:
    """증권사마다 가장 최근 목표가(90일 안)의 평균 — 투자노트와 같은 셈."""
    by = defaultdict(dict)
    for i in range(0, len(codes), 100):
        for r in sb.table('analyst_opinions').select('stock_code,firm_name,target_price,opinion_date').in_('stock_code', codes[i:i + 100]) \
                .gte('opinion_date', str(today - timedelta(days=days))).order('opinion_date', desc=True).limit(1000).execute().data or []:
            if (r['target_price'] or 0) > 0:
                by[r['stock_code']].setdefault(r['firm_name'], r['target_price'])
    return {c: sum(m.values()) / len(m) for c, m in by.items()}


def build(sb, db, fetch=True) -> dict:
    import kis_master
    from collect_utils import is_reit
    from db_utils import fetch_all_pages
    from market_close import latest_full_day

    today, t0 = date.today(), time.time()
    day = latest_full_day(sb)[0]
    order = sb.table(TABLE).select('payload').eq('kind', ORDER).order('base_date', desc=True).limit(1).execute().data[0]['payload']
    comps = {r['code']: r for r in fetch_all_pages(sb.table('companies').select('code,name,market,corp_code,product,wics_code').eq('active', True).order('code'))
             if r.get('corp_code') and not is_reit(r['name']) and '스팩' not in r['name']}
    md = {r['stock_code']: r for r in fetch_all_pages(sb.table('market_data').select('stock_code,price,listing_shares,foreign_hold_qty').eq('base_date', day).order('stock_code'))}
    comps = {c: r for c, r in comps.items() if md.get(c, {}).get('price')}
    lists = sb.table(TABLE).select('wi:payload->wi').eq('kind', 'basis_lists').order('base_date', desc=True).limit(1).execute().data[0]['wi']
    ind, par = industries(lists, {c: r.get('wics_code') for c, r in comps.items()}), _pars(kis_master)
    ref, fin = ref_quarter(sb, len(comps), today)
    fy = int(day[:4]) - (1 if day[5:7] >= '04' else 2)
    days = [f'{y}-{DAY}' for y in range(fy - 2, fy + 1)] + [day]
    shares = {c: md[c]['listing_shares'] for c in sorted(comps, key=lambda c: -(md[c]['price'] * (md[c]['listing_shares'] or 0)))}   # 큰 회사부터
    if fetch:
        refresh(db, shares, fy, today)
    kept = lambda table, c: {k: json.loads(b) for k, b in db.execute(f'select kind, body from {table} where code = ?', (c,))}   # 한꺼번에 읽으면 메모리가 모자란다
    nq = (ref[0], ref[1] + 1) if ref[1] < 4 else (ref[0] + 1, 1)
    qs, ys, uni = quarters(ref), range(FIRST_YEAR, fy + 1), set(order['uni'])
    codes = [c for c in order['all'] if c in comps]
    seen = set(codes)
    codes += sorted((c for c in comps if c not in seen), key=lambda c: -(md[c]['price'] * (shares[c] or 0)))
    first = first_quarters(db, [r['corp_code'] for r in comps.values()], today)
    eok = lambda v: None if v is None else v / 1e8

    stocks = {}
    for c in codes:
        r, m, f, fm = comps[c], md[c], fin.get(c) or {}, fiscal_year.fiscal_month(comps[c]['corp_code'])
        v = {(y, q, sp, s): x for y, q, sp, s, *x in db.execute('select y, q, span, src, rev, op, ni, eq, eps from val where code = ?', (c,))}
        none = lambda t: 0 if c_first and t < c_first else None        # 상장 전 = 0(원본), 아직 못 읽은 것 = 빈칸
        c_first = first.get(r['corp_code'])
        fill = lambda x, t: none(t) if x is None else x / 1e8
        a = {k: [fill(year_of(v, y, fm, i), year_end(y, fm)) for y in ys] for i, k in enumerate(M3)}
        q = {k: [fill(quarter_of(v, *x, i), x) for x in qs] for i, k in enumerate(M3)}
        px, ext = kept('px', c), kept('ext', c)
        ahead = px.get('nq') or {}
        for k, x in zip(M3, ahead['v'] if ahead.get('key') == ym(nq) else ()):
            q[k][qs.index(nq)] = x
        nv, months, yp = px.get('nv') or {}, px.get('m') or {}, px.get(f'y{fy}') or {}
        ratio = []
        for y in range(fy - 4, fy + 1):
            got = nv.get(f'{year_end(y, fm)[0]}{fm:02d}')
            ratio.append(got if got and got[0] is not None else old_ratio(v, y, fm, months))
        sh = shares[c]
        parent = f.get('parent_equity') if f.get('parent_equity') is not None else f.get('total_equity') if f.get('fs_div') == 'OFS' else None
        stocks[c] = {'code': c, 'market': 'KS' if r['market'] == 'KOSPI' else 'KQ', 'ind': ind.get(c) or (None, None), 'u': 'U' if c in uni else '', 'name': r['name'],
                     'prod': (r.get('product') or '')[:40], 'price': m['price'], 'shares': sh and sh / 1000, 'cap': sh and m['price'] * sh / 1e8,
                     'foreign': None if m['foreign_hold_qty'] is None else m['foreign_hold_qty'] / 1000, 'px': [yp.get(str(y), 0 if yp else None) for y in range(fy - 2, fy + 1)],   # 상장 전 연말은 원본처럼 0
                    
                     'fm': fm, 'par': par.get(c), 'per': [x[0] for x in ratio], 'pbr': [x[1] for x in ratio], 'assets': eok(f.get('total_assets')),
                     'liab': eok(f.get('total_liabilities')), 'eq': eok(parent), 'a': a, 'q': q, 'dps': pref_dps(ext.get('div')),
                     'own': owner(ext.get('own')), 'emp': staff(ext.get('emp'))}
    cols = columns(ref, fy, [d.replace('-', '') for d in days])
    cap = sum(s['cap'] or 0 for s in stocks.values())
    rows = [stock_row(stocks[c], cap, ref, fy, first=i == 0) for i, c in enumerate(codes)]
    try:
        idx = index_prices(days)
    except Exception as e:
        log.warning(f'[전종목표] 지수 종가를 못 받음: {str(e)[:100]}')
        idx = [[None] * 4, [None] * 4]
    tot = total_rows(rows, cols, ref, fy, idx, sum(c in stocks for c in order['all'][:HEAD]))

    by, ucodes = dict(zip(codes, rows)), [c for c in order['uni'] if c in stocks]
    est, tp = estimates(sb, ucodes, fy), target_prices(sb, ucodes, today)
    ucols, none = uni_columns(ref, fy), {'rev': [None] * 3, 'op': [None] * 3, 'ni': [None] * 3, 'eps': [None] * 3, 'when': None}
    late_pe, late_eps, last_eps = (set(order.get(k) or ()) for k in ('late_pe', 'late_eps', 'last_eps'))
    urows = []
    for c in ucodes:
        e, s = est.get(c, none), stocks[c]
        two = [x for x in e['eps'][:2] if x is not None]
        tpe = div(tp.get(c), sum(two) / len(two)) if two else None
        tpb = div(tp.get(c), div(s['eq'], s['shares']) and s['eq'] * 1e5 / s['shares'])
        urows.append(uni_row(by[c], cols, e, tpe, tpb, e['when'], ref, fy, c in late_pe, c in late_eps, c in last_eps))
    utot = uni_totals(urows, ucols, fy, idx[0][3], sum(c in stocks for c in order['uni'][:UNI_HEAD]))
    log.info(f'[전종목표] {day} 기준 분기 {ym(ref)} · {len(rows)}종목 · Universe {len(urows)}(추정 {len(est)}) · {time.time() - t0:.0f}초')
    meta = {'asof': day, 'ref': ym(ref), 'fy': fy}
    k = next(i for i, c in enumerate(cols) if c[3] == 2)
    k2 = next(i for i, c in enumerate(cols) if c[3] == 5)
    rows, tot = slim(rows, cols), slim(tot, cols)
    pick = lambda xs, q: [x[k:k2] for x in xs] if q else [x[:k] + x[k2:] for x in xs]
    filled = {n: sum(1 for x in rows if x[cols.index(next(c for c in cols if c[0] == g and c[1] == s))] is not None) for n, g, s in
              (('연간순이익', '년도별순이익', f'{fy}AS'), ('분기순이익', '순이익', ym(ref)), ('PER', 'PER', f'{fy - 3}AS'), ('최대주주', '최대주주명', ''), ('직원', '종업원수', ''))}
    return {'day': day, 'filled': filled, 'main': {**meta, 'cols': cols[:k] + cols[k2:], 'rows': pick(rows, 0), 'tot': pick(tot, 0), 'filled': filled},
            'q': {**meta, 'cols': cols[k:k2], 'codes': codes, 'rows': pick(rows, 1), 'tot': pick(tot, 1)},
            'uni': {**meta, 'cols': ucols, 'rows': slim(urows, ucols), 'tot': slim(utot, ucols)}}


def _pars(kis_master) -> dict:
    """액면가 {종목: 원} — KIS 종목 마스터에서 상장일 바로 앞 열두 자리. 0은 무액면."""
    from collect_listed_companies import _KIS_MASTER, _KIS_TAIL
    out = {}
    for market, url in _KIS_MASTER.items():
        at = kis_master.LISTED[market]
        for row in kis_master._read(url, market).splitlines():
            t = row[-_KIS_TAIL[market]:][at - 12:at].strip()
            if t.isdigit():
                out[row[:9].strip()] = int(t)
    return out


def run(dry: bool = False, fetch: bool = True) -> dict:
    import collect_fin_hist
    from db_client import get_supabase_client
    from db_utils import prune_snapshot

    sb, db = get_supabase_client(), collect_fin_hist.open_db()
    db.execute('create table if not exists px(code text, kind text, body text, sh real, at text, primary key(code, kind))')
    p = build(sb, db, fetch)
    db.close()
    if not dry:
        for kind, key in ((KIND, 'main'), (KIND_Q, 'q'), (KIND_U, 'uni')):
            sb.table(TABLE).upsert({'kind': kind, 'base_date': p['day'], 'payload': p[key], 'updated_at': datetime.now(timezone.utc).isoformat()},
                                   on_conflict='kind,base_date', returning='minimal').execute()
            prune_snapshot(sb, TABLE, kind, str(date.fromisoformat(p['day']) - timedelta(days=2)))
    log.info(f"[전종목표] {'dry-run ' if dry else '저장 '}{p['day']} 채워진 칸 {p['filled']}")
    return {'date': p['day'], 'filled': p['filled'], 'payload': p}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--no-fetch', action='store_true')
    a = ap.parse_args()
    got = run(a.dry, not a.no_fetch)
    print({k: got[k] for k in ('date', 'filled')}, {k: len(json.dumps(v, ensure_ascii=False)) for k, v in got['payload'].items() if isinstance(v, dict)})
