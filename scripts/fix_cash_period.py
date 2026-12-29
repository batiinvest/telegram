"""
현금 칸이 저장된 행과 다른 기간 보고서에서 들어온 것 바로잡기 (2026-12-20 일회성, 반기 결산 리츠).

결산이 6개월인 리츠(NH올원리츠 · 이리츠코크렙 등)는 한 사업연도(DART bsns_year)에 같은 종류 보고서가 두 번 나온다
(반기보고서 2026.03 · 2026.09). DART 재무 API(fnlttSinglAcntAll)는 그중 늦게 낸 것만 돌려줘서, 8월에 2026.03
보고서로 저장한 '2026 Q2' 행에 12-20 backfill_cash_runway가 11월에 나온 2026.09 보고서의 현금을 넣었다
(NH올원리츠 보유현금 801억 > 그 행의 유동자산 336억).

종목마다: DART API의 자산총계가 저장된 자산총계와 맞으면(±0.01%) 그대로 둔다. 같은 보고서면 원 단위까지 같다 —
리츠는 반기 사이 자산이 거의 안 변해 0.5%로는 못 가렸다(이리츠코크렙 2026.03 · 2026.09 차이 0.4%). 다르면 같은 종류 정기보고서 원문
(dart.fss.or.kr 뷰어)의 재무상태표를 읽어 자산총계가 맞는 보고서를 찾고, 그 표로 _pick_cash를 다시 계산해 저장한다.
못 찾으면 현금 칸을 비운다 — 다른 기간 값보다 빈칸이 낫다.

대상: 2025년부터 분기보고서 없이 반기 · 사업보고서만 낸 회사의 가장 최근 행 중 현금 칸이 있는 것. --codes로 지정 가능.
  python3 scripts/fix_cash_period.py                 # 보기만
  python3 scripts/fix_cash_period.py --apply
  python3 scripts/fix_cash_period.py --codes 400760 --apply
"""
import os as _os
import sys
sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import io
import numbers
import re
import time

import collect_financials as CF
import fiscal_year

_UNIT = {"원": 1, "천원": 1_000, "백만원": 1_000_000}
_NOTE = re.compile(r"\(\s*주\s*[\d,.\s]*\)")     # '현금및현금성자산(주5,6)'의 주석 번호


def close(a, b, tol=0.0001):
    return bool(a) and bool(b) and abs(a - b) <= abs(b) * tol


def parse_bs_html(html: str):
    """재무제표 원문 HTML → (DataFrame[sj_div · ord · account_id · account_nm · thstrm_amount], 자산총계).
    원문은 '재무상태표 · 기간 · (단위 : 원)' 머리 표 바로 다음에 본문 표(계정명 · 당기 · 전기)가 온다.
    재무상태표를 못 찾으면 (None, None)."""
    import pandas as pd
    try:
        tabs = pd.read_html(io.StringIO(html))
    except ValueError:
        return None, None
    for i, t in enumerate(tabs[:-1]):
        head = " ".join(str(v) for v in t.values.ravel())
        if "재무상태표" not in head or len(t) > 8:
            continue
        m = re.search(r"단위\s*:\s*(백만원|천원|원)", head)
        mul = _UNIT[m.group(1)] if m else 1
        rows, ta = [], None
        for o, rec in enumerate(tabs[i + 1].itertuples(index=False)):
            if len(rec) < 2:
                continue
            nm = _NOTE.sub("", str(rec[0])).strip()
            v = rec[1]
            if isinstance(v, numbers.Number):
                amt = None if v != v else int(round(v)) * mul      # NaN(제목 줄)
            else:
                p = CF.parse_amount(str(v))
                amt = p * mul if p is not None else None
            rows.append({"sj_div": "BS", "ord": o, "account_id": "", "account_nm": nm,
                         "thstrm_amount": "" if amt is None else str(amt)})
            if ta is None and CF._norm_acct(nm) in ("자산총계", "자산합계"):
                ta = amt
        return pd.DataFrame(rows), ta
    return None, None


def _bs_doc_url(subs, consolidated: bool):
    """하위 문서 목록에서 재무제표 본문(주석 말고). 연결이면 '연결재무제표', 별도면 그냥 '재무제표'."""
    for title, url in zip(subs["title"], subs["url"]):
        t = re.sub(r"^[\dIVX]+\.\s*", "", re.sub(r"\s+", "", str(title)))
        if t == ("연결재무제표" if consolidated else "재무제표"):
            return url
    return None


