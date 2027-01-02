"""
collect_exports.py
──────────────────
관세청 공공데이터 API → export_monthly (화면: 프론트 js/export-data.js '수출 데이터' 페이지)

[원본] 태린이아빠 「주요품목별수출정리」 — 목록·원본과 다른 점은 export_items.py 머리말.
  원작자는 TRASS에서 손으로 조회해 붙여넣는다. 여기서는 같은 계열을 관세청 API로 받는다.
  일평균·판가·MoM·YoY·분기 계산은 화면이 한다 — 여기서는 월별 원자료만 쌓는다.

[출처] data.go.kr 관세청 (서버 .env DATA_GO_KR_KEY = 일반 인증키 Decoding, 사용자가 직접 넣음)
  · 품목별 수출입실적(GW)       Itemtrade   — HS 2/4/6/10, 금액·중량(kg)     → lvl nat
  · 품목별 국가별 수출입실적(GW) nitemtrade  — 위 + 국가                       → lvl cnty
  · 시군구별 품목별 수출입실적   sigunguperprlstperacrs — HS 6자리 × 시도 → 시군구별 금액(중량 없음) → lvl sgg
  매월 15일경 전월분 확정치가 올라오고 정정·취하가 반영된다 → 매일 최근 3개월을 다시 받는다(멱등 upsert).
  조회 기간은 한 번에 1년 이내.

실행:
  python3 collect_exports.py                       # 최근 3개월 (일일 잡)
  python3 collect_exports.py --backfill 2022-01    # 그 달부터 지난달까지
  python3 collect_exports.py --only p002,f003      # 몇 개만 (점검용)
  python3 collect_exports.py --seed-wb FILE.json   # 원본 워크북 기록(공장 시트 과거 중량) → export_wb
"""
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

import requests
from dotenv import load_dotenv
load_dotenv()

from logger_config import get_logger
from db_client import get_supabase_client
from db_utils import fetch_all_pages
import export_items as EI

log = get_logger(__name__)

BASE = 'https://apis.data.go.kr/1220000'
PATH = {
    'nat': '/Itemtrade/getItemtradeList',
    'cnty': '/nitemtrade/getNitemtradeList',
    'sgg': '/sigunguperprlstperacrs/getSigunguPerPrlstPerAcrs',
    # 10일 단위 잠정치 네 개 — collect_exports_10d.py가 쓴다
    'd10_ei': '/prlstMmUtPrviExpAcrs/getPrlstMmUtPrviExpAcrs',
    'd10_ec': '/cntyMmUtPrviExpAcrs/getCntyMmUtPrviExpAcrs',
    'd10_ii': '/prlstMmUtPrviImpAcrs/getPrlstMmUtPrviImpAcrs',
    'd10_ic': '/cntyMmUtPrviImpAcrs/getCntyMmUtPrviImpAcrs',
}
PAUSE = 0.15          # 요청 사이(초)
RECENT_MONTHS = 3     # 일일 잡이 다시 받는 기간
CAL_TABLE = 'fear_greed_daily'   # 거래일 달력 (영업일수)
_YM = re.compile(r'(\d{4})\D{0,3}(\d{1,2})')


def _kst_today() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=9)).date()


def _ym_add(ym: str, n: int) -> str:
    y, m = int(ym[:4]), int(ym[5:7]) + n
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    return f'{y:04d}-{m:02d}'


def _windows(start: str, end: str):
    """[start, end]를 12개월 이하 구간으로 — API는 조회 기간 1년 이내."""
    s = start
    while s <= end:
        e = min(_ym_add(s, 11), end)
        yield s, e
        s = _ym_add(e, 1)


def _num(v):
    try:
        return float(str(v).replace(',', ''))
    except (TypeError, ValueError):
        return None


API_NAME = {'nat': '품목별', 'cnty': '품목별 국가별', 'sgg': '시군구별 품목별',   # 관세청 '… 수출입실적' API
            'd10_ei': '10일 잠정치(수출 품목)', 'd10_ec': '10일 잠정치(수출 국가)',
            'd10_ii': '10일 잠정치(수입 품목)', 'd10_ic': '10일 잠정치(수입 국가)'}
