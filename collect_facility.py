"""신규시설투자 공시 → market_snapshot(kind='facility')

[원본] 「일정 및 수주잔고」 엑셀의 '신규시설투자' 시트(숨김) — 2017 ~ 2024년 162건을 손으로 적은 표.
  칸: 회사 · 공시날짜(첫 공시 · 최근 공시) · 정정사유 · 투자대상 · 투자목적 · 투자금액 · 자기자본대비 · 투자기간. 사옥 · 항공기 투자는 뺀다.
[자료] 우리 공시 표(daily_disclosures, 2026-05-12부터)에서 '신규시설투자' 공시를 찾아 DART 원문을 한 번씩 읽는다.
  같은 투자(회사 · 이사회 결의일 · 시작일)의 정정 공시는 한 줄로 모으고 마지막 공시의 내용을 쓴다.
  지주회사가 대신 낸 자회사 공시는 금액 · 기간이 같은 것끼리 하나만 남긴다 — 투자하는 회사에 가장 가까운 것(SK와 SK이노베이션이 낸 SK온 투자 → SK이노베이션).
[저장] kind 한 줄(base_date = 가장 최근 공시일). payload.docs에 읽은 공시를 모아 두어 다시 받지 않는다.

실행: python3 collect_facility.py [--dry] [--max 60] [--dump 경로]
"""
import argparse
import json
import re
import time
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND = 'market_snapshot', 'facility'
MAX_NEW, TRIES = 60, 3                       # 한 번에 새로 읽을 공시 수 · 못 읽은 공시를 다시 시도할 횟수
OUT = re.compile(r'사옥|항공기')


def parse(html: str, report_nm: str) -> dict | None:
    """공시 원문 → {what 투자대상, kind 투자구분, why 목적, amt 원, pct, a 시작, b 종료, d 결의일, fix 정정사유, sub 자회사}. 금액이 없으면 None."""
    import dart_layout as L

    d = L.Doc(L.read_form(html).nodes, report_nm, 'krx')
    flat = lambda s: re.sub(r'\s+', ' ', s or '').strip(' -')
    day = lambda s: (re.search(r'\d{4}-\d{2}-\d{2}', L.dates(s or '')) or [''])[0]
    amt = L.num(re.sub(r'[^\d.,\-]', '', d.raw(r'^투자내역>투자금액$') or ''))
    if not amt:
        return None
    pct = L.num(re.sub(r'[^\d.,\-]', '', d.raw(r'^투자내역>자기자본대비$') or ''))
    return {'kind': flat(d.raw(r'^투자구분$')), 'what': flat(d.raw(r'투자대상$'))[:120], 'why': flat(d.raw(r'^투자목적$'))[:300],
            'amt': int(amt), 'pct': pct, 'a': day(d.raw(r'^투자기간>시작일$')), 'b': day(d.raw(r'^투자기간>종료일$')),
            'd': day(d.raw(r'^이사회결의일')), 'fix': flat(d.raw(r'^정정사유$'))[:160],
            'sub': flat(next((v for w in ('자회사', '종속회사') if (v := d.raw(rf'^{w}인$'))), ''))[:60]}


def nearest(same: list) -> dict:
    """금액 · 기간이 같은 공시들 — 투자하는 회사에 가장 가까운 것 하나. 직접 낸 회사가 먼저, 없으면 자회사가 다시 이 목록에 있는 회사(지주회사)는 뒤로."""
    firm = lambda s: re.sub(r'\(주\)|㈜|주식회사|\s', '', s)
    names = {firm(x['name']) for x in same}
    return min(same, key=lambda x: (bool(x['sub']), firm(x['sub']) in names, x['no']))


def build(docs: dict) -> dict:
    """읽은 공시 → 투자마다 한 줄(최근 공시가 위) — {'items', 'skipped': 사옥 · 항공기로 뺀 수}."""
    same = {}
    for no in sorted(docs):
        x = docs[no]
        if x.get('amt'):
            same.setdefault((x['corp'], x['d'] or x['a'] or no, x['a']), []).append((no, x))
    items, skipped = [], 0
    for group in same.values():
        no, x = group[-1]
        if OUT.search(x['what'] + x['why'] + x['kind']):
            skipped += 1
            continue
        fixes = [g['fix'] for _, g in group if g['fix']]
        first = group[0][1]
        items.append({**{k: x[k] for k in ('corp', 'code', 'name', 'kind', 'what', 'why', 'amt', 'pct', 'a', 'b', 'sub')}, 'no': no,
                      'first': (first['d'] or first['a'] or first['day']) if first['fix'] else first['day'], 'last': x['day'],
                      'fix': fixes[-1] if fixes else '', 'was': first['amt'] if first['amt'] != x['amt'] else None})
    twins = {}
    for x in items:
        twins.setdefault((x['amt'], x['a'], x['b']), []).append(x)
    items = [nearest(v) for v in twins.values()] if items else []
    return {'items': sorted(items, key=lambda x: (x['last'], x['no']), reverse=True), 'skipped': skipped}


def run(dry: bool = False, limit: int = MAX_NEW) -> dict:
    import dart_doc

    sb = get_supabase_client()
    old = sb.table(TABLE).select('payload').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    docs = dict((old[0]['payload'].get('docs') if old else None) or {})
    found = fetch_all_pages(sb.table('daily_disclosures').select('rcept_no,rcept_dt,corp_code,corp_name,report_nm')
                            .ilike('report_nm', '%신규시설투자%').order('rcept_no'))
    want = [r for r in found if r['rcept_no'] not in docs or (not docs[r['rcept_no']].get('amt') and docs[r['rcept_no']].get('tries', 0) < TRIES)]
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
    p = {**build(docs), 'docs': docs, 'left': max(0, len(want) - limit), 'since': min((x['day'] for x in docs.values()), default='')}
    day = max((x['day'] for x in docs.values()), default='')
    if not dry and docs and (not old or p != old[0]['payload']):
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': day, 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, day)
    log.info(f"[시설투자] {'dry-run ' if dry else ''}공시 {len(found)}건 · 이번에 읽음 {read}/{min(limit, len(want))} · 남음 {p['left']} · 투자 {len(p['items'])}건(사옥·항공기 {p['skipped']}건 뺌)")
    return {'date': day, 'n': len(p['items']), 'read': read, 'left': p['left'], 'payload': p}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--max', type=int, default=MAX_NEW, help='한 번에 새로 읽을 공시 수')
    ap.add_argument('--dump', help='계산 결과를 이 경로에 JSON으로 저장')
    a = ap.parse_args()
    r = run(dry=a.dry, limit=a.max)
    if a.dump:
        with open(a.dump, 'w', encoding='utf-8') as f:
            json.dump(r['payload'], f, ensure_ascii=False)
    print({k: v for k, v in r.items() if k != 'payload'})
