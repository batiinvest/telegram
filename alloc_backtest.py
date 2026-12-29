"""자산배분 전략의 지난 성과 — 원본 '테스트' 코드가 내는 표 · 연평균 성장률 · 최대 낙폭을 그대로 낸다(collect_alloc.py가 부른다)

🔴 이상해 보여도 고치지 말 것(12-29 사용자: "원본처럼 바꾸기" · "마음대로 하지말고 원본하고 항상 똑같이해"). 원본 코드가 이렇다:
  · 가속 듀얼 · 변형 듀얼 · 복합(2배)은 고른 **그달**의 수익을 성과로 적는다(same=True). 나머지는 고른 다음 달 수익이다.
  · 복합(2배)은 늘 담는 것 가운데 SPY · GLD · PDBC(25%)를 받지 않아 그 몫의 수익이 0으로 들어간다.
  · 방어인 달에 견주는 현금(BIL · 단기자금) 값은 그달 것이 아니라 **마지막 날** 것이다. 한국 넷은 달이 아니라 날(1 · 3 · 6 · 12일)로 잰다.
  · 복합(3배) · IRP의 테스트 코드는 추천 코드와 다르다 — 날이 아니라 달로 재고, 3배는 UST 대신 IEF, IRP는 환헤지 안 한 S&P500(360750)과 방어 둘.
  · 많이 오른 두 종목은 지금 지수에 든 종목으로 10년을 되짚고, 점수를 한 달 늦춰 쓴다. 이때만 QQQ의 5일 평균도 본다.
  · 연수 = 첫 줄 날짜 ~ 마지막 줄 날짜(24달이면 23달). 두 종목만 줄 수 ÷ 12.
줄 = [날짜, 담은 것, 월 수익 %, TIP 모멘텀 %(HAA 둘만)] — 오래된 달부터. 담은 것 = 티커 목록이거나 [티커, 비중] 목록(원본이 비중을 찍는 전략만).
마지막 줄은 아직 끝나지 않은 이번 달이다(원본도 돌린 날까지의 값으로 적는다).
"""
from datetime import datetime

SPAN = {'haa': 10, 'mix2': 10, 'mix3': 10, 'haa_kr': 3, 'dual': 3, 'dual_kr': 3, 'mix_kr': 3, 'irp': 3}      # 받는 햇수. srs · acc는 전부 받아 마지막 36줄
SAME = {'acc', 'dual', 'mix2', 'acc_kr', 'dual_kr'}
MIX3 = ['SPXL', 'TQQQ', 'UWM', 'EFO', 'EET', 'DRN', 'PDBC', 'IEF', 'TMF', 'TIP', 'BIL', 'HYG', 'LQD', 'EMB', 'BNDX', 'BWX', 'GLD', 'QYLD', 'QQQ']
MIX3_SAFE = ['BIL', 'TMF', 'HYG', 'LQD', 'IEF', 'EMB', 'TIP', 'BNDX', 'BWX', 'GLD']
SP_KR = '360750.KS'
IRP = ['133690.KS', SP_KR, '458730.KS', '101280.KS', '251350.KS', '474800.KS', '182480.KS', '229200.KS', '069500.KS']
IRP_FIX = {SP_KR: 10, '133690.KS': 10, '411060.KS': 5, '474800.KS': 5}


def _mom(d, pad=True):
    import pandas as pd
    f = d.ffill() if pad else d
    return pd.concat([f / f.shift(n) - 1 for n in (1, 3, 6, 12)], keys=range(4)).groupby(level=1).mean()


def _chg(d):
    f = d.ffill()
    return f / f.shift(1) - 1


def _since(px, years):
    import pandas as pd
    if not years:
        return px
    return px.loc[px.index[-1] + pd.Timedelta(days=1) - pd.DateOffset(years=years):]


def stats(rows: list) -> dict:
    """연평균 성장률 · 최대 낙폭(%) — 원본처럼 소수 둘째 자리로 반올림한 월 수익을 곱한다."""
    c, peak, dd = 1.0, 0.0, 0.0
    for r in rows:
        if r[2] is None:
            continue
        c *= 1 + r[2] / 100
        peak = max(peak, c)                                                     # 첫 줄 끝이 첫 꼭대기다(원본 cummax)
        dd = min(dd, c / peak - 1)
    d0, d1 = (datetime.strptime(rows[i][0], '%Y-%m-%d') for i in (0, -1))
    years = (d1 - d0).days / 365.25
    return {'cagr': round((c ** (1 / years) - 1) * 100, 2) if years else None, 'mdd': round(dd * 100, 2)}


def _pack(rows, sid) -> dict:
    return {'rows': rows, 'same': sid in SAME, **stats(rows)}


def _day(d) -> str:
    return d.strftime('%Y-%m-%d')


def _ret(chg, w: dict):
    """비중(%) × 그 줄의 수익. 원본 시세에 없는 종목은 빠진다(0)."""
    r = float(sum(chg[t] * v / 100 for t, v in w.items() if t in chg.index))
    return round(r * 100, 2) if r == r else None                                # 값이 없는 종목이 끼면 원본도 빈칸(nan)


