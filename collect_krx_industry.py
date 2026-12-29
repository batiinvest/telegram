"""
collect_krx_industry.py
───────────────────────
KIS 현재가 → 종목마다 KRX 업종 이름 → market_snapshot kind 'krx_industry'

원본 「한국 일별 수급 동향 점검」의 업종 칸은 KRX 업종분류(코스피업종 · 코스닥업종 시트)다. 앱의 다른 화면은 WICS를 쓰므로
companies에 섞지 않고 따로 둔다. 이 값은 '일별 수급' 표에 적는 이름으로만 쓰인다 — 순위 계산에는 들어가지 않는다.

KRX 정보데이터시스템은 회원 로그인이 있어야 하고 약관이 자동 수집을 막으므로 거기서 받지 않는다. 증권사 현재가 응답의
업종 이름(bstp_kor_isnm)이 KRX 업종지수 이름이다(전기·전자, 운송장비·부품, IT 서비스 …).
[다를 수 있는 곳] 금융지주 · 은행은 모두 '금융'으로 온다. KRX 표가 이를 더 나누는지는 확인하지 못했다. 이름이 오지 않는 종목은
빈칸으로 두고 화면이 '업종 미매칭'으로 센다(원본도 그 수를 적는다) — 다른 분류로 채워 넣지 말 것.

payload = {'n': 이름이 있는 종목 수, 'all': 전 종목 수, 'of': {업종: [종목코드]}}

  python3 collect_krx_industry.py [--dry]
"""
import argparse
import logging
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from db_client import get_supabase_client
from db_utils import fetch_all_pages, prune_snapshot

log = logging.getLogger(__name__)
TABLE, KIND = 'market_snapshot', 'krx_industry'
KEEP_DAYS = 14
WORKERS = 6
MIN_SHARE = .9            # 이름이 온 종목이 이보다 적으면 증권사 응답이 이상한 것 — 앞 회차 것을 그대로 둔다


def name_of(output: dict | None) -> str:
    return str((output or {}).get('bstp_kor_isnm') or '').strip()


def build(names: dict) -> dict:
    """{종목코드: 업종 이름} → payload. 이름이 없는 종목은 수에만 든다."""
    of = defaultdict(list)
    for code, n in sorted(names.items()):
        if n:
            of[n].append(code)
    return {'n': sum(map(len, of.values())), 'all': len(names), 'of': {k: of[k] for k in sorted(of)}}


def fetch(codes: list) -> dict:
    from managers import kis_auth

    def one(code):
        for i in range(2):
            d = kis_auth.call_api(tr_id='FHKST01010100', path='quotations/inquire-price', code=code)
            if (d or {}).get('output'):
                return code, name_of(d['output'])
            time.sleep(.5)
        return code, ''
    with ThreadPoolExecutor(WORKERS) as ex:
        return dict(ex.map(one, codes))


def run(dry: bool = False) -> dict:
    sb, t0 = get_supabase_client(), time.time()
    codes = [r['code'] for r in fetch_all_pages(sb.table('companies').select('code').eq('active', True).order('code'))]
    p = build(fetch(codes))
    if p['n'] < p['all'] * MIN_SHARE:
        raise RuntimeError(f"KRX 업종 이름이 {p['all']}종목 가운데 {p['n']}종목뿐이라 저장하지 않았습니다")
    today = date.today()
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': today.isoformat(), 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (today - timedelta(days=KEEP_DAYS)).isoformat())
    log.info(f"[KRX업종] {'dry-run ' if dry else ''}{p['n']} / {p['all']}종목 · 업종 {len(p['of'])}개 · {time.time() - t0:.0f}초")
    return p


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 세기만')
    r = run(ap.parse_args().dry)
    print({k: len(v) for k, v in r['of'].items()}, r['n'], r['all'])