# data.go.kr 게이트웨이 오류(cmmMsgHeader returnReasonCode) — 다시 불러도 같으니 그 API는 그 회차에서 접는다
GW_HINT = {
    '12': '서비스가 없거나 폐기됨 — 주소 확인',
    '20': '접근 거부 — 활용신청 승인 여부 확인',
    '22': '하루 호출 한도 초과 — 내일 다시',
    '30': '이 키로 활용신청이 안 된 API — data.go.kr에서 활용신청(승인 뒤 1~2시간 지나야 먹음)',
    '31': '활용 기간 만료 — data.go.kr에서 연장 신청',
    '32': '등록되지 않은 IP',
}
# 다시 불러도 같은 거절만 그 API를 접는다. 01 APPLICATION_ERROR · 04 HTTP_ERROR · 05 타임아웃 · 99 등은 일시 오류 —
# 2026-12-17 시군구 백필 중 01이 한 번 나와 314쌍을 접어 버렸다 → 이것들은 보통 오류처럼 3번 다시 묻는다.
GW_FATAL = set(GW_HINT)


class ApiFatal(RuntimeError):
    """포털이 키·활용신청·한도로 거절 — 계열마다 3번씩 다시 묻지 않는다.
    2026-12-14·15: 키는 있는데 관세청 활용신청이 없어(코드 30) 577계열 × 3회를 70분 동안 묻고 ERROR 580여 줄을 남겼다."""


class ApiError(RuntimeError):
    """관세청 API가 정상 응답 틀로 돌려준 오류(resultCode ≠ 00) — 예: 99 '존재하지 않는 시도코드입니다.'"""

    def __init__(self, lvl: str, code: str, msg: str):
        self.lvl, self.code, self.msg = lvl, code, msg or ''
        super().__init__(f'관세청 API {lvl} 오류 {code}: {msg}')


def _gateway_reason(content: bytes):
    """data.go.kr 게이트웨이 오류 응답(OpenAPI_ServiceResponse/cmmMsgHeader)이면 (코드, 영문 메시지), 아니면 None."""
    if b'cmmMsgHeader' not in (content or b'')[:4000]:
        return None
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return None
    code = (root.findtext('.//returnReasonCode') or '').strip()
    if not code or code in ('00', '0', '000'):
        return None
    return code, (root.findtext('.//errMsg') or root.findtext('.//returnAuthMsg') or '').strip()


class Customs:
    """data.go.kr 관세청 API 호출 (XML)."""

    def __init__(self):
        self.key = os.environ.get('DATA_GO_KR_KEY')
        if not self.key:
            raise RuntimeError('.env에 DATA_GO_KR_KEY(공공데이터포털 일반 인증키)가 없습니다')
        self.s = requests.Session()
        self.calls = 0
        self.dead = {}    # lvl → 포털 거절 사유 (그 API는 이번 회차에서 더 부르지 않음)

    def items(self, lvl: str, **params) -> list:
        if lvl in self.dead:
            raise ApiFatal(self.dead[lvl])
        q = {'serviceKey': self.key, 'numOfRows': 10000, 'pageNo': 1, **params}
        for attempt in range(3):
            try:
                r = self.s.get(BASE + PATH[lvl], params=q, timeout=40)
                self.calls += 1
                time.sleep(PAUSE)
                gw = _gateway_reason(r.content)
                if gw and gw[0].lstrip('0') not in {c.lstrip('0') for c in GW_FATAL}:
                    raise requests.HTTPError(f'포털 일시 오류 {gw[0]} {gw[1]}')   # 아래 except가 다시 묻는다
                if gw:
                    code, msg = gw
                    self.dead[lvl] = (f'포털 오류 {code} {msg}: '
                                      + GW_HINT.get(code, 'data.go.kr 마이페이지에서 활용신청 상태 확인'))
                    log.error(f'[수출] 관세청 {API_NAME[lvl]} 수출입실적 {self.dead[lvl]}')
                    raise ApiFatal(self.dead[lvl])
                r.raise_for_status()
                root = ET.fromstring(r.content)
                break
            except (requests.RequestException, ET.ParseError) as e:
                if attempt == 2:
                    raise
                log.warning(f'[수출] {lvl} {params} 재시도 {attempt + 1}: {e}')
                time.sleep(2 * (attempt + 1))
        code = root.findtext('.//resultCode') or root.findtext('.//returnReasonCode')
        if code and code not in ('00', '0', '000'):
            msg = root.findtext('.//resultMsg') or root.findtext('.//returnAuthMsg') or root.findtext('.//errMsg')
            raise ApiError(lvl, code, msg)
        rows = [{c.tag: (c.text or '').strip() for c in it} for it in root.iter('item')]
        total = _num(root.findtext('.//totalCount'))
        if total and total > len(rows):
            log.warning(f'[수출] {lvl} {params} 결과 {len(rows)}/{int(total)}행 — 페이지가 잘림')
        return rows