def _after(px, sid, pick, tip=False, pad=True):
    """달 끝에 골라 다음 달 끝까지 — pick(그달 모멘텀 줄) → {티커: 비중 %}, 보여 줄 것"""
    m = px.resample('ME').last()
    M, C, rows = _mom(m, pad), _chg(m), []
    for i in range(12, len(m) - 1):
        w, show = pick(M.iloc[i])
        rows.append([_day(m.index[i + 1]), show, _ret(C.iloc[i + 1], w)] + ([round(float(M['TIP'].iloc[i]) * 100, 2)] if tip else []))
    return _pack(rows, sid)


def _safe(row, names, n, floor, cash):
    s = row[names].nlargest(n)
    return [t for t in s.index if s[t] > floor] or [cash]


def _safe_kr(row, names, n, floor, cash):
    got = _safe(row, names, n, floor, cash)
    return (got if cash in got else got + [cash])[:n]


def _even(names):
    return {t: 100 / len(names) for t in names}, list(names)


def _mixed(fix, names, share):
    w = dict(fix)
    for t in names:
        w[t] = w.get(t, 0) + share / len(names)
    return w


def _show(w):
    return [[t, round(float(v), 2)] for t, v in w.items()]


def haa(px, names, safe):
    d = _since(px[names], SPAN['haa']).dropna(how='all')
    cash = _mom(d[['BIL']].resample('ME').last())['BIL'].iloc[-1]
    return _after(d, 'haa', lambda r: _even(r.nlargest(4).index if r['TIP'] > 0 else _safe(r, safe, 3, cash, 'BIL')), tip=True)


def mix3(px, fix):
    d = _since(px[MIX3], SPAN['mix3']).dropna(how='all')
    cash = _mom(d[['BIL']].resample('ME').last())['BIL'].iloc[-1]

    def pick(r):
        w = _mixed(fix, r.nlargest(4).index if r['QQQ'] > 0 and r['TIP'] > 0 else _safe(r, MIX3_SAFE, 3, cash, 'BIL'), 80)
        return w, _show(w)
    return _after(d, 'mix3', pick)


def mix2(px, names, safe, fix):
    m = _since(px[names], SPAN['mix2']).dropna(how='all').resample('ME').last()
    M, C, rows = _mom(m), _chg(m), []
    cash = M['BIL'].iloc[-1]
    for i in range(12, len(m)):
        r = M.iloc[i]
        w = _mixed(fix, r.nlargest(4).index if r['TIP'] > 0 else _safe(r, safe, 3, cash, 'BIL'), 60)
        rows.append([_day(m.index[i]), _show(dict(sorted(w.items(), key=lambda x: x[1], reverse=True))), _ret(C.iloc[i], w)])
    return _pack(rows, 'mix2')


def _month_rows(px, years):
    d = _since(px, years).dropna()
    return d.groupby([d.index.year, d.index.month]).tail(1)


def srs(px, names):
    m = _month_rows(px[names + ['SPY']], None)
    C, rows = _chg(m), []
    for i in range(max(12, len(m) - 37), len(m) - 1):
        if m['SPY'].iloc[i] > m['SPY'].iloc[i - 10:i].mean():
            s = {t: sum(m[t].iloc[i] / m[t].iloc[i - n] - 1 for n in (1, 3, 6, 9, 12)) / 5 for t in names}
            w = {t: 100 / 3 for t in sorted(s, key=s.get, reverse=True)[:3]}
        else:
            w = {}
        rows.append([_day(m.index[i + 1]), list(w) or ['CASH'], _ret(C.iloc[i + 1], w)])
    return _pack(rows, 'srs')


def acc(px, sid, agg, safe):
    m = _month_rows(px[agg + safe], None)
    C, rows = _chg(m), []
    for i in range(max(6, len(m) - 36), len(m)):
        s = {t: sum(m[t].iloc[i] / m[t].iloc[i - n] - 1 for n in (1, 3, 6)) / 3 for t in agg}
        best = max(s, key=s.get)
        if not s[best] > 0:
            best = max(safe, key=lambda t: C[t].iloc[i])
        rows.append([_day(m.index[i]), [best], _ret(C.iloc[i], {best: 100})])
    return _pack(rows, sid)


def dual(px, sid, agg, safe, cash):
    m = _month_rows(px[list(dict.fromkeys(agg + safe + [cash]))], SPAN[sid])
    C, rows = _chg(m), []
    for i in range(max(12, len(m) - 36), len(m)):
        r12 = m[agg].iloc[i] / m[agg].iloc[i - 12] - 1
        if r12[agg[0]] < 0:
            r6, w = m.iloc[i] / m.iloc[i - 6] - 1, {}
            for t, v in r6[safe].nlargest(3).items():
                t = cash if v <= r6[cash] else t
                w[t] = w.get(t, 0) + 100 / 3
        else:
            w = {r12.nlargest(1).index[0]: 100}
        rows.append([_day(m.index[i]), list(w), _ret(C.iloc[i], w)])
    return _pack(rows, sid)


