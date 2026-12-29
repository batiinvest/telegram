"""
저장된 재무상태표 세 합계(자산총계·부채총계·자본총계)가 비었거나 서로 안 맞는 행 바로잡기 (2026-12-29 일회성).

까닭: 회사가 합계 줄을 '자산'·'부채계'·'분기말자본'처럼 부르면 빈칸이 되거나 '부채와자본총계'(= 자산총계)를 총자본이나
부채총계로 읽었다. 수집기는 collect_financials._bs_totals로 고쳤고, 이미 저장된 행(2021~2026)은 이 스크립트로 고친다.
- 고칠 행: 셋 가운데 하나라도 비었거나 자산 ≠ 부채 + 자본인 행.
- 값: DART 두 자료(전체 재무제표 fnlttSinglAcntAll · 다중회사 주요계정 fnlttMultiAcnt)를 따로 받아 견준다.
  둘 다 셋이 맞으면 같아야 쓰고, 한쪽만 맞으면 그쪽을 쓴다. 둘 다 안 맞는 보고서(회사가 틀리게 낸 것)는 적힌 줄 그대로.
- 외화 공시는 저장된 칸(이미 원화) ÷ DART 금액을 환율로 써서 옮긴다. 이웃 분기 자산의 100배가 넘으면(단위 오류) 건너뛴다.
- 부채비율·ROE·ROA도 다시 계산하고, 종목의 가장 최근 분기는 비어 있던 지배지분도 채운다.
- 넣기 전에 저장된 값이 그 사이 바뀌지 않았는지 보고, 바꾸기 전 값은 계획 파일에 함께 남는다.

사용 (서버 /home/kjhofone, DIR = 받은 파일을 둘 폴더):
  python3 scripts/fix_bs_totals.py DIR --scan     # 고칠 행 찾기 → todo.json (DB는 읽기만)
  python3 scripts/fix_bs_totals.py DIR --fetch    # DART에서 받기 → single.jsonl · multi.jsonl (다시 돌리면 이어서)
  python3 scripts/fix_bs_totals.py DIR --plan     # 넣을 값 정하기 → plan.jsonl
  python3 scripts/fix_bs_totals.py DIR --apply [--limit 5]
  python3 scripts/fix_bs_totals.py DIR --check    # 다시 읽어 계획과 견주기
"""
import os as _os
import sys
sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import argparse
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv
load_dotenv('/home/kjhofone/.env')

import pandas as pd

import collect_financials as CF
import fiscal_year
from collect_utils import safe_execute
from db_client import get_supabase_client
from db_utils import fetch_all_pages
from scripts.backfill_parent_equity import URL, session

T3 = tuple(CF._BS_TOTALS)
RATIOS = ("debt_ratio", "roe", "roa")
SEL = ",".join(("id", "stock_code", "corp_code", "corp_name", "bsns_year", "quarter", "fs_div", "net_income",
                "parent_equity") + T3 + RATIOS)
YEARS = ("2021", "2022", "2023", "2024", "2025", "2026")
MULTI = "https://opendart.fss.or.kr/api/fnlttMultiAcnt.json"


def pos(r):
    return int(r["bsns_year"]) * 4 + int(str(r["quarter"])[-1])


def mkey(r):
    return "|".join((r["corp_code"], r["bsns_year"], r["quarter"], r["fs_div"]))


def scan(sb):
    with ThreadPoolExecutor(2) as ex:
        rows = [r for rs in ex.map(lambda y: fetch_all_pages(
            sb.table("financials").select(SEL).eq("bsns_year", y).order("id")), YEARS) for r in rs]
    by = defaultdict(list)
    for r in rows:
        by[r["stock_code"]].append(r)
    todo = []
    for r in rows:
        if CF._totals_ok(r):
            continue
        near = [x for x in by[r["stock_code"]] if x["total_assets"] and x["id"] != r["id"] and x["fs_div"] == r["fs_div"]]
        near.sort(key=lambda x: abs(pos(x) - pos(r)))
        todo.append({**r, "near": near[0]["total_assets"] if near else None,
                     "latest": pos(r) == max(map(pos, by[r["stock_code"]]))})
    print(f"전체 {len(rows)}행 · 고칠 후보 {len(todo)}행")
    return todo


