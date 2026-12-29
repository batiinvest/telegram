"""
감가상각비 · 무형자산상각비 바로잡기 (2026-12-29 일회성, 2021년~).

collect_financials가 (가) 현금흐름표의 상각 줄 가운데 먼저 나온 한 줄만 읽고(사용권자산 몫만 저장된 117곳),
(나) 손익계산서 줄이 있으면 그 분기 금액을 누적으로 여겨 앞 분기를 또 뺐다(2 · 3분기가 0에 가까움).
지금은 _pick_da가 줄들을 더한다. 저장된 지난 행을 같은 규칙으로 다시 계산한다.

  --fetch [N]  DART에서 상각 줄만 받아 폴더의 lines.jsonl에 쌓는다(저장 안 함, 최대 N번, 이어 받기 가능)
     1차: 회사마다 2025 · 2022 사업보고서(지난 두 해 금액이 함께 실린다)와 2026년 가장 최근 보고서
     2차: 분기 합이 1차 금액과 다르거나 한 분기만 튀는 해 → 그해 분기 보고서 모두
  (기본)       바꿀 행을 세어 보인다(저장한 뒤 다시 돌리면 0이어야 한다)   --apply  바꾸기 전 행을 old.jsonl에 적고 저장

사용:  python3 scripts/fix_depreciation.py 폴더 [--fetch [N] | --apply]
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
import fiscal_year as FY

URL = "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
C = ("depreciation", "amortization")
QS = ("Q1", "Q2", "Q3", "Q4")
YEARS, NOW = range(2021, 2027), 2026
COLS = ("id,corp_code,stock_code,corp_name,bsns_year,quarter,fs_div,is_cumulative,revenue,operating_profit,net_income,"
        + ",".join(CF.CASHFLOW_COLS + CF.DERIVED_CF_COLS))


def near(a, b):
    return abs(a - b) <= max(2e6, abs(b) * 2e-3)


# ── 받은 줄 ──
def read(folder):
    p = f"{folder}/lines.jsonl"
    return rescale({tuple(x["k"]): x for x in map(json.loads, open(p, encoding="utf8"))}) if _os.path.exists(p) else {}


def rescale(got):
    """금액 단위를 1,000배 · 100만 배로 틀리게 낸 보고서(3S 2022 3분기 · 소프트센 2022 · 다원넥스뷰 2024 2분기)를 되돌린다.
    같은 회사 보고서들의 한 분기치 중앙값과 견준다(수집기는 자산총계로 견준다 — _unit_divisor)."""
    by = defaultdict(list)
    for k, x in got.items():
        s = sum(map(abs, total(x).values()))
        if s:
            by[k[:2]].append((k, s / {"11013": 1, "11012": 2, "11014": 3, "11011": 4}[k[3]]))
    for v in by.values():
        if len(v) < 3:
            continue
        m = sorted(a for _, a in v)[len(v) // 2]
        for k, a in v:
            for d, lo, hi in CF._SCALE_BANDS:
                if m and lo < a / m < hi:
                    print("단위", k, d)
                    for x in got[k]["L"]:
                        for c in ("cur", "add", "frm", "bfe"):
                            n = CF.parse_amount(str(x[c]))
                            x[c] = "" if n is None else str(round(n / d))
    return got


class Rows(list):
    """_pick_da에 넘기는 표 — 보고서 만 장을 판다스로 만들면 서버에서 1분이 넘는다."""
    def iterrows(self):
        return enumerate(self)


def total(rec, col="cur"):
    """보고서 한 장의 상각 금액 {'depreciation': …, 'amortization': …} — col: cur(당기) · frm(전기) · bfe(전전기)."""
    if not rec or not rec["L"]:
        return {}
    df = Rows(dict(sj_div=x["sj"], account_nm=x["nm"], account_id=x["id"], thstrm_amount=x[col],
                   thstrm_add_amount=x["add"] if col == "cur" else "") for x in rec["L"])
    return {c: a for c, (a, _) in CF._pick_da(df, lambda r: CF.parse_amount(str(r["thstrm_amount"]))).items()}


def source(rec):
    """칸마다 현금흐름표 줄로 정한 값인가. 손익계산서 값(판관비 몫일 수 있다)과는 빼지 않는다."""
    cf = total({**rec, "L": [x for x in rec["L"] if x["sj"] == "CF"]})
    return {c: cf.get(c) == a for c, a in total(rec).items()}


def ytd(got, corp, fs, year, q):
    """달력 분기까지의 누적(원화). 보고서가 없으면 None, 상각 줄이 없으면 {}."""
    rec = got.get((corp, fs, str(year), FY.report_code(corp, year, q)))
    if rec is None or rec["st"] != "000":
        return None
    v = total(rec)
    if v and rec["c"] != "KRW" and not CF._to_krw(v, rec["c"], str(year), q, cumulative=True, period=FY.period(corp, year, q)):
        return None
    return v


def steady(rows, whole, n):
    """저장된 분기 값이 보고서 금액 whole과 맞고(합), 한 분기만 튀지 않는가."""
    for c, lo, hi in ((C[0], .5, 1.7), (C[1], .3, 2.5)):
        s, a = [r[c] for r in rows], whole.get(c)
        if a is None and all(x is None for x in s):
            continue
        if a is None or len(s) != n or None in s or not near(sum(s), a):
            return False
        if a > 2e7 and not all(lo * a / n <= x <= hi * a / n for x in s):
            return False
    return True


# ── DART ──
class Fetch:
    def __init__(self, folder, limit):
        self.path, self.left, self.stop = f"{folder}/lines.jsonl", limit, ""
        self.lock, self.local = threading.Lock(), threading.local()

    def one(self, k):
        with self.lock:
            if self.stop or self.left <= 0:
                self.stop = self.stop or "정한 횟수"
                return
            self.left -= 1
        s = self.local.s = getattr(self.local, "s", None) or requests.Session()
        for i in range(3):
            try:
                j = s.get(URL, params=dict(crtfc_key=CF.DART_API_KEY, corp_code=k[0], bsns_year=k[2], reprt_code=k[3],
                                           fs_div=k[1]), timeout=25).json()
            except Exception:                             # 오류 글에 주소(키)가 들어 있어 찍지 않는다
                j = {}
            if j.get("status") == "020":
                self.stop = "DART 하루 한도"
                return
            if j.get("status") in ("000", "013"):
                break
            time.sleep(1 + i)
        else:
            return
        rows = j.get("list") or []
        L = [dict(sj=x["sj_div"], nm=x["account_nm"], id=x.get("account_id") or "", cur=x.get("thstrm_amount") or "",
                  add=x.get("thstrm_add_amount") or "", frm=x.get("frmtrm_amount") or "", bfe=x.get("bfefrmtrm_amount") or "")
             for x in rows if "상각" in x["account_nm"] and x["sj_div"] in ("CF", "IS", "CIS")]
        out = dict(k=k, st=j["status"], c=(rows[0].get("currency") or "KRW") if rows else "KRW", L=L)
        with self.lock, open(self.path, "a") as f:
            f.write(json.dumps(out, ensure_ascii=False) + "\n")

    def run(self, keys, label):
        t = time.time()
        with ThreadPoolExecutor(3) as ex:
            list(ex.map(self.one, keys))
        print(label, "대상", len(keys), "남은 횟수", self.left, self.stop, f"{time.time() - t:.0f}초", flush=True)


def first(data):
    """1차로 받을 보고서와, 그 보고서로 확인하는 해 {(corp, fs, 해): (보고서, 칸)}."""
    where = {}
    for (corp, fs, y), v in data.items():
        if corp in OTHER or not any(r[c] is not None for r in v.values() for c in C):
            continue
        if y == NOW:
            q = max(v)
            where[corp, fs, y] = ((corp, fs, str(y), CF.QUARTER_REPORT[q][0]), "cur")
        else:
            base = 2025 if y >= 2023 else 2022
            where[corp, fs, y] = ((corp, fs, str(base), "11011"), ("cur", "frm", "bfe")[base - y])
    return where


def second(data, got, where):
    """그해 분기 보고서까지 받아 다시 계산할 (corp, fs, 해)."""
    out = []
    for k, v in sorted(data.items()):
        corp, fs, y = k
        if not any(r[c] is not None for r in v.values() for c in C):
            continue
        if k in where:
            rep, col = where[k]
            rec = got.get(rep)
            whole = total(rec, col) if rec and rec["st"] == "000" and rec["c"] == "KRW" else None
            n = int(max(v)[1]) if y == NOW else 4
            if whole is not None and not any(r["is_cumulative"] for r in v.values()) and steady([v[q] for q in sorted(v)], whole, n):
                continue
        out.append(k)
    return out


def reports(k, v):
    corp, fs, y = k
    return [(corp, fs, str(y), FY.report_code(corp, y, q)) for q in QS[:int(max(v)[1])]]


# ── 저장된 행 ──
def load(sb):
    from db_utils import fetch_all_pages
    q = lambda y: fetch_all_pages(sb.table("financials").select("corp_code").eq("bsns_year", str(y)).or_(
        "depreciation.not.is.null,amortization.not.is.null").order("id"))
    with ThreadPoolExecutor(3) as ex:
        corps = sorted({r["corp_code"] for z in ex.map(q, YEARS) for r in z})
        part = lambda i: fetch_all_pages(sb.table("financials").select(COLS).in_("corp_code", corps[i:i + 20])
                                         .gte("bsns_year", str(YEARS[0])).order("id"))
        rows = [r for z in ex.map(part, range(0, len(corps), 20)) for r in z]
    data = defaultdict(dict)
    for r in rows:
        data[r["corp_code"], r["fs_div"], int(r["bsns_year"])][r["quarter"]] = r
    return data


def values(got, r):
    """행 하나의 새 {감가, 무형}. 보고서가 없어 계산할 수 없으면 None."""
    corp, fs, y, q = r["corp_code"], r["fs_div"], int(r["bsns_year"]), r["quarter"]
    now = ytd(got, corp, fs, y, q)
    if now is None:
        return None
    p = FY.period(corp, y, q)
    n, prev = (p.n, p.prev) if p else (int(q[1]), (y, f"Q{int(q[1]) - 1}"))
    if n == 1 or r["is_cumulative"]:
        return {c: now.get(c) for c in C}
    b = ytd(got, corp, fs, int(prev[0]), prev[1])
    if b is None:
        return None
    s = [source(got[corp, fs, str(int(y2)), FY.report_code(corp, int(y2), q2)]) for y2, q2 in ((y, q), prev)]
    if any(c in s[0] and c in s[1] and s[0][c] != s[1][c] for c in C):
        return dict.fromkeys(C)
    # 앞 보고서에 줄이 없거나 누적이 줄었으면 그 분기 금액을 모른다 → 감가상각비는 비운다
    dep = None if None in (now.get(C[0]), b.get(C[0])) or now[C[0]] < b[C[0]] else now[C[0]] - b[C[0]]
    return {C[0]: dep, C[1]: None if now.get(C[1]) is None else now[C[1]] - (b.get(C[1]) or 0)}


def change(r, v):
    """바꿀 칸들. 파생값은 다시 계산한다."""
    v = {c: r[c] if None not in (r[c], v[c]) and near(r[c], v[c]) else v[c] for c in C}
    d = CF.calc_cashflow_derived({**r, **v})
    out = {**v, **{c: d.get(c) for c in ("da", "ebitda", "fcf_indirect")}}
    if r["fcf_direct"] is None:
        out["fcf"] = d.get("fcf")
    return {c: x for c, x in out.items() if x != r.get(c)}


def plan(data, got, todo):
    up, n, odd, again = [], Counter(), [], set(todo)
    for k in sorted(data):
        for q, r in sorted(data[k].items()):
            if r["operating_cashflow"] is None and r[C[0]] is None and r[C[1]] is None:
                continue                                  # 전년 비교용 손익 행 등 — 현금흐름을 담지 않는 행
            v = values(got, r) if k in again else {c: r[c] for c in C}
            if v is None:
                n["보고서 없음"] += 1
                continue
            u = change(r, v)
            n["바꿈" if u else "그대로"] += 1
            if not u:
                continue
            if not set(u) & set(C):
                n["파생값만"] += 1
            why = ("값이 사라짐" if any(r[c] is not None and v[c] is None for c in C) else
                   "음수" if any((v[c] or 0) < -2e6 for c in C) else
                   "매출보다 큼" if r["revenue"] and sum(v[c] or 0 for c in C) > abs(r["revenue"]) else "")
            if why:
                n[why] += 1
                odd.append((why, r["corp_name"], k[1], k[2], q, [r[c] for c in C], [v[c] for c in C]))
            up.append((r, u, why))
    return up, n, odd


OTHER = set(FY.known())

if __name__ == "__main__":
    folder, args = sys.argv[1], sys.argv[2:]
    _os.makedirs(folder, exist_ok=True)
    from collect_utils import safe_execute
    from db_client import get_supabase_client
    s = get_supabase_client()
    data = load(s)
    where = first(data)
    got = read(folder)
    if "--fetch" in args:
        i = args.index("--fetch") + 1
        f = Fetch(folder, int(args[i]) if i < len(args) else 9000)
        f.run(sorted({r for r, _ in where.values()} - set(got)), "1차")
        got = read(folder)
        todo = second(data, got, where)
        f.run(sorted({r for k in todo for r in reports(k, data[k])} - set(got)), f"2차({len(todo)}개 해)")
        print("끝", f.stop, flush=True)
        sys.exit()
    todo = second(data, got, where)
    up, n, odd = plan(data, got, todo)
    print("해", len(where) + sum(k not in where for k in todo), "다시 계산", len(todo), dict(n), flush=True)
    for y in YEARS:
        print("  ", y, "바꿀 행", sum(int(r["bsns_year"]) == y for r, _, _ in up), "회사", len({r["corp_code"] for r, _, _ in up if int(r["bsns_year"]) == y}))
    with open(f"{folder}/odd.json", "w") as f:
        json.dump(odd, f, ensure_ascii=False)
    with open(f"{folder}/plan.json", "w") as f:
        json.dump([[r["corp_name"], r["corp_code"], r["fs_div"], r["bsns_year"], r["quarter"], {c: r[c] for c in u}, u, why] for r, u, why in up], f, ensure_ascii=False)
    if "--apply" in args:
        with open(f"{folder}/old.jsonl", "a") as f:
            for r, u, _ in up:
                f.write(json.dumps({**r, "new": u}, ensure_ascii=False) + "\n")
        t = time.time()
        with ThreadPoolExecutor(3) as ex:
            list(ex.map(lambda x: safe_execute(s.table("financials").update(x[1]).eq("id", x[0]["id"]), label="감가상각비"), up))
        print("저장", len(up), f"{time.time() - t:.0f}초")
