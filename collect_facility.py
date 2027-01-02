"""신규시설투자 공시 → market_snapshot(kind='facility')

[원본] 「일정 및 수주잔고」 엑셀의 '신규시설투자' 시트(숨김) — 2017 ~ 2024년(마지막 공시 2024-09-20) 538줄을 손으로 적은 표.
  칸: 번호 · 회사명 · 공시날짜(정정전 · 최근공시) · 정정사유 · 투자대상 · 투자목적 · 투자금액(원) · 자기자본대비비율 · 투자기간(시작일 · 종료일) · 공시주소.
  줄: 끝난 투자(376줄)가 먼저, 진행 중(162줄)이 번호 1부터 다시. 둘 다 종료일이 이른 차례이고 종료일이 '-'인 줄은 맨 뒤.
  '사옥관련 투자는 제외하였습니다. 항공기'라고 적혀 있으나 원저자가 넣어 둔 여섯 줄(항공사 다섯 · 케이아이엔엑스)은 원본이라 그대로 둔다.
[밑바탕] 원본 줄은 kind='facility_base'에 있다(저장소가 공개라 코드에 적지 않는다). 이 줄을 지우면 표를 못 만든다. 원본의 오타 · 잘못 이어진 주소도 고치지 않는다.
[이어 붙이기] 2024-09-21부터는 공시 원문을 읽어 같은 방식으로 더한다.
  · 원본에 있는 투자의 정정 공시 → 그 줄을 고친다: 정정전 = 첫 공시, 최근공시 · 정정사유 · 금액 · 기간 · 주소 = 새 공시.
  · 새 투자 → 새 줄. 투자대상 = 공시의 '투자대상', 없으면 '투자구분'(원본이 쓴 방식). 사옥 · 항공기는 뺀다.
  · 종료일이 지나면 끝난 투자로 넘어간다.
  · 투자를 거둬들인 정정(금액 '-')도 새 공시 내용대로 금액 · 기간을 비우고, 끝난 투자의 맨 뒤에 둔다. 원본에는 그런 줄이 없다.
  정정 공시가 어느 줄의 것인지는 같은 회사에서 시작일 · 이사회 결의일 · 앞서 낸 공시의 날짜로 찾는다(of_row).
  지주회사가 대신 낸 자회사 공시는 금액 · 기간이 같은 것끼리 하나만 남긴다 — 투자하는 회사에 가장 가까운 것(SK와 SK이노베이션이 낸 SK온 투자 → SK이노베이션).
[저장] kind 한 줄(base_date = 가장 최근 공시일). payload.docs에 읽은 공시를 모아 두어 다시 받지 않는다.
  daily_disclosures는 2026-05-12부터이고 저녁 늦게 뜬 공시가 빠져 있다 → 지난 7일은 날마다 DART 목록으로 다시 보고(부름 5 ~ 30번),
  2024-09-21 ~ 2027-01-02는 DART 목록으로 한 번 채웠다(부름 약 1,200번). 다시 채울 때는 --fill.

실행: python3 collect_facility.py [--dry] [--max 60] [--dump 경로] [--fill 20240921 20260511]
"""
import argparse
import json
import re
import time
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, BASE = 'market_snapshot', 'facility', 'facility_base'
BASE_END = '2024-09-20'                      # 원본의 마지막 공시 — 그 뒤 공시부터 이어 붙인다
MAX_NEW, TRIES, BACK = 60, 3, 7              # 한 번에 새로 읽을 공시 수 · 못 읽은 공시를 다시 시도할 횟수 · DART 목록을 다시 볼 날수
OUT = re.compile(r'사옥|항공기')


