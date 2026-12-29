"""
지배지분(financials.parent_equity)을 종목마다 '가장 최근 분기' 한 행만 채운다 (2026-12-29 일회성).
앞으로 들어오는 분기는 collect_financials.collect_one이 같은 _pick_parent_equity로 채운다.

받기와 넣기를 나눴다 — 받는 데 10분쯤 걸리는데 칸이 아직 없어도 먼저 받아 두고 값을 견줘 볼 수 있다.
- 연결(CFS)만 받는다. 별도(OFS)는 비지배지분이 없어 앱이 총자본을 그대로 쓴다.
- 총자본이 비었거나 자산총계로 잘못 저장된 행(자본 줄 이름이 '분기말자본'·'자본'이라 못 읽은 곳)은 자산총계가 같은
  보고서일 때 총자본과 부채비율 · ROE도 함께 고친다.
- DART가 준 총자본이 저장된 total_equity와 같을 때만 쓴다. 외화 공시와 금액 단위 오류(1,000배·100만 배)는
  저장값이 이미 고쳐져 있으므로 저장된 총자본 × (지배지분 ÷ DART 총자본)으로 옮긴다.
  그 밖에 다르면 다른 기간 보고서라 건너뛴다(반기 결산 리츠 — scripts/fix_cash_period.py 머리말).

사용 (서버 /home/kjhofone):
  python3 scripts/backfill_parent_equity.py --fetch /tmp/pe.jsonl                                  # 최근 분기 받기(DB는 읽기만)
  python3 scripts/backfill_parent_equity.py --fetch /tmp/q2.jsonl --period 2026Q2 --codes a.txt    # 그 분기만(대조용)
  python3 scripts/backfill_parent_equity.py --apply /tmp/pe.jsonl                                  # 칸을 만든 뒤 넣기
다시 돌리면 이미 받은(넣은) 종목은 건너뛴다.
"""
import os as _os
import sys
sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import argparse
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv
load_dotenv('/home/kjhofone/.env')

import pandas as pd
import requests

import collect_financials as CF
import fiscal_year
from collect_utils import safe_execute
from db_client import get_supabase_client
from db_utils import fetch_all_pages

URL = "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
KEY = ("corp_code", "bsns_year", "quarter", "fs_div")
_LOCAL = threading.local()


def convert(parent, total, stored, ccy):
    """DART 지배지분을 저장된 총자본과 같은 단위로. 쓸 수 없으면 (None, 까닭)."""
    if parent is None or total is None:
        return None, "줄 없음"
    if not stored:
        return None, "저장된 총자본 없음"
    if ccy == "KRW" and total == stored:
        return parent, "그대로"
    if total == 0:
        return None, "총자본 0"
    if ccy != "KRW":
        return int(round(stored * parent / total)), "외화"
    ratio = total / stored
    if any(d * 0.9 <= ratio <= d * 1.1 for d in (1_000, 1_000_000)):
        return int(round(stored * parent / total)), "단위"
    return None, f"총자본 {ratio:.4f}배"


def bad_total(r):
    return r["total_equity"] is None or r["total_equity"] == r["total_assets"]


def targets(sb, period, codes):
    q = sb.table("financials").select("stock_code,corp_code,corp_name,bsns_year,quarter,fs_div,total_equity,total_assets")
    q = q.eq("bsns_year", period[:4]).eq("quarter", period[4:]) if period else q.gte("bsns_year", "2025")
    rows = fetch_all_pages(q.order("stock_code").order("bsns_year").order("quarter").order("fs_div"))
    latest = {}
    for r in rows:
        if codes and r["stock_code"] not in codes:
            continue
        k = (int(r["bsns_year"]), int(str(r["quarter"])[-1]), r["fs_div"] == "CFS")
        if r["stock_code"] not in latest or k > latest[r["stock_code"]][0]:
            latest[r["stock_code"]] = (k, r)
    return [r for k, r in latest.values() if k[2] or bad_total(r)]


def session():
    """스레드마다 접속 하나를 이어 쓴다 — 요청마다 새로 맺으면 서버 CPU가 대부분 거기에 든다."""
    if not hasattr(_LOCAL, "s"):
        _LOCAL.s = requests.Session()
    return _LOCAL.s


