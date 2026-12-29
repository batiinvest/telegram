"""
결산월이 12월이 아닌 회사의 financials 분기 이름을 달력 분기로 바로잡기 (2026-12-29 일회성).

까닭: DART 이름(기간이 끝난 해 + 그 회사 사업연도의 분기)을 그대로 저장해 한 해 안의 순서가 뒤섞이고, 다른 사업연도의
누적을 빼서 4분기 손익·현금흐름이 틀린 행이 있었다(fiscal_year.py 머리말). 이름만 옮기면 틀린 값이 남으므로 고친 수집기로
처음부터 다시 받는다. 결산월을 바꾼 회사는 12월 결산이 된 뒤의 행은 그대로 둔다.

사용 (서버 /home/kjhofone, DIR = 받은 파일을 둘 폴더):
  python3 scripts/fix_fiscal_quarters.py DIR --build [corp_code …]   # DART에서 받아 old.jsonl · new.jsonl (DB는 읽기만)
  python3 scripts/fix_fiscal_quarters.py DIR --apply                  # 넣기(같은 이름은 덮고, 없어진 이름은 지움)
  python3 scripts/fix_fiscal_quarters.py DIR --check                  # 다시 읽어 견주기
"""
import os as _os
import sys
sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import json
import time
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv
load_dotenv('/home/kjhofone/.env')

import pandas as pd

import collect_financials as CF
import fiscal_year as FY
from collect_utils import safe_execute
from db_client import get_supabase_client
from scripts.backfill_parent_equity import URL, session

SKIP = ("id", "created_at", "updated_at")
YEARS = range(2021, 2027)
_RC_Q = {"11013": "Q1", "11012": "Q2", "11014": "Q3", "11011": "Q4"}


class Dart:
    """OpenDartReader의 finstate_all만 — 접속을 재사용하고 한 회사 안에서는 같은 보고서를 한 번만 받는다."""
    def __init__(self):
        self.mem, self.err = {}, None

    def finstate_all(self, corp_code, bsns_year, reprt_code="11011", fs_div="CFS"):
        k = (corp_code, str(bsns_year), reprt_code, fs_div)
        if k not in self.mem:
            for i in range(4):
                try:
                    j = session().get(URL, params=dict(crtfc_key=CF.DART_API_KEY, corp_code=corp_code, bsns_year=str(bsns_year),
                                                       reprt_code=reprt_code, fs_div=fs_div), timeout=25).json()
                    if j.get("status") in ("000", "013"):
                        break
                    err = j.get("status")
                except Exception as e:            # 오류 글에 주소(키)가 들어 있어 종류만
                    err = type(e).__name__
                time.sleep(1 + i)
            else:
                self.err = f"DART {err} {bsns_year} {reprt_code} {fs_div}"   # collect_one은 오류를 삼키고 별도로 넘어간다
                raise RuntimeError(self.err)
            self.mem[k] = pd.DataFrame(j.get("list") or [])
        return self.mem[k]


def key(r):
    return str(r["bsns_year"]), r["quarter"], r["fs_div"]


def moved(corp, r) -> bool:
    """저장된 행(DART 이름)이 달력 이름과 다른 규칙으로 읽어야 하는 보고서의 것인지."""
    y, rc = r["bsns_year"], {v: k for k, v in _RC_Q.items()}[r["quarter"]]
    cal = [q for q in ("Q1", "Q2", "Q3", "Q4") if FY.report_code(corp, y, q) == rc]
    return not cal or FY.period(corp, y, cal[-1]) is not None


def build_one(corp):
    sb, dart = get_supabase_client(), Dart()
    old = safe_execute(sb.table("financials").select("*").eq("corp_code", corp).order("id"), label="financials").data
    if not old:
        return corp, [], [], []
    code, name = old[-1]["stock_code"], old[-1]["corp_name"]
    out = [r for r in old if moved(corp, r)]
    keep = [r for r in old if not moved(corp, r)]
    new, prior = [], {}
    kept = {key(r)[:2] for r in keep}
    for y in YEARS:
        for q in ("Q1", "Q2", "Q3", "Q4"):
            p = FY.period(corp, y, q)
            if p is None and (str(y - 1), q) in kept:
                continue
            row = CF.collect_one(dart, corp, code, name, str(y), q)
            pr = CF._PRIOR.pop((corp, str(y), q), None)
            if pr:
                prior[(pr["bsns_year"], q)] = pr
            if row and p:
                new += CF.with_separate_annual(dart, CF.to_single_fiscal(dart, row, p), p)
    if dart.err:
        raise RuntimeError(f"{name}: {dart.err}")
    have = {key(r)[:2] for r in new} | kept
    new += [p for k, p in prior.items() if k not in have and int(k[0]) >= YEARS[0]]
    cache = {code: {(str(r["bsns_year"]), r["quarter"], r["fs_div"]): CF._cache_entry(r) for r in keep + new}}
    for r in new:
        r.update(CF.calculate_growth_rates(cache, r))
    upd = []
    for r in keep:                               # 결산월을 바꾼 회사 — 앞 분기가 바로잡혀 성장률이 달라지는 행
        g = {k: v for k, v in CF.calculate_growth_rates(cache, r).items() if v != r.get(k) and v is not None}
        if g:
            upd.append({"id": r["id"], **g})
    cols = [c for c in old[0] if c not in SKIP]
    new = [{c: r.get(c) for c in cols} for r in new]
    return corp, out, new, upd


