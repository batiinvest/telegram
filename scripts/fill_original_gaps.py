"""
원본에는 값이 있는데 우리 financials에 비어 있던 손익 채우기 (2026-12-29 일회성).

  --prior      전년 같은 분기 행이 없는 분기(대부분 새로 상장한 회사) → 그 보고서의 비교 칸(전기 같은 분기)으로 전년 손익 행을
               만들고, 그 분기의 전년 대비를 채운다. 이미 있는 금액은 건드리지 않는다.
  --recollect  매출이 비어 있거나(보험사 · 계정 이름을 못 읽던 때 받은 행) 분기 칸에 누적이 든 것으로 보이는 분기를
               고친 수집기로 다시 받는다(종목은 아래 BLANK · YTD). 분기 차례대로(4분기·누적 분기는 앞 분기 값을 쓴다).

  --wrong F    영업이익 · 순이익을 다른 줄에서 읽던 행(은행 · 증권 · 보험사의 '계속영업손익' 등, CF._NOT_OP)을 다시 받는다.
               F = {"2026Q2": [종목코드, …]} — DART 주요 계정(fnlttMultiAcnt)과 저장값을 견줘 찾은 목록. 그 해 4분기와
               보험사는 전부 함께 받는다. 바꾸기 전 행은 F.old.jsonl에 남긴다.

  --q4         연결을 사업보고서에서 처음 낸 해의 4분기 → 별도 연간 − 별도 누적으로 별도 4분기 행을 더한다.
  --growth     앞의 셋으로 새로 낼 수 있게 된 전년 대비·직전 분기 대비를 비어 있던 칸에만 채운다.

사용 (서버 /home/kjhofone):  python3 scripts/fill_original_gaps.py --recollect|--q4|--prior|--growth [--apply] [--part 0/3]
"""
import os as _os
import sys
sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import json
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv
load_dotenv('/home/kjhofone/.env')

import collect_financials as CF
from collect_utils import safe_execute
from db_client import get_supabase_client
from db_utils import fetch_all_pages
from scripts.fix_fiscal_quarters import Dart

FIRST = ("2023", "Q1")          # 국면은 2024년부터 매긴다 → 전년 값은 2023년부터 필요
AMT = ("revenue", "operating_profit", "net_income")
GROWTH = tuple(f"{a}_{b}" for a in ("revenue", "op_profit", "net_income") for b in ("yoy", "qoq"))


def load(sb):
    act = {r["corp_code"]: r["name"] for r in fetch_all_pages(
        sb.table("companies").select("corp_code,name").eq("active", True).order("code")) if r.get("corp_code")}
    with ThreadPoolExecutor(2) as ex:
        rows = [r for rs in ex.map(lambda y: fetch_all_pages(sb.table("financials").select(
            "id,corp_code,stock_code,corp_name,bsns_year,quarter,fs_div,is_cumulative,report_type," + ",".join(AMT + GROWTH))
            .eq("bsns_year", y).order("id")), ("2021", "2022", "2023", "2024", "2025", "2026")) for r in rs]
    by = defaultdict(dict)
    for r in rows:
        if r["corp_code"] in act and not CF.is_reit(r["corp_name"]):
            k = (r["bsns_year"], r["quarter"])
            if k not in by[r["corp_code"]] or r["fs_div"] == "CFS":
                by[r["corp_code"]][k] = r
    return by


def prior(sb, by, do, part):
    todo = [(c, k) for c, v in sorted(by.items()) for k in sorted(v)
            if v[k]["report_type"] not in ("사업보고서", CF.PRIOR_TYPE) and (str(int(k[0]) - 1), k[1]) >= FIRST
            and (str(int(k[0]) - 1), k[1]) not in v]
    todo = todo[part[0]::part[1]]
    print("전년 같은 분기가 없는 분기", len(todo), flush=True)
    t, n, done = time.time(), 0, []

    def one(w):
        c, k = w
        r, dart = by[c][k], Dart()
        row = CF.collect_one(dart, c, r["stock_code"], r["corp_name"], *k)
        p = row and CF._PRIOR.get((c, *k))
        return c, k, p if p and not has(dart, c, p["bsns_year"], p["quarter"]) else None, row and row["fs_div"]
    has, CF._dart_has = CF._dart_has, lambda *a: False      # 위에서 나란히 확인했으므로 저장할 때 다시 묻지 않는다
    with ThreadPoolExecutor(4) as ex:
        for i in range(0, len(todo), 60):
            got = [(c, k, p, fs) for c, k, p, fs in ex.map(one, todo[i:i + 60]) if p and fs == by[c][k]["fs_div"]]
            if do and got:
                n += CF.fill_prior_year(sb, Dart(), [{"corp_code": c, "bsns_year": k[0], "quarter": k[1]} for c, k, _, _ in got])
            done += got
            CF._PRIOR.clear()
            print(i + 60, "비교 칸 있음", len(done), "넣음", n, f"{time.time() - t:.0f}초", flush=True)


def first_consolidated_q4(sb, by, do):
    rows = fetch_all_pages(sb.table("financials").select("corp_code,stock_code,corp_name,bsns_year,quarter,fs_div,is_cumulative")
                           .eq("quarter", "Q4").eq("fs_div", "CFS").eq("is_cumulative", True).order("id"))
    have = {(r["corp_code"], r["bsns_year"]) for r in fetch_all_pages(
        sb.table("financials").select("corp_code,bsns_year").eq("quarter", "Q4").eq("fs_div", "OFS")
        .eq("is_cumulative", False).order("id"))}
    rows = [r for r in rows if r["corp_code"] in by and (r["corp_code"], r["bsns_year"]) not in have]
    print("4분기를 못 떼어 낸 연결 사업보고서", len(rows), flush=True)
    with ThreadPoolExecutor(3) as ex:
        got = [x for x in ex.map(lambda r: CF.separate_annual(Dart(), r), rows) if x]
    CF._PRIOR.clear()
    print("별도 4분기", len(got), [(r["corp_name"], r["bsns_year"], r["revenue"], r["operating_profit"]) for r in got[:8]], flush=True)
    if do and got:
        CF.batch_upsert(sb, "financials", got, "corp_code,bsns_year,quarter,fs_div", chunk=50, progress_label="별도 4분기")


