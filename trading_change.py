"""trading_change.py — 종목별 거래대금 변화 → market_snapshot(kind='stock_tv')

[원본] 태린이아빠 「외국인기관수급오실레이터 (700)」의 '거래비중' 시트 — 시가총액 상위 700종목, 네 칸. 첫 칸이 큰 차례
  ① 거래대금 오늘 − 5거래일 평균(오늘 포함)   ② 거래대금 오늘 − 20거래일 평균(오늘 포함)
  ③ 연기금 · 사모 · 투신이 산 금액, 하루치('1일 유동성 투여') — 판정일이 아니라 그 전 거래일 것
  ④ ③ − 다섯 거래일 평균. 원본 식은 세 투자자 × 5일 = 15칸의 평균을 뺀다(하루 합의 평균보다 3분의 1). 그대로 옮겼다
[재료] 오늘 거래대금은 장 마감 값, 지난 날은 확정값(collect_flow_empty.sync_buy). 거래가 멈춘 날은 0으로 센다(원본과 같음)
[검산] 2026-09-28 원본에 저장된 숫자 — 우리 자료에 있는 종목 전부 네 칸이 같다(tests/test_original_answers.py)
[원본과 다른 점] 원본의 700종목은 예전에 뽑아 둔 명단이라 상장폐지된 종목이 섞여 있다(09-28 상위 700과 겹치는 것 572). 우리는 날마다 새로 고른다.
  상장한 지 5거래일이 안 된 종목은 견줄 평균이 없어 빠지고, 20거래일이 안 되면 ②만 빈칸이다. 원본에는 이런 종목이 없어 견줄 수 없었다.
[돌리는 때] collect_leading.run 안에서 — 저녁 18:50 · 다음 날 아침. 같은 날짜는 덮어쓴다.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'stock_tv', 10
CAP_TOP = 700
BUYERS = ('pef_buy_amt', 'trust_buy_amt', 'pension_buy_amt')      # 백만원


def compute(rows: list, target: str, top: int = CAP_TOP) -> dict | None:
    """market_data 행 → {'date', 'buy_date', 'rows': [[코드, ①, ②, ③, ④, 등락률 %] …]} — 금액은 억원, ① 큰 차례"""
    rows = [r for r in rows if r['base_date'] <= target]
    days = sorted({r['base_date'] for r in rows})[-20:]
    if len(days) < 20 or days[-1] != target:
        return None
    tv, buy, caps, chg, filled = defaultdict(dict), defaultdict(dict), {}, {}, defaultdict(int)
    for r in rows:
        c, d = r['stock_code'], r['base_date']
        if d < days[0]:
            continue
        tv[c][d] = (r.get('trading_value') or 0) / 1e8
        v = [r.get(k) for k in BUYERS]
        if any(x is not None for x in v):
            buy[c][d] = sum(x or 0 for x in v) / 100
            filled[d] += 1
        if d == target:
            caps[c], chg[c] = r.get('market_cap') or 0, r.get('price_change_rate')
    # 매수대금은 판정일 앞 거래일까지만 — 원본이 그날 저녁에 하루 전 것을 쓴다. 거의 모든 종목에 채워진 날만
    full = max(filled.values(), default=0) * 0.9
    buy_days = [d for d in days[:-1] if filled[d] >= full > 0][-5:]
    out = []
    for c in sorted(caps, key=lambda c: (-caps[c], c))[:top]:
        t = tv[c]
        if any(d not in t for d in days[-5:]):
            continue
        now = t[target]
        d5 = now - sum(t[d] for d in days[-5:]) / 5
        d20 = now - sum(t.values()) / 20 if len(t) == 20 else None
        b = b5 = None
        if len(buy_days) == 5:
            b = buy[c].get(buy_days[-1], 0)
            b5 = b - sum(buy[c].get(d, 0) for d in buy_days) / (5 * len(BUYERS))
        out.append([c, *(None if v is None else round(v, 2) for v in (d5, d20, b, b5, chg[c]))])
    out.sort(key=lambda r: (-r[1], r[0]))
    return {'date': target, 'buy_date': buy_days[-1] if len(buy_days) == 5 else None, 'rows': out}


def run(sb, rows: list, target: str, dry: bool = False) -> dict | None:
    p = compute(rows, target)
    if not p:
        log.warning(f'[거래대금 변화] {target} 거래일이 20일이 안 돼 건너뜁니다')
        return None
    if not dry:
        from db_utils import prune_snapshot
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': target, 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (date.fromisoformat(target) - timedelta(days=KEEP_DAYS)).isoformat())
    log.info(f"[거래대금 변화] {'dry-run ' if dry else ''}{target} · {len(p['rows'])}종목 · 산 금액 {p['buy_date']} · "
             f"맨 위 {', '.join(r[0] for r in p['rows'][:3])}")
    return p
