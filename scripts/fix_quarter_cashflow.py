"""
2026년 2·3분기 현금흐름 바로잡기 (2026-12-29 일회성).

매일 수집 길(run_by_corp_codes)이 2026-09-04(9f0bf6d) 전까지 2분기 현금흐름에서 1분기를 빼지 않아, 8월에 저장된 2분기가
상반기 합계였다. 3분기는 9개월 누적 − (1분기 + 저장된 2분기)로 만들어 1분기만큼 모자랐다(1~3분기 합은 맞음).

  1) scan  반기(11012) · 3분기(11014) 보고서의 누적 영업 · 투자 · 재무 현금흐름을 받아 둔다 (DART 1행 1번, 이어 받기 가능)
  2) fix   저장된 2분기가 반기 누적과 같은 행만 1분기를 빼고, 3분기에는 1분기를 더한다. 설비투자 · 상각비도 같이, 파생값은 다시 계산.
           3분기는 고친 값이 9개월 누적 − 반기 누적과 맞을 때만 저장한다. 바꾸기 전 행은 폴더의 old.jsonl.

사용:  python3 scripts/fix_quarter_cashflow.py 폴더 --scan Q2|Q3   |   폴더 --fix [--apply]   |   폴더 --check
"""
import os as _os
import sys
sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import json
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import requests
from dotenv import load_dotenv
load_dotenv('/home/kjhofone/.env')

import collect_financials as CF
import fiscal_year
from collect_utils import safe_execute
from db_client import get_supabase_client
from db_utils import fetch_all_pages

URL = "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
YEAR = "2026"
MAIN = CF.CASHFLOW_COLS[:3]                     # 영업 · 투자 · 재무
IDS = {"ifrs-full_CashFlowsFromUsedIn%sActivities" % k: c for k, c in zip(("Operating", "Investing", "Financing"), MAIN)}


def near(a, b):
    return abs(a - b) <= max(2e6, abs(b) * 1e-4)


def kind(stored, ytd, before):
    """저장된 분기 값 셋이 '맞음'(누적 − 앞 분기 합)인지 '합계'(누적 그대로)인지. 못 가리면 None."""
    got = set()
    for c in MAIN:
        s, y, b = stored.get(c), ytd.get(c), before.get(c)
        if None in (s, y, b) or near(y, y - b):      # 앞 분기가 0에 가까우면 둘이 같다
            continue
        got.add("맞음" if near(s, y - b) else "합계" if near(s, y) else "?")
    return got.pop() if len(got) == 1 and "?" not in got else None


def fixed(row, prev, sign):
    """현금흐름 칸에 prev를 더하거나(sign=1) 빼고(−1) 파생값을 다시 계산한 칸들."""
    out = {c: row[c] + sign * prev[c] for c in CF.CASHFLOW_COLS if row.get(c) is not None and prev.get(c) is not None}
    new = {**row, **out}
    out.update({c: CF.calc_cashflow_derived(new).get(c) for c in CF.DERIVED_CF_COLS})
    return {c: v for c, v in out.items() if v != row.get(c)}


def load(sb):
    cols = "id,corp_code,stock_code,corp_name,quarter,fs_div,is_cumulative,operating_profit,net_income," + ",".join(
        CF.CASHFLOW_COLS + CF.DERIVED_CF_COLS)
    with ThreadPoolExecutor(3) as ex:
        parts = list(ex.map(lambda q: fetch_all_pages(sb.table("financials").select(cols).eq("bsns_year", YEAR)
                                                      .eq("quarter", q).order("id")), ("Q1", "Q2", "Q3")))
    by, other = defaultdict(dict), fiscal_year.known()   # 12월 결산이 아닌 회사는 fix_fiscal_quarters가 이미 고침
    for r in (r for p in parts for r in p):
        if r["corp_code"] not in other and not r["is_cumulative"]:
            by[(r["corp_code"], r["fs_div"])][r["quarter"]] = r
    return by


def read(folder, q):
    p = f"{folder}/{q}.jsonl"
    return {tuple(x["k"]): x["v"] for x in map(json.loads, open(p))} if _os.path.exists(p) else {}


