"""stock_momentum.py — 꾸준히 오른 종목(종목 변동성 조정 모멘텀 상위 20) → market_snapshot(kind='stock_mom')

[원본] 태린이아빠 회원 코랩 「한국 개별종목 상대강도」의 'Momentum (risk-adjusted)' 표
  · 매수 목록 셋(기관 금액 · 기관 시총 대비 · 외국인 금액, 각 150종목 — collect_leading.buy_lists)을 하나씩 따로 본다.
  · 최근 63 · 126 · 252거래일 창마다 하루 수익률의 평균 ÷ 표준편차(표본)를 구해 셋을 평균 → 큰 차례로 20종목.
  · 목록은 가장 최근 날 것 하나로 두고, 최근 10거래일을 날마다 다시 줄 세운다(원본 표 = 날짜 10줄 × 20칸).
  · 세 창의 표준편차가 모두 0보다 커야 한다. 상장한 지 252거래일이 안 된 종목은 빠진다 — 원본은 상장 전 종가가 0이라
    상장일 수익률이 무한대가 되어 저절로 빠진다. 멈춰 있던 날(종가 없음)은 그날 수익률만 뺀다.
[검산] 원본 자료 엑셀 셋(2026-09-28)을 넣으면 원본 코드의 표 600칸과 모두 같다.
[자료] 종가 = data/close_1y.json.gz(close_history — 수정 종가), 판정일은 그날 공식 종가로 바꿔 넣는다.
[함께 담는 것] 같은 매수 목록 셋에서 고르는 다른 표 넷(눌림 뒤 반등 · 정배열 · 한 주 변동 폭 · 짝 종목 괴리)은 stock_tables가 셈하고 같은 줄에 저장한다.
[돌리는 때] collect_leading.run 안에서 — 저녁 18:50 · 다음 날 아침(매수 목록이 새로 들어온 뒤). 같은 날짜는 덮어쓴다.
"""
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'stock_mom', 10
WINDOWS = (63, 126, 252)
LAST_DAYS, TOP = 10, 20


def _scores(px):
    """px: (252행 × 종목) 종가 배열, 빈칸 NaN → 종목별 점수(못 재면 NaN). px 첫 줄이 비면 상장 전으로 본다."""
    import numpy as np

    ret = px[1:] / px[:-1] - 1
    out = np.zeros(px.shape[1])
    for w in WINDOWS:
        r = ret[-(w - 1):]
        n = (~np.isnan(r)).sum(axis=0)
        mean = np.nansum(r, axis=0) / np.maximum(n, 1)
        sd = np.sqrt(np.nansum((r - mean) ** 2, axis=0) / np.maximum(n - 1, 1))
        out += np.where((n > 1) & (sd > 0), mean / np.where(sd > 0, sd, 1), np.nan)
    return out / len(WINDOWS)


def rank(closes: dict, days: list, last: int = LAST_DAYS) -> tuple:
    """closes {코드: {날짜: 종가}} · days 거래일(오름차순) → (날짜들, 날짜마다 상위 20 코드, 마지막 날 점수)"""
    import numpy as np

    n = max(WINDOWS)
    codes = [c for c, v in closes.items() if v]
    if len(days) < n or not codes:
        return [], [], []
    px = np.array([[closes[c].get(d) or np.nan for c in codes] for d in days], dtype=float)
    first = np.array([min(closes[c]) for c in codes])
    out_days, table, last_scores = [], [], []
    for end in range(max(n, len(days) - last + 1), len(days) + 1):
        s = _scores(px[end - n:end])
        s[first > days[end - n]] = np.nan                       # 창이 시작한 뒤에 상장
        order = [i for i in np.argsort(-s, kind='stable') if not np.isnan(s[i])][:TOP]
        out_days.append(days[end - 1])
        table.append([codes[i] for i in order])
        last_scores = [round(float(s[i]), 4) for i in order]
    return out_days, table, last_scores


def compute(lists: dict, hist, price_now: dict, kospi_days, target: str, rs: dict | None = None, vol: dict | None = None) -> dict | None:
    """lists {'c'·'a'·'f': [코드 …]} 하루치 · hist CloseHistory · kospi_days 거래일('YYYYMMDD')
    rs {코드: 상대강도 0~100} · vol {코드: 한 주 변동 폭 %} — 같은 목록 안의 다른 표(stock_tables)에 쓴다"""
    from stock_tables import compute as tables

    t = target.replace('-', '')
    start = Counter(min(v) for c in hist.codes() if (v := hist.get(c))).most_common(1)
    if not start:
        return None
    days = sorted(d for d in kospi_days if start[0][0] <= d <= t)       # 종가를 들고 있는 날부터만
    top, score, asof, px = {}, {}, [], {}
    for k, codes in lists.items():
        closes = {}
        for c in codes:
            v = {d: p for d, p in (hist.get(c) or {}).items() if d <= t}
            if v and price_now.get(c):
                v[t] = price_now[c]
            closes[c] = v
        px[k] = closes
        asof, top[k], score[k] = rank(closes, days)
    if not asof or asof[-1] != t:
        return None
    return {'date': target, 'days': [f'{d[:4]}-{d[4:6]}-{d[6:]}' for d in asof], 'top': top, 'score': score,
            'span': len(days), **tables(lists, px, days, rs or {}, vol or {})}


def save(sb, payload: dict, list_date: str):
    from db_utils import prune_snapshot

    p = {**payload, 'list_date': list_date}
    sb.table(TABLE).upsert({'kind': KIND, 'base_date': p['date'], 'payload': p,
                            'updated_at': datetime.now(timezone.utc).isoformat()}, on_conflict='kind,base_date').execute()
    prune_snapshot(sb, TABLE, KIND, (date.fromisoformat(p['date']) - timedelta(days=KEEP_DAYS)).isoformat())


def run(sb, lists: dict, hist, price_now: dict, kospi_days, target: str, dry: bool = False, rs: dict | None = None,
        vol: dict | None = None) -> dict | None:
    """lists = collect_leading.buy_lists_by_day({날짜: 목록 셋}) — 가장 최근 날 것만 쓴다."""
    if not lists:
        return None
    d = max(lists)
    p = compute(lists[d], hist, price_now, kospi_days, target, rs, vol)
    if not p:
        log.warning(f'[꾸준히 오른 종목] {target} 종가 이력이 모자라 건너뜁니다')
        return None
    if not dry:
        save(sb, p, d)
    log.info(f"[꾸준히 오른 종목] {'dry-run ' if dry else ''}{target} · 목록 {d} · {len(p['days'])}일 · "
             + ' / '.join(f"{k} 꾸준히 {len(p['top'][k][-1])} · 눌림 {len(p['pull'][k])} · 정배열 {sum(1 for r in p['align'][k] if r[1])}"
                          f" · 변동 {len(p['vol'][k])} · 짝 {len(p['pair'][k])}" for k in p['top']))
    return {**p, 'list_date': d}