def _ym_of(text: str):
    m = _YM.search(text or '')
    return f'{int(m.group(1)):04d}-{int(m.group(2)):02d}' if m else None


def _by_month_code(rows: list, hs: str, code_key: str, fields: dict) -> dict:
    """품목 API 행 → {ym: {필드: 합}}. 요청 코드와 같은 행이 있으면 그 행만, 없으면 하위 코드 행을 더한다."""
    exact = [r for r in rows if (r.get(code_key) or '') == hs]
    use = exact or [r for r in rows if (r.get(code_key) or '').startswith(hs)]
    out = {}
    for r in use:
        ym = _ym_of(r.get('year'))
        if not ym:   # '총계' 행 등
            continue
        d = out.setdefault(ym, {k: None for k in fields})
        for k, src in fields.items():
            v = _num(r.get(src))
            if v is not None:
                d[k] = (d[k] or 0) + v
    return out


NAT_FIELDS = {'exp_usd': 'expDlr', 'exp_wgt': 'expWgt', 'imp_usd': 'impDlr', 'imp_wgt': 'impWgt'}


def fetch_nat(api: Customs, hs: str, cn: str, start: str, end: str) -> dict:
    out = {}
    for s, e in _windows(start, end):
        p = {'strtYymm': s.replace('-', ''), 'endYymm': e.replace('-', ''), 'hsSgn': hs}
        if cn:
            p['cntyCd'] = cn
        rows = api.items('cnty' if cn else 'nat', **p)
        if cn:
            rows = [r for r in rows if (r.get('statCd') or cn) == cn]
        out.update(_by_month_code(rows, hs, 'hsCd' if cn else 'hsCode', NAT_FIELDS))
    return out


SGG_UNIT = 1000   # 시군구 API 금액은 천 달러(끝자리 버림) — 2026-12-17 원본 「8월 확정」 대조: 16,145,046달러 → 16,144


def _kusd(v):
    """시군구 API 금액(천 달러) → 달러. 품목·국가 API(expDlr)는 원래 달러라 그대로."""
    n = _num(v)
    return None if n is None else n * SGG_UNIT


def _sgg_match(sgg: str, city: str) -> bool:
    """API 시군구명 ↔ 목록의 시군구 ('성남시'는 '성남시 분당구'도 포함)."""
    sgg = (sgg or '').strip()
    cands = [sgg]
    toks = sgg.split()
    if len(toks) > 1:
        cands.append(' '.join(toks[1:]))   # 앞에 시도 이름이 붙은 경우
    if sgg == '세종특별자치시':             # 세종은 시군구 없이 시도 이름 하나로 온다 (목록은 '세종 세종시')
        cands.append('세종시')
    return any(c == city or c.startswith(city) for c in cands)


def fetch_sgg(api: Customs, hs6: str, sido: str, start: str, end: str) -> list:
    """6자리 × 시도 → [(ym, 시군구명, 수출액, 수입액)] — 시도 코드 후보를 모두 묻고 합친다.
    API가 모르는 코드(99 '존재하지 않는 시도코드')는 건너뛴다 — 후보가 모두 그러면 실패."""
    seen, out, unknown = set(), [], []
    for code in EI.SIDO[sido]:
        try:
            for s, e in _windows(start, end):
                rows = api.items('sgg', strtYymm=s.replace('-', ''), endYymm=e.replace('-', ''), HsSgn=hs6, sidoCd=code)
                for r in rows:
                    ym, nm = _ym_of(r.get('priodTitle')), (r.get('sggNm') or '').strip()
                    if not ym or not nm or nm in ('총계', '합계', '소계', '계') or (ym, nm) in seen:
                        continue
                    seen.add((ym, nm))
                    out.append((ym, nm, _kusd(r.get('expUsdAmt')), _kusd(r.get('impUsdAmt'))))
        except ApiError as e:
            if '시도코드' not in e.msg:
                raise
            unknown.append(code)
            log.warning(f'[수출] {sido} 시도코드 {code}는 API가 모름 — 건너뜀 (export_items.SIDO에서 빼기)')
    if unknown and len(unknown) == len(EI.SIDO[sido]):
        raise RuntimeError(f'{sido} 시도코드 {unknown}를 API가 모두 모름')
    return out


