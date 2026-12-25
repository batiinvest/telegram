# -*- coding: utf-8 -*-
"""이 회사가 전에 낸 같은 종류의 공시 (2026-12-25) — '처음인가, 자주 있는 일인가'를 알림 안에서 알려 준다.

  공급계약   지난 1년 건수와 합계, 최근 다섯 건(날짜 · 상대 · 금액)
  증자·사채  지난 3년에 발행을 결정한 건수
공식 API만 쓴다 — 목록은 list.json, 계약금액은 document.xml(거래소 공시도 준다). document.xml은 접수 당일에는
주지 않으므로(status 014) 오늘 낸 것은 세지 않는다.
⚠️ 못 받거나 오래 걸리면 본문을 그대로 돌려준다 — 알림이 먼저다. 오류 글에는 API 키가 든 주소가 섞이므로 종류만 적는다.
"""
import datetime
import io
import logging
import re
import time
import zipfile
from collections import Counter, OrderedDict

import requests

from dart_brief import short_name
from dart_doc import _DART_API_BASE, _MAX_DOC_BYTES, fetch_original
from dart_layout import B, E, bold, contract_facts, won

log = logging.getLogger(__name__)

# managers.global_session은 끊기면 31초까지 다시 묻는다 — 덧붙이는 줄 하나에 그만큼 기다리지 않는다
_session = requests.Session()
_BUDGET = 8.0      # 계약 원문을 읽는 데 쓸 시간(초) — 계약이 잦은 조선·건설사가 1년에 서른 건 남짓, 한 건에 0.15초
_LATEST = 5        # 최근 계약으로 적을 건수
_facts = OrderedDict()      # 접수번호 → (계약금액, 계약 상대). 같은 회사가 또 계약하면 새것만 읽는다

_CONTRACT = '단일판매ㆍ공급계약체결'
_RAISE = re.compile(r'(유상증자|유무상증자|전환사채|신주인수권부사채|교환사채)(?:권발행)?결정')


def _get(path: str, **params):
    from config import DART_API_KEY
    return _session.get(f'{_DART_API_BASE}/{path}', params={'crtfc_key': DART_API_KEY, **params}, timeout=5)


def _filings(corp_code: str, day: datetime.date, years: int, kind: str) -> list:
    """day 전날까지 그 회사가 낸 공시 [(날짜, 이름, 접수번호)] — 새것부터.
    '[기재정정]'은 앞 공시를 고친 것이라 뺀다. '[첨부정정]·[첨부추가]'는 원래 공시의 이름에 붙는 표시라 센다."""
    rows = []
    for page in range(1, 9):
        d = _get('list.json', corp_code=corp_code, pblntf_detail_ty=kind, page_count=100, page_no=page,
                 bgn_de=f'{day - datetime.timedelta(days=365 * years):%Y%m%d}', end_de=f'{day - datetime.timedelta(days=1):%Y%m%d}').json()
        if d.get('status') == '013':             # 조회된 자료 없음
            break
        if d.get('status') != '000':
            raise RuntimeError(f"list.json {d.get('status')}")
        rows += d['list']
        if page >= int(d.get('total_page') or 1):
            break
    out = [(x['rcept_dt'], re.sub(r'\s+|\[첨부[^\]]*\]', '', x['report_nm']), x['rcept_no']) for x in rows]
    return [(f'{d[:4]}-{d[4:6]}-{d[6:]}', n, r) for d, n, r in out if not n.startswith('[')]


def _contract(rcept_no: str, name: str):
    """지난 공급계약의 (계약금액, 계약 상대). 원문을 못 받으면 None"""
    if rcept_no not in _facts:
        raw = _get('document.xml', rcept_no=rcept_no).content
        if raw[:2] != b'PK':
            return None
        z = zipfile.ZipFile(io.BytesIO(raw))
        if z.infolist()[0].file_size > _MAX_DOC_BYTES:
            return None
        _facts[rcept_no] = contract_facts(z.read(z.infolist()[0]).decode('utf-8'), name)
        while len(_facts) > 2000:
            _facts.popitem(last=False)
    return _facts[rcept_no]


