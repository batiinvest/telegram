"""새로 등록한 종목의 첫 며칠 채우기 — 상장일부터 등록 전날까지 비어 있는 market_data 행을 KIS로 넣는다.

[왜] 원본 업종 거래대금은 새 상장 종목을 첫날부터 센다(2026-09-28 원본 「업종비중」 대조: 와이즈플래닛컴퍼니의
  상장 첫 며칠을 채우자 가정용품 5일 · 20일 평균이 2,687억 · 684억으로 원본과 같아졌다). 우리는 상장사 동기화가 늦은 종목의
  첫 며칠이 비어 업종 5일 · 20일 평균이 작아졌다 — 2026-12-14~24 아홉 거래일 중 여드레의 업종 차례가 달랐다
  (다비오 12-18 상장인데 12-24부터 자료가 있어 1조 7천억이 빠짐).

[무엇을] 최근 days일 안에 companies에 등록된 종목만. 이미 있는 행은 건드리지 않고, 오늘 행은 평소 수집에 맡긴다.
  상장일(지금 시장 기준) 전은 넣지 않는다 — 코넥스에서 옮겨 온 종목은 코넥스 때 거래가 일봉에 이어져 있다(진코스텍 10-15).
  시세 = 기간별 일봉(원주가) · 수급과 매수대금 = 종목별 투자자 일별(30거래일). 시가총액 = 그날 종가 × 상장주식수.

실행: 평일 18:50 collect_leading 앞(멱등, 빈칸이 없으면 쓰지 않음) / 손으로 python3 fill_new_listings.py [일수] [--dry]
"""
import logging
import sys
from collections import defaultdict
from datetime import date, timedelta

from db_client import get_supabase_client
from db_utils import fetch_all_pages

log = logging.getLogger(__name__)

DAYS = 45                       # 등록된 지 이만큼 안 된 종목만 본다(달력일)
MARKETS = ('KOSPI', 'KOSDAQ')


def _num(v, cast=int):
    """KIS 문자열 숫자 → 수. 빈칸 · 글자는 None(0으로 바꾸지 않는다)."""
    try:
        return cast(float(str(v).strip()))
    except (TypeError, ValueError):
        return None


def fetch_chart(code: str, start: str, end: str) -> list:
    """KIS 기간별 일봉(원주가). 응답이 없으면 예외 — '거래일이 없음'과 가려야 한다."""
    from managers import kis_auth
    d = kis_auth.call_api(tr_id='FHKST03010100', path='quotations/inquire-daily-itemchartprice', code=code,
                          extra_params={'FID_INPUT_DATE_1': start.replace('-', ''), 'FID_INPUT_DATE_2': end.replace('-', ''),
                                        'FID_PERIOD_DIV_CODE': 'D', 'FID_ORG_ADJ_PRC': '1'})
    if d is None:
        raise RuntimeError(f'KIS 일봉 응답 없음: {code}')
    return d.get('output2') or []


def listed_on(code: str, market: str) -> str:
    """지금 시장에 상장한 날 'YYYY-MM-DD'. 못 읽으면 예외 — 짐작해서 채우지 않는다."""
    from managers import kis_auth
    d = kis_auth.call_api(tr_id='CTPF1002R', path='quotations/search-stock-info', code=code,
                          extra_params={'PRDT_TYPE_CD': '300', 'PDNO': code})
    b = (((d or {}).get('output') or {}).get('scts_mket_lstg_dt' if market == 'KOSPI' else 'kosdaq_mket_lstg_dt') or '').strip()
    if len(b) != 8:
        raise RuntimeError(f'상장일을 읽지 못함: {code}')
    return f'{b[:4]}-{b[4:6]}-{b[6:]}'