def parse(html: str, report_nm: str) -> dict | None:
    """공시 원문 → {what 투자대상, kind 투자구분, why 목적, amt 원, pct, a 시작, b 종료, d 결의일, fix 정정사유, sub 자회사, prev 정정한 공시의 날짜}.
    금액이 '-'이면(철회 · 공시유보) amt = None. 서식을 못 읽었으면 None."""
    import dart_layout as L

    d = L.Doc(L.read_form(html).nodes, report_nm, 'krx')
    flat = lambda s: re.sub(r'\s+', ' ', s or '').strip(' -')
    day = lambda s: (re.search(r'\d{4}-\d{2}-\d{2}', L.dates(s or '')) or [''])[0]
    won, why = d.raw(r'^투자내역>투자금액$') or '', d.raw(r'^투자목적$')
    amt = L.num(re.sub(r'[^\d.,\-]', '', won))
    if not amt and (re.search(r'\d', won) or not (why or d.raw(r'^투자구분$'))):
        return None
    pct = L.num(re.sub(r'[^\d.,\-]', '', d.raw(r'^투자내역>자기자본대비$') or ''))
    return {'kind': flat(d.raw(r'^투자구분$')), 'what': flat(d.raw(r'투자대상$'))[:120], 'why': flat(why)[:300],
            'amt': int(amt) if amt else None, 'pct': pct, 'a': day(d.raw(r'^투자기간>시작일$')), 'b': day(d.raw(r'^투자기간>종료일$')),
            'd': day(d.raw(r'^이사회결의일')), 'fix': flat(d.raw(r'^정정사유$'))[:160],
            'sub': flat(next((v for w in ('자회사', '종속회사') if (v := d.raw(rf'^{w}인$'))), ''))[:60], 'prev': day(d.raw(r'서류.*제출일$'))}


def firm(s: str) -> str:
    return re.sub(r'\(주\)|㈜|주식회사|\s', '', s)


def nearest(same: list) -> dict:
    """금액 · 기간이 같은 공시들 — 투자하는 회사에 가장 가까운 것 하나. 직접 낸 회사가 먼저, 없으면 자회사가 다시 이 목록에 있는 회사(지주회사)는 뒤로."""
    names = {firm(x['name']) for x in same}
    return min(same, key=lambda x: (bool(x['sub']), firm(x['sub']) in names, x['no']))


def iso(s: str | None) -> str:
    """원본의 공시날짜('2021.09.08') → '2021-09-08'. 비면 ''."""
    n = re.findall(r'\d+', s or '')
    return '-'.join([n[0], *(x.zfill(2) for x in n[1:])]) if len(n) == 3 else ''


def of_row(x: dict, rows: list) -> dict | None:
    """이 정정 공시가 고친 줄 — 같은 회사에서 시작일 · 결의일 · 앞서 낸 공시의 날짜 가운데 하나라도 맞는 줄. 여럿이면 많이 맞는 것, 그다음 투자대상 · 금액이 가까운 것."""
    flat = lambda t: re.sub(r'[\s\W]+', '', t or '')
    best = None
    for r in rows:
        if r['corp'] != x['corp'] or (x['sub'] and r.get('sub') and flat(x['sub']) != flat(r['sub'])):
            continue
        hit = [bool(x['a']) and x['a'] == r['a'], bool(x['d']) and x['d'] in r['days'], bool(x.get('prev')) and x['prev'] in r['days']]
        if not any(hit):
            continue
        same = bool(r['what']) and flat(r['what']) in {flat(x['what']), flat(x['kind'])}
        near = -abs(x['amt'] - r['amt']) / max(x['amt'], r['amt']) if x['amt'] and r['amt'] else 0
        if best is None or (sum(hit), same, near) > best[0]:
            best = ((sum(hit), same, near), r)
    return best and best[1]


