"""
collect_backlog.py — 정기보고서 '매출 및 수주상황'의 수주잔고 수집 (2026-10-18 · 12-13 원저자 130곳으로 확대)

쓰는 곳
  - 종목리포트 '동종 비교' 카드 · 기업 비교 '수주잔고' 지표
  - RESEARCH '주요 수주잔고'(kr-backlog.js) — 원본 태린이아빠 대시보드 v11.85 '주요수주잔고'(원저자 엑셀 그림)를
    원저자 「카페라떼 회원용 일정 및 수주잔고」 '수주잔고' 시트 130곳(AUTHOR_CODES)의 우리 DART 수집으로 그린다.
대상 = 반도체 장비(companies.sub_industry 전공정장비 · 후공정장비) ∪ AUTHOR_CODES.

저장 = dart_segment_revenue (MD 업로드분 segment_type='backlog'(품목별)과 섞이지 않게 따로)
  - 'backlog_total' · '합계'   기말 잔고 합계, 백만원(외화는 분기 말 기말 환율로 환산)
  - 'backlog_native' · 통화     외화 잔고 원래 금액(USD 등), 천 단위 — 화면이 원저자처럼 달러로 그릴 때
  - 'order_q' · '합계'         분기 수주총액, 백만원 — 원저자 메모 '수주총액기준'(하이록코리아 · 태광 · 성광벤드) · 저스템
  - 'order_ytd' · '합계'       저스템 누적 수주총액(이월 + 신규), 백만원 — order_q 계산용
  - 'order_total' · '합계'     피엔티 누적 수주금액, 백만원 — 원저자 메모 '누적 수주상황임'
  - 'backlog_author' · '합계'  원저자가 기간 중간에 기준을 바꾼 4곳(AUTHOR_BASIS)의 그 분기부터 원저자 기준 값, 백만원 —
                               화면(주요 수주잔고)만 씀. backlog_total은 DART 합계 그대로(동종비교 · 기업 비교)
  - 'exact_won' · 위 segment   같은 칸의 원 단위 값(원화만인 칸) — 백만원 반올림으로 원저자 천원 · 원 단위 끝자리가
                               사라지지 않게(태광 69,722,126천원 · SFA넥셀 242,234,018,730원). 12-13 전 분기는 천원 · 원 단위 15곳만.

읽는 법 — 원저자 엑셀과 맞춘 규칙(12-13 대조: 130곳 × 4Q20~2Q26 중 2,517칸 같음, 남은 차이는 원저자 쪽 사정):
  - 잔고 열: 머리글 '잔고' · '수주잔' · '계약잔액' — 전기말 · 기초 · 이월은 빼고, 수량 · 금액이면 금액, 여럿이면 마지막.
    기초 → 기말 증감표는 기말(이월계약잔액) 열. 행으로 적은 표('기말공사계약잔액 | 당반기')도 읽는다.
  - 행: 합계 행 → 없으면 품목 행 합(소계 · 합친 칸 복사 행 제외). 기간 행 표는 마지막 행, 합계가 소계보다 작으면
    소계 합, 잔고 칸이 모두 '-'면 0, 머리글 줄이 한 칸 밀린 표는 바로잡아 읽는다.
  - 표가 여럿: 같은 회사의 구분 표(국내 · 해외 / 관급 · 민간 · 해외)는 더하고 자회사 · 큰 계약 세부 표는 뺀다.
    별도 표 뒤에 연결 표가 있으면 연결, 본문이 '상세표 수주상황'으로 넘기면 상세표 첫 표.
  - 단위: 표 앞 · 안 '(단위 : …)', 칸 이름 괄호, 칸 속 단위. 외화는 통화별로 모아 기말 환율. 단위를 비웠거나 못 읽으면
    같은 회사 저장값 크기로 추정 — 단, 외화 표시(USD · $ · 달러 …)가 있는데 못 읽는 단위는 추정하지 않고 빈칸(12-15:
    '$K' · '1,000USD'를 못 읽어 달러 숫자가 백만원으로 들어갔던 일). 원문 단위 오기는 보고서별 보정(_UNIT_FIX). 행마다 끝 칸에 단위를 따로 적은 표
    (효성중공업 2021~24 법인별 '단위 : 천RMB' 등)는 행 단위대로 통화별로 모아 기말 환율(_row_units).
  - 표 없이 문장만 있으면 '수주잔고는 … N억원'. 회사별 기준은 BASIS.
  - 분기마다 최신 보고서 — 본문이 빈 첨부정정 · 원문 파일 없음(DART 014)이면 그 앞 보고서.

실행:
  python3 collect_backlog.py --probe                       # 대상 최신 보고서 1건씩 읽기만(저장 X)
  python3 collect_backlog.py --backfill 2021 --force       # 2021년 접수분(2020 사업보고서)부터 전부 다시
  python3 collect_backlog.py --backfill 2021 --codes 240810,095610 --dry
일일 잡(jobs_collect.job_collect_backlog): run_recent(7) — 최근 7일 정기보고서 중 대상 종목.
"""
import argparse
import html
import logging
import os
import re
import sys
import time
from datetime import date, timedelta

sys.path.insert(0, '/home/kjhofone')
from dotenv import load_dotenv
load_dotenv('/home/kjhofone/.env')

from bs4 import BeautifulSoup
from logger_config import mask_secrets

log = logging.getLogger(__name__)


def _err(e, n=60):
    """오류 문구 — 키를 가린 뒤 자른다(먼저 자르면 키 앞부분이 이름 없이 남는다)."""
    return mask_secrets(str(e))[:n]

SUBS = ('전공정장비', '후공정장비')
SEG = 'backlog_total'
VERBOSE = False     # 명령줄 실행 때 읽은 결과를 한 줄씩 바로 찍기
_REPORT = re.compile(r'(분기|반기|사업)보고서\s*\((\d{4})\.(\d{2})\)')
_QMAP = {'03': 'Q1', '06': 'Q2', '09': 'Q3', '12': 'Q4'}
_TITLE = re.compile(r'<TITLE[^>]*>(.*?)</TITLE>', re.S | re.I)
_TOP = re.compile(r'^\s*(\d+|[IVX]+|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+)\s*\.')
_NUM = re.compile(r'^\(?-?[\d,]+(\.\d+)?\)?$')
_TOTAL = re.compile(r'^(합계|총계|계|총합계|합|누계|total)$', re.I)     # '누계' — 태웅 2024~ 분기 행 아래 '누 계'


def _is_total(x):
    """합계 행 이름 — '합계'·'합 계'·'총계'·'계' 외에 '수주잔고 합계'(코윈로보틱스), '합계(주1)'처럼 앞뒤가 붙은 것.
    '소계'는 아님."""
    t = re.sub(r'\(.*?\)|\[.*?\]', '', (x or '')).replace(' ', '')
    return bool(_TOTAL.match(t)) or t.endswith('합계') or t.endswith('총계') or t.startswith('합계') or t.startswith('총계')
_EXCL = ('전기', '기초', '전년', '이월', '전분기', '직전', '전반기')
_UNIT = re.compile(r'단위\s*[:：]?\s*([^)\]]{1,25})')


def _has_bl(s):
    """잔고를 뜻하는 말이 있나 — '잔고', '수주잔액'(RFHIC 2023 사업보고서~: '품목 | 수주잔액'),
    '계약잔액'(건설사 공사별 표 '기본도급액 | 완성공사액 | 계약잔액' — GS건설 · DL이앤씨 · 자이에스앤디 · 아이에스동서)."""
    s = (s or '').replace(' ', '')
    # '수주잔' — 효성중공업 2025~ '전기말 수주잔(2025.12.31) | … | 당기말 수주잔(2026.6.30)'
    return '잔고' in s or '수주잔' in s or '계약잔액' in s


def _txt(s):
    s = re.sub(r'<[^>]+>', ' ', s or '')
    return re.sub(r'\s+', ' ', html.unescape(s)).strip()


def _num(s):
    s = (s or '').replace(' ', '')
    s = re.sub(r'(?<=\d)(백만원|억원|천원)$', '', s)        # 저스템 '6,517 백만원'(단위를 칸 안에 적음)
    if not _NUM.match(s) or not re.search(r'\d', s):
        return None
    neg = s.startswith('(') or s.startswith('-')
    v = float(s.strip('()-').replace(',', ''))
    return -v if neg else v


_FX_HINT = re.compile(r'USD|US\$|달러|\$|천불|EUR|유로|JPY|엔화|CNY|위안', re.I)   # 외화 표시


def _unit_factor(u):
    """단위 문구 → 백만원 배수. 외화·모름은 None."""
    u = (u or '').replace(' ', '')
    if _FX_HINT.search(u):
        return None
    if '백만원' in u:
        return 1.0
    if '억원' in u or u == '억':     # 오션브릿지 '(단위 : 억)'
        return 100.0
    if '천원' in u:
        return 1e-3
    if re.search(r'(^|[:：,(])원', u) or u == '원':
        return 1e-6
    return None


def _section(xml):
    """'매출 및 수주상황'(또는 '수주상황') 제목부터 다음 큰 제목(숫자·로마자 번호) 전까지."""
    ts = [(m.start(), _txt(m.group(1))) for m in _TITLE.finditer(xml)]
    for i, (pos, t) in enumerate(ts):
        if '수주' in t and ('상황' in t or '현황' in t):
            end = next((p for p, tt in ts[i + 1:] if _TOP.match(tt)), len(xml))
            return xml[pos:end]
    return ''


_CH2 = re.compile(r'^\s*(II|Ⅱ)\s*\.\s*사업의\s*내용')
_CH3 = re.compile(r'^\s*(III|Ⅲ)\s*\.')


def _chapter2(xml):
    """'II. 사업의 내용' 장(없으면 문서 전체)."""
    ts = [(m.start(), _txt(m.group(1))) for m in _TITLE.finditer(xml)]
    for i, (pos, t) in enumerate(ts):
        if _CH2.match(t):
            end = next((p for p, tt in ts[i + 1:] if _CH3.match(tt)), len(xml))
            return xml[pos:end]
    return xml


