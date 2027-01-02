"""미국 종목 순위 네 표 → market_snapshot(kind='us_rank')

[원본] 코랩 코드 넷 — '상대강도 종목(미국S&P)500' · '나스닥100 상대강도 상위' · '미국 S&P500 과 업종 거래대금 분석'
  ① 상대강도(S&P500, 기준 SPY)
       상대값 = 종목 ÷ SPY,  RS = (상대값 ÷ 상대값의 60 · 120 · 250일 평균 − 1) × 100 (소수 둘째 자리),  평균 = 셋의 평균
       점수 = 100 ÷ (1 + e^(−평균 ÷ 12)) → 70 이상을 큰 순서로. 하나도 없으면 상위 10. 60 · 120 · 250일마다의 점수도 함께(반올림 앞 RS로)
  ② 변동성 조정 모멘텀(S&P500) 최근 10거래일 각각 상위 20
       최근 1년 종가가 하루도 비지 않은 종목만. 63 · 126 · 252일 구간의 (일간 수익률 평균 ÷ 표준편차) 셋의 평균
  ③ 나스닥100 상대강도 최근 10거래일 각각 상위 15 — 명단은 원본 코드에 적힌 101개(2025년판) 그대로다(NDX). 지금 구성종목으로 바꾸지 말 것
       (12-30 사용자 결정). 상장폐지된 ANSS도 그대로 묻는다 — 지금은 하루 −1배 ETF가 같은 티커를 쓴다. 이름은 야후가 주는 지금 것이다.
       수정 종가 1년, 빈칸은 앞 값. 63 · 126 · 252일 일간 수익률 평균 × 0.5 · 0.3 · 0.2 의 합 ÷ 같은 식의 SPY 값
       ⚠ SPY 값이 음수인 날은 순서가 뒤집힌다 — 원본 식 그대로 두었다(화면에 그 날을 알린다).
  ④ 거래대금 급증 상위 30(S&P500 · 업종 ETF 170개)
       달러 거래대금 = 종가 × 거래량,  급증 = 마지막 날 − 그 앞 5거래일 평균
  종가는 배당을 반영하지 않은 값(③만 수정 종가), 자료는 야후 일봉 — 원본과 같다.
[명단] ① · ②는 위키백과의 지금 구성종목(us_flow와 같은 목록) — 원본 '상대강도 종목(미국S&P)'과 같다. ④는 원본 거래대금 코드처럼 한국경제 페이지에서 뽑는다(hankyung_list).
  원본은 돌릴 때마다 한 번 보는 도구라 저장된 숫자가 없다 → 원본 코드의 식을 그대로 옮긴 시험(tests/test_us_rank.py)으로 견준다.

[저장] 하루 한 줄(base_date = 미국 마지막 거래일), 10일만 남긴다. 시세는 job_us_flow가 받은 것을 이어받아 쓴다(따로 돌리면 새로 받는다).

실행: python3 collect_us_rank.py [--dry] [--dump 경로]
"""
import argparse
import json
import math
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'us_rank', 10
BENCH = 'SPY'
RS_WINDOWS, RS_STRONG, RS_FALLBACK = (60, 120, 250), 70, 10
VAM_WINDOWS, VAM_TOP = (63, 126, 252), 20
NDX_WEIGHTS, NDX_TOP = (0.5, 0.3, 0.2), 15
LAST_DAYS = 10
NDX = ('AAPL ABNB ADBE ADI ADP ADSK AEP AMAT AMD AMGN AMZN ANSS ARM ASML AVGO AZN BIIB BKNG BKR CCEP CDNS CDW CEG CHTR CMCSA COST CPRT '
       'CRWD CSCO CSGP CSX CTAS CTSH DASH DDOG DLTR DXCM EA EXC FANG FAST FTNT GEHC GFS GILD GOOG GOOGL HON IDXX ILMN INTC INTU ISRG KDP '
       'KHC KLAC LIN LRCX LULU MAR MCHP MDB MDLZ MELI META MNST MRNA MRVL MSFT MU NFLX NVDA NXPI ODFL ON ORLY PANW PAYX PCAR PDD PEP PYPL '
       'QCOM REGN ROP ROST SBUX SMCI SNPS TEAM TMUS TSLA TTD TTWO TXN VRSK VRTX WBD WDAY XEL ZS').split()