def _region_at(rg: str, ym: str) -> str:
    ren = EI.REGION_RENAME.get(rg)
    return ren[1] if ren and ym >= ren[0] else rg


def _upsert(sb, table: str, rows: list, conflict: str):
    for i in range(0, len(rows), 500):
        sb.table(table).upsert(rows[i:i + 500], on_conflict=conflict).execute()


def _has_schema(sb) -> bool:
    try:
        sb.table('export_monthly').select('ym').limit(1).execute()
        sb.table('export_items').select('id').limit(1).execute()
        return True
    except Exception:
        return False


def sync_items(sb, items: list):
    _upsert(sb, 'export_items', [{
        'id': it['id'], 'tab': it['tab'], 'ord': it['ord'], 'name': it['name'], 'co': it['co'], 'note': it['note'],
        'flow': it['flow'], 'parts': it['parts'], 'orig': it['orig'], 'orig_last': it['orig_last'],
        'updated_at': datetime.now(timezone.utc).isoformat()} for it in items], 'id')
    have = {r['id'] for r in fetch_all_pages(sb.table('export_items').select('id'))}
    gone = sorted(have - {it['id'] for it in items})
    if gone:
        sb.table('export_items').delete().in_('id', gone).execute()


def sync_workdays(sb, upto: str):
    """완결된 달의 영업일수 = 거래일 달력(fear_greed_daily) 날짜 수. 이미 있는 달(원본 다수 분모)은 두고 빈 달만 채운다."""
    have = {r['ym'] for r in fetch_all_pages(sb.table('export_workdays').select('ym'))}
    last = max(have) if have else '2021-12'
    rows = []
    ym = _ym_add(last, 1)
    while ym <= upto:
        start, end = f'{ym}-01', f'{_ym_add(ym, 1)}-01'
        days = fetch_all_pages(sb.table(CAL_TABLE).select('base_date').gte('base_date', start).lt('base_date', end))
        if not days:
            break
        rows.append({'ym': ym, 'days': len(days), 'src': 'cal'})
        ym = _ym_add(ym, 1)
    if rows:
        _upsert(sb, 'export_workdays', rows, 'ym')
        log.info(f'[수출] 영업일수 추가 {[(r["ym"], r["days"]) for r in rows]}')