def _section_old(xml):
    """옛 양식(2020 사업보고서 · 2021 1분기보고서 무렵) — 'II. 사업의 내용' 장 안에 소제목(TITLE)이 없고 수주 표가
    본문 사이에 그냥 있다(파크시스템스 2020 사업보고서: '(단위 : 백만원)' + '전기말 수주잔고 | 당기 수주총액 | … | 당기말
    수주잔고' 표, 바로 위 제목 없음). 그 장에서 '수주'·'잔고'가 함께 든 첫 표 앞 1,500자 ~ 이어지는 잔고 표 끝까지를 절로 본다."""
    ts = [(m.start(), _txt(m.group(1))) for m in _TITLE.finditer(xml)]
    ch = xml
    for i, (pos, t) in enumerate(ts):
        if _CH2.match(t):
            end = next((p for p, tt in ts[i + 1:] if _CH3.match(tt)), len(xml))
            ch = xml[pos:end]
            break
    tabs = [(m.start(), m.end(), _txt(m.group(0))) for m in re.finditer(r'<TABLE.*?</TABLE>', ch, re.S | re.I)]
    def rollf(s, t):    # 두산중공업 2021 1분기 '주요사업부문별 수주상황 | 기초 | 증감 | 매출계상액 | 분기말' · 한국항공우주 '기 초 | 기 말'
        t0 = t[:300].replace(' ', '')
        w = _txt(ch[max(0, s - 3000):s])[-250:].replace(' ', '')
        return '기초' in t0 and '기말' in t0 and (re.search(r'수주(상황|현황|에관한)', w) or '잔고' in w)
    first = next((k for k, (s, e, t) in enumerate(tabs)
                  if (_has_bl(t) and ('수주' in t or re.search(r'수주|계약\s*상황', _txt(ch[max(0, s - 1500):s]))))
                  or rollf(s, t)), None)       # 현대리바트 2020 사업보고서 '7. 계약상황' · '계약잔고'
    if first is None:
        return ''
    s0, e0 = tabs[first][0], tabs[first][1]
    for s, e, t in tabs[first + 1:]:          # 바로 이어지는(3천 자 안) 잔고 표·단위 표까지
        if s - e0 > 3000:
            break
        e0 = e
    return ch[max(0, s0 - 1500):e0]


# 공시 원문 단위 오기 — 보고서별로 곱할 배수(원저자는 바로잡아 적음). 단위 문구 '천원'인데 값은 백만원:
#   엠로 2022 1분기(정정) 수주총액 68,918 · 잔고 42,124 — 앞뒤 분기 잔고 409억 · 430억
#   엠로 2023 1분기 잔고 47,399 — 앞뒤 분기 460억 · 470억
_UNIT_FIX = {'20220516002076': 1e3, '20230515001562': 1e3}


def fix_unit(rno, parts, how):
    m = _UNIT_FIX.get(str(rno or ''))
    if m and parts:
        return {c: v * m for c, v in parts.items()}, how + f' · 원문 단위 오기 ×{m:,.0f}'
    return parts, how


def parse_any(d, near=None, basis='backlog'):
    """로컬 대조용(12-13 원저자 엑셀 대조): 절만 잘라 둔 캐시 한 건 {'sec' 또는 'ch2', 'xii', 'ov', 'period', 'rno'}
    → ({통화: 금액} 또는 None, 설명). 수집은 parse_backlog_ex(보고서 본문 전체)."""
    sec = d.get('sec') or ''
    old = False
    if not sec and d.get('ch2'):
        # 분기 수주총액(order_q)은 잔고 표가 없어 옛 양식 절 찾기가 안 됨 — 'II. 사업의 내용' 장 전체에서 월별 수주 표를 찾는다
        sec, old = (d['ch2'] if basis == 'order_q' else _section_old(d['ch2'])), True
    if not sec:
        return None, '수주상황 절 없음'
    if _XII_REF.search(_txt(sec)) and 'xii' not in d:
        return None, '상세표 수주상황 필요(캐시에 없음)'
    parts, how = _parse_main(sec, d.get('xii') or '', near, basis, tuple(d['period']), d.get('ov') or '', d.get('rno'))
    parts, how = fix_unit(d.get('rno'), parts, how)
    return parts, how + (' [옛 양식]' if old else '')


def _grid(table_xml):
    soup = BeautifulSoup(table_xml, 'html.parser')
    grid, carry = [], {}
    for r, tr in enumerate(soup.find_all('tr')):
        row, c = [], 0
        for cell in tr.find_all(['th', 'td', 'te', 'tu'], recursive=False):
            while (r, c) in carry:
                row.append(carry.pop((r, c)))
                c += 1
            t = re.sub(r'\s+', ' ', re.sub(r'&cr;?', ' ', cell.get_text(' '))).strip()   # 태웅 '수주&cr잔액'
            try:
                cs, rs = int(cell.get('colspan') or 1), int(cell.get('rowspan') or 1)
            except ValueError:
                cs, rs = 1, 1
            for k in range(cs):
                row.append(t)
                for rr in range(1, rs):
                    carry[(r + rr, c + k)] = t
            c += cs
        while (r, c) in carry:
            row.append(carry.pop((r, c)))
            c += 1
        grid.append(row)
    return [g for g in grid if any(x for x in g)]


def _layout(grid, end_col=False, basis='backlog'):
    """→ (머리글 행 수, 열 이름들, 잔고 금액 열 후보) 또는 None(머리글과 값을 못 가름)."""
    hdr_n = 0
    for row in grid:
        # 'USD 12,510,000'처럼 통화를 앞에 붙인 칸도 값(이노스페이스 2025 3분기~)
        if any(_num(x) is not None or re.match(r'^\s*[A-Z]{3}\s*[\d,]+', x or '') for x in row[1:]):
            break
        hdr_n += 1
    if hdr_n == 0 or hdr_n >= len(grid):
        return None
    ncol = max(len(r) for r in grid)
    labels = []
    for j in range(ncol):
        parts = []
        for h in grid[:hdr_n]:
            if j < len(h) and h[j] and h[j] not in parts:
                parts.append(h[j])
        labels.append(' '.join(parts))
    if basis == 'order':
        # 원저자 메모 '수주총액 기준'(하이록코리아 · 태광) · '누적 수주상황'(피엔티 '수주금액') — 잔고 대신 총액 열
        cands = [j for j, lab in enumerate(labels)
                 if re.search(r'수주\s*(총액|금액)', lab) and not any(x in lab for x in _EXCL)]
    else:
        ns = [lab.replace(' ', '') for lab in labels]      # 한국항공우주 '기 말(2021.06.30) 금액'
        cands = [j for j, lab in enumerate(ns)
                 if (_has_bl(lab) or (end_col and ('기말' in lab or '잔액' in lab))) and not any(x in lab for x in _EXCL)]
        if not cands and end_col and ns and '신규' in ''.join(ns) and not any(x in ns[-1] for x in _EXCL + ('신규',)):
            cands = [len(ns) - 1]                         # 저스템: 이월 + 신규 = 맨 뒤 '수주총액'
        if not cands:
            # 증감표 맨 뒤 '이월계약잔액'은 다음 기로 넘기는 기말 잔액 — SNT에너지 '기초계약잔액 | 신규수주 | 기타증감 |
            # 공사수익 | 이월계약잔액'(앞쪽 '이월 수주잔액'은 기초라 LS ELECTRIC처럼 빼야 함). 2026 3분기부터는
            # '수주총액 | 기납품액 | 이월계약잔액'(= 총액 − 기납품) — 기납품 뒤 '이월'도 기말
            jb = next((j for j, lab in enumerate(ns) if '기초' in lab or '기납품' in lab), None)
            if jb is not None:
                cands = [j for j, lab in enumerate(ns) if j > jb and _has_bl(lab) and '이월' in lab]
    # 수량 열은 빼되 '수량금액'(한 칸에 둘 다 — 대양전기공업 2025 1분기, 값은 금액)은 남긴다
    return hdr_n, labels, [j for j in cands if '수량' not in labels[j].replace('수량금액', '금액')]