SPIKE_DAYS, SPIKE_TOP = 5, 30
NAME_LIMIT = 40                 # 한 번에 새로 물어볼 ETF 이름 수
ETFS = ('QCLN PBW URA NLR PSI SOXX TAN XTL XAR QTEC CARZ XSD ITA IXN AIRR IGM IYW SOCL XLK XLY FXL FDIS VCR IGV FTEC VGT PKB ECON SKYY '
        'XME PSCT IXP FDN EMIF ICLN IYZ RXI SEA FAN PNQI VOX FCOM VPU FUTY PBD GRID XLU EXI XTN IDU XSW JXI TDIV PEJ FIDU IYC VIS FXR '
        'XHB PSP IYJ KIE IYT CUT QABA EUFN FXU INCO PSCI PICK PSCD FXZ EVX KWT PSCM FIW XLI CHIQ IXG CGW PSCF XLV PEX KBE MXI FXD FXO '
        'WOOD IHE SGDM VAW GII PBJ FMAT XHS KRE IYM IHI IXJ XRT FHLC PJP XLF VFH XHE GUNR VHT XLB IYH IAK IAT PSCU IYG KCE FNCL LIT '
        'EMLP GNR IYF XPH MLPA HAP MLPI REMX FBT KXI MOO PBE BIZD SLX ITB GDXJ XLP IAI TOLZ FXG IHF PSCH FXH VEGI AMLP MLPX GDX IYK '
        'VDC FSTA IGE XBI IBB ENFR SLVP PSCC ATMP VDE XES SIL PSCE SILJ IXC IEZ XLE IYE FENY OIH XOP PXJ FXN IEO FCG PXE').split()


# ── 계산 ────────────────────────────────────────────────────────────────
def norm(x: float, scale: float = 12) -> float:
    return 100 * (1 / (1 + math.exp(-x / scale)))


def relative_strength(close, spy) -> dict:
    """① close: 날짜 × S&P500 종목, spy: 날짜별 종가 → {'n': 계산한 종목 수, 'strong': 70 이상이 있나, 'items': [[티커, 60, 120, 250, 평균, 점수, 60 점수, 120 점수, 250 점수]]}."""
    import pandas as pd

    rows = []
    for t in close.columns:
        d = pd.concat([close[t].dropna(), spy.dropna()], axis=1, join='inner')
        if len(d) < min(RS_WINDOWS):
            continue
        rel = d.iloc[:, 0] / d.iloc[:, 1]
        full = [float(rel.iloc[-1] / rel.iloc[-w:].mean() - 1) * 100 if len(rel) >= w else None for w in RS_WINDOWS]
        raw = [None if x is None else round(x, 2) for x in full]
        have = [x for x in raw if x is not None]
        avg = round(sum(have) / len(have), 2)
        rows.append([t, *raw, avg, round(norm(avg), 2), *(None if x is None else round(norm(x), 2) for x in full)])
    rows.sort(key=lambda r: -r[5])
    strong = [r for r in rows if r[5] >= RS_STRONG]
    return {'n': len(rows), 'strong': bool(strong), 'items': strong or rows[:RS_FALLBACK]}


def adjusted_momentum(close, last_days: int = LAST_DAYS) -> dict:
    """② close: 최근 1년 날짜 × S&P500 종목 → {'n', 'days', 'top': 날마다 상위 20 티커}."""
    data = close.dropna(axis=1, how='any').sort_index()
    ret, days, top = data.pct_change(fill_method=None), [], []
    for i in range(len(data) - last_days, len(data)):
        s = 0
        for w in VAM_WINDOWS:
            r = ret.iloc[max(0, i - w + 1) + 1:i + 1]            # 구간 안에서 다시 셈한 수익률 — 첫날은 앞이 없어 빠진다
            s = s + r.mean() / r.std()
        days.append(data.index[i].date().isoformat())
        top.append((s / len(VAM_WINDOWS)).nlargest(VAM_TOP).index.tolist())
    return {'n': data.shape[1], 'days': days, 'top': top}


