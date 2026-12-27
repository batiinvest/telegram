"""거래소 시장경보(투자위험·투자경고·투자주의) 지정 종목 알림 — 자료 받기와 문구 만들기.

[왜] 예전 알림은 market_data의 경고 코드(00·01·02·03)만 보고 '전날 00이던 종목'만 보냈다.
  - 투자경고는 대부분 전날 투자주의(지정예고)를 거쳐 올라가므로 정작 지정되는 날 빠졌다
    (2026-11-23~12-22: 투자경고 49건 중 35건, 투자위험 2건 모두 누락 — KIND 목록과 대조).
  - 지정 사유가 없고, 종목 이름이 한 덩어리로 이어져 읽기 어려웠다(2026-12-22 사용자 지적).

[출처] KRX 정보데이터시스템 '투자주의·투자경고·투자위험종목 현황'(화면 20027·20030·20033, 로그인).
  오늘 지정된 종목과 투자주의 지정 사유가 온다. KIND는 서버 IP가 막혀 못 쓴다.
  KRX를 받지 못한 날은 market_data 코드로 대신 만들고, 사유가 빠졌다고 메시지에 적는다.
  ⚠ 2026-12-25부터 KRX가 회원 정보를 없애 로그인이 막혔다(CD005). 다른 수집은 모두 KIS로 옮겼고(kis_master · kis_etf),
    지정 사유는 KIS에 없어 이 글만 남았다 — 다시 회원이 될 때까지 사유 없이 나간다.

[사유] 투자주의 = 사유별로 하루만 지정. '투자경고 지정예고'·'투자경고 지정해제'도 투자주의 사유의 하나라
  따로 묶어 보여준다. 이름과 요건은 시장감시위원회 '투자주의종목이란'·'투자경고종목이란' 안내 기준.
"""
import html
import logging
import os
import time
from collections import namedtuple
from datetime import date

import requests

from db_utils import fetch_all_pages

BLD_CARE = 'dbms/MDC/STAT/issue/MDCSTAT22801'   # 투자주의종목 현황 (지정사유 있음)
BLD_WARN = 'dbms/MDC/STAT/issue/MDCSTAT23101'   # 투자경고종목 현황
BLD_RISK = 'dbms/MDC/STAT/issue/MDCSTAT23401'   # 투자위험종목 현황

NOTICE = '투자경고 지정예고'
RELEASE = '투자경고 지정해제'
# 투자주의 사유 — KRX가 주는 짧은 이름 → 읽을 이름 (여러 사유가 겹치면 이 순서로 적는다)
REASONS = {
    '소수지점/계좌': '소수 계좌 거래 집중',
    '매매관여과다종목': '특정 계좌 관여 과다',
    '소수계좌 매수관여 과다': '급등 뒤 소수 계좌 매수 과다',
    '단일계좌거래량': '단일 계좌 거래량 상위',
    '상한가잔량': '상한가 잔량 상위',
    '종가급변': '종가 급변',
    '풍문관여과다': '풍문 관여 과다',
    '스팸관여과다': '스팸 관여 과다',
}
# 맨 끝 안내 — 그날 나온 구역 것만. 위탁증거금 100% 의무는 2026-04 폐지 예고 뒤 시행 여부가 거래소 안내와
# 보도마다 달라 적지 않는다(확인되면 넣을 것).
NOTES = (
    ('risk', '투자위험', '지정된 날 하루 거래정지. 신용융자로 살 수 없음'),
    ('warn', '투자경고', '신용융자로 살 수 없음. 이틀간 40% 이상 오르면 하루 거래정지될 수 있음'),
    ('notice', '지정예고', '10거래일 안에 급등 요건을 다시 채우면 투자경고로 지정'),
    ('release', '해제', '10거래일 안에 이틀간 40% 이상 오르면 재지정될 수 있음'),
    ('care', '투자주의', '하루만 적용. 매매 제한 없음'),
)

# name=종목명, tag=이름 뒤 괄호에 적을 말(시장·겹친 사유), reasons=투자주의 사유(읽을 이름)
Stock = namedtuple('Stock', 'name tag reasons')
Stock.__new__.__defaults__ = ((), ())


def _day_key(day) -> str:
    return (day.isoformat() if isinstance(day, date) else str(day)).replace('-', '/')


def _reason_names(raw) -> tuple:
    """KRX 사유 이름들 → 읽을 이름(정해진 순서, 모르는 이름은 그대로 뒤에)."""
    known = tuple(v for k, v in REASONS.items() if k in raw)
    return known + tuple(sorted(r for r in raw if r not in REASONS))