def _read_table(grid, end_col=False, basis='backlog'):
    """→ (값, 설명) 또는 (None, 이유). 값은 표 단위 그대로.
    end_col: 표 앞 문구가 '계약잔액·잔고'인 표 — 머리글에 '잔고'가 없고 '기초 | 신규계약 | 수익인식 | 기말'로
    적는 회사(유진테크)는 '기말'(또는 '잔액') 열이 잔고다."""
    lay = _layout(grid, end_col, basis)
    if not lay:
        return None, '머리글/값 구분 안 됨'
    hdr_n, labels, amt = lay
    if not amt:
        # 행으로 적은 표 — '수주잔고 | 금액'(한빛레이저), '기말공사계약잔액 | 당반기 | 전기'(케이씨텍):
        # 첫 칸에 '잔고'(계약잔액 표면 '기말')가 든 행 — 기간 열이 있으면 '당…' 열, 없으면 마지막 숫자
        def is_bl(c0):
            if basis == 'order':
                return bool(re.search(r'수주\s*(총액|금액)', c0)) and not any(x in c0 for x in _EXCL)
            return (_has_bl(c0) or (end_col and '기말' in c0)) and not any(x in c0 for x in _EXCL)
        rows = [r for r in grid[hdr_n:] if r and is_bl(r[0])]
        if rows:
            r = rows[-1]
            cur = [j for j, lab in enumerate(labels) if j > 0 and lab.replace(' ', '').startswith('당') and j < len(r)]
            if cur and _num(r[cur[0]]) is not None:
                return _num(r[cur[0]]), f'행 "{r[0]}" · 열 "{labels[cur[0]]}"'
            nums = [v for v in (_num(x) for x in r[1:]) if v is not None]
            if nums:
                return nums[-1], f'행 "{r[0]}"'
        return None, f'잔고 금액 열 없음 {labels}'
    col = amt[-1]
    data = grid[hdr_n:]
    g0, g1 = grid[0], grid[hdr_n - 1]
    if (hdr_n >= 2 and any('일자' in (g1[k] or '') and '일자' not in (g0[k] or '') for k in range(min(len(g0), len(g1))))):
        # 둘째 머리글 줄이 한 칸 밀린 표 — '수주 | 납기 | 일자 | 수량 | 금액 | 수량 | 금액 | 수량 | 금액 | 수량'('수주일자'가
        # 두 칸으로 갈려 '수량·금액' 이름이 한 칸씩 왼쪽): 잔고 금액은 '금액' 이름 칸의 오른쪽 칸.
        # 벽산 2022 사업보고서('금액' 칸 모두 '-', 오른쪽 135,631) · 힘스 2024 1분기('금액' 칸 140 = 수량, 오른쪽 31,208)
        for j in (col + 1,) + (() if any(_num(r[col]) is not None for r in data if col < len(r)) else (col - 1,)):
            if (0 <= j < len(g0) and col < len(g0) and g0[j] == g0[col] and _has_bl(g0[j].replace(' ', ''))
                    and any(_num(r[j]) is not None for r in data if j < len(r))):
                col = j
                break
    tot = [r for r in data if any(_is_total(x) for x in r[:3])]
    tot_all = list(tot)
    # 이름만 '합 계'이고 값은 '-'인 행 — 피엔티 2022 사업보고서는 값을 그 아래 이름 없는 행에 적었다 → 버리고 아래 규칙으로
    tot = [r for r in tot if col < len(r) and _num(r[col]) is not None]
    if not tot and len(data) >= 3:
        # 합계 행 이름을 잘못 적은 표 — 톱텍 2021 사업보고서는 맨 아래 합계 행 이름이 '기타'(위 행 합과 정확히 같음).
        # 마지막 행 값이 위 행(2개 이상) 합과 같으면 합계로 본다.
        cell0 = lambda r: _num(r[col]) if col < len(r) else None
        lv0 = cell0(data[-1])
        ab = [v for v in (cell0(r) for r in data[:-1]) if v is not None]
        if lv0 is not None and len(ab) >= 2 and abs(lv0 - sum(ab)) <= max(1, abs(lv0) * 1e-4) and any(ab):
            tot = [data[-1]]
    if not tot and len(data) >= 3:
        # 이름 없는 합계 행 — 품목·수주일자·납기 칸이 빈 마지막 행(다른 행엔 날짜 등이 있음)이고 잔고가 위 행 합 이상이면
        # 합계. 3S는 '합계' 글자 없이 맨 아래에 합계를 두고, 비밀유지로 금액을 숨긴 계약(주1)까지 그 합계에 넣는다 —
        # 예전엔 품목 행과 함께 더해 2배 가까이 저장했음(2024Q4 원문 209억 → 395억, 2025Q2 30억 → 60억). 2026-10-19
        lab_cols = [j for j, lab in enumerate(labels)
                    if not any(k in lab.replace(' ', '') for k in ('수주총액', '기납품', '잔고', '수량', '금액'))]
        cell = lambda r, j: (r[j] if j < len(r) else '') or ''
        last = data[-1]
        lv = _num(cell(last, col))
        others = [v for v in (_num(cell(r, col)) for r in data[:-1]) if v is not None]
        if (lab_cols and lv is not None and not any(cell(last, j).strip() for j in lab_cols)
                and any(cell(r, j).strip() for r in data[:-1] for j in lab_cols)
                and lv >= sum(others) - 1):
            tot = [last]
    if tot:
        cellv = (tot[-1][col] if col < len(tot[-1]) else '') or ''
        v = _num(cellv)
        if v is not None and re.fullmatch(r'\s*\d{1,3}(\.\d{3})+\s*', cellv):
            # 쉼표 자리에 점을 찍은 합계 — 삼성중공업 2024 사업보고서 '315.350'(품목 행 308,411 + 6,939 = 315,350)
            alt = float(re.sub(r'\D', '', cellv))
            items = [x for x in (_num(r[col]) for r in data
                                 if col < len(r) and not any(_is_total(y) for y in r[:3])) if x is not None]
            if items and abs(sum(items) - alt) <= max(1, alt * 1e-3):
                return alt, f'합계 행 · 열 "{labels[col]}" · 점을 쉼표로 읽음'
        subs = [x for x in (_num(r[col]) for r in data if col < len(r) and any('소계' in (y or '').replace(' ', '') for y in r[:3]))
                if x is not None]
        if v is not None and len(subs) >= 2 and v < max(subs) - 1:
            # 합계가 부문 소계 하나보다 작은 표 — KG케미칼 2025 반기 '합계 7,662'(= 비료 소계만, 철골 소계 13,601 빠짐):
            # 소계들의 합(원저자 21,263)
            return sum(subs), f'소계 {len(subs)}개 합(합계 행 {v:,.0f}이 소계보다 작음) · 열 "{labels[col]}"'
        if v is not None:
            return v, f'합계 행 · 열 "{labels[col]}"'
    rows = [r for r in data if col < len(r) and not any('소계' in (x or '') for x in r[:3])]
    # 같은 계약을 '기준'만 달리해 두 번 적은 표 — 삼성바이오로직스 '현 최소구매물량 기준' / '고객사 제품개발 성공시
    # 예상 수요물량 기준'(더하면 안 됨, 원저자는 첫 기준). 생산량(리터) 행도 금액이 아니라 뺀다.
    rows = [r for r in rows if not any(re.search(r'생산량|\(리터\)|^수량$', (x or '').replace(' ', '')) for x in r[:col])]
    bases = []
    for r in rows:
        b = next((x for x in r[:col] if '기준' in (x or '')), None)
        if b and b not in bases:
            bases.append(b)
    note = ''
    if len(bases) >= 2:
        rows = [r for r in rows if bases[0] in r[:col]]
        note = f' · 첫 기준 "{bases[0][:20]}"'
    # 행 이름이 모두 기간('2020년' · '2021년 반기' · '제54기')인 표는 기간별 잔고를 나란히 적은 것 — 마지막(당기) 행.
    # 태웅 '구분 | 전기 수주잔액 | 신규 수주액 | … | 수주 잔액' 행 '2020년 | … | 33,214' · '2021년 반기 | … | 68,782'
    per = re.compile(r'^\s*((19|20)\d\d\s*년|제\s*\d+\s*기|당\s*(분|반)?\s*기|전\s*기)')     # '2023.03'(수주일자)은 아님
    vrows = [r for r in rows if _num(r[col]) is not None]
    if len(vrows) >= 2 and all(any(per.match(x or '') for x in r[:2]) for r in vrows):
        return _num(vrows[-1][col]), f'기간 행 중 마지막 "{vrows[-1][0]}" · 열 "{labels[col]}"'
    # 기간을 이어지는 날짜 구간으로 적은 경우 — 태웅 2025 반기 '2025.01.01~2025.03.31' · '2025.04.01~2025.06.30'
    if len(vrows) >= 2:
        from datetime import date as _d, timedelta as _td
        def span(r):
            for x in r[:2]:
                mm = re.match(r'^\s*(\d{4})\.(\d{1,2})\.(\d{1,2})\s*~\s*(\d{4})\.(\d{1,2})\.(\d{1,2})\s*$', x or '')
                if mm:
                    try:
                        v = [int(g) for g in mm.groups()]
                        return _d(*v[:3]), _d(*v[3:])
                    except ValueError:
                        return None
            return None
        sp = [span(r) for r in vrows]
        if all(sp) and all(sp[i][1] + _td(days=1) == sp[i + 1][0] for i in range(len(sp) - 1)):
            return _num(vrows[-1][col]), f'이어지는 기간 행 중 마지막 · 열 "{labels[col]}"'
    # 원저자가 한 부문만 쓰는 회사(basis 'seg:부문') — 효성중공업 '중공업'(건설 부문 행은 뺌)
    if basis.startswith('seg:'):
        rows = [r for r in rows if basis[4:] in (r[0] or '').replace(' ', '')]
        note += f' · 부문 "{basis[4:]}"만'
    # 칸 합치기(rowspan)로 같은 값이 여러 행에 복사된 경우 한 번만 — 효성중공업 중공업 부문 5개 회사 행이 한 칸
    num_cols = [j for j in range(len(labels)) if j not in (0,) and any(_num(r[j]) is not None for r in rows if j < len(r))]
    dedup, prev = [], None
    for r in rows:
        key = tuple(r[j] if j < len(r) else '' for j in num_cols)
        if key != prev:
            dedup.append(r)
        prev = key
    if len(dedup) < len(rows):
        note += f' · 합친 칸 복사 {len(rows) - len(dedup)}행 뺌'
    rows = dedup
    vals = [v for v in (_num(r[col]) for r in rows) if v is not None]
    if vals:
        return sum(vals), f'품목 {len(vals)}행 합 · 열 "{labels[col]}"{note}'
    # 잔고 금액 칸이 '-'뿐 — 수주총액 − 기납품액(잔고의 정의). 한미반도체 2026 반기: 총액 442억·기납품 '-' → 442억,
    # 프로이천: 총액 = 기납품 → 0
    def _amt_col(key):
        cs = [j for j, lab in enumerate(labels) if key in lab.replace(' ', '') and '수량' not in lab]
        return cs[-1] if cs else None
    jt, jd = _amt_col('수주총액'), _amt_col('기납품')
    row = tot[-1] if tot else (tot_all[-1] if tot_all else None)     # 엑시콘 2024 3분기: 합계 행 잔고 '-'
    if row and jt is not None and jd is not None and max(jt, jd) < len(row):
        t, d = _num(row[jt]), _num(row[jd])
        if t is not None:
            return t - (d or 0), '합계 행 수주총액 − 기납품액(잔고 칸 비어 있음)'
    # 잔고 칸이 모두 '-' — 야스 2025 사업보고서 '품목 | 수주총액 | 수주잔고' 행마다 잔고 '-'(원저자 0)
    cells = [((r[col] if col < len(r) else '') or '').strip() for r in data]
    if any(cells) and all(re.fullmatch(r'[-–―－]?', c) for c in cells):
        return 0.0, '잔고 칸이 모두 "-" → 0'
    return None, '값 없음'


# 단위 문구 조각 → (통화, 배수). 'K$, 백만원'(네오셈) = 달러는 천 달러, 원화는 백만원
_UNIT_TOKENS = [
    # 인텔리안테크 2026 3분기 '$K' · 제주반도체 2026 3분기 '1,000USD'(그 앞 분기는 'US$1,000')
    (r'^(K\$|\$K|천USD|USD천|천달러|천불|US\$1,?000|USD1,?000|\$1,?000|1,?000USD|1,?000US\$|1,?000\$)$', 'USD', 1e3),
    (r'^(백만USD|USD백만|백만달러|M\$|백만불|Mil\$|USDMil|\$Mil|USDm|mUSD)$', 'USD', 1e6),     # 씨에스윈드 'USDm'
    (r'^(USD|US\$|\$|달러|미화|불)$',    'USD', 1.0),
    # 그 밖의 외화 — 에스티팜 '천 USD, 천 CHF, 백만 KRW'
    *[(rf'^(천{c}|{c}천)$', c, 1e3) for c in ('EUR', 'CHF', 'JPY', 'CNY', 'GBP')],
    *[(rf'^(백만{c}|{c}백만)$', c, 1e6) for c in ('EUR', 'CHF', 'JPY', 'CNY', 'GBP')],
    *[(rf'^{c}$', c, 1.0) for c in ('EUR', 'CHF', 'JPY', 'CNY', 'GBP')],
    (r'^(백만KRW|KRW백만)$', 'KRW', 1e6), (r'^(천KRW|KRW천)$', 'KRW', 1e3), (r'^KRW$', 'KRW', 1.0),
    (r'^백만원$', 'KRW', 1e6), (r'^억원$', 'KRW', 1e8), (r'^천원$', 'KRW', 1e3), (r'^원$', 'KRW', 1.0),
]


def _unit_tokens(u):
    out = {}
    u = re.sub(r'(\d),(\d{3})', r'\1\2', (u or '').replace(' ', ''))     # 'US$1,000' → 'US$1000'
    for tok in re.split(r'[,/·]', u):
        tok = re.sub(r'^1(?=[A-Za-z$])', '', tok)                       # 이노스페이스 '1USD,1EUR,1KRW'
        for pat, ccy, mult in _UNIT_TOKENS:
            if re.match(pat, tok, re.I):
                out.setdefault(ccy, mult)
                break
    return out