def ndx_strength(adj, last_days: int = LAST_DAYS) -> dict:
    """③ adj: 최근 1년 수정 종가(나스닥100 + SPY) → {'days', 'top': 날마다 상위 15, 'neg': SPY 값이 음수였던 날}."""
    data = adj.sort_index().ffill()
    days, top, neg = [], [], []
    for i in range(len(data) - last_days, len(data)):
        s = 0
        for w, k in zip(VAM_WINDOWS, NDX_WEIGHTS):
            s = s + data.iloc[max(0, i - w + 1):i + 1].pct_change(fill_method=None).mean() * k
        d = data.index[i].date().isoformat()
        days.append(d)
        top.append((s.drop(BENCH) / s[BENCH]).nlargest(NDX_TOP).index.tolist())
        if s[BENCH] <= 0:
            neg.append(d)
    return {'days': days, 'top': top, 'neg': neg}


def dollar_spike(close, volume, top: int = SPIKE_TOP) -> list:
    """④ [[티커, 마지막 날 거래대금, 앞 5일 평균, 급증, 비율]] 급증 큰 순서 — 원본처럼 달러 단위 그대로."""
    rows = []
    for t in close.columns:
        if t not in volume.columns:
            continue
        dv = (close[t] * volume[t]).dropna()
        if len(dv) < SPIKE_DAYS + 1:
            continue
        last, avg = float(dv.iloc[-1]), float(dv.iloc[-SPIKE_DAYS - 1:-1].mean())
        rows.append([t, last, avg, last - avg, (last - avg) / avg if avg else None])
    rows.sort(key=lambda r: -r[3])
    return [[r[0], *(round(x) for x in r[1:4]), None if r[4] is None else round(r[4], 4)] for r in rows[:top]]


# ── 자료 받기 ────────────────────────────────────────────────────────────
def fetch_extra(ndx: list, days) -> tuple:
    """(SPY 종가, 나스닥100 + SPY 수정 종가 1년, ETF 종가, ETF 거래량) — days(미국 거래일)에 든 날만."""
    import pandas as pd
    import yfinance as yf

    def get(tickers, start, cols):
        parts = {c: [] for c in cols}
        for i in range(0, len(tickers), 60):
            raw = yf.download(tickers[i:i + 60], start=start, interval='1d', auto_adjust=False, progress=False, threads=False, group_by='column')
            for c in cols if raw is not None and not raw.empty else ():
                parts[c].append(raw[c].dropna(axis=1, how='all'))
        out = {}
        for c in cols:
            if not parts[c]:
                raise RuntimeError('야후 일봉을 받지 못했습니다')
            d = pd.concat(parts[c], axis=1).sort_index()
            d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
            out[c] = d.loc[:, ~d.columns.duplicated()].reindex([x for x in days if x >= d.index[0]])
        return out

    spy = get([BENCH], days[0].strftime('%Y-%m-%d'), ('Close',))['Close'][BENCH]
    adj = get([*ndx, BENCH], year_ago(days[-1]).strftime('%Y-%m-%d'), ('Adj Close',))['Adj Close']
    e = get(ETFS, (days[-1] - timedelta(days=21)).strftime('%Y-%m-%d'), ('Close', 'Volume'))
    if pd.isna(spy.iloc[-1]) or BENCH not in adj or e['Close'].shape[1] < len(ETFS) * 0.8 or adj.shape[1] < len(ndx) * 0.9:
        raise RuntimeError(f"야후 일봉이 모자랍니다(ETF {e['Close'].shape[1]}/{len(ETFS)} · 나스닥100 {adj.shape[1] - 1}/{len(ndx)})")
    return spy, adj, e['Close'], e['Volume']


def year_ago(d):
    """마지막 거래일에서 1년 앞 — 원본의 period='1y'."""
    import pandas as pd
    return pd.Timestamp(d) - pd.DateOffset(years=1)