def scan(folder, q, keys):
    done, local, lock, stop, t = read(folder, q), threading.local(), threading.Lock(), [], time.time()
    todo = [k for k in sorted(keys) if k not in done]
    print("대상", len(keys), "남음", len(todo), flush=True)
    with open(f"{folder}/{q}.jsonl", "a") as f, ThreadPoolExecutor(4) as ex:
        def one(k):
            if stop:
                return
            s = local.s = getattr(local, "s", None) or requests.Session()
            for i in range(3):
                try:
                    j = s.get(URL, params=dict(crtfc_key=CF.DART_API_KEY, corp_code=k[0], bsns_year=YEAR,
                                               reprt_code=CF.QUARTER_REPORT[q][0], fs_div=k[1]), timeout=25).json()
                except Exception:                         # 오류 글에 주소(키)가 들어 있어 찍지 않는다
                    j = {}
                if j.get("status") == "020":
                    stop.append(1)
                    return
                if j.get("status") in ("000", "013"):
                    break
                time.sleep(1 + i)
            else:
                return
            v = {}
            for x in j.get("list", []):
                c = IDS.get(x["account_id"].replace("ifrs_", "ifrs-full_"))
                if x["sj_div"] == "CF" and c and c not in v and x.get("currency", "KRW") == "KRW":
                    a = CF.parse_amount(x["thstrm_amount"])
                    if a is not None:
                        v[c] = a
            with lock:
                f.write(json.dumps({"k": k, "v": v}) + "\n")
        list(ex.map(one, todo))
    print("끝", "DART 한도" if stop else "", f"{time.time() - t:.0f}초", flush=True)


def plan(by, h1, m9):
    """[(행, 바꿀 칸)], 세기, 살펴볼 행"""
    up, n, odd = [], Counter(), []
    for k, v in by.items():
        q1, q2, q3 = v.get("Q1"), v.get("Q2"), v.get("Q3")
        if not q1 or not q2 or k not in h1:
            continue
        a = kind(q2, h1[k], q1)
        n["2분기 " + str(a)] += 1
        if a is None:
            odd.append((q2["corp_name"], k[1], "2분기"))
        if a != "합계":
            continue
        up.append((q2, fixed(q2, q1, -1)))
        if not q3:
            n["3분기 없음"] += 1
            continue
        good = {c: (m9.get(k, {}).get(c), h1[k].get(c)) for c in MAIN}
        new = {c: q3[c] + q1[c] for c in MAIN if q3[c] is not None and q1[c] is not None}
        chk = [near(new[c], n9 - h) for c, (n9, h) in good.items() if c in new and None not in (n9, h)]
        if chk and all(chk):
            up.append((q3, fixed(q3, q1, 1)))
            n["3분기 고침"] += 1
        else:
            n["3분기 확인 필요"] += 1
            odd.append((q3["corp_name"], k[1], "3분기", {c: (q3[c], q1[c], good[c]) for c in MAIN}))
    return up, n, odd


if __name__ == "__main__":
    folder, args = sys.argv[1], sys.argv[2:]
    _os.makedirs(folder, exist_ok=True)
    s = get_supabase_client()
    data = load(s)
    if "--scan" in args:
        q = args[args.index("--scan") + 1]
        keys = {k for k, v in data.items() if "Q1" in v and "Q2" in v}
        if q == "Q3":
            h = read(folder, "Q2")
            keys = {k for k in keys if "Q3" in data[k] and k in h and kind(data[k]["Q2"], h[k], data[k]["Q1"]) == "합계"}
        scan(folder, q, keys)
    elif "--check" in args:
        h, m = read(folder, "Q2"), read(folder, "Q3")
        n = Counter()
        for k, v in data.items():
            if k in h and "Q1" in v and "Q2" in v:
                n["2분기 " + str(kind(v["Q2"], h[k], v["Q1"]))] += 1
                if k in m and "Q3" in v:
                    n["3분기 " + str(kind(v["Q3"], m[k], h[k]))] += 1
        print(dict(n))
    else:
        up, n, odd = plan(data, read(folder, "Q2"), read(folder, "Q3"))
        print(dict(n), "바꿀 행", len(up), "칸", sum(len(u) for _, u in up))
        for o in odd[:40]:
            print("  ", o)
        if "--apply" in args:
            with open(f"{folder}/old.jsonl", "a") as f:
                for r, u in up:
                    f.write(json.dumps({**r, "new": u}, ensure_ascii=False) + "\n")
            t = time.time()
            with ThreadPoolExecutor(3) as ex:
                list(ex.map(lambda x: safe_execute(s.table("financials").update(x[1]).eq("id", x[0]["id"]), label="현금흐름"),
                            [x for x in up if x[1]]))
            print("저장", f"{time.time() - t:.0f}초")
