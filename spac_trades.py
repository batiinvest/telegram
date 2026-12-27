"""스팩 거래대금 — 업종 거래대금(leading_sectors.tv_* · buy3_*)에만 더한다.

[왜] 원본 「업종비중」 시트의 업종 거래대금은 스팩을 센다. 2026-09-28 원본의 창업투자 5일 평균은 3,310억인데 우리는 725억이었고,
  차이 2,584억이 그 무렵 상장한 스팩의 몫이었다. 그 탓에 원본에서 거래가 줄어든 업종 4위인 '다각화된 금융'이 우리 표에는 없었다.
  원본의 종목 목록(매수 상위 50 · 거래대금 상위 100)에는 스팩이 없다 → 종목 조건(lead_flags)에는 넣지 않는다.

[무엇을] 스팩은 사업도 재무도 없어 우리 종목 명단(companies.active)에서 뺀다. 그래서 market_data에 행이 없다.
  종목 마스터에서 지금 상장된 스팩을 찾아 KIS로 일봉(거래대금)과 투자자별 매수대금을 읽는다(약 70종목, DB에 쓰지 않음).
  업종은 WICS 창업투자(G403020) — collect_wics가 스팩에 붙인 값과 같다.
"""
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

log = logging.getLogger(__name__)

MID = 'G4030'       # 다각화된금융(창업투자 G403020의 중분류)
WORKERS = 4


def spac_codes(active: set) -> dict:
    """지금 상장된 스팩 → {코드: 이름}. active = 우리 명단의 종목(이름에 '스팩'이 든 보통 회사, 예: 아인스팩씨엔에스)은 뺀다."""
    import io
    import zipfile

    import requests
    from collect_listed_companies import _KIS_CODE_RE, _KIS_MASTER, _KIS_TAIL, _is_spac
    out = {}
    for market, url in _KIS_MASTER.items():
        r = requests.get(url, timeout=20)
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            text = zf.read(zf.namelist()[0]).decode('cp949', errors='replace')
        tail = _KIS_TAIL[market]
        for row in text.splitlines():
            if len(row) <= tail:
                continue
            code, name = row[:9].strip(), row[21:-tail].strip()
            if row[-tail:][:2] == 'ST' and _KIS_CODE_RE.match(code) and _is_spac(name) and code not in active:
                out[code] = name
    return out


def build_rows(code: str, chart: list, buys: dict, days: set) -> list:
    """일봉 + 투자자별 매수대금 → sector_interest가 읽는 행. days = 우리 자료에 있는 거래일(그 밖의 날은 버린다)."""
    from collect_flow_empty import BUY_COLS
    from fill_new_listings import _num
    out = []
    for r in chart:
        b = (r.get('stck_bsop_date') or '').strip()
        d = f'{b[:4]}-{b[4:6]}-{b[6:]}'
        tv = _num(r.get('acml_tr_pbmn'))
        if len(b) != 8 or d not in days or not tv:
            continue
        f = buys.get(d) or {}
        out.append({'stock_code': code, 'base_date': d, 'trading_value': tv,
                    **{k: _num(f.get(src)) for k, src in BUY_COLS.items()}})
    return out


def load(active: set, days: set) -> list:
    """상장된 스팩 전부의 최근 거래 행. 몇 종목이 실패해도 나머지는 돌려준다(실패 수는 로그)."""
    from collect_flow_empty import _fetch_daily_raw
    from fill_new_listings import fetch_chart
    names = spac_codes(active)
    if not names or not days:
        return []
    start, end = min(days), max(days)
    # 투자자별 매수대금은 오늘 날짜로 물으면 거절된다 — 어제까지
    ymd = min(end, (date.today() - timedelta(days=1)).isoformat()).replace('-', '')

    def one(code):
        for wait in (0.5, 1.0, None):
            try:
                chart = fetch_chart(code, start, end)
                return build_rows(code, chart, _fetch_daily_raw(code, ymd) if chart else {}, days)
            except Exception as e:
                if wait is None:
                    log.debug(f'[스팩] {code} 실패: {e}')
                    return None
                time.sleep(wait)
    t0, rows, failed = time.time(), [], 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for part in ex.map(one, names):
            if part is None:
                failed += 1
            else:
                rows += part
    (log.warning if failed else log.info)(
        f'[스팩] {len(names)}종목 거래대금 {len(rows)}행 {time.time() - t0:.0f}초'
        + (f' · 실패 {failed}종목 — 다각화된금융 거래대금이 그만큼 적습니다' if failed else ''))
    return rows