def run(start: str = None, only: set = None) -> dict:
    """start(YYYY-MM)부터 지난달까지 목록의 모든 계열을 받아 upsert. 반환 {'series': n, 'rows': n, 'calls': n}."""
    sb = get_supabase_client()
    if not _has_schema(sb):
        log.warning('[수출] sql/export_data.sql 미실행 — 건너뜀')
        return {}
    if not os.environ.get('DATA_GO_KR_KEY'):
        log.warning('[수출] .env DATA_GO_KR_KEY 없음 — 건너뜀 (공공데이터포털 키 발급 후 서버에 넣기)')
        return {}
    api = Customs()
    today = _kst_today()
    end = _ym_add(today.strftime('%Y-%m'), -1)
    start = start or _ym_add(end, -(RECENT_MONTHS - 1))
    items = EI.items()
    if not only:
        sync_items(sb, items)
    else:
        items = [it for it in items if it['id'] in only]

    # 계열 모으기 — 같은 계열을 여러 항목이 쓰면 한 번만 받는다
    nat, sgg = set(), {}
    for it in items:
        for p in it['parts']:
            lv = EI.lvl_of(p)
            if lv in ('nat', 'cnty'):
                nat.add((p['hs'], p['cn']))
            elif lv == 'sgg':
                sido = p['rg'].split()[0]
                for h6 in EI.sgg_hs6(p['hs']):
                    sgg.setdefault((h6, sido), set()).add(p['rg'])
            # total(총수출·국가 총액)은 아직 받지 않는다 — 품목 API로는 합계를 바로 못 받음

    now = datetime.now(timezone.utc).isoformat()
    n_rows, fails, n_skip = 0, [], 0
    for hs, cn in sorted(nat):
        try:
            data = fetch_nat(api, hs, cn, start, end)
        except ApiFatal:   # 포털이 그 API를 거절 — 사유는 api.dead에 한 번만 남김
            n_skip += 1
            continue
        except Exception as e:
            fails.append(f'{hs}@{cn}: {e}')
            log.error(f'[수출] {hs}@{cn} 실패: {e}')
            continue
        rows = [{'lvl': 'cnty' if cn else 'nat', 'hs': hs, 'area': cn, 'ym': ym, **v, 'updated_at': now}
                for ym, v in sorted(data.items())]
        if rows:
            _upsert(sb, 'export_monthly', rows, 'lvl,hs,area,ym')
            n_rows += len(rows)

    # 시군구: 목록 부분 = (원본 HS 4·6·10자리, 지역) → 6자리 하위 합 × 지역 이름이 맞는 시군구 합
    acc = {}   # (part_hs, rg, ym) → [exp, imp]
    parts_of = {}   # (h6, sido) → [(part_hs, rg)]
    for it in items:
        for p in it['parts']:
            if EI.lvl_of(p) == 'sgg':
                for h6 in EI.sgg_hs6(p['hs']):
                    parts_of.setdefault((h6, p['rg'].split()[0]), set()).add((p['hs'], p['rg']))
    unmatched = set()
    for (h6, sido), regs in sorted(sgg.items()):
        try:
            rows = fetch_sgg(api, h6, sido, start, end)
        except ApiFatal:
            n_skip += 1
            continue
        except Exception as e:
            fails.append(f'{h6}/{sido}: {e}')
            log.error(f'[수출] 시군구 {h6}/{sido} 실패: {e}')
            continue
        for part_hs, rg in parts_of[(h6, sido)]:
            hit = False
            for ym, nm, ex, im in rows:
                city = _region_at(rg, ym).split(maxsplit=1)[1]
                if _sgg_match(nm, city):
                    hit = True
                    a = acc.setdefault((part_hs, rg, ym), [None, None])
                    if ex is not None:
                        a[0] = (a[0] or 0) + ex
                    if im is not None:
                        a[1] = (a[1] or 0) + im
            if rows and not hit:
                unmatched.add((rg, h6, tuple(sorted({nm for _, nm, _, _ in rows}))[:8]))
    rows = [{'lvl': 'sgg', 'hs': hs, 'area': rg, 'ym': ym, 'exp_usd': v[0], 'exp_wgt': None,
             'imp_usd': v[1], 'imp_wgt': None, 'updated_at': now} for (hs, rg, ym), v in sorted(acc.items())]
    if rows:
        _upsert(sb, 'export_monthly', rows, 'lvl,hs,area,ym')
        n_rows += len(rows)
    for rg, h6, names in sorted(unmatched):
        log.info(f'[수출] 시군구 이름 불일치? {rg} ({h6}) — API 시군구 예: {list(names)}')

    try:
        sync_workdays(sb, end)
    except Exception as e:
        log.warning(f'[수출] 영업일수 갱신 실패: {e}')
    log.info(f'[수출] {start}~{end} 완료 — 전국·국가 {len(nat)}계열 · 시군구 {len(sgg)}쌍 · {n_rows}행 · API {api.calls}회'
             + (f' · 실패 {len(fails)}' if fails else '') + (f' · 포털 거절로 건너뜀 {n_skip}' if n_skip else ''))
    msg = []
    if api.dead:
        by_why = {}
        for lvl, why in api.dead.items():
            by_why.setdefault(why, []).append(API_NAME[lvl])
        msg.append(f'포털 거절로 {n_skip}개 계열 건너뜀 — '
                   + ' / '.join(f'관세청 {" · ".join(names)} 수출입실적 {why}' for why, names in by_why.items()))
    if fails:
        msg.append(f'{len(fails)}개 계열 실패: ' + ' | '.join(fails[:5]))
    if msg:
        raise RuntimeError(' · '.join(msg))
    return {'series': len(nat) + len(sgg), 'rows': n_rows, 'calls': api.calls}