def _read_fx(grid, unit_txt, end_col=False, basis='backlog'):
    """외화로 적은 잔고 표 → ({통화: 원래 통화 금액(배수 반영, 달러·원)}, 설명) 또는 (None, 이유).
    환율은 여기서 곱하지 않는다 — 원화 환산은 _to_mil(기말 환율), 화면은 원래 통화 그대로(원저자 엑셀처럼 달러).
      - 코세스: 표 전체가 USD → 합계
      - 네오셈: '통화' 열(USD·KRW) + 단위 'K$, 백만원' → 통화별 품목 합
      - 에스티팜 2025~: 통화별 합계 행('합계 | USD | … | 274,967' · '합계 | CHF | … | 17,650') → 통화별 그대로"""
    toks = _unit_tokens(unit_txt)
    fx = [c for c in toks if c != 'KRW']
    if not fx:
        return None, f'외화 단위 모름 ({unit_txt})'
    ccy = fx[0]                                          # 주 통화(단위 줄 첫 외화)
    lay = _layout(grid, end_col, basis)
    if not lay or not lay[2]:
        return None, '외화 표 잔고 열 없음'
    hdr_n, labels, amt = lay
    col = amt[-1]
    pref = re.compile(r'^\s*([A-Z]{3})\s*([\d,]+(?:\.\d+)?)\s*$')
    pc = [pref.match(r[col] or '') if col < len(r) else None for r in grid[hdr_n:]]
    if any(pc):
        # 칸마다 통화를 앞에 붙인 표 — 이노스페이스 2025 3분기~ 'USD 12,510,000' · 'EUR 31,750' · 'KRW 45,000,000'
        # (단위 '1USD,1EUR,1KRW'): 통화별 품목 합(합계 행은 통화가 섞여 안 씀)
        sums = {}
        for r, mm in zip(grid[hdr_n:], pc):
            if mm and not any(_is_total(x) for x in r[:3]):
                sums[mm.group(1)] = sums.get(mm.group(1), 0) + float(mm.group(2).replace(',', ''))
        out = {c: v * toks.get(c, 1.0) for c, v in sums.items()}
        return out, f'통화 붙은 칸 통화별 합({", ".join(f"{c} {v:,.0f}" for c, v in sums.items())}) · 단위 {unit_txt}'
    j_cur = next((j for j, lab in enumerate(labels) if '통화' in lab), None)
    if j_cur is None:                                    # 표 전체가 한 외화
        if len(toks) > 1:
            return None, f'통화 여럿인 단위인데 통화 열 없음 ({unit_txt})'
        v, how = _read_table(grid, end_col, basis)
        if v is None:
            return None, how
        return {ccy: v * toks[ccy]}, f'{how} · 단위 {unit_txt}'

    def key_mult(cur):
        if cur in ('KRW', '원'):
            return 'KRW', toks.get('KRW')
        return cur, toks.get(cur, toks[ccy])             # 단위 줄에 없는 외화는 주 통화 배수

    def cur_of(r):
        return (r[j_cur] if j_cur < len(r) else '').upper().strip()

    curs = {cur_of(r) for r in grid[hdr_n:]} - {''}
    tot_rows = [r for r in grid[hdr_n:] if any(_is_total(x) for x in r[:3]) and col < len(r) and _num(r[col]) is not None]
    # 통화별 합계 행 — 합계 행마다 통화 칸이 통화 이름
    tc = {}
    for r in tot_rows:
        cur = cur_of(r)
        if re.fullmatch(r'[A-Z]{3}|원', cur):
            tc[cur] = tc.get(cur, 0) + _num(r[col])
    if tc and all(re.fullmatch(r'[A-Z]{3}|원', cur_of(r)) for r in tot_rows):
        out = {}
        for cur, v in tc.items():
            k, m = key_mult(cur)
            if m is None:
                return None, f'원화 행 단위 모름 ({unit_txt})'
            out[k] = out.get(k, 0) + v * m
        return out, f'통화별 합계 행({", ".join(f"{c} {v:,.0f}" for c, v in tc.items())}) · 단위 {unit_txt}'
    # 통화가 여럿이어도 회사가 합계 행 하나를 적었으면 그 값 — 에스티팜 2021~24 '주6) USD와 CHF의 비교환율이 미미하여 …
    # 1 : 1로 적용'(원저자 값 = 이 합계). 원화가 섞인 표(네오셈 USD · KRW)는 합계가 단위가 달라 쓰지 않는다.
    if tot_rows and not (curs & {'KRW', '원'}) and len(curs - {'합계', '합 계', '계'}) >= 1:
        return {ccy: _num(tot_rows[-1][col]) * toks[ccy]}, f'합계 행(통화 {sorted(curs)} 회사 합산) · 단위 {unit_txt}'
    sums = {}
    for r in grid[hdr_n:]:
        lab0 = ' '.join(r[:3])
        if '합계' in lab0 or '소계' in lab0 or any(_TOTAL.match(re.sub(r'\(.*?\)', '', x or '').replace(' ', '')) for x in r[:3]):
            continue
        cur = cur_of(r)
        v = _num(r[col]) if col < len(r) else None
        if cur and v is not None:
            sums[cur] = sums.get(cur, 0) + v
    if not sums:
        return None, '외화 표 값 없음'
    out, parts = {}, []
    for cur, sm in sums.items():
        if not re.fullmatch(r'[A-Z]{3}|원', cur):
            return None, f'통화 칸 값 모름 ({cur})'
        k, m = key_mult(cur)
        if m is None:
            return None, f'원화 행 단위 모름 ({unit_txt})'
        out[k] = out.get(k, 0) + sm * m
        parts.append(f'{cur} {sm:,.0f}')
    return out, f'통화별 품목 합({", ".join(parts)}) · 단위 {unit_txt}'


# 행마다 끝 칸(비고)에 단위를 따로 적은 잔고 표 — 효성중공업 2021 1분기 ~ 2024 사업보고서 '중공업' 부문: 법인별 행이
# '단위 : 백만원'(효성중공업) · '단위 : 천RMB'(Nantong) · '단위 : 천INR'(India) · '단위 : 천USD'(HICO 2곳), 표 위는
# '(단위 : 백만원, 천RMB, 천INR, 천USD)'. 예전엔 머리 단위(백만원)로 행을 그냥 더해 4Q24 40,955,803 — 회사가 다음 해
# 1분기 보고서에 원화로 적은 '전기말 수주잔(2024.12.31)'은 10,828,667백만원(12-13 원본 앱 대조에서 찾음).
_ROW_UNIT = re.compile(r'^\(?\s*단위\s*[:：]\s*([^)]+?)\s*\)?$')
# 원문이 행 단위를 안 적은 보고서 — {접수번호: {행 이름 조각: 단위, '*': 나머지 행}}. 효성중공업 2020 사업보고서: 비고 칸 '-',
# 단위 줄 '백만원, 천RMB, 천INR'(HICO 천USD 빠짐) — 다음 보고서(2021 1분기~)가 같은 법인 행에 '단위 : 천RMB' · '천INR' ·
# '천USD'를 적고, 2021 반기 HICO '전기말 수주잔(2020.12.31) 101,190'(단위 : 천USD) = 이 보고서 HICO 당기말
_ROW_UNIT_FIX = {'20210310001217': {'Nantong': '천RMB', 'India': '천INR', 'HICO': '천USD', '*': '백만원'}}
_CCY_ALIAS = {'RMB': 'CNY'}


def _row_tok(u):
    """행 단위 → (통화, 배수) 또는 None — '천RMB' → ('CNY', 1e3) · '천INR' → ('INR', 1e3) · '백만원' → ('KRW', 1e6).
    표 머리 단위 읽기(_UNIT_TOKENS)는 그대로 두고 여기서만 RMB · INR까지 읽는다(환율은 fx_history가 통화 이름으로 받음)."""
    t = _unit_tokens(u)
    if len(t) == 1:
        return next(iter(t.items()))
    m = re.fullmatch(r'(천|백만)?([A-Za-z]{3})(천|백만)?', (u or '').replace(' ', ''))
    if not m or (m.group(1) and m.group(3)):
        return None
    c = m.group(2).upper()
    return _CCY_ALIAS.get(c, c), {'천': 1e3, '백만': 1e6, None: 1.0}[m.group(1) or m.group(3)]


def _row_units(grid, end_col=False, basis='backlog', fix=None):
    """행마다 단위가 다른 잔고 표 → ({통화: 금액(원 · 외화 1단위)}, 설명) 또는 (None, 이유), 해당 없는 표는 None(원래 길).
    단위별로 행을 나눠 같은 규칙(_read_table — 부문 기준 · 합친 칸 · 합계 행)으로 읽고 통화별로 모은다 → _to_mil이 기말 환율.
    fix: _ROW_UNIT_FIX 한 보고서 — 행 단위 칸이 없을 때 행 이름으로 단위를 정한다."""
    lay = _layout(grid, end_col, basis)
    if not lay or not lay[2]:
        return None
    hdr_n = lay[0]
    unit_of = {}
    for i in range(hdr_n, len(grid)):
        cells = [x for x in grid[i] if (x or '').strip()]
        if len(cells) >= 2 and any(_num(x) is not None for x in cells[:-1]):
            mm = _ROW_UNIT.match(cells[-1].strip())
            if mm:
                unit_of[i] = re.sub(r'\s+', '', mm.group(1))
    how0 = '행마다 단위'
    if len(set(unit_of.values())) < 2:
        if not fix:
            return None
        unit_of = {i: next((u for k, u in fix.items() if k != '*' and k in ' '.join(grid[i][:3])), fix.get('*'))
                   for i in range(hdr_n, len(grid))}
        if len(set(unit_of.values())) < 2 or None in unit_of.values():
            return None
        how0 = '행 단위 보정(원문에 없음 — 다음 보고서의 같은 법인 행 단위)'
    parts, notes, how = {}, [], ''
    for u in dict.fromkeys(unit_of.values()):
        tok = _row_tok(u)
        if not tok:
            return None, f'행 단위 모름 ({u})'
        ccy, mult = tok
        v, h = _read_table(grid[:hdr_n] + [grid[i] for i in sorted(unit_of) if unit_of[i] == u], end_col, basis)
        if v is None:
            if h == '값 없음':      # 부문 기준(seg:)에 맞는 행이 없는 단위 — 효성중공업 건설 부문만 있는 단위
                continue
            return None, f'행 단위 {u} 못 읽음 ({h})'
        parts[ccy] = parts.get(ccy, 0) + v * mult
        notes.append(f'{u} {v:,.0f}')
        how = how or h
    if not parts:
        return None, '행 단위 표 값 없음'
    return parts, f'{how0} — {" · ".join(notes)} ({how})'


def _to_mil(parts, period):
    """{통화: 금액} → (백만원, 환율 설명). 외화는 분기 말 기말 환율(fx_history.close_rate — 재무 외화 환산과 같은 출처)."""
    total, notes = 0.0, []
    for ccy, v in parts.items():
        if ccy == 'KRW':
            total += v / 1e6
            continue
        if not period:
            raise ValueError(f'{ccy} 기간 없음')
        import fx_history
        rate = fx_history.close_rate(ccy, fx_history.quarter_bounds(*period)[2])
        total += v * rate / 1e6
        notes.append(f'기말 환율 {rate:,.1f}원')
    return total, ' · '.join(notes)


def _guess_factor(v, near):
    """'(단위 : )'처럼 단위를 비워 둔 보고서(테스 2025 반기·유니테스트 등) — 같은 회사 저장값(백만원) 크기에
    가장 가까운 단위. 10배 넘게 어긋나면 모른다(None)."""
    import math
    if not near or not v:
        return None
    ref = math.log10(near)
    f = min((1.0, 1e-3, 1e-6, 100.0), key=lambda f: abs(math.log10(abs(v * f)) - ref))
    return f if abs(math.log10(abs(v * f)) - ref) < 1 else None