def build(docs: dict, base: list | None = None, today: str | None = None) -> dict:
    """원본 줄 + 읽은 공시(오래된 것부터) → {'done': 끝난 투자, 'going': 진행 중, 'skipped': 사옥 · 항공기로 뺀 수}. 줄은 원본의 칸 그대로."""
    today, dot = today or date.today().isoformat(), lambda d: (d or '').replace('-', '.')
    rows = [{**r, 'days': {iso(r['was']), iso(r['last'])} - {''}} for r in base or []]
    have, new, skipped = {r['no'] for r in rows if r['no']}, [], 0
    for no in sorted(docs):
        x = docs[no]
        if 'amt' not in x or no in have or (rows and x['day'] <= BASE_END):
            continue
        cells = {'what': x['what'] or x['kind'], 'why': x['why'], 'amt': x['amt'], 'pct': x['pct'], 'a': x['a'], 'b': x['b'],
                 'no': no, 'last': dot(x['day']), 'fix': x['fix']}
        r = of_row(x, rows + new) if x['fix'] else None
        if r:
            r['days'] |= {x['day'], x['d']} - {''}
            r.update({**cells, 'was': r['was'] or r['last'], 'code': r['code'] or x['code'], 'off': not x['amt'] and not x['b']})
            continue
        if x['fix'] and not x['amt'] and not x['b']:
            continue                                                                       # 목록에 없던 투자를 거둬들인 공시 — 적을 것이 없다
        new.append({**cells, 'corp': x['corp'], 'code': x['code'], 'name': x['name'], 'sub': x['sub'], 'days': {x['day'], x['d']} - {''},
                    'was': dot(x['prev'] if x.get('prev') else x['d'] or x['a'] or x['day']) if x['fix'] else '',
                    'out': bool(OUT.search(x['what'] + x['why'] + x['kind']))})
    key = lambda x: (x['amt'], x['a'], x['b']) if x['amt'] else x['no']
    there, own, twins = {key(r) for r in rows}, {(firm(r['name']), r['a']) for r in rows + new if not r.get('sub')}, {}
    for x in new:
        if x.pop('out'):
            skipped += 1
        elif not (x['sub'] and (key(x) in there or (firm(x['sub']), x['a']) in own)):      # 자회사가 직접 낸 줄이 있으면 그 줄로
            twins.setdefault(key(x), []).append(x)
    for v in twins.values():
        x = nearest(v)
        sub = re.sub(r'\(주\)|㈜|주식회사', '', x.pop('sub')).strip()
        rows.append({**x, 'name': f"{x['name']}({sub})" if sub else x['name']})        # 원본의 'LS(LS전선)'처럼
    rows.sort(key=lambda r: r['b'] or '9999')                                          # 같은 날이면 원본 차례 그대로
    over = [bool(r.pop('off', False) or r['b'] and r['b'] < today) for r in rows]
    for r in rows:
        del r['corp'], r['days']
    return {'done': [r for r, o in zip(rows, over) if o], 'going': [r for r, o in zip(rows, over) if not o], 'skipped': skipped}


def dart_list(bgn: str, end: str) -> list:
    """DART 공시 목록(거래소 수시공시)에서 신규시설투자만 — daily_disclosures에 없는 지난 기간용. 한 달에 부름 약 20 ~ 80번."""
    import requests
    from config import DART_API_KEY

    http, out = requests.Session(), []
    a, last = datetime.strptime(bgn, '%Y%m%d').date(), datetime.strptime(end, '%Y%m%d').date()
    while a <= last:
        b, page = min(a + timedelta(days=30), last), 1
        while True:
            r = http.get('https://opendart.fss.or.kr/api/list.json', timeout=20, params={
                'crtfc_key': DART_API_KEY, 'bgn_de': f'{a:%Y%m%d}', 'end_de': f'{b:%Y%m%d}', 'pblntf_detail_ty': 'I001', 'page_count': 100, 'page_no': page}).json()
            if r.get('status') not in ('000', '013'):
                raise RuntimeError(f"list.json {r.get('status')}")
            out += [x for x in r.get('list', []) if '신규시설투자' in x['report_nm']]
            if page >= int(r.get('total_page') or 1):
                break
            page += 1
            time.sleep(.05)
        a = b + timedelta(days=1)
    return out


