"""
collect_exports_10d.py
──────────────────────
관세청 10일 단위 잠정치(무료 API 4종) → market_snapshot(kind='export_10d', 한 줄)
화면: 프론트 js/export-data.js '수출 데이터' 페이지의 '10일 잠정치' 탭 · 품목 목록의 총수출·미국·중국 줄

[출처] data.go.kr 관세청 '… 10일 단위 잠정치 통계' (2026-04 공개, 이용허락 제한 없음, 키는 .env DATA_GO_KR_KEY)
  15157908 수출 품목 · 15157941 수출 국가 · 15157901 수입 품목 · 15157909 수입 국가 — 2016-01부터, 천 달러, 중량 없음
  1~10일치는 11일, 1~20일치는 21일, 한 달치는 다음 달 1일에 나온다. 지난달까지는 신고 정정이 반영돼 발표 당시 값과 조금 다르다.
  조회 기간은 한 번에 10년 이내. 응답 칸은 itemUsdAmt00(전체)~10이고 이름이 없다 → NAMES 순서는 포털 설명 순서이며
  2026-12-25에 관세청 발표 증감률(12월 1~20일 반도체 +237.3 · 석유제품 +36.1 · 중국 +129.2 · 미국 +109.3 등)과 맞춰 확인했다.

[조업일수] 관세청이 일평균에 쓰는 기준: 평일 1 · 토요일 0.5 · 일요일·공휴일·노동절 0 (12월 31일은 일한 날).
  발표문에 적힌 조업일수와 대조했다(tests/test_collect_exports_10d.py). 평일 공휴일은 증시 휴장일로 안다 —
  2025년까지는 CLOSED 목록, 2026년부터는 거래일 달력(fear_greed_daily)에 없는 평일.

실행: python3 collect_exports_10d.py        # 2016년부터 전부 다시 받아 한 줄을 덮어씀(호출 8번)
"""
import calendar
import os
from datetime import date, datetime, timedelta, timezone

from collect_exports import CAL_TABLE, Customs, _kst_today, _num
from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND = 'market_snapshot', 'export_10d'
START_YEAR = 2016
NAMES = {   # 0번은 전체
    'ei': ['전체', '반도체', '철강제품', '승용차', '석유제품', '무선통신기기', '선박', '자동차부품',
           '컴퓨터 주변기기', '정밀기기', '가전제품'],
    'ec': ['전체', '중국', '미국', '유럽연합', '베트남', '홍콩', '일본', '대만', '인도', '싱가포르', '말레이시아'],
    'ii': ['전체', '반도체', '원유', '기계류', '가스', '반도체 제조용 장비', '정밀기기', '석유제품',
           '무선통신기기', '승용차', '석탄'],
    'ic': ['전체', '중국', '미국', '유럽연합', '일본', '베트남', '호주', '대만', '사우디아라비아', '러시아', '말레이시아'],
}

# 평일 공휴일(MMDD) — 증시 휴장일에서 연말 휴장일(12-29~31, 일하는 날)을 뺀 것. 노동절 포함
CLOSED = {
    2016: '0101 0208 0209 0210 0301 0413 0505 0506 0606 0815 0914 0915 0916 1003',
    2017: '0127 0130 0301 0501 0503 0505 0509 0606 0815 1002 1003 1004 1005 1006 1009 1225',
    2018: '0101 0215 0216 0301 0501 0507 0522 0606 0613 0815 0924 0925 0926 1003 1009 1225',
    2019: '0101 0204 0205 0206 0301 0501 0506 0606 0815 0912 0913 1003 1009 1225',
    2020: '0101 0124 0127 0415 0430 0501 0505 0817 0930 1001 1002 1009 1225',
    2021: '0101 0211 0212 0301 0505 0519 0816 0920 0921 0922 1004 1011',
    2022: '0131 0201 0202 0301 0309 0505 0601 0606 0815 0909 0912 1003 1010',
    2023: '0123 0124 0301 0501 0505 0529 0606 0815 0928 0929 1002 1003 1009 1225',
    2024: '0101 0209 0212 0301 0410 0501 0506 0515 0606 0815 0916 0917 0918 1001 1003 1009 1225',
    2025: '0101 0127 0128 0129 0130 0303 0501 0505 0506 0603 0606 0815 1003 1006 1007 1008 1009 1225',
}
# 토요일에 걸린 공휴일을 알아내는 데 쓴다 — (설날, 추석, 부처님오신날). 2031년이 되기 전에 이어 적을 것
LUNAR = {
    2016: ('0208', '0915', '0514'), 2017: ('0128', '1004', '0503'), 2018: ('0216', '0924', '0522'),
    2019: ('0205', '0913', '0512'), 2020: ('0125', '1001', '0430'), 2021: ('0212', '0921', '0519'),
    2022: ('0201', '0910', '0508'), 2023: ('0122', '0929', '0527'), 2024: ('0210', '0917', '0515'),
    2025: ('0129', '1006', '0505'), 2026: ('0217', '0925', '0524'), 2027: ('0207', '0915', '0513'),
    2028: ('0127', '1003', '0502'), 2029: ('0213', '0922', '0520'), 2030: ('0203', '0912', '0509'),
}
SOLAR = ('0101', '0301', '0501', '0505', '0606', '0815', '1003', '1009', '1225')


def _d(y: int, mmdd: str) -> date:
    return date(y, int(mmdd[:2]), int(mmdd[2:]))


def _named_holidays(y: int) -> set:
    """날짜로 정해진 공휴일(대체공휴일·임시공휴일 제외). 제헌절은 2026년부터 다시 쉰다."""
    out = {_d(y, m) for m in SOLAR + (('0717',) if y >= 2026 else ())}
    if y in LUNAR:
        seol, chu, bud = (_d(y, m) for m in LUNAR[y])
        out |= {c + timedelta(k) for c in (seol, chu) for k in (-1, 0, 1)} | {bud}
    return out