def growth(sb, by, do):
    """전년·직전 분기가 새로 생겨 비어 있던 성장률이 채워지는 행 — 비어 있던 칸만."""
    up = []
    for v in by.values():
        cache = {next(iter(v.values()))["stock_code"]: {(r["bsns_year"], r["quarter"], r["fs_div"]): r for r in v.values()}}
        for r in v.values():
            g = {k: x for k, x in CF.calculate_growth_rates(cache, r).items() if x is not None and r.get(k) is None}
            if g:
                up.append((r["id"], g))
    print("성장률을 채울 행", len(up), flush=True)
    if do:
        with ThreadPoolExecutor(3) as ex:
            list(ex.map(lambda u: safe_execute(sb.table("financials").update(u[1]).eq("id", u[0]), label="성장률"), up))


# 매출이 비어 있는데 고친 수집기로는 읽히는(읽힐 수 있는) 종목. 은행 · 증권 · 카드 · 캐피탈은 DART에 순액만 적어 매출을 만들 수 없어 뺐다
BLANK = ("000370 000400 000540 000810 001450 003690 005830 031210 032830 085620 088350 "        # 보험
         "001290 276040 476080 486990 "                                                          # 상상인증권 · 스코넥 · M83 · 노타
         "045660 052770 070300 136490 187660 214610 219750 261780 288330 299660 323990 347700 365270 378800 397030 "
         "462350 476830 900250").split()
# 분기 칸에 누적을 적은 보고서(원본 분기값과 대조해 확인) — (연도, 분기): 종목
YTD = {("2021", "Q2"): ["004920"], ("2021", "Q3"): ["018310"], ("2022", "Q3"): ["134580"], ("2024", "Q2"): ["000210"],
       ("2024", "Q3"): ["000210"], ("2025", "Q2"): ["388210"], ("2026", "Q2"): ["489460", "365330"]}


def recollect(sb, by, do):
    want, corp = defaultdict(set), {}
    for c, v in by.items():
        code = next(iter(v.values()))["stock_code"]
        corp[code] = c
        for k, r in v.items():
            if code in BLANK and k >= FIRST and r["revenue"] is None and r["report_type"] != CF.PRIOR_TYPE:
                want[k].add(c)
    for k, codes in YTD.items():
        want[k] |= {corp[x] for x in codes if x in corp}
    CF.OpenDartReader = lambda key: Dart()       # 분기마다 회사 목록을 새로 읽지 않게(서버에서 20초씩 걸린다)
    for k in sorted(want):
        print(k, len(want[k]), flush=True)
        if do:
            CF.run_by_corp_codes(sorted(want[k]), *k)


def wrong(sb, by, do, path, part):
    corp = {next(iter(v.values()))["stock_code"]: c for c, v in by.items()}
    want = defaultdict(set)
    for p, codes in json.load(open(path)).items():
        for c in codes:
            if c in corp:
                want[(p[:4], p[4:])].add(corp[c])
                if (p[:4], "Q4") in by[corp[c]]:
                    want[(p[:4], "Q4")].add(corp[c])
    for c in BLANK[:11]:                                 # 보험사
        for k, r in by.get(corp.get(c), {}).items():
            if k >= FIRST and r["report_type"] != CF.PRIOR_TYPE:
                want[k].add(corp[c])
    who = sorted({c for v in want.values() for c in v})
    print("회사", len(who), "행", sum(map(len, want.values())), flush=True)
    if do:
        with open(f"{path}.{part[0]}.old.jsonl", "w", encoding="utf8") as f:
            for i in range(0, len(who), 40):
                for r in fetch_all_pages(sb.table("financials").select("*").in_("corp_code", who[i:i + 40]).order("id")):
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
    t = time.time()
    for k in sorted(want):
        cs, d = sorted(want[k])[part[0]::part[1]], Dart()
        print(k, len(cs), f"{time.time() - t:.0f}초", flush=True)
        if not do or not cs:
            continue

        def ahead(c):                                    # 보고서를 나란히 받아 두고 저장은 평소 길로
            for fs in ("CFS", "OFS"):
                if len(d.finstate_all(c, k[0], CF.QUARTER_REPORT[k[1]][0], fs)):
                    return k[1] == "Q4" and d.finstate_all(c, k[0], "11014", fs)
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(ahead, cs))
        CF.OpenDartReader = lambda key: d
        CF.run_by_corp_codes(cs, *k)


if __name__ == "__main__":
    s, args = get_supabase_client(), sys.argv[1:]
    do = "--apply" in args
    pt = tuple(map(int, args[args.index("--part") + 1].split("/"))) if "--part" in args else (0, 1)
    data = load(s)
    if "--prior" in args:
        prior(s, data, do, pt)
    elif "--q4" in args:
        first_consolidated_q4(s, data, do)
    elif "--wrong" in args:
        wrong(s, data, do, args[args.index("--wrong") + 1], pt)
    elif "--growth" in args:
        growth(s, data, do)
    else:
        recollect(s, data, do)