def build_rows(co: dict, chart: list, flows: dict, have: set, shares: int | None, end: str) -> list:
    """일봉 한 종목 → 비어 있는 날의 market_data 행. have = 이미 행이 있는 날, end = 이날까지."""
    from collect_flow_empty import BUY_COLS
    out = []
    for r in chart:
        b = (r.get('stck_bsop_date') or '').strip()
        if len(b) != 8:
            continue
        d = f'{b[:4]}-{b[4:6]}-{b[6:]}'
        px, vol, tv = _num(r.get('stck_clpr')), _num(r.get('acml_vol')), _num(r.get('acml_tr_pbmn'))
        if d in have or d > end or not px or not vol or not tv:
            continue
        chg = _num(r.get('prdy_vrss'))
        prev = px - chg if chg is not None else None    # 상장 첫날은 공모가
        f = flows.get(d) or {}
        row = {'stock_code': co['code'], 'corp_name': co['name'], 'market': co['market'], 'base_date': d,
               'price': px, 'price_change': chg,
               'price_change_rate': round(chg / prev * 100, 2) if prev and prev > 0 else None,
               'price_change_sign': (r.get('prdy_vrss_sign') or '').strip() or None,
               'high_price': _num(r.get('stck_hgpr')), 'low_price': _num(r.get('stck_lwpr')),
               'volume': vol, 'trading_value': tv,
               'listing_shares': shares, 'market_cap': px * shares if shares else None,
               'foreign_net_buy': _num(f.get('frgn_ntby_qty')), 'institution_net_buy': _num(f.get('orgn_ntby_qty'))}
        row.update({k: _num(f.get(src)) for k, src in BUY_COLS.items()})
        out.append(row)
    return out


def run(days: int = DAYS, dry: bool = False) -> list:
    """빈 행을 채우고 넣은 행을 돌려준다(없으면 빈 목록). 한 종목이 실패해도 나머지는 넣는다."""
    from collect_flow_empty import _fetch_daily_raw
    from collect_utils import batch_upsert
    sb = get_supabase_client()
    since = (date.today() - timedelta(days=days)).isoformat()
    end = (date.today() - timedelta(days=1)).isoformat()
    cos = [c for c in fetch_all_pages(sb.table('companies').select('code,name,market,created_at')
                                      .eq('active', True).gte('created_at', since).order('code'))
           if c.get('code') and c.get('market') in MARKETS]
    if not cos:
        return []
    have, shares = defaultdict(set), {}
    for i in range(0, len(cos), 50):
        for r in fetch_all_pages(sb.table('market_data').select('stock_code,base_date,listing_shares')
                                 .in_('stock_code', [c['code'] for c in cos[i:i + 50]])
                                 .gte('base_date', since).order('base_date').order('stock_code')):
            have[r['stock_code']].add(r['base_date'])
            if r.get('listing_shares'):
                shares.setdefault(r['stock_code'], r['listing_shares'])     # 상장에 가장 가까운 날의 값
    rows, failed = [], []
    for c in cos:
        code = c['code']
        if not have[code]:
            continue        # 평소 수집이 아직 한 번도 안 된 종목 — 첫 수집 뒤에 채운다
        try:
            chart = fetch_chart(code, since, end)
            gaps = build_rows(c, chart, {}, have[code], shares.get(code), end)
            if not gaps:
                continue    # 빈칸 없음 — 수급은 물어보지 않는다
            first = listed_on(code, c['market'])
            last = max(r['base_date'] for r in gaps)        # 빈칸의 마지막 날부터 거꾸로 30거래일
            if last < first:
                continue
            got = build_rows(c, chart, _fetch_daily_raw(code, last.replace('-', '')), have[code], shares.get(code), end)
            rows += [r for r in got if r['base_date'] >= first]
        except Exception as e:
            failed.append(c['name'])
            log.warning(f"[새 종목 채우기] {c['name']}({code}) 실패: {e}")
    if rows:
        n = defaultdict(int)
        for r in rows:
            n[r['corp_name']] += 1
        log.info(f"[새 종목 채우기] {len(n)}종목 {len(rows)}행{' (dry)' if dry else ''}: "
                 + ' · '.join(f'{k} {v}일' for k, v in n.items()))
        if not dry:
            batch_upsert(sb, 'market_data', rows, 'stock_code,base_date', chunk=100,
                         ignore_duplicates=True, raise_on_error=True)
    if failed:
        log.warning(f"[새 종목 채우기] 실패 {len(failed)}종목 — 다음 실행에서 다시: {' · '.join(failed)}")
    return rows


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    for _n in ('httpx', 'httpcore', 'hpack', 'urllib3'):
        logging.getLogger(_n).setLevel(logging.WARNING)
    a = [x for x in sys.argv[1:] if x.isdigit()]
    run(int(a[0]) if a else DAYS, dry='--dry' in sys.argv)