def parse_backlog(xml, near=None, period=None):
    """보고서 본문 → (백만원, 설명) 또는 (None, 이유). 원래 통화 금액까지 필요하면 parse_backlog_ex.
    near: 단위가 빈칸일 때 부를 함수 → 같은 회사 저장 잔고의 중앙값(백만원) 또는 None.
    period: (연도, 'Qn') — 외화 잔고를 기말 환율로 바꿀 때."""
    mil, how, _ = parse_backlog_ex(xml, near, period)
    return mil, how


# 본문이 '※상세 현황은 '상세표-4. 수주상황(상세)' 참조'로 넘기는 회사 — 본문 표는 큰 계약만(DL이앤씨 '4천억원 이상'),
# 회사 전체 잔고는 보고서 끝 'XII. 상세표 › 수주상황[상세]'의 첫 표 합계(원저자 값과 같음, 2022 반기~)
_XII_REF = re.compile(r'상세표\s*-\s*[\d\-]+\s*\.?\s*수주')


def _section_xii(xml):
    ts = [(m.start(), m.end(), _txt(m.group(1))) for m in _TITLE.finditer(xml)]
    ks = [n for n, (_, _, t) in enumerate(ts) if '수주' in t and '상세' in t]
    if not ks:
        return ''
    k = ks[-1]
    return xml[ts[k][1]:(ts[k + 1][0] if k + 1 < len(ts) else len(xml))]


def _section_ov(xml):
    """'1. 사업의 개요' 절."""
    ts = [(m.start(), m.end(), _txt(m.group(1))) for m in _TITLE.finditer(xml)]
    k = next((n for n, (_, _, t) in enumerate(ts) if re.search(r'사업의\s*개요', t)), None)
    return xml[ts[k][1]:(ts[k + 1][0] if k + 1 < len(ts) else len(xml))] if k is not None else ''


def _parse_main(sec, xii, near, basis, period=None, ov='', rno=None):
    """본문 절(+ 상세표 수주 절) → (parts, how). rno: 보고서별 행 단위 보정(_ROW_UNIT_FIX)용."""
    if basis == 'order_q':
        return _order_q(sec, period)
    if basis == 'overview':
        # 현대로템: '수주상황' 표는 진행률 적용 철도 계약뿐 — 회사 전체 잔고는 '1. 사업의 개요' 문장
        # '… 수주잔고는 95,229억원을 확보하고 있습니다'(원저자 값과 같음)
        parts, how = _read_text(ov)
        return (parts, how + ' [사업의 개요]') if parts else (None, '사업의 개요에 수주잔고 문장 없음')
    if basis.startswith('sec:'):
        # 원저자 기준이 본문 요약 표인 곳 — 삼성E&A '해외' 행(상세표가 있어도 본문 표)
        parts, how = parse_section(sec, near, basis[4:], rno)
        return (parts, how + ' [본문 표]') if parts is not None else (None, how)
    if xii and _XII_REF.search(_txt(sec)):
        parts, how = parse_section(xii, near, basis, rno)
        if parts is not None:
            return parts, how + ' [상세표 수주상황]'
    return parse_section(sec, near, basis, rno)


def parse_backlog_ex(xml, near=None, period=None, basis='backlog', rno=None):
    """→ (백만원, 설명, {통화: 원래 통화 금액}) 또는 (None, 이유, None). rno: 원문 단위 오기 보정(_UNIT_FIX)용."""
    sec = _section(xml) or (_chapter2(xml) if basis == 'order_q' else _section_old(xml))
    if not sec:
        return None, '수주상황 절 없음', None
    parts, how = _parse_main(sec, _section_xii(xml) if _XII_REF.search(_txt(sec)) else '', near, basis, period,
                             _section_ov(xml) if basis == 'overview' else '', rno)
    if parts is None:
        return None, how, None
    parts, how = fix_unit(rno, parts, how)
    try:
        mil, note = _to_mil(parts, period)
    except Exception as e:
        return None, f'{how} · 기말 환율 없음 ({_err(e, 40)})', None
    return round(mil), f'{how} · {note}' if note else how, parts


# 표 없이 문장으로만 적는 회사 — 원익피앤이 '본 보고서 작성기준일 현재 수주잔고는 6,008억원입니다',
# 2020 사업보고서 '20년 기말 기준 1,011억원 가량의 수주 잔고가 있습니다'
_AMT = r'((?:[\d,]+(?:\.\d+)?\s*조\s*)?[\d,]+(?:\.\d+)?)\s*(조|억|백만|천)?\s*(?:억\s*)?원'   # 현대로템 2022 3분기 '14조 4,653억억원'(원문 오타)
# 슈어소프트테크 '당사의 수주잔고는 2023년 06월 30일 현재 24,340백만원 입니다.'
_TXT_BL = (re.compile(r'수주\s*잔(?:고|액)\s*(?:는|은|가|이)?\s*(?:\d{4}\s*년\s*\d{1,2}\s*월(?:\s*\d{1,2}\s*일)?\s*)?(?:현재|기준)?\s*(?:약\s*)?' + _AMT),
           re.compile(_AMT + r'\s*(?:가량|정도|규모|수준)?\s*의\s*수주\s*잔(?:고|액)'))
_UNIT_WON = {'조': 1e12, '억': 1e8, '백만': 1e6, '천': 1e3, None: 1.0, '': 1.0}


def _won(num, unit):
    """'1조 2,345' + '억' → 원."""
    m = re.match(r'([\d,]+(?:\.\d+)?)\s*조\s*([\d,]+(?:\.\d+)?)?$', num.strip())
    if m:   # 'N조 M억원' — 조 앞은 조, 뒤는 단위
        hi = float(m.group(1).replace(',', '')) * 1e12
        lo = float((m.group(2) or '0').replace(',', '')) * _UNIT_WON[unit if unit != '조' else None]
        return hi + lo
    return float(num.replace(',', '')) * _UNIT_WON[unit]


def _read_text(sec):
    t = _txt(sec)
    for rx in _TXT_BL:
        m = rx.search(t)
        if m:
            v = _won(m.group(1), m.group(2))
            if v > 0:
                return {'KRW': v}, f'문장 "{t[max(0, m.start() - 10):m.end()][:60]}"'
    return None, None


def _labels(tx):
    lay = _layout(_grid(tx))
    return tuple(x.replace(' ', '') for x in lay[1]) if lay else ()


# 같은 회사 안의 구분 표(이어서 더함)와 자회사 표(멈춤)를 가르는 말
_SUB_MARK = re.compile(r'●|㈜|\(주\)|종속|자회사|관계|지분|연결대상|Co\.|Ltd|Inc|S\.A\.|^\s*\d+\s*\)|전기|전년|계약별|계약수익', re.I)


# 같은 회사 표를 나눌 때 쓰는 구분 이름 — GS건설 '[관급공사]' · '[민간공사]' · '[해외공사]', 티앤엘 '1) 국내' · '2) 해외'.
# 회사 이름('[LS 메탈]' · '2) 자이에스앤디 [민간공사]')과 가르려고 이름 전체가 이 꼴일 때만 인정한다
_CATW = r'(?:국내|해외|관급|민간|내수|수출|공공|관수)'
_CATX = _CATW + r'[가-힣]{0,6}(?:\s*수주\s*(?:현황|상황))?'      # 티앤엘 '가. 국내 수주 현황' · '나. 해외 수주 현황'
_LABEL = re.compile(r'\[?\s*' + _CATX + r'\s*\]?')


def _label_text(t):
    t = re.sub(r'\((단위|기준일)[^)]*\)', ' ', t or '')
    t = re.sub(r'&cr;', ' ', t)
    # 각주(* · ※ · 주1) 로 시작)는 다음 '[' 앞까지 버린다 — GS건설 2026 반기 '* 상대원2구역 … 수주잔고에 미포함'
    t = re.sub(r'(^|\s)(\*+|※|주\s*\d*\))[^\[]*', ' ', t)
    t = re.sub(r'\(?\d{1,2}\)|[가-하]\)|[①-⑩]|(?:^|(?<=\s))[가-하]\.', ' ', t)     # 번호 '1)' · '(2)' · '가)' · '가.'
    return re.sub(r'\s+', ' ', t).strip(' -·:')


def _cat_label(before):
    """표 바로 앞이 구분 이름('[관급공사]' · '1) 국내')으로 끝나면 그 이름."""
    t = _label_text((before or '')[-120:])
    m = re.search(r'(\[\s*' + _CATX + r'\s*\]|(?:^|\s)' + _CATX + r')$', t)
    return m.group(1).strip() if m else ''


def _sep_ok(sep):
    """앞 잔고 표와 이 표 사이 글이 구분 이름 하나뿐인가(앞 표의 표 밖 합계 숫자 · 각주는 무시)."""
    t = _label_text(sep)
    t = re.sub(r'합\s*계|소\s*계|총\s*계', ' ', t)
    t = re.sub(r'[\d,.\-]+', ' ', t)                           # 티앤엘: 표 밖에 적은 앞 표 합계 '9,412 4,042'
    t = re.sub(r'\s+', ' ', t).strip()
    return bool(_LABEL.fullmatch(t))


def _order_q(sec, period):
    """원저자 메모 '수주총액기준'(하이록코리아 · 태광) — 그 분기 석 달의 수주총액(수주금액).
    보고서 표는 1월부터 그 달까지 월별 행('01월 | 21.01.01 ~ 21.01.31 | 10,253 | …')이라 분기 달 행만 더하고,
    품목 표가 여럿이면(태광 관이음쇠류 · 2차전지용생산설비류) 모두 더한다. → ({'KRW': 원}, 설명) 또는 (None, 이유)"""
    if not period:
        return None, '기간 없음'
    n = int(str(period[1]).upper().lstrip('Q'))
    months = {3 * n - 2, 3 * n - 1, 3 * n}
    total, rows_n, tabs, notes = 0.0, 0, 0, []
    for m in re.finditer(r'<TABLE.*?</TABLE>', sec, re.S | re.I):
        tx = m.group(0)
        g = _grid(tx)
        if len(g) < 2:
            continue
        hdr = [x.replace(' ', '') for x in g[0]]
        jt = next((j for j, x in enumerate(hdr) if re.search(r'수주(총액|금액)', x)), None)
        if jt is None:
            continue
        units = _UNIT.findall(_txt(tx)[:300]) or _UNIT.findall(_txt(sec[max(0, m.start() - 1500):m.start()]))[-1:]
        f = _unit_factor(units[-1]) if units else None
        if f is None:
            return None, f'단위 못 읽음 ({units[-1] if units else "없음"})'
        got = 0
        for r in g[1:]:
            mon = None
            for x in r[:3]:
                x = (x or '').strip()
                mm = re.match(r'^(\d{1,2})\s*월$', x)                                   # '01월'(하이록코리아 · 태광)
                md = re.match(r'^(\d{4})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*\d{1,2}\s*~', x)  # '2021.04.01~2021.04.30'(성광벤드)
                if mm:
                    mon = int(mm.group(1))
                elif md and md.group(1) == str(period[0]):
                    mon = int(md.group(2))
                if mon:
                    break
            if mon in months and jt < len(r) and _num(r[jt]) is not None:
                total += _num(r[jt]) * f * 1e6
                got += 1
        if got:
            tabs += 1
            rows_n += got
            notes.append(units[-1].strip())
    if not rows_n:
        return None, '분기 달 수주 행 없음'
    return {'KRW': total}, f'분기 석 달 수주총액 합 · 표 {tabs}개 {rows_n}행 · 단위 {", ".join(dict.fromkeys(notes))}'


