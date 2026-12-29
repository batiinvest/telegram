"""
fiscal_year.py — 결산월이 12월이 아닌 회사의 분기 이름 (2026-12-29)
────────────────────────────────────────────────────────────────
financials의 (bsns_year, quarter)는 모든 회사가 '달력 분기'다 — 보고서 기간이 끝난 달이 든 분기.
원본(원저자 엑셀, DataGuide 202606 = 2026년 2분기)과 같은 이름이고, 다른 회사와 나란히 견줄 수 있다.

DART의 이름은 다르다. bsns_year = '기간이 끝난 해', 보고서 종류 = 그 회사 사업연도의 몇 번째 분기:
    6월 결산  11013 2026 = 2026.07~09   11012 2026 = 2026.07~12   11014 2026 = 2025.07~2026.03   11011 2026 = 2025.07~2026.06
12-29 전에는 DART 이름을 그대로 저장해서 한 해 안의 순서가 뒤섞이고(6월 결산 2025 = 9월·12월·3월·6월),
현금흐름·4분기 손익을 '이름이 앞선 분기'로 빼서 다른 사업연도 값이 섞였다(3월 결산 4분기 등).

여기서는 달력 분기 → 어느 보고서를 어떤 기간으로 읽을지를 정한다. 12월 결산 회사는 None(부르는 쪽의 기본 길).
결산월을 바꾼 회사(짧은 사업연도)도 같은 식으로 풀린다. 리츠는 재무를 받지 않으므로 없다.
새로 생기거나 바뀌는 회사는 보고서 이름에서 배워 STATE_PATH에 남긴다(collect_financials.learn_fiscal_months).
"""
import json
import logging
import os
import re
from collections import namedtuple
from datetime import date, timedelta

log = logging.getLogger(__name__)

STATE_PATH = '/home/kjhofone/data/fiscal_months.json'

# corp_code: 결산월 — 2026년에 나온 사업·반기보고서 이름으로 확인(DART 다중회사 API의 실제 기간과 대조)
FISCAL_MONTHS = {
    "01041828": 2,   # JTC
    "00106614": 3,   # 기신정기
    "00110875": 3,   # 대신정보통신
    "00118008": 3,   # 동원모빌리티
    "00136101": 3,   # 메이슨캐피탈
    "00136721": 3,   # 신영증권
    "00141626": 3,   # 오리엔트바이오
    "00241209": 3,   # 모아텍
    "00304915": 3,   # 코리아에셋투자증권
    "00378363": 3,   # 3S
    "00400060": 3,   # 이씨에스
    "00490090": 3,   # 이지케어텍
    "00599151": 3,   # SV인베스트먼트
    "01957282": 4,   # 테라뷰
    "00120872": 6,   # MH머트리얼즈
    "00134316": 6,   # 세원정공
    "00138747": 6,   # 아세아텍
    "00139685": 6,   # 양지사
    "00367385": 6,   # 효성오앤비
    "00441243": 6,   # 형지엘리트
    "00800084": 6,   # 씨엑스아이
    "00877174": 6,   # 엠브레인
    "00939942": 6,   # 포시에스
    "01170962": 6,   # GRT
    "01510489": 6,   # 프레스티지바이오파마
    "00155373": 8,   # 풍강
    "00122348": 9,   # 방림
    "00145914": 9,   # 인터엠
    "00168401": 9,   # 금비
    "00349060": 9,   # 한스바이오메드
    "00531078": 9,   # 유비온
    "00164706": 11,  # 현대약품
}
# 결산월을 바꾼 회사: ((결산월, 그 결산월로 처음 끝난 기말 'YYYYMM'), …) — 첫 칸은 처음부터
CHANGED = {
    "00155586": ((3, ""), (12, "202312")),   # HLB이노베이션 (2023.04~12 아홉 달)
    "00125576": ((6, ""), (12, "202312")),   # 체시스 (2023.07~12 여섯 달)
    "01444380": ((6, ""), (12, "202412")),   # 에이텀 (2024.07~12 여섯 달)
    "00867478": ((9, ""), (12, "202512")),   # 아시아종묘 (2025.10~12 석 달)
    "00231691": ((12, ""), (6, "202206")),   # 판타지오 (2022.01~06 여섯 달)
    "01258428": ((12, ""), (6, "202306")),   # 프레스티지바이오로직스 (2023.01~06 여섯 달)
}
_RC = {1: "11013", 2: "11012", 3: "11014"}
ANNUAL_RC = "11011"
REPORT_TYPE = {"11013": "분기보고서", "11012": "반기보고서", "11014": "분기보고서", "11011": "사업보고서"}

# n: 사업연도의 몇 번째 분기 · annual: 사업보고서인지 · rc: DART 보고서 코드 · prev: 같은 사업연도의 직전 분기(달력 이름) 또는 None
# start/q_start/end: 사업연도 첫날 · 그 분기 첫날 · 마지막 날
# reachable: DART가 주는지 — 결산월을 바꿔 한 해에 같은 종류 보고서가 두 번이면 나중 것만 준다
Period = namedtuple("Period", "n annual rc prev start q_start end reachable")

_learned = None


def _load() -> dict:
    global _learned
    if _learned is None:
        try:
            _learned = {k: tuple((int(m), s) for m, s in v) for k, v in json.load(open(STATE_PATH)).items()}
        except Exception:
            _learned = {}
    return _learned