def main():
    import argparse
    import datetime as dt
    import requests
    from dotenv import load_dotenv
    load_dotenv('/home/kjhofone/.env')
    import OpenDartReader
    from db_client import get_supabase_client
    from db_utils import fetch_all_pages
    from collect_utils import safe_execute

    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--codes", default="")
    args = ap.parse_args()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]

    sb = get_supabase_client()
    dart = OpenDartReader(CF.DART_API_KEY)
    q = sb.table("financials").select(
        "stock_code,corp_code,corp_name,bsns_year,quarter,report_type,fs_div,total_assets,current_assets,"
        "cash_equivalents,liquid_funds,lt_fin_assets").gte("bsns_year", "2025")
    if codes:
        q = q.in_("stock_code", codes)
    rows = fetch_all_pages(q.order("stock_code").order("bsns_year").order("quarter").order("fs_div"))
    by = {}
    for r in rows:
        by.setdefault(r["stock_code"], []).append(r)
    targets = []
    for code, rs in by.items():
        if not codes and any("분기" in (x.get("report_type") or "") for x in rs):
            continue
        last = max(rs, key=lambda x: (int(x["bsns_year"]), int(str(x["quarter"])[-1]), x["fs_div"] == "CFS"))
        if last.get("liquid_funds") is not None or last.get("cash_equivalents") is not None:
            targets.append(last)
    print(f"대상 {len(targets)}곳 · {'저장' if args.apply else '보기만'}", flush=True)

    n_ok = n_fix = n_clear = 0
    eok = lambda v: "없음" if v is None else f"{v / 1e8:,.0f}억"
    for r in targets:
        name, y, qtr, fs, ta_db = r["corp_name"], r["bsns_year"], r["quarter"], r["fs_div"], r["total_assets"]
        try:
            df = dart.finstate_all(r["corp_code"], bsns_year=str(y), reprt_code=fiscal_year.report_code(r["corp_code"], y, qtr), fs_div=fs)
        except Exception:
            df = None
        ta_api = None
        if df is not None and not df.empty and "sj_div" in df.columns:
            ta_api = CF._pick_accounts(df[df["sj_div"] == "BS"],
                                       lambda x: CF.parse_amount(str(x.get("thstrm_amount", ""))),
                                       {"total_assets"}).get("total_assets", (None,))[0]
        if df is not None and not df.empty and CF._df_currency(df) != "KRW":
            print(f"  [외화 공시 — 건너뜀] {name} {y}{qtr}", flush=True)     # 저장값은 원화 환산이라 자산총계로 못 맞춤
            continue
        if close(ta_api, ta_db):
            n_ok += 1
            continue
        print(f"  [어긋남] {name} {y}{qtr} {fs}: 저장 자산 {eok(ta_db)} · DART API {eok(ta_api)} "
              f"· 지금 보유현금 {eok(r.get('liquid_funds'))}", flush=True)

        kind = r.get("report_type") or CF.QUARTER_REPORT[qtr][1]
        lst = dart.list(r["stock_code"], start=f"{int(y) - 1}-01-01", end=dt.date.today().isoformat(), kind="A")
        cands = [] if lst is None or lst.empty else (
            lst[lst["report_nm"].astype(str).str.contains(kind)].sort_values("rcept_no", ascending=False)
            [["rcept_no", "report_nm"]].values.tolist())
        vals, src = None, None
        for rcp, rnm in cands[:6]:
            try:
                url = _bs_doc_url(dart.sub_docs(rcp), fs == "CFS")
                if not url:
                    continue
                html = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"}).text
                bs, ta = parse_bs_html(html)
            except Exception as e:
                print(f"    {rnm}: 원문 읽기 실패 {e}", flush=True)
                continue
            time.sleep(0.5)
            if close(ta, ta_db):
                vals, src = CF._pick_cash(bs), rnm
                break
        if vals is None:
            vals = dict.fromkeys(CF.CASH_COLS)
            n_clear += 1
            print(f"    → 자산총계가 맞는 보고서를 못 찾음 → 현금 칸 비움", flush=True)
        else:
            n_fix += 1
            print(f"    → {src}: 현금 {eok(vals['cash_equivalents'])} · 보유현금 {eok(vals['liquid_funds'])} "
                  f"· 장기 {eok(vals['lt_fin_assets'])} (유동자산 {eok(r.get('current_assets'))})", flush=True)
        if args.apply:
            safe_execute(sb.table("financials").update(vals)
                           .eq("corp_code", r["corp_code"]).eq("bsns_year", y)
                           .eq("quarter", qtr).eq("fs_div", fs), label="financials 현금 칸(기간 바로잡기)")
        time.sleep(0.3)
    print(f"끝: 맞음 {n_ok} · 바로잡음 {n_fix} · 비움 {n_clear}", flush=True)


if __name__ == "__main__":
    main()