def from_krx(care: list, warn: list, risk: list, day, prev_codes: dict = None) -> dict:
    """KRX 세 화면의 행 → 구역별 종목. 지정일이 그날인 것만 담는다.

    prev_codes: 전 거래일 {종목코드: 경고코드}. 투자위험에서 내려온 투자경고(자동 지정)를 가려 적는 데 쓴다.
    """
    key = _day_key(day)
    prev_codes = prev_codes or {}
    out = {'risk': [], 'warn': [], 'notice': [], 'release': [], 'care': []}

    def market_tag(r):
        return ('코넥스',) if r.get('MKT_ID') == 'KNX' else ()

    def name(r):
        return (r.get('ISU_NM') or r.get('ISU_CD') or '').strip()

    for sec, rows in (('risk', risk), ('warn', warn)):
        for r in rows:
            if r.get('DESIGN_DD') != key:
                continue
            tag = market_tag(r)
            if sec == 'warn' and prev_codes.get(r.get('ISU_CD')) == '03':
                tag += ('투자위험에서 내려옴',)
            out[sec].append(Stock(name(r), tag))

    seen = {}          # 종목코드 → [행, {사유}] — 사유가 둘이면 행도 둘로 온다
    for r in care:
        if r.get('DESIGN_DD') == key:
            seen.setdefault(r.get('ISU_CD'), [r, set()])[1].add((r.get('SPOT_WTC_DTEC_DTL_TP_NM') or '').strip())
    for r, raw in seen.values():
        extra = _reason_names(raw - {NOTICE, RELEASE, ''})
        if RELEASE in raw:
            out['release'].append(Stock(name(r), market_tag(r) + extra))
        elif NOTICE in raw:
            out['notice'].append(Stock(name(r), market_tag(r) + extra))
        else:
            out['care'].append(Stock(name(r), market_tag(r), extra))
    return out


def from_codes(today: list, prev_codes: dict) -> dict:
    """KRX를 받지 못한 날 — market_data 경고 코드의 전날 대비 변화로 구역을 나눈다(사유는 알 수 없다).

    01(투자주의)은 하루짜리라 오늘 01이면 전날도 01이었더라도 오늘 다시 지정된 것이고,
    전날 02·03이던 종목의 01은 투자경고 해제다(해제되면 하루 투자주의로 지정된다).
    """
    out = {'risk': [], 'warn': [], 'notice': [], 'release': [], 'care': []}
    for r in today:
        code, before = r.get('market_warn_code'), prev_codes.get(r.get('stock_code')) or '00'
        s = Stock((r.get('corp_name') or r.get('stock_code') or '').strip())
        if code == '03' and before != '03':
            out['risk'].append(s)
        elif code == '02' and before != '02':
            out['warn'].append(s._replace(tag=('투자위험에서 내려옴',)) if before == '03' else s)
        elif code == '01':
            out['release' if before in ('02', '03') else 'care'].append(s)
    return out


def build_message(day, groups: dict, has_reasons: bool = True) -> str:
    """구역별 종목 → 텔레그램 HTML. 알릴 종목이 없으면 ''.

    한 줄에 한 종목(이어 쓰면 휴대폰에서 이름이 중간에 끊긴다), 중요한 구역부터, 안내는 맨 끝에 모은다.
    본문에는 이모지를 넣지 않는다(제목 줄만).
    """
    if not any(groups.values()):
        return ''
    d = day if isinstance(day, date) else date.fromisoformat(str(day))
    e = html.escape

    def lines(stocks):
        return ['• ' + e(s.name) + (f" ({e(', '.join(s.tag))})" if s.tag else '')
                for s in sorted(stocks, key=lambda s: s.name)]

    out = [f"📢 <b>거래소 시장경보 종목 · {d.month}월 {d.day}일({'월화수목금토일'[d.weekday()]})</b>"]
    if not has_reasons:
        out.append('거래소 자료를 받지 못해 지정 사유는 빠졌습니다.')
    for sec, title in (('risk', '투자위험 지정'), ('warn', '투자경고 지정'),
                       ('notice', NOTICE), ('release', '투자경고 해제')):
        if groups[sec]:
            out += ['', f'<b>{title}</b> {len(groups[sec])}종목'] + lines(groups[sec])
    if groups['care']:
        out += ['', f"<b>투자주의</b> {len(groups['care'])}종목"]
        by = {}
        for s in groups['care']:
            by.setdefault(s.reasons, []).append(s)
        # 사유별 묶음 — 종목이 많은 사유부터, 같으면 사유 이름 순서
        for why, stocks in sorted(by.items(), key=lambda x: (-len(x[1]), x[0])):
            if why:
                out += ['', e(' + '.join(why))]
            out += lines(stocks)
    notes = []
    for sec, name, text in NOTES:
        if groups[sec]:
            if any('코넥스' in s.tag for s in groups[sec]):      # 급등 기준이 코넥스만 다르다
                text = text.replace('40%', '40%(코넥스 20%)')
            notes.append(f'<b>{name}</b> {text}')
    return '\n'.join(out) + '\n\n<blockquote>' + '\n'.join(notes) + '</blockquote>'