def _read_shifted(sec):
    """머리글 첫 줄이 밀려 '잔고' 글자가 빠진 수주 표 — LS에코에너지 2026 1분기 '… | 납기 | 납기 | 납기 | 수주총액 | 수주총액 |
    기납품액 | 기납품액'(수량·금액 세 쌍 중 마지막이 잔고): 합계 행의 마지막 세 금액이 '수주총액 − 기납품액 = 잔고'로
    맞을 때만 마지막 값을 잔고로 읽는다."""
    for m in re.finditer(r'<TABLE.*?</TABLE>', sec, re.S | re.I):
        t = _txt(m.group(0)).replace(' ', '')
        if '수주총액' not in t or '기납품' not in t:
            continue
        g = _grid(m.group(0))
        tot = [r for r in g if r and any(_is_total(x) for x in r[:3])]
        if not tot:
            continue
        nums = [v for v in (_num(x) for x in tot[-1]) if v is not None]
        if len(nums) < 3:
            continue
        x, y, z = nums[-3:]
        if z <= 0 or abs(x - y - z) > max(1, x * 1e-4):
            continue
        units = _UNIT.findall(_txt(sec[max(0, m.start() - 600):m.start()]))
        f = _unit_factor(units[-1]) if units else None
        if f:
            return {'KRW': z * f * 1e6}, f'머리글 밀린 표 합계 행 마지막 값(수주총액 − 기납품액과 같음) · 단위 {units[-1]}'
    return None, None


def parse_section(sec, near=None, basis='backlog', rno=None):
    """'수주상황' 절 → ({통화: 금액(원·달러)}, 설명) 또는 (None, 이유).
    basis='order': 잔고 대신 수주총액(수주금액) 합계 — 원저자 메모 '수주총액 기준' 회사만.
    rno: 보고서 접수번호 — 원문이 행 단위를 안 적은 보고서 보정(_ROW_UNIT_FIX)."""
    row_fix = _ROW_UNIT_FIX.get(str(rno or ''))
    found = []          # (parts 또는 None, 설명, 머리글, 앞 표와 사이 글)
    prev_end = 0
    for m in re.finditer(r'<TABLE.*?</TABLE>', sec, re.S | re.I):
        tx = m.group(0)
        head, before = _txt(tx)[:300], _txt(sec[max(0, m.start() - 600):m.start()])
        # 표 앞 문구가 '…계약잔액·잔고' + 머리글에 '기말' — 유진테크 '(1) 당반기말 장비수주 계약잔액 | 기초 신규계약 수익인식 기말'
        # 두산에너빌리티 '다. 당반기말 현재 주요사업부문별 수주상황 (단위 : 억원) | 구분 | 주요 계약명 | 기초 | 증감 | 매출계상액 | 기말'
        h0 = head.replace(' ', '')       # 한국항공우주 '구 분 | 기 초(2021.01.01) | 기 말(2021.06.30)'
        end_col = basis != 'order' and not _has_bl(_txt(tx)) and (('기말' in h0 and (
            '잔액' in before[-200:] or '잔고' in before[-200:]
            or ('기초' in h0 and re.search(r'수주(상황|현황)', _txt(sec[max(0, m.start() - 3000):m.start()])[-250:].replace(' ', '')))))
            # 저스템 '[ 당사 수주 잔고 추이 ] 구 분 | 전년도 이월 수주액 | 당해 신규 수주액 | 수주총액' — 맨 뒤 열이 잔고
            or ('신규' in h0 and re.search(r'이월|기초|전기', h0) and '잔고' in before[-120:].replace(' ', '')))
        if basis == 'order':
            if not re.search(r'수주\s*(총액|금액)', _txt(tx)):
                continue
        elif not _has_bl(_txt(tx)) and not end_col:
            continue
        # 전기말 표 건너뜀 — 바로 앞 문구에서 '전기·전년'이 '당기·당반기…'보다 뒤에 나오면 지난 기간 표
        # (유진테크는 '(2) 전기말 장비수주 계약잔액'을 같은 모양으로 한 번 더 싣는다 — 합치면 두 배)
        last = lambda ws: max((before.rfind(w) for w in ws), default=-1)
        if last(('전기말', '전기 말', '전년말', '전반기말', '전분기말')) > last(('당기', '당반기', '당분기', '당기말')):
            continue
        sep = _txt(sec[prev_end:m.start()]) if prev_end else ''
        prev_end = m.end()
        # 표 바로 앞 '별도/연결 재무제표 기준' — 신성이엔지 '*별도 재무제표 기준' 표 다음 '*연결 재무제표 기준' 표
        mb = list(re.finditer(r'(별도|연결)\s*(재무제표)?\s*기준', before[-300:]))
        meta = (_labels(tx), sep, mb[-1].group(1) if mb else '', _cat_label(before), before[-400:])
        # 행마다 끝 칸에 단위를 따로 적은 표(효성중공업 법인별 천RMB · 천INR · 천USD) — 머리 단위보다 먼저
        ru = _row_units(_grid(tx), end_col, basis, row_fix)
        if ru is not None:
            found.append(ru + meta)
            continue
        # 단위: 표 안 머리 → 없으면 표 바로 앞에서 가장 가까운 것(단위 줄이 따로 작은 표로 붙는 일이 많다)
        units = _UNIT.findall(head) or _UNIT.findall(_txt(sec[max(0, m.start() - 1500):m.start()]))[-1:]
        if units and _unit_factor(units[-1]) is None and not _unit_tokens(units[-1]):
            # 표 바로 앞 단위 줄이 둘인데 뒤엣것을 못 읽음 — KG케미칼 2022 3분기 '(단위 : 톤, 백만원) (단위 : 톤, 백단위)'
            allu = _UNIT.findall(head) or _UNIT.findall(_txt(sec[max(0, m.start() - 1500):m.start()]))
            near_u = [u for u in allu[-2:] if _unit_factor(u) is not None or _unit_tokens(u)]
            if near_u:
                units = near_u[-1:]
        if not units:
            mc = re.search(r'\d\s*(백만원|억원|천원)', _txt(tx))      # 칸 안 단위 — 저스템 '6,517 백만원'
            units = [mc.group(1)] if mc else []
        if not units:
            # 단위 문구 없이 칸 이름에 괄호로 — 삼성바이오로직스 2021~23 '금액(백만불)'
            mu = re.search(r'\((백만\s*불|천\s*불|백만\s*달러|천\s*달러|천\s*USD|백만\s*USD|USDm|백만원|천원|억원)\)', _txt(tx))
            units = [mu.group(1)] if mu else []
        lay0 = _layout(_grid(tx), end_col, basis)
        if units and lay0 and lay0[2] and '원화' in lay0[1][lay0[2][-1]].replace(' ', ''):
            # 잔고를 외화 · 원화 두 열로 적은 표의 원화 열 — 비츠로셀 2023~ '(단위 => USD : Mil$ / KRW : 백만원)'
            mk = re.search(r'(백만원|천원|억원)', units[-1].replace(' ', ''))
            units = [mk.group(1) if mk else '']
        if units and set(_unit_tokens(units[-1])) - {'KRW'}:      # 외화 단위(코세스 USD, 네오셈 K$·백만원)
            parts, how = _read_fx(_grid(tx), units[-1].strip(), end_col, basis)
            found.append((parts, how) + meta)
            continue
        v, how = _read_table(_grid(tx), end_col, basis)
        if v is None:
            found.append((None, how) + meta)
            continue
        f = _unit_factor(units[-1]) if units else None
        unit_note = f'단위 {units[-1].strip()}' if units else ''
        if f is None and units and not units[-1].strip() and v == 0:
            f, unit_note = 1.0, '단위 빈칸이지만 잔고 0'   # 유니테스트 2024 3·4분기 — 총액 = 기납품
        unk = units and _unit_factor(units[-1]) is None and not _unit_tokens(units[-1])   # KG케미칼 '톤, 백단위'
        # 외화 표시가 있는데 못 읽는 단위는 원화 크기로 짐작하지 않는다 — 짐작하면 달러 숫자가 백만원으로 들어간다
        # (12-15: 인텔리안테크 2026 3분기 '$K' 76,568 · 제주반도체 2026 3분기 '1,000USD' 218,847 — 지금은 위 표로 읽음)
        fxu = bool(units) and bool(_FX_HINT.search(units[-1]))
        if f is None and not fxu and (not units or not units[-1].strip() or unk) and near and near() is not None:
            # 단위 칸이 비었거나 단위 문구가 아예 없는 표(한화에어로스페이스 2020 사업보고서) — 저장된 잔고 크기로
            f = _guess_factor(v, near())
            unit_note = '단위 빈칸 → 저장된 잔고 크기로 추정'
        if f is None:
            found.append((None, f'단위 못 읽음/외화 ({units[-1] if units else "없음"})') + meta)
            continue
        found.append(({'KRW': v * f * 1e6}, f'{how} · {unit_note}') + meta)
    ok = [x for x in found if x[0] is not None]
    if basis in ('major', 'krw_table'):
        return _pick_author(ok, basis)
    if not ok and basis != 'order' and not any('단위' in x[1] for x in found):   # 단위 빈칸 표는 near로 다시 읽는다
        parts, how = _read_text(sec)
        if parts:
            return parts, how
    if not ok and not found and basis != 'order':
        parts, how = _read_shifted(sec)
        if parts:
            return parts, how
    if not ok:
        return None, (found[0][1] if found else '잔고 표 없음')
    first = ok[0]
    # 별도 기준 표 뒤에 연결 기준 표가 있으면 연결 — 신성이엔지(원저자 값 = '연결 재무제표 기준' 표 합계)
    if first[4] == '별도':
        first = next((x for x in ok if x[4] == '연결'), first)
    parts, how = dict(first[0]), first[1] + (' · 연결 기준 표' if first[4] == '연결' and ok[0] is not first else '')
    # 첫 잔고 표와 머리글이 같고 사이 글이 '[민간공사]'처럼 짧은 구분 이름뿐인 표는 같은 회사의 나머지 부분 — 더한다.
    # (GS건설: [관급공사] + [민간공사] + [해외공사] 계약잔액 합계 = 원저자 값. '2) 자이에스앤디'부터는 자회사라 멈춤)
    k = found.index(first)
    added = 0
    # basis 'all' — 회사별 표(지배회사 + 종속회사)를 모두 더함: HD현대일렉트릭 2020~21(원저자 = 3개 법인 표 합, 2022부터는
    # 회사가 연결 표 하나로 공시)
    for x in (found[k + 1:] if first[5] or basis == 'all' else []):   # 첫 표부터 구분 이름이 붙은 경우만(GS건설) — LS ELECTRIC '[LS 메탈]'은 자회사
        # 머리글 비교는 첫 칸 이름 빼고 — 티앤엘 2022 1분기 국내 표 '부문 | 수주일 | …' · 해외 표 '품목 | 수주일 | …'
        if x[0] is None or x[2][1:] != first[2][1:] or (set(x[0]) != set(parts) and basis != 'all'):
            break
        if basis != 'all' and (x[4] != first[4] or not _sep_ok(x[3])):
            break
        for c, v in x[0].items():
            parts[c] = parts.get(c, 0) + v
        added += 1
    if added:
        how += f' (같은 머리글 구분 표 {added + 1}개 합)'
    rest = [x for x in ok if x is not first][added:]
    if rest:
        # 그 밖의 잔고 표는 더하지 않는다 — 원문 대조(10-19)에서 뒤 표는 지분법 자회사 참고 정보(원익홀딩스:
        # [주요 자회사] 원익IPS 6,346억 등 — 연결 대상 아님)거나 첫 표에 이미 든 큰 계약 세부(에스티아이:
        # '계약수익금액이 전기 매출액의 5% 이상인 계약별 정보')였음. 예전엔 합쳐 2.6배·1.24배
        r2 = [{c: round(v / (1e6 if c == 'KRW' else 1e3)) for c, v in x[0].items()} for x in rest]
        how += f' (잔고 표 {len(ok)}개 중 앞 {added + 1}개 — 뒤 표 {r2}는 자회사·계약 세부)'
    return parts, how