# ── 원본 「9월 잠정」의 첫 시트 '반도체 수출 판가 증가율' ─────────────────────
DRAM_HS, DRAM_CO, DRAM_FROM, DRAM_KIND = '8542321010', '005930', 2007, 'dram_yoy'


def dram_rows(px: dict, price: dict, now: str) -> list:
    """[[YYYY-MM, 월간수정주가, 디램판가(달러/kg), 디램판가 yoy], …] 2007년 1월부터 이달까지.
    판가가 아직 안 나온 달은 원본 식(C252 = C251)처럼 마지막 판가를 이어 쓴다 — 전년비는 그 값으로 계산된다."""
    out, c, last, ym = [], {}, max(price, default=''), f'{DRAM_FROM}-01'
    while ym <= now:
        v = price.get(ym)
        c[ym] = v if v is not None else c.get(_ym_add(ym, -1)) if last and ym > last else None
        was = c.get(_ym_add(ym, -12))
        out.append([ym, px.get(ym), c[ym] and round(c[ym], 2), round(c[ym] / was - 1, 4) if c[ym] and was else None])
        ym = _ym_add(ym, 1)
    return out


def dram_sheet(bars=None) -> int:
    """삼성전자 월간 수정주가 × 디램 수출 판가 전년비 → market_snapshot(kind 'dram_yoy'). 2021년까지의 판가는
    `collect_exports.py --backfill 2007-01 --only p002`로 한 번 채워 둔 값(2027-01-02)."""
    if bars is None:
        from collect_all_stocks import _bars as bars
    from db_utils import fetch_all_pages
    sb, today = get_supabase_client(), _kst_today()
    price = {r['ym']: r['exp_usd'] / r['exp_wgt'] for r in fetch_all_pages(
        sb.table('export_monthly').select('ym,exp_usd,exp_wgt').eq('lvl', 'nat').eq('hs', DRAM_HS).eq('area', '').order('ym')) if r['exp_usd'] and r['exp_wgt']}
    px = {}
    for y in range(DRAM_FROM, today.year + 1, 8):            # 월봉은 한 번에 100달까지
        for d, v in bars(DRAM_CO, f'{y}0101', min(f'{y + 7}1231', f'{today:%Y%m%d}'), 'M', True):
            px[f'{d[:4]}-{d[4:6]}'] = v
    rows = dram_rows(px, price, f'{today:%Y-%m}')
    if sum(r[1] is not None for r in rows) < 200 or sum(r[2] is not None for r in rows) < 200:
        raise RuntimeError(f'디램 판가 시트 재료가 모자람 — 주가 {len(px)}달 · 판가 {len(price)}달')
    sb.table('market_snapshot').upsert({'kind': DRAM_KIND, 'base_date': str(today), 'payload': {'rows': rows}}, on_conflict='kind,base_date').execute()
    sb.table('market_snapshot').delete().eq('kind', DRAM_KIND).lt('base_date', str(today - timedelta(days=5))).execute()
    log.info(f'[수출] 반도체 수출 판가 증가율 {rows[0][0]}~{rows[-1][0]} · 판가 {max(price)}까지')
    return len(rows)


def seed_wb(path: str):
    """원본 워크북 기록 → export_wb (관리자만 읽음). JSON {item_id: [[ym, usd, wgt], ...]}"""
    sb = get_supabase_client()
    data = json.load(open(path, encoding='utf-8'))
    rows = [{'item_id': iid, 'ym': ym, 'usd': usd, 'wgt': wgt} for iid, rs in data.items() for ym, usd, wgt in rs]
    _upsert(sb, 'export_wb', rows, 'item_id,ym')
    log.info(f'[수출] 원본 기록 {len(data)}개 항목 · {len(rows)}행')


if __name__ == '__main__':
    args = sys.argv[1:]
    if '--seed-wb' in args:
        seed_wb(args[args.index('--seed-wb') + 1])
    elif '--dram' in args:
        print(dram_sheet())
    else:
        st = args[args.index('--backfill') + 1] if '--backfill' in args else None
        only = set(args[args.index('--only') + 1].split(',')) if '--only' in args else None
        print(run(st, only))