def _get(url, p):
    for i in range(3):
        try:
            return session().get(url, params={"crtfc_key": CF.DART_API_KEY, **p}, timeout=25).json()
        except Exception as e:   # 오류 글에 주소(키)가 들어 있어 종류만 적는다
            err = type(e).__name__
            time.sleep(2 * (i + 1))
    return {"status": err}


def fetch_single(r):
    j = _get(URL, dict(corp_code=r["corp_code"], bsns_year=r["bsns_year"],
                       reprt_code=fiscal_year.report_code(r["corp_code"], r["bsns_year"], r["quarter"]), fs_div=r["fs_div"]))
    rows = j.get("list") or []
    return {"id": r["id"], "st": j.get("status"), "ccy": rows[0].get("currency") if rows else None,
            "bs": [[x.get("account_id"), x.get("account_nm"), x.get("thstrm_amount"), x.get("ord")]
                   for x in rows if x.get("sj_div") == "BS"]}


def fetch_multi(w):
    y, q, i, corps = w
    j = _get(MULTI, dict(corp_code=",".join(corps), bsns_year=y, reprt_code=CF.QUARTER_REPORT[q][0]))
    out = {}
    for x in j.get("list") or []:
        if x.get("sj_div") == "BS":
            out.setdefault(mkey({**x, "bsns_year": y, "quarter": q}), {}).setdefault(
                x["account_nm"].replace(" ", ""), x["thstrm_amount"])
    return {"k": [y, q, i], "st": j.get("status"), "o": out}


def fetch(d, todo):
    by = defaultdict(set)
    for r in todo:
        if not fiscal_year.segments(r["corp_code"]):      # 결산월이 12월이 아닌 회사는 분기마다 보고서 종류가 달라 따로만 받는다
            by[(r["bsns_year"], r["quarter"])].add(r["corp_code"])
    groups = [(y, q, i, sorted(c)[i:i + 40]) for (y, q), c in sorted(by.items()) for i in range(0, len(c), 40)]
    have = {tuple(x["k"]) for x in read(d, "multi.jsonl")}
    done = {x["id"] for x in read(d, "single.jsonl")}
    for name, fn, work in (("multi.jsonl", fetch_multi, [g for g in groups if g[:3] not in have]),
                           ("single.jsonl", fetch_single, [r for r in todo if r["id"] not in done])):
        bad = Counter()
        with open(_os.path.join(d, name), "a", encoding="utf-8") as f, ThreadPoolExecutor(4) as ex:
            for x in ex.map(fn, work):
                if x["st"] in ("000", "013"):    # 013 = DART에 자료 없음
                    f.write(json.dumps(x, ensure_ascii=False) + "\n")
                else:
                    bad[x["st"]] += 1
        print(name, "받음", len(work) - sum(bad.values()), "실패", dict(bad), flush=True)


def official(bs, multi):
    """(전체 재무제표 줄, 주요계정) → ([자산, 부채, 자본], 어느 자료인지). 못 구한 칸은 None."""
    df = pd.DataFrame([("BS", *x) for x in bs], columns=["sj_div", "account_id", "account_nm", "thstrm_amount", "ord"])
    one = CF._bs_totals(df)
    two = {c: CF.parse_amount(str(multi.get(n) or "")) for c, n in zip(T3, ("자산총계", "부채총계", "자본총계"))}
    if one and CF._totals_ok(two):
        return ([one[c] for c in T3], "두 자료 같음") if one == two else ([None] * 3, "두 자료 다름")
    if one or CF._totals_ok(two):
        return [(one or two)[c] for c in T3], "한 자료"
    line = {c: a for c, (a, _) in CF._pick_accounts(df, lambda r: CF.parse_amount(str(r["thstrm_amount"])), T3).items()}
    if line.get("total_equity") is None:
        line["total_equity"] = CF._std_total_equity(df)
    return [line.get(c) for c in T3], "보고서가 안 맞음"


