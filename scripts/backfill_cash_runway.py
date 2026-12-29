"""
현금 버티기 칸(cash_equivalents · liquid_funds · lt_fin_assets)을 종목마다 '가장 최근 분기' 한 행만 채운다
(2026-12-19 일회성). 앞으로 들어오는 분기는 collect_financials.collect_one이 같은 _pick_cash로 채운다.

종목당 DART 재무제표 API(fnlttSinglAcntAll) 1번 — 저장된 행과 같은 연도·분기·연결/별도 기준으로 받는다.
- 외화 공시는 수집기와 같은 _to_krw(기말 환율)로 원화 환산, 환율을 못 구하면 건너뛴다.
- DART 금액 단위 오류(1,000배 · 100만 배)는 받은 자산총계 ÷ 저장된 자산총계로 판정해 나눈다
  (저장값은 수집기가 이미 바로잡은 값).
- 이미 liquid_funds가 있는 행은 건너뛴다 — 중간에 끊겨도 다시 돌리면 이어서 한다.
- 받은 자산총계가 저장된 자산총계와 다르면(±0.01%, 단위 오류 말고) 다른 기간 보고서라 건너뛴다(12-20 추가).
  결산이 6개월인 리츠는 한 사업연도에 반기보고서가 두 번 나오고 API는 늦은 것만 줘서, 8월에 2026.03 보고서로
  저장한 행에 2026.09 현금이 들어갔다(NH올원리츠 · 이리츠코크렙) — 바로잡기는 scripts/fix_cash_period.py.

사용 (서버 /home/kjhofone, financials에 세 칸을 만든 뒤):
  python3 scripts/backfill_cash_runway.py --codes 174900,141080     # 몇 종목만, 저장 안 함(보기만)
  python3 scripts/backfill_cash_runway.py --apply                   # 전 종목 저장
  python3 scripts/backfill_cash_runway.py --apply --codes 174900    # 몇 종목만 저장
"""
import os as _os
import sys
sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import argparse
import time

from dotenv import load_dotenv
load_dotenv('/home/kjhofone/.env')

import OpenDartReader
from db_client import get_supabase_client
from db_utils import fetch_all_pages
from collect_utils import safe_execute
import collect_financials as CF
import fiscal_year

ap = argparse.ArgumentParser()
ap.add_argument("--apply", action="store_true")
ap.add_argument("--codes", default="")
ap.add_argument("--sleep", type=float, default=0.25)
args = ap.parse_args()

sb = get_supabase_client()
if not CF._cash_cols_ok():
    sys.exit("financials에 현금 칸이 없습니다 — SQL로 칸을 먼저 만드세요.")
dart = OpenDartReader(CF.DART_API_KEY)
codes = [c.strip() for c in args.codes.split(",") if c.strip()]


def _qnum(q):
    return int(str(q)[-1])


# 종목마다 가장 최근 (연도, 분기) 한 행 — 연결(CFS)이 있으면 연결
q = sb.table("financials").select(
    "stock_code,corp_code,corp_name,bsns_year,quarter,fs_div,total_assets,liquid_funds"
).gte("bsns_year", "2025")
if codes:
    q = q.in_("stock_code", codes)
rows = fetch_all_pages(q.order("stock_code").order("bsns_year").order("quarter").order("fs_div"))
latest = {}
for r in rows:
    k = (int(r["bsns_year"]), _qnum(r["quarter"]), 1 if r["fs_div"] == "CFS" else 0)
    cur = latest.get(r["stock_code"])
    if cur is None or k > cur[0]:
        latest[r["stock_code"]] = (k, r)
targets = [r for _, r in latest.values()]
todo = [r for r in targets if r.get("liquid_funds") is None or codes]
print(f"대상 {len(targets)}종목 · 채울 것 {len(todo)} · {'저장' if args.apply else '보기만'}", flush=True)

ok = skip = fail = 0
for i, r in enumerate(todo, 1):
    y, qtr, fs = r["bsns_year"], r["quarter"], r["fs_div"]
    rc = fiscal_year.report_code(r["corp_code"], y, qtr)
    try:
        df = dart.finstate_all(r["corp_code"], bsns_year=str(y), reprt_code=rc, fs_div=fs)
    except Exception as e:
        df = None
        print(f"  [DART 오류] {r['corp_name']} {y}{qtr}: {e}", flush=True)
    if df is None or df.empty:
        skip += 1
        time.sleep(args.sleep)
        continue
    try:
        vals = CF._pick_cash(df)
        ccy = CF._df_currency(df)
        if ccy != "KRW" and not CF._to_krw(vals, ccy, str(y), qtr):
            print(f"  [환율 없음] {r['corp_name']} {ccy}", flush=True)
            skip += 1
            continue
        if ccy == "KRW" and r.get("total_assets"):
            ta = CF._pick_accounts(df[df["sj_div"] == "BS"],
                                   lambda x: CF.parse_amount(str(x.get("thstrm_amount", ""))),
                                   {"total_assets"}).get("total_assets", (None,))[0]
            if ta and r["total_assets"] > 0:
                ratio = ta / r["total_assets"]
                for div in (1_000_000, 1_000):
                    if div * 0.9 <= ratio <= div * 1.1:
                        vals = {k: (int(round(v / div)) if v is not None else None) for k, v in vals.items()}
                        print(f"  [단위] {r['corp_name']}: DART 금액이 저장값의 {div:,}배 → ÷{div:,}", flush=True)
                        break
                else:
                    if abs(ratio - 1) > 0.0001:   # 같은 보고서면 원 단위까지 같다(리츠 반기 사이 차이 0.4%도 있음)
                        print(f"  [기간 어긋남] {r['corp_name']} {y}{qtr}: DART 자산총계가 저장값의 {ratio:.3f}배 → 건너뜀", flush=True)
                        skip += 1
                        continue
        show = " · ".join(f"{k}={v / 1e8:,.0f}억" if v is not None else f"{k}=없음" for k, v in vals.items())
        if codes or i % 100 == 0:
            print(f"  [{i}/{len(todo)}] {r['corp_name']} {y}{qtr} {fs}: {show}", flush=True)
        if args.apply:
            safe_execute(sb.table("financials").update(vals)
                            .eq("corp_code", r["corp_code"]).eq("bsns_year", y)
                            .eq("quarter", qtr).eq("fs_div", fs), label="financials 현금 칸")
        ok += 1
    except Exception as e:
        fail += 1
        print(f"  [실패] {r['corp_name']} {y}{qtr}: {e}", flush=True)
    time.sleep(args.sleep)

print(f"끝: 채움 {ok} · DART 없음/건너뜀 {skip} · 실패 {fail}", flush=True)
