"""KIS ETF 구성종목 · '이 값이 어느 날 것인가' 가리기 — 액티브 ETF · ETF 좌수 · 업종 수급 34개가 함께 쓴다.

[구성종목] FHKST121600C0 — 지금 것만, 비중이 큰 30종목까지(이어받기 없음). 2026-12-24 KRX PDF와 견줘 ETF 30개의 수량
  778 / 778 같다. 응답 머리에는 종목 수(현금 한 줄 포함) · NAV · CU당 좌수 · 주식 전체 금액이 있어 30종목 밖의 합과 현금을 셈할 수 있다.

[날짜] KIS는 구성종목과 상장좌수에 날짜를 붙여 주지 않는다. 그래서 앞서 저장한 날과 견줘 정한다(belongs).
  · 그날 저녁에 받은 값이 앞날과 다르면 그날 값이다. 하나도 다르지 않으면 KIS가 아직 안 바꾼 것이므로 적지 않고 표시만 남긴다.
  · 다음 날 아침에 다시 받아 달라졌으면 그 표시가 있는 날의 값으로 적는다.
  · 저녁에 아예 못 받은 날은 비워 둔다. 다음 날 값일 수 있는 것을 그날로 적지 않는다.
  · 거래일이 하나 넘게 밀리면 실패로 알린다. 사람이 날짜를 확인하고 --force로 적는다.
  날마다 바뀌는지는 확인했다 — 액티브 ETF 30개 중 구성 수량이 바뀐 것이 2026-12-11 ~ 12-24 하루 9 ~ 16개.
"""
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

log = logging.getLogger(__name__)

TOP = 30             # KIS가 주는 구성종목 수의 위 끝
SNAP = 'market_snapshot'


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def parse_components(d: dict | None) -> dict | None:
    """응답 → {'n': 주식 수(전체), 'nav_cu': CU 하나의 순자산, 'total': 주식 전체 금액,
    'stocks': [{code, name, qty, price, amt}]} — 금액은 KIS 현재가로 잰 값(원)"""
    d = d or {}
    head = d.get('output1') or {}
    stocks = [{'code': (r.get('stck_shrn_iscd') or '').strip(), 'name': (r.get('hts_kor_isnm') or '').strip(),
               'qty': _f(r.get('etf_cu_unit_scrt_cnt')), 'price': _f(r.get('stck_prpr')), 'amt': _f(r.get('etf_cnfg_issu_avls'))}
              for r in d.get('output2') or [] if (r.get('stck_shrn_iscd') or '').strip()]
    if not stocks:
        return None
    n = int(_f(head.get('etf_cnfg_issu_cnt'))) - 1          # 현금 한 줄이 함께 세어진다
    return {'n': len(stocks) if len(stocks) < TOP else max(n, len(stocks)),
            'nav_cu': _f(head.get('nav')) * _f(head.get('etf_cu_unit_scrt_cnt')),
            'total': _f(head.get('etf_cnfg_issu_avls')) * 10_000, 'stocks': stocks}


def components(codes: list, tries: int = 3) -> dict:
    """{ETF 코드: parse_components 결과} — 못 받은 ETF는 빠진다."""
    from managers import kis_auth

    def one(code):
        for i in range(tries):
            try:
                got = parse_components(kis_auth.call_api(
                    tr_id='FHKST121600C0', path='../../etfetn/v1/quotations/inquire-component-stock-price', code=code,
                    extra_params={'FID_COND_SCR_DIV_CODE': '11216'}))
                if got:
                    return code, got
            except Exception as e:
                log.debug(f'[ETF 구성] {code}: {e}')
            time.sleep(0.5 * (i + 1))
        return code, None
    with ThreadPoolExecutor(3) as ex:
        out = {c: v for c, v in ex.map(one, codes) if v}
    miss = [c for c in codes if c not in out]
    if miss:
        log.warning(f"[ETF 구성] 받지 못한 ETF {len(miss)}개: {', '.join(miss)}")
    return out


def kst_today() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=9)).date()


def belongs(sb, key: str, day: str, same: bool, last: str | None = None, today: str | None = None) -> bool:
    """지금 받은 값을 day(마지막 거래일)의 값으로 적어도 되는가. same = 앞서 저장한 날(last)과 모두 같다.

    False면 적지 않고 다음 실행에 맡긴다. 거래일이 하나 넘게 밀리면 어느 날 값인지 알 수 없으므로 실패로 알린다."""
    today = today or kst_today().isoformat()
    kind = f'late_{key}'
    marks = [r['base_date'] for r in sb.table(SNAP).select('base_date').eq('kind', kind).lte('base_date', day)
             .order('base_date', desc=True).limit(10).execute().data or []]
    if [d for d in marks if (last or '') < d < day]:
        raise RuntimeError(f'[{key}] {last} 뒤로 KIS 값이 하루 넘게 밀려 {day} 값인지 가릴 수 없습니다')
    if today == day:
        if same:
            sb.table(SNAP).upsert({'kind': kind, 'base_date': day, 'payload': {'seen': datetime.now(timezone.utc).isoformat()}},
                                  on_conflict='kind,base_date').execute()
            log.info(f'[{key}] {day} KIS 값이 아직 앞날 그대로라 적지 않습니다 — 다시 받습니다')
        return not same
    if day not in marks:
        log.warning(f'[{key}] {day} 저녁에 받지 못해 그날 값을 가릴 수 없습니다 — 비워 둡니다')
        return False
    if same:
        log.warning(f'[{key}] {day} 값이 아직도 앞날 그대로입니다')
    return not same


def trading_days(sb, day: str, n: int) -> list:
    """day까지 거래일 n개(오름차순) — 늘 시세가 있는 삼성전자의 저장 날짜."""
    rows = (sb.table('market_data').select('base_date').eq('stock_code', '005930').lte('base_date', day)
            .order('base_date', desc=True).limit(n).execute().data or [])
    return sorted(r['base_date'] for r in rows)