def etf_names(cache: dict, tickers, limit: int = NAME_LIMIT) -> dict:
    """{티커: [영문 이름, 업종 또는 분류]} — 원본 Name · Sector/Category와 같은 값. 모르는 것만 야후에 묻고, 못 받으면 비워 두고 다음에 다시."""
    import yfinance as yf

    out, asked = {t: cache[t] for t in tickers if cache.get(t, ['', ''])[1]}, 0
    for t in tickers:
        if t in out or asked >= limit:
            continue
        asked += 1
        try:
            d = yf.Ticker(t).info or {}
            if d.get('longName') or d.get('shortName'):
                out[t] = [d.get('longName') or d.get('shortName'), d.get('sector') or d.get('category') or d.get('quoteType') or '']
        except Exception as e:
            log.debug(f'[미국순위] {t} 이름 조회 실패: {e}')
    return out


# ── 실행 ────────────────────────────────────────────────────────────────
def compute(px: dict, universe: list, extra: tuple, lists: dict) -> dict:
    """px: collect_us_flow.fetch_prices의 결과. universe: [[티커, 한글 이름, 영문 이름, 업종, 지수]]. lists: hankyung_list.load의 결과."""
    spy, adj, etf_c, etf_v = extra
    close = px['Close']
    sp = [u[0] for u in universe if 'S' in u[4] and u[0] in close.columns]
    p = {'asof': close.index[-1].date().isoformat(),
         'rs': relative_strength(close[sp], spy),
         'vam': adjusted_momentum(close.loc[close.index >= year_ago(close.index[-1]), sp]),
         'ndx': ndx_strength(adj),
         'dv': {'n': len(lists['sp']), 'sp': dollar_spike(lists['px']['Close'][lists['sp']], lists['px']['Volume']), 'etf': dollar_spike(etf_c, etf_v)}}
    used = {r[0] for r in p['rs']['items']} | {r[0] for r in p['dv']['sp']} | {t for k in ('vam', 'ndx') for d in p[k]['top'] for t in d}
    p['names'] = {u[0]: [u[1] or u[2], u[3]] for u in universe if u[0] in used}
    p['more'] = sorted(used - set(p['names']))                    # 지금 S&P500 · 나스닥100에 없는 종목 — 이름은 야후에 묻는다
    return p


def run(dry: bool = False, px: dict | None = None, universe: list | None = None, lists: dict | None = None) -> dict:
    import collect_us_flow
    import hankyung_list

    sb = get_supabase_client()
    if px is None or not universe:
        universe = collect_us_flow._last(sb).get('uni') or collect_us_flow.fetch_universe()
        px = collect_us_flow.fetch_prices([u[0] for u in universe])
    days = list(px['Close'].index)
    p = compute(px, universe, fetch_extra(NDX, days), lists or hankyung_list.load(sb, px))
    old = sb.table(TABLE).select('names:payload->etf,more:payload->ndx,sp:payload->sp').eq('kind', KIND).order('base_date', desc=True).limit(1).execute().data
    known = (old[0]['names'] if old else None) or {}
    p['etf'] = {**known, **etf_names(known, [r[0] for r in p['dv']['etf']])}
    was = (old[0].get('sp') if old else None) or {}
    p['sp'] = {**was, **etf_names(was, [r[0] for r in p['dv']['sp']])}
    seen = ((old[0].get('more') if old else None) or {}).get('names') or {}
    p['ndx']['names'] = {**seen, **etf_names(seen, p.pop('more'))}
    p['names'].update({t: v for t, v in p['ndx']['names'].items() if t not in p['names']})
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': p['asof'], 'payload': p,
                                'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (datetime.fromisoformat(p['asof']) - timedelta(days=KEEP_DAYS)).date().isoformat())
    log.info(f"[미국순위] {'dry-run ' if dry else ''}{p['asof']} 상대강도 70 이상 {len(p['rs']['items']) if p['rs']['strong'] else 0}/{p['rs']['n']}"
             f" · 모멘텀 {p['vam']['top'][-1][:3]} · 나스닥100 {p['ndx']['top'][-1][:3]} · 거래대금 {[r[0] for r in p['dv']['sp'][:3]]}")
    return {'date': p['asof'], 'n': p['rs']['n'], 'payload': p}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--dump', help='계산 결과를 이 경로에 JSON으로 저장')
    a = ap.parse_args()
    r = run(dry=a.dry)
    if a.dump:
        with open(a.dump, 'w', encoding='utf-8') as f:
            json.dump(r['payload'], f, ensure_ascii=False)
    print({k: v for k, v in r.items() if k != 'payload'})