def one(r):
    p = dict(crtfc_key=CF.DART_API_KEY, corp_code=r["corp_code"], bsns_year=r["bsns_year"],
             reprt_code=fiscal_year.report_code(r["corp_code"], r["bsns_year"], r["quarter"]), fs_div=r["fs_div"])
    for i in range(3):
        try:
            j = session().get(URL, params=p, timeout=20).json()
            break
        except Exception as e:   # 오류 글에 주소(키)가 들어 있어 종류만 적는다
            if i == 2:
                return {**r, "why": f"접속 실패 {type(e).__name__}"}
            time.sleep(2 * (i + 1))
    if j.get("status") == "020":
        raise SystemExit("DART 하루 한도를 넘었습니다")
    if j.get("status") != "000":
        return {**r, "why": f"DART {j.get('status')}"}
    df = pd.DataFrame([x for x in j["list"] if x.get("sj_div") == "BS"])
    if df.empty:
        return {**r, "why": "재무상태표 없음"}
    total = CF._pick_parent_equity(df, "OFS")["parent_equity"]
    parent = CF._pick_parent_equity(df, r["fs_div"])["parent_equity"]
    ccy = CF._df_currency(df)
    v, why = convert(parent, total, r["total_equity"], ccy)
    if bad_total(r) and total is not None and total != r["total_equity"] and ccy == "KRW" and r["total_assets"]:
        ta = [CF.parse_amount(str(x)) for x in df[df["account_id"] == "ifrs-full_Assets"]["thstrm_amount"]]
        if r["total_assets"] in ta:
            return {**r, "parent_equity": parent, "fill_total": total, "why": "총자본도 고침"}
    return {**r, "parent_equity": v, "why": why, "std": bool(df["account_id"].isin(CF._EQ_PARENT_IDS).any())}


def read(path):
    if not _os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def fetch(sb, path, period, codes):
    done = {r["stock_code"] for r in read(path) if not str(r["why"]).startswith("접속")}
    todo = [r for r in targets(sb, period, codes) if r["stock_code"] not in done]
    print(f"받을 것 {len(todo)} · 이미 받음 {len(done)}", flush=True)
    n = ok = 0
    with open(path, "a", encoding="utf-8") as f, ThreadPoolExecutor(4) as ex:
        for r in ex.map(one, todo):
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            n += 1
            ok += r.get("parent_equity") is not None
            if n % 200 == 0:
                f.flush()
                print(f"  {n}/{len(todo)} · 값 있음 {ok}", flush=True)
    print(f"끝: {n} · 값 있음 {ok}", flush=True)


def where(q, r):
    for k in KEY:
        q = q.eq(k, r[k])
    return q


def apply(sb, path):
    if not CF._parent_col_ok():
        sys.exit("financials에 parent_equity 칸이 없습니다 — SQL로 칸을 먼저 만드세요.")
    vals = {r["corp_code"]: r for r in read(path) if r.get("parent_equity") is not None}
    have = fetch_all_pages(sb.table("financials").select(",".join(KEY + ("total_equity",))).gte("bsns_year", "2025")
                           .is_("parent_equity", "null")
                           .order("corp_code").order("bsns_year").order("quarter").order("fs_div"))
    # 받은 뒤에 재무가 다시 수집돼 총자본이 달라진 행은 넣지 않는다
    todo = [vals[h["corp_code"]] for h in have if h["corp_code"] in vals
            and all(vals[h["corp_code"]][k] == h[k] for k in KEY + ("total_equity",))]
    print(f"파일 {len(vals)} · 넣을 것 {len(todo)}", flush=True)

    def put(r):
        new = {"parent_equity": r["parent_equity"]}
        if r.get("fill_total") is not None:
            full = safe_execute(where(sb.table("financials").select("*"), r), label="financials 한 행").data[0]
            full["total_equity"] = new["total_equity"] = r["fill_total"]
            ratio = CF.calc_ratios(full)
            new.update({k: ratio[k] for k in ("debt_ratio", "roe") if k in ratio})
        safe_execute(where(sb.table("financials").update(new), r), label="financials 지배지분")
    t = time.time()
    with ThreadPoolExecutor(3) as ex:
        for i, _ in enumerate(ex.map(put, todo), 1):
            if i % 300 == 0:
                print(f"  {i}/{len(todo)} · {time.time() - t:.0f}초", flush=True)
    print(f"끝: 넣음 {len(todo)}", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch")
    ap.add_argument("--apply")
    ap.add_argument("--period", default="")
    ap.add_argument("--codes", default="", help="종목코드가 한 줄에 하나씩 든 파일")
    a = ap.parse_args()
    only = set(open(a.codes, encoding="utf-8").read().split()) if a.codes else set()
    client = get_supabase_client()
    if a.fetch:
        fetch(client, a.fetch, a.period, only)
    if a.apply:
        apply(client, a.apply)