def customs_days(start: date, end: date, trading: set = frozenset()) -> float:
    """관세청 조업일수 — 평일 1 · 토요일 0.5 · 공휴일 0. trading = 거래일 달력(ISO 날짜, 2026년부터 쓴다)."""
    last = max(trading) if trading else ''
    n, d = 0.0, start
    while d <= end:
        named = d in _named_holidays(d.year)
        if d.weekday() == 5:
            n += 0 if named else 0.5
        elif d.weekday() < 5:
            if d.year in CLOSED:
                off = d.strftime('%m%d') in CLOSED[d.year].split()
            elif d.isoformat() <= last and not (d.month == 12 and d.day >= 29):
                off = d.isoformat() not in trading
            else:          # 달력에 아직 없는 날 · 연말 휴장일
                off = named
            n += 0 if off else 1
        d += timedelta(1)
    return n


def _rows_of(raw: list) -> dict:
    """API 행 → {(ym, 기간): [천 달러 11개]}. 기간 '10' 1~10일 · '20' 1~20일 · 'm' 한 달."""
    out = {}
    for r in raw:
        mon, to = r.get('priodMon') or '', (r.get('priodDt') or '').split('~')[-1]
        vals = [_num(r.get(f'itemUsdAmt{i:02d}')) for i in range(11)]
        if len(mon) != 6 or not to.isdigit() or None in vals:
            raise RuntimeError(f'10일 잠정치 형식이 바뀜: {r}')
        ym, to = f'{mon[:4]}-{mon[4:]}', int(to)
        per = '10' if to == 10 else '20' if to == 20 else 'm'
        if per == 'm' and to != calendar.monthrange(int(mon[:4]), int(mon[4:]))[1]:
            raise RuntimeError(f'10일 잠정치 기간이 낯섦: {mon} {r.get("priodDt")}')
        out[(ym, per)] = [int(v) for v in vals]
    return out


def period_end(ym: str, per: str) -> date:
    y, m = int(ym[:4]), int(ym[5:])
    return date(y, m, calendar.monthrange(y, m)[1] if per == 'm' else int(per))


def build(parts: dict, trading: set) -> dict:
    """parts = {'ei': {(ym, per): [...]}, …} → payload. 네 표의 기간이 같고 전체 금액이 품목·국가 표에서 같아야 한다."""
    keys = set(parts['ei'])
    for k in ('ec', 'ii', 'ic'):
        if set(parts[k]) != keys:
            raise RuntimeError(f'네 표의 기간이 다름 — {k}: {sorted(set(parts[k]) ^ keys)[:4]}')
    diff = [k for k in keys if parts['ei'][k][0] != parts['ec'][k][0] or parts['ii'][k][0] != parts['ic'][k][0]]
    if diff:
        raise RuntimeError(f'품목 표와 국가 표의 전체 금액이 다름: {sorted(diff)[-3:]}')
    rows = []
    for ym, per in sorted(keys, key=lambda k: (k[0], period_end(*k))):
        end = period_end(ym, per)
        rows.append([ym, per, customs_days(end.replace(day=1), end, trading)]
                    + [parts[k][(ym, per)] for k in ('ei', 'ec', 'ii', 'ic')])
    return {'src': '관세청 10일 단위 잠정치 통계(data.go.kr 15157908 · 15157941 · 15157901 · 15157909), 천 달러',
            'cols': ['ym', 'per', 'days', 'ei', 'ec', 'ii', 'ic'], 'names': NAMES, 'rows': rows}


def run() -> dict:
    if not os.environ.get('DATA_GO_KR_KEY'):
        log.warning('[수출 10일] .env DATA_GO_KR_KEY 없음 — 건너뜀')
        return {}
    sb, api, today = get_supabase_client(), Customs(), _kst_today()
    parts = {k: {} for k in NAMES}
    for k in NAMES:
        for y in range(START_YEAR, today.year + 1, 9):     # 한 번에 10년 이내
            s, e = f'{y}01', min(f'{y + 8}12', today.strftime('%Y%m'))
            parts[k].update(_rows_of(api.items(f'd10_{k}', strtYymm=s, endYymm=e)))
    cal = {str(r['base_date']) for r in fetch_all_pages(
        sb.table(CAL_TABLE).select('base_date').gte('base_date', '2026-01-01').order('base_date'))}
    payload = build(parts, cal)

    old = sb.table(TABLE).select('base_date,n:payload->n').eq('kind', KIND) \
        .order('base_date', desc=True).limit(1).execute().data
    payload['n'] = len(payload['rows'])
    if old and (old[0]['n'] or 0) > payload['n']:          # 일부만 온 응답으로 덮지 않는다
        raise RuntimeError(f"받은 기간 {payload['n']}개 < 저장된 {old[0]['n']}개 — 저장하지 않음")
    ym, per = payload['rows'][-1][:2]
    base = period_end(ym, per).isoformat()
    sb.table(TABLE).upsert({'kind': KIND, 'base_date': base, 'payload': payload,
                            'updated_at': datetime.now(timezone.utc).isoformat()},
                           on_conflict='kind,base_date').execute()
    prune_snapshot(sb, TABLE, KIND, base)                  # 한 줄만 둔다
    if not old or old[0]['base_date'] != base:
        log.info(f'[수출 10일] 새 기간 {base} — 수출 {payload["rows"][-1][3][0]:,}천 달러 · 조업일수 {payload["rows"][-1][2]}')
    return {'latest': base, 'rows': payload['n'], 'calls': api.calls}


if __name__ == '__main__':
    print(run())