def haa_kr(px, names, safe, cash):
    d = _since(px[names + safe + ['TIP']], SPAN['haa_kr']).dropna(how='all')
    floor = _mom(d[[cash]], pad=False)[cash].iloc[-1]
    return _after(d, 'haa_kr', lambda r: _even(r.nlargest(4).index if r['TIP'] > 0 else _safe_kr(r, safe, 2, floor, cash)), tip=True, pad=False)


def fixed_kr(px, sid, names, safe, fix, cash, whole, canary=('TIP',)):
    """한국 복합 · IRP — 늘 담는 것 + 65%, 비중은 정수로 맞춘다"""
    d = _since(px[list(dict.fromkeys(names + safe + list(fix) + list(canary)))], SPAN[sid]).dropna(how='all')
    floor = _mom(d[[cash]])[cash].iloc[-1]

    def pick(r):
        w = whole(_mixed(fix, r[names].nlargest(4).index if all(r[t] > 0 for t in canary) else _safe_kr(r, safe, 2, floor, cash), 65))
        return w, _show(w)
    return _after(d, sid, pick)


# ── 많이 오른 두 종목 ───────────────────────────────────────────────────────
TOP2_ETF = ['QQQ', 'SPY', 'PSQ', 'IAU', 'BIL', 'SPMO']


def top2(etf, stocks) -> dict:
    """etf: ETF 여섯의 일별 종가 10년 · stocks: 종목의 달 끝 종가 10년(날의 80%가 안 되는 종목은 뺀 것). 둘 다 배당을 반영하지 않은 종가"""
    import pandas as pd
    m = pd.concat([stocks, etf.resample('ME').last()], axis=1)

    def ok(t, spans):
        s = etf[t]
        last = s.resample('ME').last()
        return pd.concat([last > s.rolling(n).mean().resample('ME').last() for n in spans], axis=1).any(axis=1)
    q, sp = ok('QQQ', (5, 10, 20)), ok('SPMO', (10, 20))
    f = stocks.ffill()
    score = ((f / f.shift(12) - 1) * 4 + (f / f.shift(6) - 1) * 3 + (f / f.shift(3) - 1) * 2).shift(1).reindex(m.index)
    rows = []
    for i in range(len(m) - 1):
        s = score.iloc[i].dropna().sort_values(ascending=False)
        if len(s) < 2:
            continue
        a, b = s.index[:2]
        d = m.index[i]
        if q[d]:
            w = {a: 35, b: 35, 'SPY': 10, 'IAU': 10, 'BIL': 10} if sp[d] else {'QQQ': 70, 'SPY': 10, 'IAU': 10, 'BIL': 10}
        else:
            w = {'PSQ': 50, 'IAU': 10, 'BIL': 10, a: 15, b: 15}
        r = sum((m[t].iloc[i + 1] / m[t].iloc[i] - 1) * v / 100 for t, v in w.items())
        if r == r:
            rows.append([d.strftime('%Y-%m'), list(w), float(r), m.index[i + 1]])
    cum = pd.Series([r[2] + 1 for r in rows], index=[r[3] for r in rows]).cumprod()
    spy = (1 + _chg(m[['SPY']])['SPY'].dropna()).cumprod().loc[cum.index[0]:]
    line = cum.reindex(spy.index, method='ffill')
    return {'rows': [[r[0], r[1], round(r[2] * 100, 2)] for r in rows[-12:]], 'same': False,
            'cagr': round(float(cum.iloc[-1] ** (12 / len(cum)) - 1) * 100, 2), 'mdd': round(float((cum / cum.cummax() - 1).min()) * 100, 2),
            'line': {'m': [d.strftime('%Y-%m') for d in spy.index], 'v': [round(float(v), 3) for v in line], 'spy': [round(float(v), 3) for v in spy / spy.iloc[0]]}}


def month_closes(tickers, start, now_utc) -> 'tuple':
    """종목 달 끝 종가 10년 — (달 × 티커). 20개씩 받아 달 끝만 남긴다(서버 메모리 1GB)."""
    import pandas as pd
    import yfinance as yf
    from zoneinfo import ZoneInfo

    ny = now_utc.astimezone(ZoneInfo('America/New_York'))
    out, days = [], 0
    for i in range(0, len(tickers), 20):
        raw = yf.download(tickers[i:i + 20], start=start, interval='1d', auto_adjust=False, progress=False, threads=False, group_by='column')
        if raw is None or raw.empty:
            continue
        c = raw['Close'].copy()
        c.index = pd.DatetimeIndex(c.index).tz_localize(None).normalize()
        if (ny.hour, ny.minute) < (16, 15):
            c = c[c.index < pd.Timestamp(ny.date())]
        days = max(days, len(c))
        out.append((c.resample('ME').last(), c.notna().sum()))
    if not out:
        raise RuntimeError('야후에서 종목 10년 시세를 받지 못했습니다')
    m, n = pd.concat([a for a, _ in out], axis=1), pd.concat([b for _, b in out])
    return m.loc[:, [t for t in m.columns if n[t] >= days * .8]]
