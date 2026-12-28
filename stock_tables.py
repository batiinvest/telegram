"""stock_tables.py — 매수 상위 150종목 안에서 고르는 표 넷 → market_snapshot(kind='stock_mom')의 pull · align · vol · pair

[원본] 태린이아빠 회원 코랩 「한국 개별종목 상대강도」(꾸준히 오른 종목은 stock_momentum). 매수 목록 셋을 하나씩 따로 본다.
  pull  눌림 뒤 반등(Pullback Rebound Top30) — 상대강도 65 이상 중 한 주 변동 폭 상위 5%를 빼고 점수 큰 차례 30개
        점수 = 45% 상대강도 + 20% 눌림(20일 고점에서 10% 내린 곳이 만점) + 15% RSI14(55보다 낮을수록)
             + 15% 60일선 거리(+2%가 만점) + 5% 한 주 변동 폭(좁을수록)
  align 정배열 — 완전: 현재가 > 20 > 65 > 130 > 260일선 / 이평: 20 > 65 > 130 > 260일선. 이어진 거래일 수, 같으면 간격 합이 큰 차례
  vol   한 주 변동 폭 상위 30(Top30_WeeklyVol_1W) — 이번 주 (고가 − 저가) ÷ 종가
  pair  짝 종목 괴리(Pair Divergence) — 1년 하루 수익률이 가장 닮은 종목(상관 0.6 이상)과의 가격 차이가
        60일 평균에서 표준편차 2배 넘게 벌어진 것 30개. 한쪽이 싸진 것(z < 0)인지 비싸진 것인지
[원본과 다르게 둔 것]
  · 한 주 변동 폭: 원본 엑셀은 고가 · 저가 시트와 종가 시트의 종목 차례가 달라 남의 종가로 나눈 칸이 많다(SK하이닉스 0.9%, 삼성전자 71%).
    식은 그대로 두고 자기 종가로 나눈다. 종목 이름으로 다시 맞춘 원본 원자료와는 104종목 모두 같다(2026-09-18).
[상장한 지 얼마 안 된 종목] 원본 종가표는 상장 전을 빈칸이 아니라 0으로 둔다. 그래서 이동평균이 낮게 나와 갓 상장한 종목도 정배열에 들고,
  눌림은 65일이 안 돼도 셈한다. 원본 그대로 0을 넣는다(2026-12-28 사용자 결정 — 그전에는 빈칸으로 두어 뺐다). 짝은 0을 빼고 셈하므로 같다.
[자료] 종가 close_history, 한 주 고가 · 저가는 market_data(정규장), 상대강도 collect_leading.stock_rs
"""
WIN_PAIR, WIN_Z, CORR_MIN, Z_ENTRY = 252, 60, 0.60, 2.0
RS_CUT, PULL_MAX, PULL_CENTER, RSI_SOFT, VOL_Q = 65.0, 30.0, 10.0, 55.0, 0.95
MAS = (20, 65, 130, 260)       # 4 · 13 · 26 · 52주
TOP = 30


def frame(closes: dict, days: list):
    """{코드: {날짜: 종가}} → 날짜 × 종목 표. 멈춰 있던 날은 앞 종가를 잇고, 상장 전은 0(원본 종가표와 같게)."""
    import pandas as pd

    return pd.DataFrame({c: pd.Series(v, dtype=float) for c, v in closes.items() if v}).reindex(days).ffill().fillna(0.0)


def week_range(rows: list, target: str, adjusted=None) -> dict:
    """market_data 행(base_date · price · high_price · low_price) → {코드: 이번 주 (고가 − 저가) ÷ 종가 %}. 이번 주 = 판정일이 든 월~금.

    adjusted(코드) → {YYYYMMDD: 수정종가}. 주중에 액면분할 · 증자가 있으면 그 앞 날의 고가 · 저가를 같은 비율로 맞춘다."""
    from datetime import date, timedelta

    d = date.fromisoformat(target)
    mon, hi, lo, px = (d - timedelta(days=d.weekday())).isoformat(), {}, {}, {}
    for r in rows:
        c, h, l = r['stock_code'], r.get('high_price'), r.get('low_price')
        if not mon <= r['base_date'] <= target:
            continue
        if h and l and adjusted and r.get('price') and r['base_date'] < target:
            k = ((adjusted(c) or {}).get(r['base_date'].replace('-', '')) or r['price']) / r['price']
            if abs(k - 1) > 0.02:
                h, l = h * k, l * k
        if h and l:                                             # 거래가 없던 날은 고가 · 저가가 비어 있다
            hi[c], lo[c] = max(h, hi.get(c, h)), min(l, lo.get(c, l))
        if r['base_date'] == target and r.get('price'):
            px[c] = r['price']
    return {c: round((hi[c] - lo[c]) / px[c] * 100, 4) for c in hi if px.get(c)}


def top_range(codes: list, vol: dict) -> list:
    v = [(c, vol[c]) for c in sorted(codes) if vol.get(c) is not None]
    return [[c, round(x, 2)] for c, x in sorted(v, key=lambda t: -t[1])[:TOP]]


def _rsi(s, period: int = 14):
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    return 100 - (100 / (1 + up / dn))