def _pick_author(ok, basis):
    """원저자 기준(AUTHOR_BASIS) 표 하나 — 없으면 (None, 이유): 그 분기는 원저자 기준 값을 안 쓴다(화면은 DART 합계).
      major      SNT에너지 — '…계약수익금액이 전기 매출액의 5% 이상인 계약별 정보' 표(2026 3분기 보고서엔 이 표가 없다)
      krw_table  이노스페이스 — 원화 계약 표(단위 백만원 · 모의 발사체 등). 앞 표는 달러 · 유로 · 원화 섞인 발사 서비스"""
    if basis == 'major':
        hit = [x for x in ok if re.search(r'5\s*%\s*이상', x[6])]
        return (dict(hit[0][0]), hit[0][1] + ' · 5% 이상 계약 표') if hit else (None, '5% 이상 계약 표 없음')
    hit = [x for x in ok if set(x[0]) == {'KRW'}]
    return (dict(hit[-1][0]), hit[-1][1] + ' · 원화 표만') if hit else (None, '원화 표 없음')


# ── 대상 · 회사별 기준 ─────────────────────────────────────────────────────────
# RESEARCH '주요 수주잔고'(kr-backlog.js) — 원저자 「카페라떼 회원용 일정 및 수주잔고」 '수주잔고' 시트 130곳(시트 순서).
# 화면 순서 · 이름 · 단위는 kr-backlog.js가 가진다. 회사를 더하거나 빼면 두 곳을 같이 고친다.
AUTHOR_CODES = tuple('''
    217820 137400 108230 282880 222080 382840 372170 126700 218410 161580 264450 140860 230240
    009470 207940 053030 237690 006360 375500 344820 007210 317400 014280 035890 045100 010780
    079430 018310 229640 060370 056190 017800 034020 100090 112610 007660 353200 340570 222800
    007810 255440 238490 265520 297890 078150 040910 171090 141000 083930 083310 110990 089030
    053080 011930 241790 039440 417840 064290 079370 092870 232680 080220 000990 064760 036930
    084370 095610 348210 003160 036200 083450 281820 240810 131290 420770 064350 474610 047810
    079550 012450 099320 211270 189300 295310 462350 475150 082920 051600 272210 370090 298830
    307950 058970 315640 328130 338220 082740 077970 071970 443060 306200 013030 044490 014620
    100840 294090 059090 028050 108380 083650 023160 119850 000500 001440 006260 267260 010120
    103590 062040 033100 298040 017960 042660 010140 329180 009540 066130 035150 033500 001390
    356860 232140 448900
'''.split())
# ↑ 맨 끝 3곳(티엘비 · 와이씨 · 한국피아이엠)은 원본 앱 12-10 판 '주요수주잔고' 그림에 새로 나온 회사(사용자 결정 12-13
#   "12-10 판에 맞춰") — 원저자 12-10 판 시트를 못 봐 시트 위치는 모름. 와이씨는 후공정장비라 원래도 대상.

# 원저자 방식에 맞춘 회사별 기준(12-13 원저자 엑셀 대조 — 남은 차이 목록은 기억 peer_backlog_compare)
BASIS = {
    '137400': 'order',        # 피엔티 — 원저자 메모 '누적 수주상황임': 잔고 대신 누적 수주금액 → order_total
    '013030': 'order_q',      # 하이록코리아 — 메모 '수주총액기준': 분기 석 달 수주총액 → order_q
    '023160': 'order_q',      # 태광 — 〃
    '014620': 'order_q',      # 성광벤드 — 원저자 값이 분기 수주총액
    '417840': 'ytd_diff',     # 저스템 — '수주 잔고 추이' 표의 누적 수주총액(이월 + 신규) → order_ytd, 분기 차이 → order_q
    '298040': 'seg:중공업',   # 효성중공업 — 중공업 부문 행만(건설 부문 뺌)
    '267260': 'all',          # HD현대일렉트릭 — 2020~21 법인별 표 3개 합(2022~ 연결 표 하나)
    '462350': 'all',          # 이노스페이스 — 달러 계약 표 + 원화 계약 표
    '064350': 'overview',     # 현대로템 — 수주상황 표는 진행률 적용 계약뿐, '1. 사업의 개요' 문장 '수주잔고는 N억원'
}
SEGS = (SEG, 'order_q', 'order_ytd', 'order_total')
WON = 'exact_won'   # 같은 칸의 원 단위 값(category = 위 segment) — 화면 kr-backlog.js가 천원 · 원 단위 회사에 쓴다

# 원저자가 기간 중간에 기준을 바꾼 곳 — 그 분기부터 화면(주요 수주잔고)용 값을 원저자 기준으로 따로 'backlog_author'에
# 저장한다(backlog_total은 DART 합계 그대로). 사용자 결정 12-13 "원저자 기준으로"(3Q26부터도 원저자 기준).
# 그 분기 앞 · 원저자 단위 실수 칸은 화면 고정 표 KB_AUTHOR(원저자 값).  {코드: ((연도, 분기), 기준)}
AUTH_SEG = 'backlog_author'
AUTHOR_BASIS = {
    '051600': ((2022, 1), 'seg:해외'),    # 한전KPS — 부문 표 '해외' 행(2021은 원저자가 '화력' 행)
    '100840': ((2025, 3), 'major'),       # SNT에너지 — 5% 이상 계약 표 합계(이월계약잔액 표 말고)
    '028050': ((2025, 3), 'sec:seg:해외'),   # 삼성E&A — 본문 요약 표 '해외' 행(상세표 해외 합은 2026 1분기에 다름)
    '462350': ((2025, 2), 'krw_table'),   # 이노스페이스 — 원화 계약 표(백만원) 합계, 원저자는 'USD 1000' 칸에 그대로 적음
}


def _auth_from(code, y, q):
    ab = AUTHOR_BASIS.get(code)
    return ab[1] if ab and (int(y), int(str(q)[-1])) >= ab[0] else None


def seg_of(code):
    return {'order': 'order_total', 'order_q': 'order_q', 'ytd_diff': 'order_ytd'}.get(BASIS.get(code), SEG)


# ── DART ──────────────────────────────────────────────────────────────────────
_dart = None


def _get_dart():
    global _dart
    if _dart is None:
        import OpenDartReader
        _dart = OpenDartReader(os.environ['DART_API_KEY'])
    return _dart


def _period(report_nm):
    m = _REPORT.search(report_nm or '')
    if not m or m.group(3) not in _QMAP:
        return None
    return m.group(2), _QMAP[m.group(3)]


def _db(fn):
    """Supabase 한 번 부르기 — 연결이 끊기면(12-13 백필: 'Server disconnected', 보고서 본문을 받는 동안 쉰 연결)
    2초 · 4초 쉬고 두 번 더. 끝내 안 되면 올린다."""
    for attempt in (1, 2, 3):
        try:
            return fn().data or []
        except Exception as e:
            if attempt == 3:
                raise
            log.warning(f'[수주잔고] DB 다시 시도 {attempt}/2: {_err(e, 80)}')
            time.sleep(2 * attempt)


def _targets(sb, codes=None):
    cols = 'code,name,corp_code,sub_industry'
    rows = _db(lambda: sb.table('companies').select(cols).eq('industry', '반도체').in_('sub_industry', list(SUBS))
               .eq('active', True).execute())
    by = {r['code']: r for r in rows}
    for i in range(0, len(AUTHOR_CODES), 100):
        part = list(AUTHOR_CODES[i:i + 100])
        for r in _db(lambda: sb.table('companies').select(cols).in_('code', part).execute()):
            by.setdefault(r['code'], r)
    out = [r for r in by.values() if r.get('corp_code') and r.get('code')]
    if codes:
        out = [r for r in out if r['code'] in codes]
    return out


def _existing(sb, codes):
    have = set()
    for i in range(0, len(codes), 100):
        part = codes[i:i + 100]
        for r in _db(lambda: sb.table('dart_segment_revenue').select('stock_code,bsns_year,quarter,segment_type')
                     .in_('segment_type', list(SEGS)).in_('stock_code', part).execute()):
            if r['segment_type'] == seg_of(r['stock_code']):
                have.add((r['stock_code'], str(r['bsns_year']), r['quarter']))
    return have