def run(dry: bool = False, limit: int = MAX_NEW, extra: list | None = None) -> dict:
    import dart_doc

    sb = get_supabase_client()
    old = sb.table(TABLE).select('payload').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    docs = dict((old[0]['payload'].get('docs') if old else None) or {})
    base = sb.table(TABLE).select('payload').eq('kind', BASE).limit(1).execute().data[0]['payload']['rows']
    found = fetch_all_pages(sb.table('daily_disclosures').select('rcept_no,rcept_dt,corp_code,corp_name,report_nm')
                            .ilike('report_nm', '%신규시설투자%').order('rcept_no'))
    try:                                                                                    # 저녁 늦게 뜬 공시는 daily_disclosures에 없다
        extra = (extra or []) + dart_list(f'{date.today() - timedelta(days=BACK):%Y%m%d}', f'{date.today():%Y%m%d}')
    except Exception as e:
        log.warning(f'[시설투자] DART 목록을 못 받음: {type(e).__name__}')
    known = {r['rcept_no'] for r in found} | {r['no'] for r in base}
    found += list({r['rcept_no']: r for r in extra or [] if r['rcept_no'] not in known}.values())
    want = [r for r in found if r['rcept_no'] not in docs or ('amt' not in docs[r['rcept_no']] and docs[r['rcept_no']].get('tries', 0) < TRIES)]
    corps = sorted({r['corp_code'] for r in want if r['corp_code']})
    codes = {}
    for i in range(0, len(corps), 150):
        codes.update({c['corp_code']: c['code'] for c in
                      sb.table('companies').select('code,corp_code').in_('corp_code', corps[i:i + 150]).execute().data or []})
    read = 0
    for r in reversed(want[-limit:] if limit > 0 else []):                                  # 최근 것부터
        no, was = r['rcept_no'], docs.get(r['rcept_no']) or {}
        base = {'corp': r['corp_code'], 'code': codes.get(r['corp_code'], ''), 'name': r['corp_name'],
                'day': f"{r['rcept_dt'][:4]}-{r['rcept_dt'][4:6]}-{r['rcept_dt'][6:8]}"}
        try:
            html = dart_doc._download_html(no)
            got = parse(html, r['report_nm'].strip()) if html else None
        except Exception as e:
            log.warning(f"[시설투자] {no} {r['corp_name']} 읽기 실패: {type(e).__name__}")
            got = None
        docs[no] = {**base, **got} if got else {**base, 'tries': was.get('tries', 0) + 1}
        read += bool(got)
        time.sleep(.3)
    p = {**build(docs, base), 'docs': docs, 'left': max(0, len(want) - limit), 'base_end': BASE_END}
    day = max((x['day'] for x in docs.values()), default='')
    if not dry and docs and (not old or p != old[0]['payload']):
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': day, 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, day)
    log.info(f"[시설투자] {'dry-run ' if dry else ''}공시 {len(found)}건 · 이번에 읽음 {read}/{min(limit, len(want))} · 남음 {p['left']} · 끝난 투자 {len(p['done'])} · 진행 중 {len(p['going'])}(사옥·항공기 {p['skipped']}건 뺌)")
    return {'date': day, 'n': len(p['done']) + len(p['going']), 'read': read, 'left': p['left'], 'payload': p}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--max', type=int, default=MAX_NEW, help='한 번에 새로 읽을 공시 수')
    ap.add_argument('--fill', nargs=2, metavar=('부터', '까지'), help='이 기간의 공시 목록을 DART에서 받아 함께 읽는다(YYYYMMDD)')
    ap.add_argument('--dump', help='계산 결과를 이 경로에 JSON으로 저장')
    a = ap.parse_args()
    r = run(dry=a.dry, limit=a.max, extra=dart_list(*a.fill) if a.fill else None)
    if a.dump:
        with open(a.dump, 'w', encoding='utf-8') as f:
            json.dump(r['payload'], f, ensure_ascii=False)
    print({k: v for k, v in r.items() if k != 'payload'})