def segments(corp_code) -> tuple:
    """((결산월, 처음 끝난 기말), …). 늘 12월이면 빈 튜플."""
    got = _load().get(corp_code)
    if got:
        return got
    if corp_code in CHANGED:
        return CHANGED[corp_code]
    m = FISCAL_MONTHS.get(corp_code)
    return ((m, ""),) if m else ()


def known() -> list:
    """12월 결산이 아니거나 아니었던 회사의 corp_code."""
    return sorted(set(FISCAL_MONTHS) | set(CHANGED) | set(_load()))


def fiscal_month(corp_code) -> int:
    """지금 결산월."""
    s = segments(corp_code)
    return s[-1][0] if s else 12


def remember(corp_code: str, month: int, since: str = ""):
    """새로 알게 된 결산월을 남긴다. since = 그 결산월로 처음 끝나는 기말 'YYYYMM'(새로 상장한 회사면 '')."""
    prev = segments(corp_code) or ((12, ""),)
    segs = ((int(month), ""),) if not since else tuple(s for s in prev if s[1] < since) + ((int(month), since),)
    _load()[corp_code] = segs
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(_learned, f)
        os.replace(tmp, STATE_PATH)
    except Exception as e:
        log.warning(f"[결산월] 저장 실패({corp_code}): {e}")


# ── 보고서 이름 ───────────────────────────────────────────────────
_NAME = re.compile(r"(분기|반기|사업)보고서\s*\((\d{4})\.(\d{2})\)")


def parse_report(report_nm):
    """'반기보고서 (2026.09)' → ('반기', 2026, 9). 정기보고서 이름이 아니면 None."""
    m = _NAME.search(report_nm or "")
    if not m or not 1 <= int(m.group(3)) <= 12:
        return None
    return m.group(1), int(m.group(2)), int(m.group(3))


def calendar_quarter(year, month) -> tuple:
    """기간이 끝난 달 → ('2026', 'Q3')."""
    return str(int(year)), f"Q{(int(month) + 2) // 3}"


def implied_month(report_nm, corp_code):
    """보고서 이름이 알고 있는 결산월과 어긋나면 (결산월, 그 기말 'YYYYMM'), 맞으면 None.
    분기보고서는 결산월을 하나로 못 정하므로 어긋날 때 (0, '')을 준다 — DART 기업개황으로 확인할 것."""
    p = parse_report(report_nm)
    if not p:
        return None
    kind, y, m = p
    fy = fiscal_month(corp_code)
    if kind == "분기":
        return None if (m - fy) % 12 in (3, 9) else (0, "")
    if kind == "반기":
        y, m = (y, m + 6) if m <= 6 else (y + 1, m - 6)
    if m == fy or any(s and f"{y}{m:02d}" < s for _, s in segments(corp_code)):   # 결산월을 바꾸기 전 보고서
        return None
    return m, f"{y}{m:02d}"


# ── 달력 분기 → 보고서 ────────────────────────────────────────────
def _ends(segs, y0: int, y1: int) -> list:
    """사업연도 기말들 (연*12+월-1, 오름차순)."""
    out = []
    for i, (m, since) in enumerate(segs):
        until = segs[i + 1][1] if i + 1 < len(segs) else "999999"
        out += [y * 12 + m - 1 for y in range(y0, y1 + 1) if since <= f"{y}{m:02d}" < until]
    return sorted(out)


def _last_day(idx: int) -> date:
    y, m = divmod(idx + 1, 12)
    return date(y, m + 1, 1) - timedelta(days=1)


def _locate(segs, year, quarter) -> tuple:
    """달력 분기 → (기간 끝 달 idx, 사업연도 첫 달, 몇 번째 분기, 사업보고서인지)."""
    y, q = int(year), int(str(quarter)[-1])
    ends = _ends(segs, y - 2, y + 2)
    fy = segs[-1][0]
    idx = next(i for i in range(y * 12 + 3 * q - 1, y * 12 + 3 * q - 4, -1) if (i % 12 + 1 - fy) % 3 == 0)
    end = next(e for e in ends if e >= idx)
    start = [e for e in ends if e < idx][-1] + 1
    return idx, start, (idx - start + 1) // 3, end == idx


def _rc(n, annual) -> str:
    return ANNUAL_RC if annual else _RC[n]


def period(corp_code, year, quarter):
    """달력 분기에 맞는 DART 보고서. 보통의 12월 결산(1~12월 사업연도) 분기면 None."""
    segs = segments(corp_code)
    if not segs:
        return None
    q = int(str(quarter)[-1])
    idx, start, n, annual = _locate(segs, year, q)
    end = next(e for e in _ends(segs, int(year) - 2, int(year) + 2) if e >= idx)
    if end % 12 == 11 and end - start == 11:
        return None
    rc = _rc(n, annual)
    pi = idx - 3
    return Period(
        n=n, annual=annual, rc=rc,
        prev=calendar_quarter(pi // 12, pi % 12 + 1) if n > 1 else None,
        start=date(start // 12, start % 12 + 1, 1), q_start=date((idx - 2) // 12, (idx - 2) % 12 + 1, 1),
        end=_last_day(idx),
        reachable=all(_rc(*_locate(segs, year, k)[2:]) != rc for k in range(q + 1, 5)))


def report_code(corp_code, year, quarter) -> str:
    """달력 분기 → DART 보고서 코드(bsns_year는 그대로 그해)."""
    p = period(corp_code, year, quarter)
    if p:
        return p.rc
    q = int(str(quarter)[-1])
    return _rc(q, q == 4)