def _near(sb, code):
    """같은 회사 저장값(0 제외)의 중앙값(백만원) — 단위 빈칸 · 못 읽는 단위 보고서의 단위 추정용."""
    vs = sorted(abs(r['revenue']) for r in _db(lambda: sb.table('dart_segment_revenue').select('revenue')
                .eq('segment_type', seg_of(code)).eq('stock_code', code).execute()) if r['revenue'])
    return vs[len(vs) // 2] if vs else None


def _row(code, y, q, seg, val, cat='합계'):
    return {'stock_code': code, 'bsns_year': int(y), 'quarter': q, 'segment_type': seg,
            'category': cat, 'subcategory': '', 'revenue': val, 'revenue_ratio': None}


def _upsert(sb, rows):
    if rows:
        _db(lambda: sb.table('dart_segment_revenue').upsert(
            rows, on_conflict='stock_code,bsns_year,quarter,segment_type,category,subcategory').execute())


def _drop(sb, code, y, q, seg, cat=None):
    def f():
        qq = sb.table('dart_segment_revenue').delete().eq('stock_code', code).eq('bsns_year', int(y)) \
            .eq('quarter', q).eq('segment_type', seg)
        return (qq.eq('category', cat) if cat else qq).execute()
    _db(f)


def _save(sb, code, y, q, mil, parts=None, auth=None):
    """auth: 원저자 기준 값(AUTHOR_BASIS 4곳, 그 분기부터) — (백만원, 설명, 통화별) 또는 None(그 기준 표가 없음)."""
    seg = seg_of(code)
    rows = [_row(code, y, q, seg, mil)]
    if seg == SEG:
        # 외화 잔고 원래 금액(천 단위) — 화면이 원저자처럼 달러로 그릴 때(심텍 · 일진전기 · 씨에스윈드 …)
        rows += [_row(code, y, q, 'backlog_native', round(v / 1e3), c) for c, v in (parts or {}).items() if c != 'KRW']
    # 원 단위 값 — 원화만인 칸만(외화가 섞이면 환율 환산이라 끝자리가 의미 없다). 원화만이던 칸이 바뀌었으면 옛 값을 지운다.
    if parts and set(parts) == {'KRW'}:
        rows.append(_row(code, y, q, WON, round(parts['KRW']), seg))
    else:
        _drop(sb, code, y, q, WON, seg)
    if _auth_from(code, y, q):
        # 원저자 기준 값 — 그 기준 표가 없는 분기는 지운다(화면은 DART 합계로)
        if auth and auth[0] is not None:
            rows.append(_row(code, y, q, AUTH_SEG, auth[0]))
            if auth[2] and set(auth[2]) == {'KRW'}:
                rows.append(_row(code, y, q, WON, round(auth[2]['KRW']), AUTH_SEG))
            else:
                _drop(sb, code, y, q, WON, AUTH_SEG)
        else:
            _drop(sb, code, y, q, AUTH_SEG)
            _drop(sb, code, y, q, WON, AUTH_SEG)
    _upsert(sb, rows)
    if seg == 'order_ytd':
        _ytd_to_q(sb, code, y)


def _ytd_to_q(sb, code, y):
    """저스템 — 누적 수주총액(order_ytd)의 분기 차이를 order_q로(1분기는 누적 그대로 — 원저자 값과 같음)."""
    ytd = {r['quarter']: r['revenue'] for r in _db(lambda: sb.table('dart_segment_revenue').select('quarter,revenue')
           .eq('segment_type', 'order_ytd').eq('stock_code', code).eq('bsns_year', int(y)).execute())}
    rows = []
    for n in range(1, 5):
        q, pq = f'Q{n}', f'Q{n - 1}'
        if q in ytd and (n == 1 or pq in ytd):
            rows.append(_row(code, y, q, 'order_q', ytd[q] - (ytd[pq] if n > 1 else 0)))
    _upsert(sb, rows)


def _versions(corp_code, start, end):
    """정기보고서 전부(정정 전 원본 포함) → {(연도, 'Qn'): [(접수번호, 보고서명) 최신순]}."""
    df = _get_dart().list(corp_code, start=start, end=end, kind='A', final=False)
    by = {}
    if df is None or not len(df):
        return by
    for rno, nm in zip(df['rcept_no'], df['report_nm']):
        p = _period(nm)
        if p:
            by.setdefault(p, []).append((str(rno), nm))
    for v in by.values():
        v.sort(reverse=True)
    return by


_NOBODY = ('수주상황 절 없음', '본문 실패', '본문 없음')


def _read(code, vers, near):
    """한 분기 — 최신 보고서부터. 본문이 빈 첨부정정 · 원문 파일 없음(DART 014 — 한화에어로스페이스 2026 1분기)이면
    그 앞 보고서(12-12 대조: 피엔티 · 동성화인텍 · 대한광통신 첨부정정은 본문 없이 첨부만). 첨부정정은 본문이 있어도
    못 읽으면 앞 보고서(12-13: 하이록코리아 2023 사업보고서 첨부정정 — 수주 표 없이 첨부만 고침).
    near: 단위 빈칸 · 못 읽는 단위를 같은 회사 저장값 크기로 짐작할 때(없으면 짐작 안 함).
    → (백만원, 설명, 통화별, 보고서명, 원저자 기준 (백만원, 설명, 통화별) 또는 None)"""
    basis = BASIS.get(code, 'backlog')
    pbasis = 'backlog' if basis == 'ytd_diff' else basis
    last = (None, '보고서 없음', None, '', None)
    for rno, nm in vers:
        try:
            xml = _get_dart().document(rno) or ''
        except Exception as e:
            last = (None, f'본문 실패 {_err(e)}', None, nm, None)
            continue
        if not xml.strip():
            last = (None, '본문 없음', None, nm, None)
            continue
        mil, how, parts = parse_backlog_ex(xml, near, _period(nm), pbasis, rno)
        ab = _auth_from(code, *_period(nm)) if mil is not None and _period(nm) else None
        auth = parse_backlog_ex(xml, near, _period(nm), ab, rno) if ab else None
        del xml
        last = (mil, how, parts, nm, auth)
        if mil is not None or not (how.startswith(_NOBODY) or '첨부정정' in nm):
            break
        time.sleep(0.2)
    return last


def _collect(sb, t, by, have, force, save, out):
    code = t['code']
    near = lambda: _near(sb, code)
    retry = []
    for p in sorted(by):
        y, q = p
        vers = by[p]
        if not force and (code, y, q) in have and '정정' not in vers[0][1]:
            continue
        # 처음엔 단위를 짐작하지 않는다 — 단위 빈 표 뒤에 단위 있는 표가 있으면 그 표(HB솔루션 2021 반기: 앞 표
        # '(단위 : )' 5,494 · 뒤 '당사 수주상황 (단위 : 백만원)' 38,733 = 원저자). 못 읽은 분기만 아래에서 짐작해 다시.
        mil, how, parts, nm, auth = _read(code, vers, None)
        out.append((t['name'], y, q, mil, how))
        if VERBOSE:
            print(t['name'], y, q, mil, how, nm, sep=' | ', flush=True)
            if auth:
                print(t['name'], y, q, auth[0], '원저자 기준: ' + auth[1], nm, sep=' | ', flush=True)
        if mil is None:
            if not how.startswith(_NOBODY) and how != '보고서 없음':
                retry.append(p)
            continue
        if save:
            _save(sb, code, y, q, mil, parts, auth)
            have.add((code, y, q))
        time.sleep(0.2)
    # 못 읽은 분기(단위 빈칸 · 못 읽는 단위 등) — 같은 회사 저장값이 있으면 그 크기로 단위를 짐작해 다시 읽는다
    if retry and save and _near(sb, code):
        for p in retry:
            mil, how, parts, nm, auth = _read(code, by[p], near)
            out.append((t['name'], p[0], p[1], mil, how + ' (다시 읽음)'))
            if VERBOSE:
                print(t['name'], p[0], p[1], mil, how, nm, '다시', sep=' | ', flush=True)
            if mil is not None:
                _save(sb, code, p[0], p[1], mil, parts, auth)
                have.add((code, p[0], p[1]))


def run_backfill(from_year=2021, codes=None, force=False, save=True, workers=2):
    """from_year 1월 1일 접수분부터(2021 → 2020 사업보고서 = 원저자 첫 칸 4Q20). 보고서 본문이 한 건 수 MB라
    종목 단위로 나눠 동시에 받는다(서버 메모리 — 2개)."""
    from concurrent.futures import ThreadPoolExecutor
    from collect_financials import _get_sb
    sb = _get_sb()
    ts = _targets(sb, codes)
    have = _existing(sb, [t['code'] for t in ts])
    out = []

    def one(t):
        try:
            by = _versions(t['corp_code'], f'{from_year}-01-01', date.today().isoformat())
        except Exception as e:
            out.append((t['name'], '', '', None, f'목록 실패 {_err(e)}'))
            return
        # 접수일로 거르면 옛 보고서 정정본(디아이 2013 사업보고서를 2021년 뒤에 정정)도 딸려 온다 — 기간으로 한 번 더
        by = {p: v for p, v in by.items() if int(p[0]) >= from_year - 1}
        try:
            _collect(sb, t, by, have, force, save, out)
        except Exception as e:   # DB가 끝내 안 되면 이 회사만 건너뛴다 — 다음 실행(없는 분기)이 채운다
            log.error(f"[수주잔고] {t['name']} 중단: {_err(e, 120)}")
            out.append((t['name'], '', '', None, f'중단 {_err(e)}'))

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, ts))
    return out


def run_recent(days=7):
    """최근 days일 정기보고서 중 대상 종목 — 없는 분기 또는 정정 보고서만 읽는다(일일 잡)."""
    from collect_financials import _get_sb
    sb = _get_sb()
    ts = {t['corp_code']: t for t in _targets(sb)}
    df = _get_dart().list(start=(date.today() - timedelta(days=days)).isoformat(),
                          end=date.today().isoformat(), kind='A', final=True)
    if df is None or not len(df):
        return []
    df = df[df['corp_code'].isin(ts.keys())].sort_values('rcept_no')
    have = _existing(sb, [t['code'] for t in ts.values()])
    out = []
    for cc, grp in df.groupby('corp_code'):
        periods = {p for p in (_period(nm) for nm in grp['report_nm']) if p}
        if not periods:
            continue
        try:   # 같은 분기 앞 보고서까지(빈 첨부정정이면 앞 것으로)
            by = _versions(cc, f'{min(int(y) for y, _ in periods)}-01-01', date.today().isoformat())
        except Exception as e:
            out.append((ts[cc]['name'], '', '', None, f'목록 실패 {_err(e)}'))
            continue
        try:
            _collect(sb, ts[cc], {p: v for p, v in by.items() if p in periods}, have, False, True, out)
        except Exception as e:
            log.error(f"[수주잔고] {ts[cc]['name']} 중단: {_err(e, 120)}")
            out.append((ts[cc]['name'], '', '', None, f'중단 {_err(e)}'))
    return out


def probe(codes=None):
    from collect_financials import _get_sb
    sb = _get_sb()
    out = []
    for t in _targets(sb, codes):
        try:
            by = _versions(t['corp_code'], '2026-01-01', date.today().isoformat())
        except Exception as e:
            out.append((t['name'], t.get('sub_industry') or '', '', None, f'목록 실패 {_err(e)}'))
            continue
        if not by:
            out.append((t['name'], t.get('sub_industry') or '', '', None, '보고서 없음'))
            continue
        mil, how, _, nm, _a = _read(t['code'], by[max(by)], None)
        out.append((t['name'], t.get('sub_industry') or '', nm, mil, how))
        time.sleep(0.2)
    return out


if __name__ == '__main__':
    logging.basicConfig(level=logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument('--probe', action='store_true')
    ap.add_argument('--backfill', type=int)
    ap.add_argument('--codes')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--workers', type=int, default=2)
    a = ap.parse_args()
    codes = a.codes.split(',') if a.codes else None
    if a.probe:
        for r in probe(codes):
            print(*r, sep=' | ')
    elif a.backfill:
        VERBOSE = True
        res = run_backfill(a.backfill, codes, a.force, save=not a.dry, workers=a.workers)
        print(f"읽음 {len(res)} · 저장 {sum(1 for r in res if r[3] is not None)}")