def pullback(px, rs: dict, vol: dict) -> list:
    """[[코드, 점수, 20일 고점에서 내린 %, 60일선과의 거리 %, RSI14, 상대강도] …] 점수 큰 차례"""
    import numpy as np
    import pandas as pd

    rows = []
    for c in sorted((c for c in px.columns if (rs.get(c) or 0) >= RS_CUT), key=lambda c: -rs[c]):
        s = px[c].dropna()
        if len(s) < 65:
            continue
        last, hh = float(s.iloc[-1]), float(s.tail(20).max())
        rows.append((c, (hh - last) / hh * 100, (last / float(s.tail(60).mean()) - 1) * 100, float(_rsi(s).iloc[-1]),
                     vol.get(c, np.nan), float(rs[c])))
    if not rows:
        return []
    d = pd.DataFrame(rows, columns=['c', 'pb', 'd60', 'rsi', 'vol', 'rs'])
    if d.vol.notna().sum() >= 10:                               # 한 주 변동 폭 상위 5%는 뺀다
        d = d[d.vol.isna() | (d.vol <= float(d.vol.quantile(VOL_Q)))].copy()
    lo, hi = d.vol.min(), d.vol.max()
    v = (1 - (d.vol - lo) / (hi - lo)).fillna(0.5) if hi > lo else 0.5
    d['score'] = 100 * (0.45 * (d.rs / 100).clip(0, 1)
                        + 0.20 * (1 - (d.pb.clip(0, PULL_MAX) - PULL_CENTER).abs() / PULL_CENTER).clip(lower=0)
                        + 0.15 * ((RSI_SOFT - d.rsi.clip(0, 100)) / RSI_SOFT).clip(0, 1)
                        + 0.15 * (1 - (d.d60 - 2).abs() / 8).clip(lower=0)
                        + 0.05 * v)
    d = d.sort_values('score', ascending=False).head(TOP)
    return [[r.c, round(r.score, 2), round(r.pb, 2), round(r.d60, 2), round(r.rsi, 1), round(r.rs, 1)] for r in d.itertuples()]


def alignment(px) -> list:
    """[[코드, 완전 정배열 이어진 거래일, 이평 정배열 이어진 거래일, 간격 합 %] …] — 이평 정배열이라도 맞는 종목만.
    차례는 원본처럼 완전 정배열 일수 → 간격 합(이평만 맞는 것은 뒤에서 이평 일수 → 간격 합)."""
    ma = [px.rolling(n, min_periods=n).mean() for n in MAS]
    ok_ma = (ma[0] > ma[1]) & (ma[1] > ma[2]) & (ma[2] > ma[3])
    ok = ok_ma & (px > ma[0])
    out = []
    for c in px.columns:
        if not bool(ok_ma[c].iloc[-1]):
            continue
        run = [int(m[c].iloc[::-1].cummin().sum()) for m in (ok, ok_ma)]
        a = [float(px[c].iloc[-1]), *(float(m[c].iloc[-1]) for m in ma)]
        out.append([c, *run, round(sum((x / y - 1) * 100 for x, y in zip(a, a[1:])), 2)])
    full = sorted((r for r in out if r[1]), key=lambda r: (-r[1], -r[3]))
    return full + sorted((r for r in out if not r[1]), key=lambda r: (-r[2], -r[3]))


def pairs(px) -> list:
    """[[종목, 짝, 상관, z] …] |z| 큰 차례. z < 0 = 종목이 짝보다 평소보다 싸짐"""
    import numpy as np
    import pandas as pd

    lg = np.log(px.where(px > 0).tail(WIN_PAIR + 5))
    ret = lg.diff().dropna(how='all')
    corr = ret.corr(min_periods=int(min(len(ret), WIN_PAIR) * 0.6))
    out = []
    for a in corr.columns:
        s = corr[a].drop(index=a).dropna()
        if s.empty or float(s.max()) < CORR_MIN:
            continue
        b = s.idxmax()
        w = (lg[a] - lg[b]).dropna()
        if len(w) < 36:
            continue
        sd = float(w.tail(WIN_Z).std(ddof=1))
        z = (float(w.iloc[-1]) - float(w.tail(WIN_Z).mean())) / sd if sd > 0 else 0
        if abs(z) >= Z_ENTRY:
            out.append([a, b, round(float(s.max()), 3), round(z, 2)])
    d = pd.DataFrame(out, columns=['a', 'b', 'corr', 'z'])
    d['abs'] = d.z.abs()
    return [[r.a, r.b, r.corr, r.z] for r in d.sort_values(['abs', 'corr'], ascending=False).head(TOP).itertuples()]


def compute(lists: dict, closes: dict, days: list, rs: dict, vol: dict) -> dict:
    """lists {목록: [코드 …]} · closes {목록: {코드: {날짜: 종가}}} → {'pull'·'align'·'vol'·'pair': {목록: 표}}"""
    out = {k: {} for k in ('pull', 'align', 'vol', 'pair')}
    for k, codes in lists.items():
        px = frame(closes[k], days)
        out['pull'][k], out['align'][k] = pullback(px, rs, vol), alignment(px)
        out['vol'][k], out['pair'][k] = top_range(codes, vol), pairs(px)
    return out
