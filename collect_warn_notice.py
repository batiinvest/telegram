"""투자경고 · 투자위험 지정예고 종목 → market_snapshot(kind='warn_notice')

[원본] 「일정 및 수주잔고」 엑셀의 '투경관리' 시트 — 투경지정예고(종목 · 유형 · 공시일 · 지정일 · 판단 마지막날). 손으로 적어 온 표다.
  공시일 = 지정일의 앞 거래일(장이 끝난 뒤 공시한다), 판단 마지막날 = 지정일을 첫날로 쳐 10거래일째 —
  원본 예: 2026-04-20 공시 → 04-21 지정 → 05-06까지(노동절 · 어린이날 쉼).
  같은 시트의 '투자경고종목'(종목명 · 공시일 · 지정일 · 최초 해제 판단일)은 앱이 시세 표로 만든다 — 앞날의 판단일을 셀 거래일이 payload.open.
[자료] KIS 종목 마스터의 '경고 예고' 표시. 아침 7시 반쯤 그날 것으로 바뀌고, 예고된 날 하루만 켜진다 → 날마다 받아 이어 붙인다.
  그래서 처음 돌린 2026-12-29 앞의 예고는 없다. 휴장일은 KIS 국내휴장일조회.
[저장] 하루 한 줄(base_date = 받은 날), 30일. payload.items = 판단 마지막날이 지나지 않은 예고 전부(새 것이 위).

실행: python3 collect_warn_notice.py [--dry]
"""
import argparse
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

import kis_master
from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'warn_notice', 30
JUDGE_DAYS = 10
TYPES = {'02': '투자위험 지정예고'}          # 이미 투자경고인 종목의 예고는 투자위험. 나머지는 투자경고


def merge(old: list, rows: dict, today: str, before: str, last: str) -> list:
    """앞서 모은 예고 + 오늘 켜진 예고 — 판단 마지막날이 지난 것은 뺀다. 이미 있는 종목이 다시 예고되면 새로 적는다."""
    new = {c: {'c': c, 'n': r.name, 'm': r.market, 't': TYPES.get(r.warn, '투자경고 지정예고'), 'd0': before, 'd1': today, 'd2': last}
           for c, r in rows.items() if r.notice}
    keep = [x for x in old if x['d2'] >= today and not (x['c'] in new and x['d1'] <= today)]
    out = list(new.values()) + keep
    for x in out:
        r = rows.get(x['c'])
        x['w'] = r.warn if r else ''                                   # 지금 시장경고(00 없음 · 01 주의 · 02 경고 · 03 위험)
    return sorted(out, key=lambda x: (x['d1'], x['t'], x['n']), reverse=True)


def open_days(today: date) -> list:
    """오늘부터의 거래일 ['YYYY-MM-DD'] — KIS 국내휴장일조회(한 번에 3주 남짓)."""
    from managers import kis_auth
    out, start = [], today
    for _ in range(3):
        d = kis_auth.kis_get('CTCA0903R', 'quotations/chk-holiday',
                             {'BASS_DT': start.strftime('%Y%m%d'), 'CTX_AREA_FK': '', 'CTX_AREA_NK': ''}, custtype='P', timeout=8)
        got = (d or {}).get('output') or []
        if not got:
            break
        out += [r['bass_dt'] for r in got if r.get('opnd_yn') in ('Y', '1')]
        start = datetime.strptime(max(r['bass_dt'] for r in got), '%Y%m%d').date() + timedelta(days=1)
        if len(set(out)) >= JUDGE_DAYS:
            break
    days = [f'{x[:4]}-{x[4:6]}-{x[6:]}' for x in sorted(set(out))]
    if len(days) < JUDGE_DAYS:
        raise RuntimeError(f'앞으로의 거래일을 {len(days)}일밖에 받지 못했습니다')
    return days


def run(dry: bool = False) -> dict:
    from kis_etf import kst_today, trading_days

    sb, t = get_supabase_client(), kst_today()
    today = t if isinstance(t, str) else t.isoformat()
    days = open_days(date.fromisoformat(today))
    if days[0] != today:
        log.info(f'[지정예고] {today}은 휴장일이라 건너뜁니다')
        return {'date': today, 'n': 0, 'payload': None}
    before = [d for d in trading_days(sb, today, 2) if d < today][-1]
    old = sb.table(TABLE).select('base_date,payload').eq('kind', KIND).lt('base_date', today).order('base_date', desc=True).limit(1).execute().data
    p = {'asof': today, 'open': days, 'since': (old[0]['payload'].get('since') if old else None) or today,
         'items': merge(old[0]['payload']['items'] if old else [], kis_master.load(), today, before, days[JUDGE_DAYS - 1])}
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': today, 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (date.fromisoformat(today) - timedelta(days=KEEP_DAYS)).isoformat())
    log.info(f"[지정예고] {'dry-run ' if dry else ''}{today} 새 예고 {sum(x['d1'] == today for x in p['items'])} · 판단 중 {len(p['items'])}")
    return {'date': today, 'n': len(p['items']), 'payload': p}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    print(run(dry=ap.parse_args().dry))