def _deal(day: str, fact) -> str:
    """'2026-12-08 한국토지주택공사 812억원'"""
    if not fact:
        return day
    return f"{day} {short_name(re.sub('^주식회사(?=[가-힣])', '', fact[1]), 40) or '상대 비공개'} {won(fact[0]) if fact[0] else '(금액 비공개)'}"


def _contracts(corp_code: str, day: datetime.date, now) -> str:
    """공급계약 — now는 이번 계약금액"""
    rows = _filings(corp_code, day, 1, 'I001')
    past, off = ([x for x in rows if x[1].startswith(s)] for s in (_CONTRACT, '단일판매ㆍ공급계약해지'))
    until, facts = time.monotonic() + _BUDGET, []
    for _, name, rcept_no in past:
        if time.monotonic() > until:
            break
        facts.append(_contract(rcept_no, name))
    head = f'{len(past)}건' if past else '이번이 처음'
    sums = [f[0] for f in facts if f and f[0]]
    if len(past) == 1 and facts and facts[0]:
        head += f' ({_deal(past[0][0], facts[0])})'
    elif len(past) > 1 and len(facts) == len(past) and None not in facts and sums:      # 하나라도 못 읽었으면 합계를 적지 않는다
        whole = len(sums) == len(past)
        head += (', 합계 ' if whole else f', 금액을 밝힌 {len(sums)}건 합계 ') + won(sum(sums))
        if whole and now and now > max(sums):
            head += ' (이번이 가장 큼)'
    if off:
        head += f', 해지 {len(off)}건'
    text = f"{bold('지난 1년 공급계약 공시')} {head}"
    if len(past) > 1 and facts and facts[0]:
        text += '\n' + '\n'.join([bold('최근 공급계약'), *(f'• {_deal(x[0], f)}' for x, f in list(zip(past, facts))[:_LATEST])])
    return text


def _raises(corp_code: str, day: datetime.date) -> str:
    """증자·사채 — 주식이 늘어나는 결정을 얼마나 자주 했나"""
    past = [(d, m[1]) for d, n, _ in _filings(corp_code, day, 3, 'B001') if (m := _RAISE.search(n)) and not re.search('자회사|종속회사', n)]
    kinds = ', '.join(f'{k} {n}건' for k, n in Counter(k for _, k in past).most_common())
    return f"{bold('지난 3년 증자·사채 발행 결정')} " + (f'{len(past)}건 ({kinds}, 최근 {past[0][0]})' if past else '이번이 처음')


def add(body: str, item: dict) -> str:
    """본문에 지난 공시를 끼운다. 공급계약은 참고사항 앞, 증자·사채는 첫 묶음 다음(뒤의 긴 조건에 묻히지 않게)"""
    name, rcept_no = re.sub(r'\s+', '', item.get('report_nm') or ''), item.get('rcept_no') or ''
    contract = name.startswith(_CONTRACT)
    if not body or not item.get('corp_code') or not contract and (name.startswith('[') or not _RAISE.search(name) or re.search('자회사|종속회사', name)):
        return body
    try:
        day = datetime.datetime.strptime(rcept_no[:8], '%Y%m%d').date()
        if contract:
            html = fetch_original(rcept_no)
            text = _contracts(item['corp_code'], day, contract_facts(html, name)[0] if html else None)
        else:
            text = _raises(item['corp_code'], day)
    except Exception as e:
        log.warning(f'[지난 공시] 붙이지 못함 ({rcept_no} {name}): {type(e).__name__}')
        return body
    blocks = body.split('\n\n')
    at = next((i for i, b in enumerate(blocks) if i and re.match(f'{B}(?:참고사항|참고|투자 유의|관련 공시){E}', b)), len(blocks)) if contract else 1
    return '\n\n'.join([*blocks[:at], text, *blocks[at:]])