def build(d, only):
    corps = only or FY.known()
    t = time.time()
    with ThreadPoolExecutor(3) as ex, open(_os.path.join(d, "old.jsonl"), "a", encoding="utf-8") as fo, \
            open(_os.path.join(d, "new.jsonl"), "a", encoding="utf-8") as fn:
        for corp, old, new, upd in ex.map(build_one, corps):
            for r in old:
                fo.write(json.dumps(r, ensure_ascii=False) + "\n")
            fn.write(json.dumps({"corp": corp, "new": new, "upd": upd}, ensure_ascii=False) + "\n")
            fo.flush(); fn.flush()
            print(corp, new[0]["corp_name"] if new else "", "옛", len(old), "새", len(new), "성장률만", len(upd),
                  f"{time.time() - t:.0f}초", flush=True)


def read(d, name):
    with open(_os.path.join(d, name), encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def apply(sb, d):
    old = {}
    for r in read(d, "old.jsonl"):
        old.setdefault(r["corp_code"], []).append(r)
    n = dict(update=0, insert=0, delete=0, growth=0)
    for x in read(d, "new.jsonl"):
        corp, mine = x["corp"], old.get(x["corp"], [])
        now = safe_execute(sb.table("financials").select("id,bsns_year,quarter,fs_div,total_assets,revenue")
                           .eq("corp_code", corp), label="financials").data
        cur = {r["id"]: r for r in now}
        if any(r["id"] not in cur or cur[r["id"]]["total_assets"] != r["total_assets"] or cur[r["id"]]["revenue"] != r["revenue"]
               or key(cur[r["id"]]) != key(r) for r in mine):
            print(corp, "받은 뒤 바뀐 행이 있어 건너뜀", flush=True)
            continue
        ids = {key(r): r["id"] for r in mine}
        ins = []
        for r in x["new"]:
            if key(r) in ids:
                safe_execute(sb.table("financials").update(r).eq("id", ids.pop(key(r))), label="분기 이름")
                n["update"] += 1
            else:
                ins.append(r)
        if ins:
            safe_execute(sb.table("financials").insert(ins), label="분기 이름")
            n["insert"] += len(ins)
        if ids:
            safe_execute(sb.table("financials").delete().in_("id", list(ids.values())), label="분기 이름")
            n["delete"] += len(ids)
        for u in x["upd"]:
            safe_execute(sb.table("financials").update({k: v for k, v in u.items() if k != "id"}).eq("id", u["id"]), label="성장률")
            n["growth"] += 1
    print(n)


def check(sb, d):
    bad = tot = 0
    for x in read(d, "new.jsonl"):
        now = {key(r): r for r in safe_execute(sb.table("financials").select("*").eq("corp_code", x["corp"]), label="financials").data}
        for r in x["new"]:
            tot += 1
            h = now.get(key(r))
            diff = ["없음"] if not h else [c for c, v in r.items() if h.get(c) != v
                                        and not (isinstance(v, float) and h.get(c) is not None and abs(h[c] - v) < 0.006)]
            if diff:
                bad += 1
                print(r["corp_name"], key(r), diff[:6])
        extra = [k for k, r in now.items() if k not in {key(r) for r in x["new"]} and moved(x["corp"], r)
                 and FY.period(x["corp"], k[0], k[1]) is not None]
        if extra:
            print(x["corp"], "남은 옛 이름", extra)
    print(f"견준 행 {tot} · 다름 {bad}")


if __name__ == "__main__":
    folder, mode = sys.argv[1], sys.argv[2]
    _os.makedirs(folder, exist_ok=True)
    if mode == "--build":
        build(folder, sys.argv[3:])
    elif mode == "--apply":
        apply(get_supabase_client(), folder)
    else:
        check(get_supabase_client(), folder)