BASE = 'https://data.krx.co.kr'
HDR = {'User-Agent': 'Mozilla/5.0', 'X-Requested-With': 'XMLHttpRequest',
       'Referer': BASE + '/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0201030108'}


class Krx:
    """KRX 정보데이터시스템 로그인 세션."""

    def __init__(self):
        self.s = requests.Session()

    def login(self):
        uid, pw = os.environ.get('KRX_ID'), os.environ.get('KRX_PW')
        if not uid or not pw:
            raise RuntimeError('.env에 KRX_ID·KRX_PW가 없습니다')
        self.s.get(BASE + '/contents/MDC/MDI/mdiLoader/index.cmd', headers=HDR, timeout=15)
        self.s.get(BASE + '/contents/MDC/COMS/client/MDCCOMS001.cmd', headers=HDR, timeout=15)
        form = {'mbrNm': '', 'telNo': '', 'di': '', 'certType': '', 'mbrId': uid, 'pw': pw}
        url = BASE + '/contents/MDC/COMS/client/MDCCOMS001D1.cmd'
        d = self.s.post(url, data=form, headers=HDR, timeout=15).json()
        if d.get('_error_code') == 'CD011':          # 중복 로그인 → 기존 접속 끊고 들어감
            d = self.s.post(url, data={**form, 'skipDup': 'Y'}, headers=HDR, timeout=15).json()
        if d.get('_error_code') != 'CD001':
            raise RuntimeError(f"KRX 로그인 실패: {d.get('_error_code')} {d.get('_error_message')}")

    def get(self, bld: str, **kw) -> dict:
        for attempt in range(2):
            r = self.s.post(BASE + '/comm/bldAttendant/getJsonData.cmd', headers=HDR, timeout=30,
                            data={'bld': bld, 'locale': 'ko_KR', **kw})
            if r.status_code == 400 and 'LOGOUT' in r.text and attempt == 0:   # 세션 만료 → 다시 로그인
                self.login()
                continue
            r.raise_for_status()
            return r.json()
        return {}


def fetch_krx(attempts: int = 2, wait: float = 5) -> tuple:
    """KRX 로그인 → (투자주의, 투자경고, 투자위험) 행. 끝내 실패하면 마지막 예외를 올린다."""
    err = None
    for i in range(attempts):
        if i:
            time.sleep(wait)
        try:
            krx = Krx()
            krx.login()
            common = dict(mktId='ALL', share='1', money='1', csvxls_isNo='false')
            care = krx.get(BLD_CARE, inqTpCd1='01', inqTp='1', **common).get('output') or []   # 1 = 주식(ELW 제외)
            warn = krx.get(BLD_WARN, **common).get('output') or []
            risk = krx.get(BLD_RISK, **common).get('output') or []
            if not care or not warn:      # 투자주의는 날마다 16종목 이상, 투자경고는 늘 수십 종목이 있다
                raise RuntimeError('KRX 시장경보 응답이 비어 있음')
            return care, warn, risk
        except Exception as ex:
            err = ex
    raise err


def make(sb, fetch=fetch_krx) -> str:
    """최근 거래일(market_data 기준)에 지정된 종목 메시지. 알릴 것이 없으면 ''."""
    def last_day(q):
        return ((q.order('base_date', desc=True).limit(1).execute().data or [{}])[0]).get('base_date')

    def codes(day, cols):
        return fetch_all_pages(sb.table('market_data').select(cols).eq('base_date', day)
                               .neq('market_warn_code', '00').order('stock_code'))

    day = last_day(sb.table('market_data').select('base_date'))
    if not day:
        return ''
    prev = last_day(sb.table('market_data').select('base_date').lt('base_date', day))
    prev_codes = {r['stock_code']: r['market_warn_code']
                  for r in (codes(prev, 'stock_code,market_warn_code') if prev else [])}
    try:
        groups = from_krx(*fetch(), day=day, prev_codes=prev_codes)
        if any(groups.values()):
            return build_message(day, groups)
        logging.warning(f'[시장경보] KRX에 지정일이 {day}인 종목이 없음 — 시세 코드로 대신 만듭니다')
    except Exception as ex:
        logging.error(f'❌ [시장경보] KRX 자료 받기 실패 — 시세 코드로 대신 만듭니다: {ex}')
    if not prev:
        return ''      # 견줄 전날이 없으면 무엇이 새로 지정됐는지 알 수 없다
    return build_message(day, from_codes(codes(day, 'stock_code,corp_name,market_warn_code'), prev_codes),
                         has_reasons=False)
