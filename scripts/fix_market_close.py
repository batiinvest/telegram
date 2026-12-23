"""
지난 거래일의 market_data 종가를 KIS 일봉(공식 종가)으로 바로잡는다.

마감 수집이 제때(15:40~16:00) 돌지 않은 날은 장중 · 장후 가격이 '종가'로 저장된다:
  2026-11-19 수능일 — 정규장이 16:30에 끝나는데 15:45에 수집(지금은 kr_session이 16:45로 늦춘다)
  2026-11-26 서버 멈춤 — 19:30에 뒤늦게 수집(지금은 market_close.late_close가 종가만 맞추고 고가 · 저가는 남는다)
일봉은 '오늘' 봉만 장후 거래를 따라 움직이고 지난 봉은 공식 종가다 → 다음 날부터 돌린다.

고치는 칸
  · 종가 · 전일 대비 · 등락률 · 부호 · 고가 · 저가 · 거래량 · 거래대금 = 일봉 그대로
    (일봉 거래량은 장후 거래까지 센 하루치라, 15:45에 받은 평소 날의 정규장 거래량보다 4%쯤 많다)
  · 시총 · 회전율 · PER · PBR · 거래량 증감률 = 바뀐 값으로 다시 계산. 산식은 KIS 저장값으로 확인(깨끗한 네 날 전 종목 일치)
  · 52주 고저와 신고가 · 신저가 표시 = 그날 고가 · 저가가 바뀌어 달라지는 종목만
그 뒤 이 종가를 쓰는 수익률(그날과, 그날을 1주 · 1달 · 3달 전으로 보는 날)과 SIO를 다시 계산한다.
수급 지도 · 업종 수급은 매일 저녁 최근 45일(달력)을 다시 계산하므로 저절로 따라온다. 그보다 옛날 날이면
sector_flow_daily(업종 합계)와 그 뒤 날들의 sector_flow_osc를 따로 맞춰야 한다(2026-12-23에 9월 여섯 날을 그렇게 했다).

사용 (서버 /home/kjhofone, KIS 한도를 나눠 쓰므로 저녁 수집 18:30~21:10은 피한다. 하루에 5분쯤):
  python3 scripts/fix_market_close.py 2026-11-19 2026-11-26            # 대조만
  python3 scripts/fix_market_close.py 2026-11-19 2026-11-26 --apply    # backups/에 원래 행 저장 뒤 고침
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import datetime
import gzip
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

RATE = 8                 # KIS 초당 호출 — 봇과 한도를 나눠 쓴다
COLS = ('price', 'price_change', 'price_change_rate', 'price_change_sign', 'high_price', 'low_price',
        'volume', 'trading_value', 'volume_change_rate', 'market_cap', 'vol_turnover', 'per', 'pbr',
        'w52_high', 'w52_high_date', 'w52_low', 'w52_low_date', 'hgpr_cls', 'hgpr_cls_code')
PERIODS = {'week': 5, 'month': 21, 'quarter': 63, 'year': 252}      # collect_market.compute_returns와 같다
FALLBACK = 3


def _int(v):
    return int(float(v or 0))


def _w52(row: dict, prev: dict, side: str, new: int) -> tuple:
    """그날 고가(저가)를 new로 바꿨을 때 52주 고가(저가)와 그 날짜. side = 'high' | 'low'."""
    day, old, at = row['base_date'], row[f'w52_{side}'], row[f'w52_{side}_date']
    reaches = (lambda a, b: a >= b) if side == 'high' else (lambda a, b: a <= b)
    if not old or not new:
        return old, at
    if reaches(new, old):
        return (old, at) if new == old else (new, day)
    if at != day:
        return old, at
    # 그날 값이 52주 기록이었는데 그 값이 틀렸다 → 전날 기록으로 되돌린다
    before, when = (prev or {}).get(f'w52_{side}'), (prev or {}).get(f'w52_{side}_date')
    a_year_ago = (datetime.date.fromisoformat(day) - datetime.timedelta(days=365)).isoformat()
    if not before or not when or when <= a_year_ago or (reaches(new, before) and new != before):
        return new, day
    return before, when


def patch_row(row: dict, bar: dict, prev_bar: dict = None, prev: dict = None) -> dict:
    """market_data 행에서 고칠 칸만 {칸: 값}. bar = 그날 일봉, prev_bar = 전날 일봉, prev = 전날 행."""
    close, change, volume = _int(bar['stck_clpr']), _int(bar['prdy_vrss']), _int(bar['acml_vol'])
    if close <= 0:
        return {}
    new = {'price': close, 'price_change': change}
    if close != change:
        new['price_change_rate'] = round(change / (close - change) * 100, 2)
    if row.get('listing_shares'):
        new['market_cap'] = round(close * row['listing_shares'] / 1e8) * 100_000_000
    for ratio, per_share in (('per', 'eps'), ('pbr', 'bps')):
        if row.get(per_share):
            new[ratio] = round(close / row[per_share], 2) or None
    if volume:                      # 거래가 없던 날(거래정지)은 나머지 칸이 비어 있는 게 맞다
        new.update(price_change_sign=bar['prdy_vrss_sign'], volume=volume, trading_value=_int(bar['acml_tr_pbmn']),
                   high_price=_int(bar['stck_hgpr']), low_price=_int(bar['stck_lwpr']))
        if row.get('listing_shares'):
            new['vol_turnover'] = round(volume / row['listing_shares'] * 100, 2) or None
        if _int((prev_bar or {}).get('acml_vol')):
            new['volume_change_rate'] = round(volume / _int(prev_bar['acml_vol']) * 100, 2)
        mark = row.get('hgpr_cls_code')
        for side, word in (('high', '신고가'), ('low', '신저가')):
            value, at = _w52(row, prev, side, new[f'{side}_price'])
            new[f'w52_{side}'], new[f'w52_{side}_date'] = value, at
            was, now = row.get(f'w52_{side}_date') == row['base_date'], at == row['base_date']
            if was and not now and mark == word:
                mark = None
            elif now and not was:
                mark = word
        new['hgpr_cls'] = new['hgpr_cls_code'] = mark
    return {k: v for k, v in new.items() if v != row.get(k)}


def affected_days(calendar: list, day: str) -> list:
    """그날 종가로 수익률을 계산한 날들 — 그날과, 그날이 1주 · 1달 · 3달 · 1년 전(또는 대체일)인 날."""
    cal = sorted(calendar, reverse=True)
    i = cal.index(day)
    later = {cal[i - days - k] for days in PERIODS.values() for k in range(FALLBACK) if i - days - k >= 0}
    return [day] + sorted(later)


def merge_returns(row: dict, computed: dict, old_price: int = None) -> dict:
    """다시 계산한 수익률에서 지금 값과 다른 칸만.

    지난 날은 달력이 모자라 계산 못 하는 기간이 있다(보존 120일) → 있던 값을 지우지 않고, 그날 종가가 바뀐
    만큼만 옮긴다(old_price = 바꾸기 전 종가).
    """
    out = {}
    for period in PERIODS:
        col = f'{period}_return'
        old, new = row.get(col), (computed or {}).get(col)
        if new is None and old is not None and old_price and row.get('price'):
            new = round(((1 + old / 100) * row['price'] / old_price - 1) * 100, 2)
        if new is not None and new != old:
            out[col] = new
    return out


# ── 아래는 KIS · DB를 쓰는 부분 ─────────────────────────────────

def _fetch_bars(codes: list, first: str, last: str) -> dict:
    """{종목: {날짜: 일봉}} — 원주가(저장된 종가와 같은 기준). 못 받은 종목은 빠진다."""
    from managers import kis_auth, kis_rate_limiter
    kis_rate_limiter.max_calls = min(kis_rate_limiter.max_calls, RATE)

    def one(code):
        for wait in (1, 2, 4):
            body = kis_auth.kis_get('FHKST03010100', 'quotations/inquire-daily-itemchartprice', {
                'FID_COND_MRKT_DIV_CODE': 'J', 'FID_INPUT_ISCD': code, 'FID_INPUT_DATE_1': first.replace('-', ''),
                'FID_INPUT_DATE_2': last.replace('-', ''), 'FID_PERIOD_DIV_CODE': 'D', 'FID_ORG_ADJ_PRC': '1'},
                custtype='P')
            if body and body.get('rt_cd') == '0':
                return code, [b for b in body.get('output2') or [] if b.get('stck_bsop_date')]
            time.sleep(wait)
        return code, None

    with ThreadPoolExecutor(4) as pool:
        got = dict(pool.map(one, codes))
    missing = [c for c, b in got.items() if b is None]
    if missing:
        print(f'  ⚠️ 일봉을 못 받은 종목 {len(missing)}개: {missing[:10]}')
    iso = lambda d: f'{d[:4]}-{d[4:6]}-{d[6:]}'
    return {c: {iso(b['stck_bsop_date']): b for b in bars} for c, bars in got.items() if bars}


def _rows(sb, day: str, cols: str = '*') -> dict:
    from db_utils import fetch_all_pages
    return {r['stock_code']: r for r in
            fetch_all_pages(sb.table('market_data').select(cols).eq('base_date', day).order('stock_code'))}


def _write(sb, day: str, rows: dict, patches: dict, cols: tuple) -> int:
    """이미 있는 행만, cols 칸만 고친다. corp_name은 NOT NULL 검사 때문에 같이 보낸다(값은 그대로)."""
    from collect_utils import batch_upsert
    payload = [{'stock_code': c, 'base_date': day, 'corp_name': rows[c]['corp_name'],
                **{k: p.get(k, rows[c].get(k)) for k in cols}} for c, p in patches.items()]
    return batch_upsert(sb, 'market_data', payload, 'stock_code,base_date', chunk=200)


def _backup(name: str, data) -> str:
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'backups')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f'{name}_{datetime.datetime.now():%Y%m%d_%H%M%S}.json.gz')
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    return path


def _report(day: str, rows: dict, patches: dict):
    moved = sorted(abs(p['price'] / rows[c]['price'] - 1) * 100 for c, p in patches.items()
                   if p.get('price') and rows[c].get('price'))
    print(f'{day} — {len(rows)}행 중 고칠 행 {len(patches)}, 종가가 다른 행 {len(moved)}', end='')
    if moved:
        print(f' (평균 {sum(moved) / len(moved):.2f}% · 최대 {moved[-1]:.1f}% · 3% 넘게 {sum(m > 3 for m in moved)})')
    else:
        print()
    print('  칸별:', dict(Counter(k for p in patches.values() for k in p)))


def main(days: list, apply: bool, bars: dict = None):
    from db_client import get_supabase_client
    import collect_market

    sb = get_supabase_client()
    cal = sorted(r['base_date'] for r in sb.table('market_data').select('base_date').eq('stock_code', '005930')
                 .order('base_date', desc=True).limit(400).execute().data)
    today = datetime.date.today().isoformat()
    for day in days:
        if day not in cal or day >= today:
            raise SystemExit(f'{day}: 저장된 지난 거래일이 아닙니다')
    before, old_price = {}, {}
    for day in sorted(days):
        i = cal.index(day)
        rows, prev = _rows(sb, day), _rows(sb, cal[i - 1]) if i else {}
        got = bars or _fetch_bars(sorted(rows), cal[max(i - 1, 0)], day)
        patches = {}
        for c, row in rows.items():
            bar = got.get(c, {}).get(day)
            patch = patch_row(row, bar, got[c].get(cal[i - 1]) if i else None, prev.get(c)) if bar else {}
            if patch:
                patches[c] = patch
        _report(day, rows, patches)
        before[day], old_price[day] = rows, {c: r.get('price') for c, r in rows.items()}
        if apply and patches:
            print('  원래 행 백업:', _backup(f'market_data_close_{day}', list(rows.values())))
            print(f'  고침 {_write(sb, day, rows, patches, COLS)}행')

    targets = sorted({d for day in days for d in affected_days(cal, day)})
    print('수익률을 다시 계산할 날:', ', '.join(targets))
    if not apply:
        print('대조만 했습니다 — 고치려면 --apply')
        return
    cols = tuple(f'{p}_return' for p in PERIODS)
    saved = {}
    for day in targets:
        rows = _rows(sb, day, 'stock_code,corp_name,price,' + ','.join(cols))
        computed = {r['stock_code']: r for r in collect_market.compute_returns(sb, target_date=day)}
        patches = {c: p for c, r in rows.items()
                   if (p := merge_returns(r, computed.get(c), old_price.get(day, {}).get(c)))}
        saved[day] = [{k: rows[c][k] for k in ('stock_code',) + cols} for c in patches]
        if patches:
            path = _backup(f'market_data_returns_{day}', saved[day])
            print(f'  {day} 수익률 {_write(sb, day, rows, patches, cols)}행 고침 (백업 {path})')

    from collect_active_etf import Krx
    import collect_sio
    krx = Krx()
    krx.login()
    old = sb.table('sio_daily').select('*').in_('base_date', days).execute().data or []
    print('  SIO 백업:', _backup('sio_daily_close', old))
    for day in sorted(days):
        new = collect_sio.compute_day(sb, krx, day)
        if new:
            sb.table('sio_daily').upsert(new, on_conflict='base_date,grp').execute()
        was = {r['grp']: r['sio'] for r in old if r['base_date'] == day}
        print(f'  {day} SIO', ' · '.join(f"{r['grp']} {was.get(r['grp'])} → {r['sio']}" for r in new))


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if not args:
        raise SystemExit(__doc__)
    main(args, '--apply' in sys.argv)