def decide(r, x, multi):
    """고칠 행 하나 → (바꿀 칸, 까닭). 바꿀 것이 없으면 ({}, 까닭)."""
    val, why = official(x["bs"], multi)
    if val[2] is None or not val[0]:            # 자산이 0이거나 빈 보고서(코스나인 2026 1분기)는 믿지 않는다
        return {}, why if why == "두 자료 다름" else "DART에 값 없음"
    if (x["ccy"] or "KRW") != "KRW":
        a, e = r["total_assets"], r["total_equity"]
        have = (e, val[2]) if e and e != a else (a, val[0])
        if not have[0] or not have[1]:
            return {}, "외화인데 저장된 값 없음"
        val = [v if v is None else int(round(v * have[0] / have[1])) for v in val]
        why += "·외화"
    if val[0] and r["near"] and not 0.01 < val[0] / r["near"] < 100:
        return {}, "이웃 분기와 단위가 다름"
    new = {c: v for c, v in zip(T3, val) if v is not None and v != r[c]}
    if r["latest"] and r["parent_equity"] is None and x["bs"]:
        df = pd.DataFrame([("BS", *b) for b in x["bs"]], columns=["sj_div", "account_id", "account_nm", "thstrm_amount", "ord"])
        p = CF._pick_parent_equity(df, r["fs_div"])["parent_equity"]
        if p is not None and (x["ccy"] or "KRW") == "KRW":
            new["parent_equity"] = p
    if any(c in new for c in T3):
        ratio = CF.calc_ratios({k: v for k, v in {**r, **new}.items() if k in T3 + ("net_income",)})
        for k in ("total_liabilities",) + RATIOS:   # 부채 줄이 없는 보고서는 수집기처럼 자산 − 자본
            if ratio.get(k) is not None and ratio[k] != r[k]:
                new[k] = ratio[k]
    return new, why


def read(d, name):
    p = _os.path.join(d, name)
    if not _os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def plan(d, todo):
    single = {x["id"]: x for x in read(d, "single.jsonl")}
    multi = {k: v for x in read(d, "multi.jsonl") for k, v in x["o"].items()}
    n = Counter()
    with open(_os.path.join(d, "plan.jsonl"), "w", encoding="utf-8") as f:
        for r in todo:
            new, why = decide(r, single.get(r["id"]) or {"bs": [], "ccy": None}, multi.get(mkey(r)) or {})
            n[(why, "고침" if new else "그대로")] += 1
            f.write(json.dumps({**r, "new": new, "why": why}, ensure_ascii=False) + "\n")
    for k, v in n.most_common():
        print(v, *k)


def stored(sb, ids):
    out = {}
    for i in range(0, len(ids), 200):
        for r in safe_execute(sb.table("financials").select(SEL).in_("id", ids[i:i + 200]), label="financials").data:
            out[r["id"]] = r
    return out


def apply(sb, d, limit):
    todo = [p for p in read(d, "plan.jsonl") if p["new"]]
    now = stored(sb, [p["id"] for p in todo])
    same = [p for p in todo if p["id"] in now and all(now[p["id"]][c] == p[c] for c in T3 + ("net_income", "parent_equity"))]
    print(f"계획 {len(todo)} · 받은 뒤 바뀌었거나 이미 넣은 행 {len(todo) - len(same)}", flush=True)
    same = same[:limit] if limit else same
    t = time.time()
    with ThreadPoolExecutor(3) as ex:
        list(ex.map(lambda p: safe_execute(sb.table("financials").update(p["new"]).eq("id", p["id"]), label="재무 합계"), same))
    print(f"넣음 {len(same)} · {time.time() - t:.0f}초")


def check(sb, d):
    todo = [p for p in read(d, "plan.jsonl") if p["new"]]
    now, n = stored(sb, [p["id"] for p in todo]), Counter()
    for p in todo:
        ok = all(now[p["id"]][k] == v for k, v in p["new"].items())
        n["같음" if ok else "다름"] += 1
        if not ok and n["다름"] <= 10:
            print("다름", p["corp_name"], p["bsns_year"], p["quarter"], p["new"], {k: now[p["id"]][k] for k in p["new"]})
    print(dict(n))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    for a in ("scan", "fetch", "plan", "apply", "check"):
        ap.add_argument("--" + a, action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    client = get_supabase_client()
    path = _os.path.join(a.dir, "todo.json")
    if a.scan:
        _os.makedirs(a.dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(scan(client), fp, ensure_ascii=False)
    if a.fetch or a.plan:
        with open(path, encoding="utf-8") as fp:
            rows = json.load(fp)
        if a.fetch:
            fetch(a.dir, rows)
        if a.plan:
            plan(a.dir, rows)
    if a.apply:
        apply(client, a.dir, a.limit)
    if a.check:
        check(client, a.dir)
