"""
collect_financials.py
─────────────────────
DART OpenAPI → Supabase financials 테이블 수집기

실행:
    python collect_financials.py                  # 최근 분기 자동 감지
    python collect_financials.py --year 2024 --quarter Q4  # 직접 지정
    python collect_financials.py --all-listed      # 전체 상장사

스케줄 (run_all.py에서):
    토요일 새벽 2시 — 분기 보고서 제출 시즌에 자동 실행
"""

import itertools
import os
import re
import sys
import time
from logger_config import get_logger
log = get_logger(__name__)

import argparse
from datetime import datetime
from typing import Optional
from collect_utils import batch_upsert, is_reit
from format_utils import get_prev_quarter
from fin_rules import is_annual_q4
import fiscal_year

try:
    from db_client import get_supabase_client as _get_sb
except ImportError:
    from supabase import create_client as _cs
    def _get_sb():
        return _cs(os.getenv("SB_URL",""), os.getenv("SB_SERVICE_KEY",""))

try:
    import OpenDartReader
except ImportError:
    print("pip install opendartreader 필요")
    sys.exit(1)

from dotenv import load_dotenv
load_dotenv()

# supabase_bridge 활용 (페이지네이션 공통 헬퍼)
try:
    from supabase_bridge import bridge as _bridge
    _BRIDGE_OK = True
except Exception:
    _bridge = None
    _BRIDGE_OK = False

# ── 설정 ──
DART_API_KEY   = os.getenv("DART_API_KEY", "")
SB_URL         = os.getenv("SB_URL", "")
SB_SERVICE_KEY = os.getenv("SB_SERVICE_KEY", "")

# ── 계정과목 패턴 매핑 ──────────────────────────────────────────
# 정확 일치(ACCOUNT_MAP) + 패턴 매칭(ACCOUNT_PATTERNS) 두 단계로 처리
# 1단계: 정확 일치 → 빠르고 명확
# 2단계: 패턴 매칭 → 회사별 변형 계정명 처리
# ────────────────────────────────────────────────────────────────

# 1단계: 정확 일치 맵
ACCOUNT_MAP = {
    # 매출
    "매출액":                    "revenue",
    "수익(매출액)":               "revenue",
    "영업수익":                   "revenue",
    "I. 영업수익":                "revenue",   # 솔트룩스, 루닛 등 번호 붙은 형태
    "매출":                      "revenue",   # 오뚜기, 젬백스 등
    "수익":                      "revenue",   # 일부 종목
    "매출액 및 지분법손익":          "revenue",   # 솔브레인홀딩스 등 지주사
    "순이자이익":                  "revenue",   # 은행/금융지주 전용
    "보험료수익":                  "revenue",   # 보험사
    "순수수료이익":                 "revenue",   # 증권사
    "영업수익(매출액)":             "revenue",   # 일부 변형
    # 영업이익 — 이익/손실/손익 모든 변형
    "매출총이익":                  "gross_profit",
    "매출총손실":                  "gross_profit",
    "매출총이익(손실)":             "gross_profit",
    "매출원가":                   "cogs",
    "제품매출원가":                 "cogs",
    "상품매출원가":                 "cogs",
    "판매비와관리비":               "sga",
    "판매비및관리비":               "sga",
    "판매비와 관리비":              "sga",   # 공백 변형
    "판매관리비":                  "sga",
    # "영업비용": sga 제거 — 영업비용은 매출원가+판관비+R&D 합계 계정이라 이중계산됨
    "연구개발비":                  "rd_expense",   # R&D 별도 계정
    "경상개발비":                  "rd_expense",   # 한미약품 등
    "연구개발비용":                 "rd_expense",   # 변형
    "연구비":                     "rd_expense",   # 일부 기업
    "기타영업수익":                 "other_operating_income",
    "기타영업외수익":               "other_operating_income",
    "기타영업수익(비용)":            "other_operating_income",
    "기타영업비용":                 "other_operating_expense",
    "기타영업외비용":               "other_operating_expense",
    "영업이익(손실)":              "operating_profit",
    "영업손익":                   "operating_profit",
    "영업손실":                   "operating_profit",   # 적자 기업
    "III. 영업손실":              "operating_profit",   # 솔트룩스 번호 붙은 형태
    "III. 영업이익":              "operating_profit",
    "영업순손익":                  "operating_profit",   # 원익IPS 2023 4분기~ ('영업손익' 패턴에 안 걸림)
    # 순이익
    "당기순이익":                  "net_income",
    "당기순이익(손실)":             "net_income",
    "당기순손실":                  "net_income",
    "당기순손익":                  "net_income",
    "분기순이익":                  "net_income",
    "분기순이익(손실)":             "net_income",
    "분기순손실":                  "net_income",
    "분기순손익":                  "net_income",
    "분기순수익(손실)":             "net_income",
    "분기손이익(손실)":             "net_income",
    "반기순이익":                  "net_income",
    "반기순이익(손실)":             "net_income",
    "반기순손실":                  "net_income",
    "반기순손익":                  "net_income",
    "연결당기순이익":               "net_income",
    "연결당기순이익(손실)":          "net_income",
    "연결당기순손실":               "net_income",
    "연결분기순이익":               "net_income",
    "연결분기순이익(손실)":          "net_income",
    "연결분기순손실":               "net_income",
    "연결반기순이익":               "net_income",
    "연결반기순이익(손실)":          "net_income",
    "연결반기순손실":               "net_income",
    "VI. 반기순이이익":             "net_income",   # 원익홀딩스 오타
    "분기손이익(순실)":             "net_income",   # 에코프로비엠 오타
    "보통주당기순이익":             "net_income",   # 디어유
    "보통주분기순이익":             "net_income",
    "보통주반기순이익":             "net_income",
    "지배주주당기순이익":             "net_income",   # 피에스케이 등
    "지배주주분기순이익":             "net_income",
    "지배주주반기순이익":             "net_income",
    "지배주주당기순이익(손실)":        "net_income",
    "지배주주분기순이익(손실)":        "net_income",
    "지배주주반기순이익(손실)":        "net_income",
    # 세전이익
    "법인세비용차감전순이익":         "pretax_income",
    "법인세비용차감전순이익(손실)":    "pretax_income",
    "법인세비용차감전분기순이익(손실)": "pretax_income",
    "법인세비용차감전반기순이익(손실)": "pretax_income",
    "법인세차감전순손실":            "pretax_income",   # 제이엘케이 등
    "법인세차감전순이익":            "pretax_income",
    "법인세차감전순손익":            "pretax_income",
    "법인세차감전이익":              "pretax_income",   # "순"자 없는 변형
    "법인세차감전손실":              "pretax_income",
    "법인세차감전이익(손실)":         "pretax_income",
    # 금융손익 (이자상환능력용 — finance_cost=금융비용/금융원가, finance_income=금융수익)
    "금융비용":                    "finance_cost",
    "금융원가":                    "finance_cost",
    "금융비용(순액)":               "finance_cost",
    "금융수익":                    "finance_income",
    "금융이익":                    "finance_income",
    # 재무상태표
    "자산총계":                   "total_assets",
    "자산 합계":                  "total_assets",
    "자산합계":                   "total_assets",
    "부채총계":                   "total_liabilities",
    "부채 합계":                  "total_liabilities",
    "부채합계":                   "total_liabilities",
    "자본총계":                   "total_equity",
    "자본 합계":                  "total_equity",
    "자본합계":                   "total_equity",
    "유동자산":                   "current_assets",
    "유동자산합계":                 "current_assets",
    "유동자산 합계":               "current_assets",
    "유동부채":                   "current_liabilities",
    "유동부채합계":                 "current_liabilities",
    "유동부채 합계":               "current_liabilities",
    "비유동부채": "non_current_liabilities",
    "비유동부채합계": "non_current_liabilities",
    "비유동부채 합계": "non_current_liabilities",
    "비유동자산":                  "non_current_assets",
    "비유동자산합계":               "non_current_assets",
    "비유동자산 합계":              "non_current_assets",
    "자본금":                    "capital_stock",
    "이익잉여금":                  "retained_earnings",
    "이익잉여금(결손금)":            "retained_earnings",   # 적자 기업
    "미처분이익잉여금":              "retained_earnings",
    # 현금흐름
    "영업활동 현금흐름":             "operating_cashflow",
    "영업활동으로 인한 현금흐름":      "operating_cashflow",
    "영업활동현금흐름":              "operating_cashflow",
    "투자활동 현금흐름":             "investing_cashflow",
    "투자활동으로 인한 현금흐름":      "investing_cashflow",
    "투자활동현금흐름":              "investing_cashflow",
    "재무활동 현금흐름":             "financing_cashflow",
    "재무활동으로 인한 현금흐름":      "financing_cashflow",
    "재무활동현금흐름":              "financing_cashflow",
    # CapEx (유형자산 취득) — FCF 계산용
    "유형자산의 취득":               "capex",
    "유형자산취득":                  "capex",
    "유형자산의취득":                "capex",
    "유형자산 취득":                 "capex",
    "유형자산의 구입":               "capex",
    "유형자산 구입":                 "capex",
    "유형자산의 증가":               "capex",
    "유형자산 증가":                 "capex",
    "유형자산취득으로인한현금유출":     "capex",
    # CapEx (무형자산 취득) — FCF 계산용 확장
    "무형자산의 취득":               "capex_intangible",
    "무형자산취득":                  "capex_intangible",
    "무형자산 취득":                 "capex_intangible",
    "무형자산의취득":                "capex_intangible",
    "소프트웨어의 취득":             "capex_intangible",
    "소프트웨어취득":                "capex_intangible",
    "소프트웨어의취득":              "capex_intangible",
    "개발비의 취득":                 "capex_intangible",
    "개발비취득":                   "capex_intangible",
    # D&A (감가상각비) — 현금흐름표 영업활동 조정항목 (누적값)
    "감가상각비":                   "depreciation",
    "유형자산감가상각비":            "depreciation",
    "유형자산 감가상각비":           "depreciation",
    "사용권자산감가상각비":          "depreciation",
    "사용권자산 감가상각비":         "depreciation",
    "투자부동산감가상각비":          "depreciation",   # 일부 금융·부동산사
    "감가상각비및상각비":            "depreciation",   # D&A 합산 계정 (일부 기업)
    "무형자산상각비":               "amortization",
    "무형자산 상각비":              "amortization",
    "무형자산의상각":               "amortization",
    "무형자산의 상각":              "amortization",
    "개발비상각":                   "amortization",
    "개발비 상각":                  "amortization",
    "영업권상각비":                 "amortization",   # 일부 기업
}

# 이름에 '영업이익'이 들어 있어도 영업이익이 아닌 줄. 은행 · 증권 · 보험사는 영업이익보다 이런 줄이 먼저 나와 '계속영업손익'
# (지배기업 귀속) · '기타영업손익' · '계속영업 주당이익'이 영업이익으로 저장돼 있었다(신한지주 2026 2분기 −5,268억, 실제 24,763억. 2026-12-29).
# '순영업이익' · '총영업이익'은 충당금 · 판관비를 빼기 전 이익(기업은행 · 하나금융 · SK증권 · 삼성증권)이라 영업이익이 아니다.
_NOT_OP = ("계속영업", "중단영업", "기타영업", "기타 영업", "기타의영업", "기타의 영업", "순영업", "총영업", "반영전", "귀속", "주당")
# '당기순이익'이 들어 있어도 회사 순이익이 아닌 줄(관계기업 순이익의 우리 몫, 나중에 순이익으로 바뀔 포괄손익, 중단영업)
_NOT_NI = ("지분법", "관계기업", "공동기업", "재분류", "중단영업", "중단사업", "조정", "가감")   # 조정 · 가감 = 현금흐름표의 순이익 조정 줄


# 2단계: 패턴 매칭 (정확 일치 실패 시 순서대로 적용)
# (포함 키워드 리스트, 제외 키워드 리스트, DB 컬럼)
ACCOUNT_PATTERNS = [
    # 매출 — "매출액" 또는 단순 "매출" (채권/원가/총이익 제외)
    (["수익(매출액)"],                ["원가"],                        "revenue"),
    (["매출액"],                     ["채권","원가","총이익","기타"],    "revenue"),
    (["매출"],                       ["채권","원가","총이익","기타","비유동"], "revenue"),
    # 영업이익 — 이익/손익/손실 모든 변형
    (["매출원가"],                   ["채권","총이익","비유동"],        "cogs"),
    (["판매비","관리비"],             ["주당","비율"],                   "sga"),
    (["판관비"],                     ["주당","비율"],                   "sga"),
    (["영업이익"],                   ["외","수익","비용","현금",*_NOT_OP],   "operating_profit"),
    (["영업손익"],                   ["외","수익","비용","현금",*_NOT_OP],   "operating_profit"),
    (["영업손실"],                   ["외","수익","비용","현금",*_NOT_OP],   "operating_profit"),
    # 순이익 — 손실/손익/손 모든 변형
    (["계속영업", "순이익"],          ["비용","세","주당","법인","비지배","포괄",*_NOT_NI],   "net_income"),
    (["계속영업", "순손익"],          ["비용","세","주당","법인","비지배","포괄",*_NOT_NI],   "net_income"),
    (["계속영업", "순손"],            ["비용","세","주당","법인","귀속","비지배","포괄",*_NOT_NI], "net_income"),
    (["계속영업", "귀속"],            ["비용","세","주당","법인","비지배","포괄",*_NOT_NI],   "net_income"),
    (["분기순이익"],                  ["비지배","주당",*_NOT_NI],            "net_income"),
    (["분기순손실"],                  ["비지배","주당",*_NOT_NI],            "net_income"),
    (["분기순손익"],                  ["비지배","주당",*_NOT_NI],            "net_income"),
    (["반기순이익"],                  ["비지배","주당",*_NOT_NI],            "net_income"),
    (["반기순손실"],                  ["비지배","주당",*_NOT_NI],            "net_income"),
    (["반기순손익"],                  ["비지배","주당",*_NOT_NI],            "net_income"),
    (["당기순이익"],                  ["비지배","주당",*_NOT_NI],            "net_income"),
    (["당기순손실"],                  ["비지배","주당",*_NOT_NI],            "net_income"),
    (["당기순손익"],                  ["비지배","주당",*_NOT_NI],            "net_income"),
    (["연결", "순이익"],              ["비지배","주당",*_NOT_NI],            "net_income"),
    (["연결", "순손익"],              ["비지배","주당",*_NOT_NI],            "net_income"),
    (["연결", "순손실"],              ["비지배","주당",*_NOT_NI],            "net_income"),
    (["지배주주", "순이익"],           ["비지배","주당","포괄",*_NOT_NI],      "net_income"),
    (["지배주주", "순손실"],           ["비지배","주당","포괄",*_NOT_NI],      "net_income"),
    (["지배주주", "순손익"],           ["비지배","주당","포괄",*_NOT_NI],      "net_income"),
    # 세전이익
    (["법인세비용차감전", "순이익"],    ["주당"],                    "pretax_income"),
    (["법인세비용차감전", "순손익"],    ["주당"],                    "pretax_income"),
    # 재무상태표
    (["자산총계"],                   [],                         "total_assets"),
    (["자산합계"],                   [],                         "total_assets"),
    (["부채총계"], ["자본"],                         "total_liabilities"),
    (["부채합계"], ["자본"],                         "total_liabilities"),
    # '부채및자본총계'(= 자산총계)를 자본총계로 읽지 않는다 — 자본 줄 이름이 '자본'인 회사(리노공업)는 총자본이
    # 자산총계로 저장돼 있었다(2026-12-29). 그런 회사의 합계는 collect_one이 _bs_totals로 찾는다.
    (["자본총계"],                   ["부채"],                    "total_equity"),
    (["자본합계"],                   ["부채"],                    "total_equity"),
    (["이익잉여금"],                  ["처분"],                    "retained_earnings"),
    # 현금흐름 — "영업/투자/재무" + "현금흐름" 포함
    (["영업활동", "현금흐름"],         [],                         "operating_cashflow"),
    (["영업활동", "현금"],            ["유출","유입","창출","변동"],  "operating_cashflow"),
    (["투자활동", "현금흐름"],         [],                         "investing_cashflow"),
    (["투자활동", "현금"],            ["유출","유입"],              "investing_cashflow"),
    (["재무활동", "현금흐름"],         [],                         "financing_cashflow"),
    (["재무활동", "현금"],            ["유출","유입"],              "financing_cashflow"),
    # CapEx 패턴 (투자활동 하위 계정 — 유형자산 취득)
    (["유형자산", "취득"],             ["처분","대체","감소","손상"],  "capex"),
    (["유형자산", "구입"],             ["처분","대체"],               "capex"),
    (["유형자산", "증가"],             ["처분","감소","손상","재평가"],"capex"),
    # CapEx 무형자산 패턴 (투자활동 하위 계정)
    (["무형자산", "취득"],             ["처분","손상","감소","재평가"], "capex_intangible"),
    (["소프트웨어", "취득"],           ["처분","감소"],               "capex_intangible"),
    (["개발비", "취득"],              ["처분","감소"],               "capex_intangible"),
    # D&A 패턴 (현금흐름표 영업활동 조정항목)
    (["감가상각비"],                   ["손실","손상","누계","처분","평가","비유동","계정"],  "depreciation"),
    (["감가상각"],                     ["손실","손상","누계","처분","평가","비유동","계정"],  "depreciation"),
    (["사용권자산", "감가상각"],        ["처분","손상","누계"],                              "depreciation"),
    (["무형자산", "상각비"],           ["손상","처분","환입","재평가","누계"],               "amortization"),
    (["무형자산", "상각"],             ["손상","처분","환입","재평가","누계","취득"],         "amortization"),
    (["개발비", "상각"],              ["취득","처분"],                                     "amortization"),
]


# 3단계: 번호 머리·공백만 다른 이름 — 'Ⅰ.영업수익'·'영  업  수  익'·'1.금융수익' → ACCOUNT_MAP 정확 일치.
# 1·2단계에서 못 찾은 이름에만 쓴다(이미 해석되던 계정은 그대로). 2026-10-12: 넷마블·동아쏘시오홀딩스·
# 한국정보인증('Ⅰ.영업수익'), 키움증권 2025 1분기('영  업  수  익') 매출이 빈칸이었다.
_ACCT_NUM_PREFIX = re.compile(r'^(?:[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|[IVX]+|\d+|[가나다라마바사아자차카타파하])\s*[.)]\s*')


def _norm_acct(acct: str) -> str:
    return re.sub(r'\s+', '', _ACCT_NUM_PREFIX.sub('', acct.strip()))


_ACCOUNT_MAP_NORM = {}
for _k, _v in ACCOUNT_MAP.items():
    _ACCOUNT_MAP_NORM.setdefault(_norm_acct(_k), _v)


def resolve_account(acct: str) -> Optional[str]:
    """
    계정명 → DB 컬럼 변환.
    1단계: ACCOUNT_MAP 정확 일치
    2단계: ACCOUNT_PATTERNS 패턴 매칭
    3단계: 번호 머리·공백 뗀 이름으로 ACCOUNT_MAP 정확 일치
    """
    # 1단계: 정확 일치
    col = ACCOUNT_MAP.get(acct)
    if col:
        return col

    # 2단계: 패턴 매칭
    for includes, excludes, target_col in ACCOUNT_PATTERNS:
        if all(kw in acct for kw in includes):
            if not any(kw in acct for kw in excludes):
                return target_col

    # 3단계: 번호 머리·공백 정규화
    return _ACCOUNT_MAP_NORM.get(_norm_acct(acct))

# 분기별 보고서 타입
QUARTER_REPORT = {
    "Q1": ("11013", "분기보고서"),   # 1분기
    "Q2": ("11012", "반기보고서"),   # 반기
    "Q3": ("11014", "분기보고서"),   # 3분기
    "Q4": ("11011", "사업보고서"),   # 연간
    "FY": ("11011", "사업보고서"),
}

# ── 누적→단독 변환 대상 컬럼 ──
# 손익계산서: Q1/Q2/Q3는 단독값, Q4만 연간누적 → Q4만 변환
INCOME_COLS = [
    "revenue", "gross_profit", "cogs", "sga", "rd_expense",
    "other_operating_income", "other_operating_expense",
    "operating_profit", "net_income", "pretax_income",
]
# 현금흐름: Q1~Q4 모두 누적값 → 항상 변환 (Q1 제외)
CASHFLOW_COLS = [
    "operating_cashflow", "investing_cashflow", "financing_cashflow",
    "capex",            # 유형자산취득 (투자활동 하위 — 누적값 변환 필요)
    "capex_intangible", # 무형자산취득 (투자활동 하위 — 누적값 변환 필요)
    "depreciation",     # 감가상각비 (영업활동 조정항목 — 누적값 변환 필요)
    "amortization",     # 무형자산상각비 (영업활동 조정항목 — 누적값 변환 필요)
]
# 재무상태표: 특정 시점 잔액 → 변환 불필요
# total_assets, total_liabilities, total_equity 등

# 전체 FLOW_COLS (캐시 저장용)
FLOW_COLS = INCOME_COLS + CASHFLOW_COLS

# ── 파생 현금흐름 컬럼 ──
# base 컬럼에서 계산되는 값 → base가 '순분기'로 변환된 뒤 반드시 재계산해야 한다.
# (누적 상태로 저장되면 프론트 4분기 합산에서 최대 ~2배 과대집계됨)
DERIVED_CF_COLS = ["capex_total", "da", "ebitda", "fcf", "fcf_direct", "fcf_indirect"]


def calc_cashflow_derived(row: dict) -> dict:
    """
    현금흐름 파생값 계산: D&A · CapEx합계 · EBITDA · FCF(직접/간접).
    ⚠️ base 컬럼(operating_cashflow·capex·capex_intangible·operating_profit·
       net_income·depreciation·amortization)이 '순분기' 값일 때 호출해야 정확하다.
       Q2/Q3/Q4는 convert_to_pure_quarter가 base를 순분기로 변환한 뒤 재호출한다.
    """
    result = {}
    op          = row.get("operating_profit")
    ni          = row.get("net_income")
    ocf         = row.get("operating_cashflow")
    capex_tan   = row.get("capex")            # 유형자산취득
    capex_int   = row.get("capex_intangible") # 무형자산취득
    dep         = row.get("depreciation")     # 감가상각비
    amo         = row.get("amortization")     # 무형자산상각비

    # D&A 합계 — 감가상각비를 모르면 무형 몫만으로 만들지 않는다(EBITDA가 일부만 더한 값이 된다)
    da = None
    if dep is not None:
        da = (dep or 0) + (amo or 0)
        if da > 0:
            result["da"] = da

    # CapEx 합계 (유형+무형, DART 음수 표기 → 절댓값)
    capex_total = None
    if capex_tan is not None or capex_int is not None:
        capex_total = abs(capex_tan or 0) + abs(capex_int or 0)
        result["capex_total"] = capex_total

    # EBITDA = 영업이익 + D&A
    if op is not None and da is not None:
        result["ebitda"] = op + da

    # FCF 직접법 = OCF - CapEx 합계  (가장 신뢰도 높음)
    fcf_direct = None
    if ocf is not None and capex_total is not None:
        fcf_direct = ocf - capex_total
        result["fcf_direct"] = fcf_direct
    elif ocf is not None and capex_tan is not None:
        # capex_intangible 없을 때 유형만으로 계산
        fcf_direct = ocf - abs(capex_tan)
        result["fcf_direct"] = fcf_direct

    # FCF 간접법 = 순이익 + D&A - CapEx 합계  (OCF 없는 분기 폴백)
    fcf_indirect = None
    if ni is not None and da is not None and capex_total is not None:
        fcf_indirect = ni + da - capex_total
        result["fcf_indirect"] = fcf_indirect

    # FCF 최선값: 직접법 → 간접법 → OCF 근사 순
    if fcf_direct is not None:
        result["fcf"] = fcf_direct
    elif fcf_indirect is not None:
        result["fcf"] = fcf_indirect
    elif ocf is not None:
        result["fcf"] = ocf  # CapEx 없음 — OCF 근사 (보수적)
    return result


# 매출 계정 우선순위 — 합계 계정을 세부항목(재화판매·용역·임대 등)보다 먼저 고른다.
# collect_one(분기·연간 행)과 get_q3_cumulative(4분기 변환용 3분기 누적)가 같은 규칙이어야
# 4분기 = 연간 − 3분기 누적이 맞는다. 2026-10-12 수정: 3분기 누적만 첫 계정을 잡아 세부항목을 빼는 바람에
# 한국알콜(2023 4분기 4,317억, 실제 1,065억) 등 해마다 30여 종목의 4분기 매출이 연간값에 가깝게 저장됐다.
_REVENUE_PRIORITY = ['매출액', '수익(매출액)', '영업수익', '매출', '수익',
                    '순매출액', '매출액 및 지분법손익', '총매출액', '영업수익(매출액)']
_REVENUE_RANK = {}
for _i, _a in enumerate(_REVENUE_PRIORITY):
    _REVENUE_RANK.setdefault(_norm_acct(_a), _i)

# 이름으로 매출을 못 찾을 때 쓰는 XBRL 표준 매출 계정 (손익계산서 줄만)
_REVENUE_IDS = ('ifrs-full_Revenue', 'ifrs_Revenue')
_REV_PART = ('상품매출', '제품매출', '용역매출', '기타수익', '재화의판매', '용역의제공')      # 매출의 일부 — 합계 줄(위 계정)이 있으면 그것을 쓴다(케이아이이)
# 이름으로 영업이익을 못 찾을 때 쓰는 표준 계정 (손익계산서 줄만). 2026-10-17: 원익IPS '영업순손익'·
# 우리기술투자 '영업활동으로부터의 이익(손실)'이 이름으로 안 잡혀 영업이익이 2023년부터 대부분 빈칸이었다.
_OP_IDS = ('dart_OperatingIncomeLoss', 'ifrs-full_ProfitLossFromOperatingActivities',
           'ifrs_ProfitLossFromOperatingActivities')
# 순이익은 비지배 몫까지 더한 합계 줄. 이름으로 고른 것이 지배주주 몫 · 계속영업분이거나 못 찾았으면 이 계정의 줄을 쓴다.
_NI_IDS = ('ifrs-full_ProfitLoss', 'ifrs_ProfitLoss')
_NI_PART = ("귀속", "지배", "계속영업", "계속기업")


# 보험사 매출 = 보험영업수익 + 투자영업수익(회사에 따라 '보험서비스수익'·'투자서비스수익'). 손익계산서에 합계 줄이 없어
# 2023년부터 빈칸이었다. 원본(DataGuide 매출액)과 12개 사 2023~2026년 값이 같음을 확인(2026-12-29).
_INS_REV_IDS = ('dart_OperatingIncomeInsurance', 'ifrs-full_InvestmentIncome')


def _rev_rank(acct: str) -> int:
    return _REVENUE_RANK.get(_norm_acct(acct), 999)


# ── 감가상각비 · 무형자산상각비 (2026-12-29) ──
# 현금흐름표의 조정 줄은 서로 더해지는 값이다 — 유형자산 · 사용권자산 · 투자부동산 줄을 모두 더해야 보고서의 '조정 합계'와
# 맞는다(하이트진로 · 성우하이텍 · 오리온 2025 사업보고서로 확인). 전에는 먼저 나온 한 줄만 읽어 동원산업 상반기가
# 1,290억이 아니라 8억이었다(117곳).
_DA_COLS = ("depreciation", "amortization")
_DEP_PART = ("사용권자산", "투자부동산", "생물자산", "기타의감가상각")     # 일부만 담은 줄 — 이것만 있으면 전체가 아니다
_DA_NOT = ("대손", "손상", "손실", "누계", "처분", "평가", "환입", "상각후", "할인", "할증", "계약", "선급", "이연", "사채",
           "채권", "대출", "차입", "비유동", "계정", "취득", "보조금")
_DA_BOTH = re.compile(r"유[·,.]?무형|감가상각비?(및|와|과|[,·/])(기타)?(무형|상각)|무형자산상각비?(및|와|과|[,·/])감가")


def _da_kind(name, account_id="") -> Optional[str]:
    """상각 줄의 갈래: 'depreciation'(유형 · 사용권 · 투자부동산, 무형까지 합친 줄 포함) / 'amortization'(무형) / None."""
    n = _norm_acct(str(name))
    if "상각" not in n or any(w in n for w in _DA_NOT):
        return None
    if _DA_BOTH.search(n):
        return "depreciation"
    if any(w in n for w in ("무형", "개발비", "영업권", "소프트웨어")):
        return "amortization"
    if any(w in n for w in ("감가상각", "유형자산", "사용권자산", "투자부동산", "생물자산")):
        return "depreciation"
    tag = str(account_id or "")
    if tag.endswith(("DepreciationExpense", "DepreciationAndAmortisationExpense")):
        return "depreciation"
    return "amortization" if tag.endswith("AmortisationExpense") else None


def _dep_whole(n) -> bool:
    """유형자산까지 담은 감가상각비 줄인가('감가상각비' · '감가상각비및투자부동산상각비'). '감가상각비(사용권자산)'은 아니다."""
    return "유형자산" in n or bool(re.match(r"감가상각비?(및|와|과)", n)) or not any(w in n for w in _DEP_PART)


def _sum_lines(lines) -> int:
    """줄들의 합. 한 줄이 나머지의 합과 같으면(소계 · 같은 줄이 두 번) 그 줄만."""
    v = sorted((abs(a) for a, _ in lines), reverse=True)
    return v[0] if len(v) > 1 and v[0] and abs(v[0] - sum(v[1:])) <= max(1000, v[0] * 1e-6) else sum(v)


def _pick_da(df, amount_of) -> dict:
    """{'depreciation': (금액, 계정명), 'amortization': …} — 1월부터 누적.
    현금흐름표 줄의 합. 거기 전체 줄이 없으면(없음 · 사용권자산 등 일부뿐) 손익계산서 줄의 누적 칸 — 손익계산서의 당기 칸은
    그 분기 금액이라, 그것을 누적으로 여기면 앞 분기를 또 빼서 2 · 3분기가 0에 가까워진다(LG유플러스)."""
    cf, pl = {c: [] for c in _DA_COLS}, {c: [] for c in _DA_COLS}
    for _, r in df.iterrows():
        kind = _da_kind(r.get("account_nm", ""), r.get("account_id"))
        sj = r.get("sj_div")
        amt = amount_of(r) if kind and sj in ("CF", "IS", "CIS", None) else None
        if amt is None:
            continue
        name = _norm_acct(str(r.get("account_nm", "")))
        if sj in ("IS", "CIS"):
            ytd = parse_amount(str(r.get("thstrm_add_amount", "")))
            if ytd is not None and amt == parse_amount(str(r.get("thstrm_amount", ""))):
                amt = ytd
            if amt:
                pl[kind].append((amt, name))
        else:
            cf[kind].append((amt, name))
    # '감가상각비와 상각비' 줄이 따로 적은 감가 + 무형의 합이면 소계 — 더하지 않는다(다올투자증권 · 유안타증권)
    rest = [x for x in cf["depreciation"] if not _DA_BOTH.search(x[1])]
    if rest and len(rest) < len(cf["depreciation"]):
        both = sum(abs(a) for a, n in cf["depreciation"] if _DA_BOTH.search(n))
        if abs(both - sum(abs(a) for a, _ in rest + cf["amortization"])) <= max(1000, both * 1e-3):
            cf["depreciation"] = rest
    out = {}
    for c in ("amortization", "depreciation"):
        lines = cf[c]
        whole = c == "amortization" or any(_dep_whole(n) for _, n in lines)
        if pl[c] and not (lines and whole):
            total = _sum_lines(pl[c])
            if c == "depreciation" and "amortization" in out and any(_DA_BOTH.search(n) for _, n in pl[c]):
                total -= abs(out["amortization"][0])       # 합친 줄 — 무형 몫을 두 번 세지 않게
            out[c] = (total, pl[c][0][1])
        elif lines:
            out[c] = (_sum_lines(lines), lines[0][1])
    return out


def _pick_accounts(df, amount_of, cols=None) -> dict:
    """DART 재무제표 행 → {컬럼: (금액, 계정명)}. collect_one(분기·연간 행)과 get_q3_cumulative
    (4분기 변환용 3분기 누적)가 같이 쓴다 — 같은 계정을 골라야 4분기 = 연간 − 3분기 누적이 맞다.
      - 매출: _REVENUE_PRIORITY(합계 계정) 우선. 이름으로 하나도 못 찾으면 손익계산서의 XBRL 표준 매출 줄
        (account_id ifrs-full_Revenue, 금액 큰 것)을 쓴다 — 회사가 '합계'·'수익 합계'·'총 수익'·
        '매출액 및 기타영업수익'·'고객과의 계약에서 생기는 수익' 등으로 이름 붙인 경우.
        다른 컬럼으로 해석되는 이름(예: 현대차증권 '영업이익'에 단 매출 태그)은 쓰지 않는다.
        보험사는 합계 줄이 없으면 보험영업수익 + 투자영업수익(_INS_REV_IDS).
        2026-10-12: 이 둘로 매출 빈칸 38행(하이트진로홀딩스 2025 3분기 등) — 3분기가 비면 4분기 매출이
        연간값으로 남았다.
      - 영업이익: 이름으로 못 찾으면 손익계산서의 표준 영업이익 줄(_OP_IDS, 0 아닌 첫 값).
      - 순이익: 이름으로 못 찾거나 지배주주 몫 · 계속영업분이면 손익계산서의 표준 순이익 합계 줄(_NI_IDS).
      - 감가상각비 · 무형자산상각비: _pick_da(현금흐름표 줄의 합).
      - 그 밖의 현금흐름 칸: 현금흐름표 줄만.
      - 나머지: 첫 값(0이면 뒤의 실제값).
    amount_of(r) → 금액 또는 None. cols를 주면 그 컬럼만."""
    picked, by_id, op_by_id, ni_by_id, ins = {}, [], [], [], {}
    for _, r in df.iterrows():
        acct = str(r.get("account_nm", "")).strip()
        col  = resolve_account(acct)
        is_pl = r.get("sj_div") in ("IS", "CIS")
        if is_pl and r.get("account_id") in _INS_REV_IDS and r.get("account_id") not in ins:
            amt = amount_of(r)
            if amt is not None:
                ins[r.get("account_id")] = amt
        rev_id = col in (None, 'revenue') and r.get("account_id") in _REVENUE_IDS and is_pl
        op_id = col in (None, 'operating_profit') and r.get("account_id") in _OP_IDS and is_pl
        ni_id = r.get("account_id") in _NI_IDS and is_pl
        if not col and not rev_id and not op_id and not ni_id:
            continue
        amt = amount_of(r)
        if amt is None:
            continue
        if rev_id:
            by_id.append((amt, acct))
        if op_id:
            op_by_id.append((amt, acct))
        if ni_id:
            ni_by_id.append((amt, acct))
        if not col or (cols is not None and col not in cols):
            continue
        if col in _DA_COLS or (col in CASHFLOW_COLS and r.get("sj_div") not in ("CF", None)):
            continue
        if col not in picked:
            # 첫 등장: 0이라도 일단 저장 (DART에서 실제 0 보고한 경우)
            picked[col] = (amt, acct)
        elif col == 'revenue':
            if _rev_rank(acct) < _rev_rank(picked[col][1]):
                log.debug(f"[우선순위] revenue: {picked[col][1]} → {acct}")
                picked[col] = (amt, acct)
        elif picked[col][0] == 0 and amt != 0:
            # 기존에 0이 저장됐는데 뒤에 실제값(비-0)이 나오면 교체
            picked[col] = (amt, acct)
    if cols is None or any(c in cols for c in _DA_COLS):
        picked.update({c: v for c, v in _pick_da(df, amount_of).items() if cols is None or c in cols})
    if len(ins) == 2 and (cols is None or 'revenue' in cols) and (
            'revenue' not in picked or not picked['revenue'][0] or _rev_rank(picked['revenue'][1]) == 999):   # '영업수익 0' 줄만 남긴 보고서(한화생명 2023)
        picked['revenue'] = (sum(ins.values()), '보험영업수익+투자영업수익')
    if by_id and (cols is None or 'revenue' in cols) and (
            'revenue' not in picked or _norm_acct(picked['revenue'][1]).startswith(_REV_PART)):
        picked['revenue'] = max(by_id, key=lambda t: abs(t[0]))
        log.debug(f"[매출 표준계정] {picked['revenue'][1]}")
    if 'operating_profit' not in picked and op_by_id and (cols is None or 'operating_profit' in cols):
        picked['operating_profit'] = next((t for t in op_by_id if t[0] != 0), op_by_id[0])
        log.debug(f"[영업이익 표준계정] {picked['operating_profit'][1]}")
    if ni_by_id and (cols is None or 'net_income' in cols) and (
            'net_income' not in picked or any(w in picked['net_income'][1] for w in _NI_PART)):
        picked['net_income'] = next((t for t in ni_by_id if t[0] != 0), ni_by_id[0])
    return picked


# ── 현금 버티기(런웨이)용 재무상태표 칸 (2026-12-19) ──
# 적자 바이오처럼 쓰는 돈이 버는 돈보다 많은 회사가 '가진 현금으로 몇 년 버티나'를 보려고 받는다.
#   cash_equivalents : 현금및현금성자산
#   liquid_funds     : 유동 구역의 현금 + 단기금융상품 + 유동 금융자산(공정가치·상각후원가·기타 유동 금융자산)
#   lt_fin_assets    : 비유동 구역의 금융자산(장기금융상품·공정가치 측정 금융자산 등) — 바로 쓸 돈은 아니라 참고용
# 채권·대여금·파생상품·보증금·관계기업 투자는 뺀다. 같은 이름(예: '당기손익-공정가치 측정 금융자산')이
# 유동·비유동 양쪽에 있어서, DART 표시 순서(ord)로 '유동 자산' ~ '비유동 자산' ~ 그 뒤 구역을 나눠 더한다.
# 12-19 DART 대조(2026 3분기): 앱클론 317 · 리가켐바이오 8,242 · 에이비엘바이오 1,247 · 지아이이노베이션 251(+352) 억.
CASH_COLS = ("cash_equivalents", "liquid_funds", "lt_fin_assets")
_COLS_OK = {}          # {칸 묶음: True | 다시 볼 시각}
_CASH_IDS = ("ifrs-full_CashAndCashEquivalents", "ifrs_CashAndCashEquivalents")
_CUR_ASSET_IDS = ("ifrs-full_CurrentAssets", "ifrs_CurrentAssets")
_NONCUR_ASSET_IDS = ("ifrs-full_NoncurrentAssets", "ifrs_NoncurrentAssets")
_SECTION_END_IDS = tuple(p + s for p in ("ifrs-full_", "ifrs_") for s in (
    "Assets", "Liabilities", "CurrentLiabilities", "NoncurrentLiabilities", "Equity",
    "EquityAndLiabilities", "EquityAttributableToOwnersOfParent"))
_FIN_EXCL_WORDS = ("파생", "채권", "대여금", "미수", "보증금", "리스", "법인세", "관계기업", "종속기업",
                   "공동기업", "선급", "재고")
_FIN_EXCL_IDS = ("Derivative", "Receivable", "Loan", "Associate", "Subsidiar", "JointVenture", "Tax",
                 "Inventor", "Prepayment")


def _cols_ok(cols: tuple, label: str) -> bool:
    """financials에 이 칸들이 있는지. SQL로 칸을 만들기 전에 upsert하면 묶음 전체가 실패하므로 없으면 아예
    넣지 않는다. 있으면 계속 기억하고, '없음'은 1시간 뒤 다시 본다(봇이 켜진 채로 칸을 만들어도 재시작 없이
    채우기 시작). 접속 오류면 다음 호출에서 다시 본다."""
    st = _COLS_OK.get(cols)
    if st is True:
        return True
    if isinstance(st, float) and time.time() < st:
        return False
    try:
        _get_sb().table("financials").select(",".join(cols)).limit(1).execute()
        _COLS_OK[cols] = True
        return True
    except Exception as e:
        if "42703" in str(e) or "does not exist" in str(e):
            _COLS_OK[cols] = time.time() + 3600
            log.info(f"[{label}] financials에 칸이 아직 없음({', '.join(cols)}) — 건너뜀(1시간 뒤 다시 확인)")
        else:
            log.warning(f"[{label}] 칸 확인 실패(다음에 다시): {e}")
        return False


def _cash_cols_ok() -> bool:
    return _cols_ok(CASH_COLS, "현금")


def _parent_col_ok() -> bool:
    return _cols_ok(PARENT_COLS, "지배지분")


# ── 지배지분 (2026-12-29) ──
# 투자노트의 목표PB가 원본처럼 '지배기업 소유주 몫'의 순자산을 쓴다(docs/original_logic.md 5장 12-29).
# 총자본(total_equity)에는 자회사의 다른 주주 몫(비지배지분)이 섞여 있어 그것으로는 못 구한다.
# 별도(OFS)는 비지배지분이 없으니 총자본 그대로.
PARENT_COLS = ("parent_equity",)
_EQ_IDS = ("ifrs-full_Equity", "ifrs_Equity")
_EQ_PARENT_IDS = ("ifrs-full_EquityAttributableToOwnersOfParent", "ifrs_EquityAttributableToOwnersOfParent")
_EQ_NCI_IDS = ("ifrs-full_NoncontrollingInterests", "ifrs_NoncontrollingInterests")


def _std_total_equity(df) -> Optional[int]:
    """재무상태표의 표준 계정 '자본총계' 금액. 없으면 None."""
    for _, r in df[(df["sj_div"] == "BS") & df["account_id"].isin(_EQ_IDS)].iterrows():
        amt = parse_amount(str(r.get("thstrm_amount", "")))
        if amt is not None:
            return amt
    return None


# ── 재무상태표 세 합계 (2026-12-29) ──
# 회사가 합계 줄을 '자산'·'총자산'·'부채계'·'자 본 총 계'·'분기말자본'으로 부르거나 표준 계정을 엉뚱한 줄에 달면
# 이름만으로는 빈칸이 되거나 다른 줄(부채와자본총계·자본금)을 읽었다 — 2021~2026년 1,200여 행을
# scripts/fix_bs_totals.py로 바로잡았다. 이제 표준 계정과 이름에서 후보를 모아 자산 = 부채 + 자본이 맞는 짝만 쓴다.
_BS_TOTALS = {
    "total_assets":      (("ifrs-full_Assets", "ifrs_Assets"), "자산"),
    "total_liabilities": (("ifrs-full_Liabilities", "ifrs_Liabilities"), "부채"),
    "total_equity":      (_EQ_IDS, "자본"),
}
_EQ_LIAB_IDS = ("ifrs-full_EquityAndLiabilities", "ifrs_EquityAndLiabilities")   # 부채와자본총계 = 자산총계


def _totals_ok(t: dict) -> bool:
    """세 합계가 모두 있고 자산 = 부채 + 자본인지 (반올림 차이만 허용)."""
    a, l, e = (t.get(c) for c in _BS_TOTALS)
    return None not in (a, l, e) and a > 0 and abs(a - l - e) <= max(2, a * 1e-5)


def _bs_totals(df) -> dict:
    """DART 재무상태표 → {total_assets, total_liabilities, total_equity}. 맞는 짝이 없으면 {}."""
    if df is None or "sj_div" not in df.columns:
        return {}
    by_id, by_nm = ({c: [] for c in _BS_TOTALS} for _ in range(2))
    both = []                          # 부채와자본총계
    for _, r in df[df["sj_div"] == "BS"].iterrows():
        amt = parse_amount(str(r.get("thstrm_amount", "")))
        if amt is None:
            continue
        aid = str(r.get("account_id") or "")
        nm = re.sub(r"\([^)]*\)$", "", _norm_acct(str(r.get("account_nm") or "")))   # '부채총계(A)' → '부채총계'
        for c, (ids, w) in _BS_TOTALS.items():
            if aid in ids:
                by_id[c].append(amt)
            elif nm in (w, w + "총계", w + "합계", w + "총액", w + "계", "총" + w):
                by_nm[c].append(amt)
        if aid in _EQ_LIAB_IDS:
            both.append(amt)
    if not by_id["total_assets"] + by_nm["total_assets"]:   # 자산총계 칸이 빈 보고서(서부T&D 2024 3분기)만 — 두 줄이 다르면 어느 쪽이 틀렸는지 모른다
        by_id["total_assets"] = both
    for v in itertools.product(*(by_id[c] + by_nm[c] for c in _BS_TOTALS)):
        t = dict(zip(_BS_TOTALS, v))
        if _totals_ok(t):
            return t
    return {}


def _pick_parent_equity(df, fs_div: str) -> dict:
    """DART 재무제표 → {parent_equity} (원 단위, 못 찾으면 None).
    표준 계정 → 이름이 '지배…지분/자본'인 줄 → 총자본 − 비지배지분 차례로 찾는다. 지배·비지배 줄이 모두 없는
    연결 재무제표는 자회사가 전부 100%인 회사라 총자본이 곧 지배지분이다(에스엔시스·메디아나 — 원본도 같음)."""
    out = dict.fromkeys(PARENT_COLS)
    if df is None or "sj_div" not in df.columns:
        return out
    total = parent = named = nci = None
    for _, r in df[df["sj_div"] == "BS"].iterrows():
        aid, nm = str(r.get("account_id") or ""), _norm_acct(str(r.get("account_nm") or ""))
        amt = parse_amount(str(r.get("thstrm_amount", "")))
        if amt is None:
            continue
        if aid in _EQ_IDS or nm in ("자본총계", "자본합계"):
            total = amt if total is None else total
        elif aid in _EQ_PARENT_IDS:
            parent = amt if parent is None else parent
        elif aid in _EQ_NCI_IDS or (("비지배" in nm or "소수주주" in nm) and "부채" not in nm):   # '비지배지분부채'는 부채(펀드 연결)
            nci = amt if nci is None else nci
        elif nm.startswith(("지배기업", "지배회사", "지배주주")) and nm.endswith(("지분", "자본", "합계", "소계", "총계")):
            named = amt if named is None else named
    if fs_div == "OFS":
        out["parent_equity"] = total
    elif parent is not None or named is not None:
        out["parent_equity"] = parent if parent is not None else named
    elif total is not None:
        out["parent_equity"] = total - (nci or 0)
    return out


def _is_fin_asset(aid: str, nm: str, current: bool) -> bool:
    """재무상태표 한 줄이 '현금처럼 쓸 수 있는 금융자산'인지. nm은 공백 뺀 계정명."""
    if any(w in nm for w in _FIN_EXCL_WORDS) or any(w in aid for w in _FIN_EXCL_IDS):
        return False
    if current and ("ShorttermDeposits" in aid
                    or any(w in nm for w in ("단기금융상품", "단기예금", "단기투자자산", "정기예금", "단기매매증권"))):
        return True
    if not current and any(w in nm for w in ("장기금융상품", "장기예금", "장기투자증권", "매도가능증권")):
        return True
    return "FinancialAsset" in aid or "금융자산" in nm or "금융상품" in nm


def _pick_cash(df) -> dict:
    """DART 재무제표 → {cash_equivalents, liquid_funds, lt_fin_assets} (원 단위, 못 찾은 칸은 None).
    두 번 더해졌을 때(하위 계정까지 같이 나온 경우)를 막으려고 유동 합이 유동자산을, 비유동 합이
    비유동자산을 넘으면 그 칸은 비운다."""
    out = dict.fromkeys(CASH_COLS)
    if df is None or "sj_div" not in df.columns or "ord" not in df.columns:
        return out
    lines = []
    for _, r in df[df["sj_div"] == "BS"].iterrows():
        try:
            o = int(r.get("ord"))
        except (TypeError, ValueError):
            continue
        lines.append((o, str(r.get("account_id") or ""), _norm_acct(str(r.get("account_nm") or "")),
                      parse_amount(str(r.get("thstrm_amount", "")))))
    lines.sort(key=lambda t: t[0])
    sec, seen = None, set()
    ca = nca = cash = None
    cur_sum, cur_n, lt_sum, lt_seen = 0, 0, 0, False
    for _, aid, nm, amt in lines:
        if aid in _CUR_ASSET_IDS or nm in ("유동자산", "유동자산합계"):
            sec, ca = "cur", amt
            continue
        if aid in _NONCUR_ASSET_IDS or nm in ("비유동자산", "비유동자산합계"):
            sec, nca, lt_seen = "non", amt, True
            continue
        # 자산 구역이 끝나는 줄(부채·자본·자산총계). 'Equity'를 그냥 찾으면 지분법투자
        # (InvestmentsAccountedForUsingEquityMethod)에서 끊기므로 계정 ID는 정확히 맞춘다.
        if sec and (aid in _SECTION_END_IDS or nm.startswith(("부채", "유동부채", "비유동부채", "자본", "자산총계", "자산합계"))):
            sec = None
            continue
        if sec is None or amt is None or (sec, aid, nm) in seen:
            continue
        if sec == "cur" and (aid in _CASH_IDS or nm in ("현금및현금성자산", "현금및현금등가물")):
            seen.add((sec, aid, nm))
            if cash is None:
                cash = amt
            cur_sum += amt
            cur_n += 1
        elif _is_fin_asset(aid, nm, sec == "cur"):
            seen.add((sec, aid, nm))
            if sec == "cur":
                cur_sum += amt
                cur_n += 1
            else:
                lt_sum += amt
    out["cash_equivalents"] = cash
    if cur_n and not (ca and cur_sum > ca * 1.01):
        out["liquid_funds"] = cur_sum
    if lt_seen and not (nca and lt_sum > nca * 1.01):
        out["lt_fin_assets"] = lt_sum
    return out


# ── 외화 공시 → 원화 (규칙·출처는 fx_history 머리말) ──
# 2026-10-12: 두산밥캣(2023~ USD)·엑세스바이오·중국계 9곳(CNY)·JTC(JPY) 등 23곳이 외화로 공시하는데
# 'KRW'로 그대로 저장해 금액이 1/1,400(USD)·1/190(CNY)·1/9(JPY)로 보였다(두산밥캣 분기 매출 ~15억).
# 재무상태표 = 기말 환율, 손익·현금흐름 = 그 금액이 덮는 기간의 평균 환율.
_FX_BS_COLS = {"total_assets", "total_liabilities", "total_equity", "current_assets", "current_liabilities",
               "non_current_assets", "non_current_liabilities", "capital_stock", "retained_earnings",
               *CASH_COLS, *PARENT_COLS}
_FX_FLOW_COLS = set(FLOW_COLS) | {"finance_cost", "finance_income"}


def _df_currency(df) -> str:
    """DART 응답의 통화(행마다 같은 값). 칸이 없거나 비면 KRW."""
    try:
        v = df["currency"].dropna().astype(str).str.strip().str.upper()
        v = v[v != ""]
        return v.mode().iloc[0] if len(v) else "KRW"
    except Exception:
        return "KRW"


def _to_krw(row: dict, ccy: str, year: str, quarter: str, cumulative: bool = False, label: str = None,
            period=None) -> bool:
    """row의 금액 컬럼을 ccy → 원화로 바꾼다(제자리). 환율을 못 구하면 False — 호출부는 저장하지 않는다.
    DART 금액이 덮는 기간: 손익 = 분기 단독(4분기 = 사업보고서 연간), 현금흐름 = 연초부터 누적, 재무상태표 = 기말.
    cumulative=True(3분기 누적 조회)면 손익도 연초부터 누적.
    period(fiscal_year.Period)를 주면 그 회사 사업연도의 기간으로 환산한다."""
    import fx_history
    q_start, y_start, end = ((period.q_start, period.start, period.end) if period
                             else fx_history.quarter_bounds(year, quarter))
    annual = period.annual if period else quarter == "Q4"
    try:
        r_q   = fx_history.avg_rate(ccy, q_start, end)
        r_ytd = fx_history.avg_rate(ccy, y_start, end)
        r_end = fx_history.close_rate(ccy, end)
    except Exception as e:
        log.error(f"[환산실패] {label or row.get('corp_name', '')} {year} {quarter} {ccy}: {e} — 저장 안 함")
        return False
    for col, v in list(row.items()):
        if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        if col in _FX_BS_COLS:
            rate = r_end
        elif col in CASHFLOW_COLS or (col in _FX_FLOW_COLS and (cumulative or annual)):
            rate = r_ytd
        elif col in _FX_FLOW_COLS:
            rate = r_q
        else:
            continue
        row[col] = int(round(v * rate))
    log.info(f"[환산] {label or row.get('corp_name', '')} {year} {quarter}{' 누적' if cumulative else ''} {ccy}→KRW "
             f"분기평균 {r_q:,.2f} · 누적평균 {r_ytd:,.2f} · 기말 {r_end:,.2f}")
    return True


# ── DART 금액 단위 오류(1,000배·100만 배) 바로잡기 ──
# 2026-10-12: 회사가 XBRL 금액 단위를 틀리게 내 DART 값이 통째로 1,000배·100만 배인 보고서가 있다 —
# 대산F&B 2023 사업보고서(자산총계 56.7조, 실제 567억 → 4분기 매출 128조로 저장)·에프알텍·CMG제약
# 2024 1분기·다원넥스뷰 2024 2분기(100만 배). DART는 정정 없이 그대로라 다시 받아도 같은 값이다.
# 저장된 이웃 분기(가까운 4개, 같은 분기 제외) 자산총계가 모두 같은 배수 근처로 어긋나면 그 배수로 나눈다.
# 원화 보고서만 본다 — 외화 공시는 원화로 바꾼 직후라 이웃 행이 아직 외화일 수 있고(USD 환율 ~1,300배가
# 1,000배 띠에 걸림), 이웃 중 하나라도 띠 밖이면(합병 등 실제 변화·이웃 자체 오류) 손대지 않는다.
_SCALE_BANDS = ((1_000_000, 5e5, 2e6), (1_000, 500, 2000))


def _unit_divisor(corp_code: str, fs_div: str, year: str, quarter: str, total_assets) -> int:
    """이웃 분기 자산총계가 모두 total_assets의 1/1,000(1/100만) 근처면 1000(1000000), 아니면 1.
    이웃이 2개 미만이면 판단하지 않는다(1)."""
    if not total_assets or total_assets <= 0:
        return 1
    try:
        res = _get_sb().table("financials").select("bsns_year,quarter,total_assets") \
            .eq("corp_code", corp_code).eq("fs_div", fs_div).execute().data or []
    except Exception as e:
        log.debug(f"[단위검사] 이웃 조회 실패 {corp_code}: {e}")
        return 1
    key = (str(year), quarter)
    pos = lambda y, q: int(y) * 4 + int(str(q)[-1])
    me = pos(*key)
    refs = sorted((r for r in res if (r["bsns_year"], r["quarter"]) != key and (r.get("total_assets") or 0) > 0),
                  key=lambda r: abs(pos(r["bsns_year"], r["quarter"]) - me))[:4]
    if len(refs) < 2:
        return 1
    ratios = [total_assets / r["total_assets"] for r in refs]
    for div, lo, hi in _SCALE_BANDS:
        if all(lo <= x <= hi for x in ratios):
            return div
    return 1


def _apply_divisor(row: dict, div: int):
    """금액 컬럼(재무상태표·손익·현금흐름)을 div로 나눈다(제자리)."""
    for col, v in list(row.items()):
        if (col in _FX_BS_COLS or col in _FX_FLOW_COLS) and isinstance(v, (int, float)) and not isinstance(v, bool):
            row[col] = int(round(v / div))


# ── 4분기 = 연간 − 3분기 누적의 기준 불일치(중단영업 재분류) ──
# 2026-10-12: 사업보고서에서 사업 일부를 중단영업으로 재분류하면 연간 매출·영업익은 계속영업분만인데
# 3분기보고서 누적은 그 사업까지 포함한 값이라, 빼면 4분기가 음수·과소가 된다(크리스탈신소재 2025 매출 −89억,
# SKC 2023 −2,588억 등). 재작성된 9개월 누적은 다음 해 3분기보고서의 '전기 누적'(frmtrm_add_amount)에 나온다
# → 있으면 그걸로 빼고, 아직 없으면(다음 해 11월 전) 기준이 다른 손익 칸은 비운다(알 수 없음 — 매년 11월
# 재무백필 잡이 refix_q4_basis로 다시 계산). 순이익·현금흐름은 연간·분기 모두 중단영업 포함 전체 기준이라
# 원래 3분기 누적으로 뺀다.
_BASIS_COLS = [c for c in INCOME_COLS if c != "net_income"]
_Q4_ANNUAL = {}   # (corp_code, 연도, fs_div) → collect_one이 읽은 사업보고서 {'disc': 중단영업 있음, 'revenue': 연간 매출}


def _disc_ops(df, amount_of) -> bool:
    """손익계산서에 중단영업 손익 줄이 0 아닌 값으로 있는지."""
    try:
        inc = df[df["sj_div"].isin(["IS", "CIS"])]
    except Exception:
        return False
    for _, r in inc.iterrows():
        if ("중단영업" in str(r.get("account_nm", ""))
                or r.get("account_id") == "ifrs-full_ProfitLossFromDiscontinuedOperations"):
            if amount_of(r):
                return True
    return False


def _restated_9m(dart, corp_code: str, year: str, fs_div: str, period=None) -> Optional[dict]:
    """다음 해 3분기보고서의 전기 누적 = 재작성된 그해 9개월 누적(기준 칸만). 보고서가 아직 없거나 값이 없으면 None.
    period = 결산월이 12월이 아닌 회사의 그 분기(fiscal_year.Period)."""
    try:
        df = dart.finstate_all(corp_code, bsns_year=str(int(year) + 1), reprt_code=period.rc if period else "11014",
                               fs_div=fs_div)
    except Exception:
        return None
    if df is None or df.empty or "frmtrm_add_amount" not in df.columns:
        return None
    res = {c: a for c, (a, _) in _pick_accounts(
        df, lambda r: parse_amount(str(r.get("frmtrm_add_amount", ""))), set(_BASIS_COLS)).items()}
    if res.get("revenue") is None:
        return None
    ccy = _df_currency(df)
    if ccy != "KRW" and not _to_krw(res, ccy, year, "Q3", cumulative=True, label=corp_code, period=period):
        return None
    return res


# 비용 계정 — 회사에 따라 손익계산서에 음수(괄호)로 적는다(솔브레인 2023 3분기 매출원가·판관비). 늘 양수로 둔다:
# 음수 그대로면 그 분기 판관비가 음수로 보이고, 4분기 = 연간 − (음수 3분기 누적)이 '연간 + 9개월'이 된다
# (솔브레인 2023 4분기 매출원가 1조1,403억, 매출 1,950억). 2026-10-19.
_EXPENSE_COLS = ("cogs", "sga", "rd_expense", "other_operating_expense")


def _abs_expenses(d: dict) -> None:
    for c in _EXPENSE_COLS:
        v = d.get(c)
        if v is not None and v < 0:
            d[c] = -v


def _stored_income_sum(corp_code: str, fs_div: str, quarters: list, cols: list) -> Optional[dict]:
    """저장된 분기 단독 손익의 합(값이 모두 있는 칸만). quarters = [('2026', 'Q1'), …] — 하나라도 없으면 None."""
    acc = {c: 0 for c in cols}
    for y, q in quarters:
        r = _get_sb().table("financials").select("is_cumulative,quarter," + ",".join(cols)).eq("corp_code", corp_code) \
            .eq("bsns_year", y).eq("quarter", q).eq("fs_div", fs_div).limit(1).execute().data
        if not r or is_annual_q4(r[0]):
            return None
        acc = {c: v + r[0][c] for c, v in acc.items() if r[0].get(c) is not None}
    return acc


def _ytd_in_quarter(df) -> bool:
    """분기 칸(thstrm_amount)에 연초부터 누적을 적은 반기·3분기 보고서인지 — 손익 금액이 모두 누적 칸과 같다.
    2026-12-29: 흥국화재 2026 반기, DL 2024 반기·3분기 등 — 그대로 두면 분기 매출이 두세 배로 보인다."""
    try:
        inc = df[df["sj_div"].isin(["IS", "CIS"])]
        pairs = [(parse_amount(str(r.get("thstrm_amount", ""))), parse_amount(str(r.get("thstrm_add_amount", ""))))
                 for _, r in inc.iterrows()]
    except Exception:
        return False
    pairs = [(a, b) for a, b in pairs if a and b]
    return len(pairs) >= 5 and all(a == b for a, b in pairs)


def _q13_income_sum(corp_code: str, year, fs_div: str, cols: list) -> dict:
    """저장된 1~3분기 단독 손익의 합 — 3분기보고서 누적 칸에 계정이 빠졌을 때(오리온 2023 판관비) 4분기 변환용.
    손익은 1~3분기가 늘 단독값(fin_rules). 세 분기 모두 값이 있는 칸만."""
    try:
        rows = _get_sb().table("financials").select("quarter," + ",".join(cols)).eq("corp_code", corp_code) \
            .eq("bsns_year", str(year)).eq("fs_div", fs_div).in_("quarter", ["Q1", "Q2", "Q3"]).execute().data or []
    except Exception as e:
        log.warning(f"[Q3누적 보충 실패] {corp_code} {year}: {e}")
        return {}
    if len({r["quarter"] for r in rows}) < 3:
        return {}
    out = {}
    for c in cols:
        vs = [r.get(c) for r in rows]
        if all(v is not None for v in vs):
            out[c] = sum(abs(v) if c in _EXPENSE_COLS else v for v in vs)
    if out:
        log.info(f"[Q3누적 보충] {corp_code} {year} {fs_div}: {sorted(out)} = 저장된 1~3분기 합")
    return out


def get_q3_cumulative(dart, corp_code: str, year: str, fs_div: str = "CFS") -> Optional[dict]:
    """
    Q4 변환용 Q3 누적값을 DART 3분기보고서에서 직접 조회.
    분기보고서에는 두 가지 금액 컬럼이 있음:
      - thstrm_amount    : 당분기(Q3 단독값)
      - thstrm_add_amount: 당기누적(Q1+Q2+Q3 누적값) ← Q4 변환에 필요한 값
    """
    try:
        df = dart.finstate_all(
            corp_code, bsns_year=year,
            reprt_code="11014",  # 3분기보고서
            fs_div=fs_div
        )
        if df is None:
            return None
        def _cum(r):
            # thstrm_add_amount(누적) 우선, 없으면 thstrm_amount(단독) 사용
            amt = parse_amount(str(r.get("thstrm_add_amount", "")))
            return amt if amt is not None else parse_amount(str(r.get("thstrm_amount", "")))
        # 계정 고르기는 collect_one(연간 행)과 같은 _pick_accounts — 다르면 4분기 = 연간 − 엉뚱한 계정이 된다.
        result = {col: amt for col, (amt, _) in _pick_accounts(df, _cum, FLOW_COLS).items()}
        _abs_expenses(result)
        ccy = _df_currency(df)
        if result and ccy != "KRW" and not _to_krw(result, ccy, year, "Q3", cumulative=True, label=corp_code):
            return None
        if result and ccy == "KRW":
            ta = _pick_accounts(df[df["sj_div"] == "BS"], lambda r: parse_amount(str(r.get("thstrm_amount", ""))),
                                {"total_assets"}).get("total_assets", (None,))[0] if "sj_div" in df.columns else None
            div = _unit_divisor(corp_code, fs_div, year, "Q3", ta)
            if div > 1:
                log.warning(f"[단위오류] {corp_code} {year} Q3 누적 {fs_div}: DART 금액이 이웃 분기의 {div:,}배 → ÷{div:,}")
                _apply_divisor(result, div)
        # 사업보고서와 3분기 누적의 기준이 다르면(중단영업 재분류·사업보고서 재작성) 재작성 9개월 누적으로
        ann = _Q4_ANNUAL.pop((corp_code, str(year), fs_div), None)
        if result and ann:
            ann_rev, q3_rev = ann.get("revenue"), result.get("revenue")
            neg = ann_rev is not None and q3_rev is not None and ann_rev < q3_rev     # 4분기 매출이 음수가 될 판
            # 중단영업 재분류: 사업보고서에만 있거나, 둘 다 있어도 연간 < 9개월(SKC 2023 — 4분기에 범위 확대)
            disc = bool(ann.get("disc")) and (neg or not _disc_ops(df, _cum))
            if disc or neg:
                rs = _restated_9m(dart, corp_code, year, fs_div)
                if rs and ann_rev is not None and ann_rev < rs["revenue"]:
                    rs = None   # 다음 해 비교값도 연간보다 큼 = 재작성 안 된 값 → 못 쓴다
                if rs:
                    for c in _BASIS_COLS:
                        result[c] = rs.get(c)
                    why = "다음 해 3분기보고서의 재작성 9개월 누적으로 계산"
                elif disc:
                    for c in _BASIS_COLS:
                        result[c] = None   # 4분기 단독 알 수 없음 → convert_to_pure_quarter가 비움
                    why = "재작성 누적 없음 → 매출·영업익 등 4분기 손익 비움(순이익·현금흐름은 계산)"
                else:
                    # 중단영업 없이 음수 — 사업보고서 재작성(다음 해 11월에 다시 계산)이거나 투자사 평가손실 같은 실제 음수
                    why = "재작성 근거 없음 → 그대로(투자사 평가손실 등 실제 음수일 수 있음)"
                log.warning(f"[4분기 기준불일치] {corp_code} {year} {fs_div} "
                            f"{'중단영업 재분류' if disc else '연간 매출 < 9개월 누적'} — {why}")
        # 3분기 누적에 손익 계정이 아예 없으면 convert_to_pure_quarter가 4분기에 연간 값을 그대로 둔다
        # (오리온 2023 판관비 6,350억 = 연간) → 저장된 1~3분기 합으로. 1~3분기에도 없는 계정(연간에만 적는
        # 연구개발비 등)은 그대로 — 그때는 4분기 = 연간이 맞다.
        if result:
            miss = [c for c in INCOME_COLS if c not in result]
            if miss:
                result.update(_q13_income_sum(corp_code, year, fs_div, miss))
        return result if result else None
    except Exception as e:
        log.warning(f"[Q3누적조회실패] {corp_code} {year}: {e}")
        return None


# 직전 분기보고서에 이 계정이 없으면 분기 단독을 알 수 없는 칸(연구개발비처럼 연간에만 적는 계정은 그대로 둔다)
_FY_MUST = ("revenue", "gross_profit", "cogs", "sga", "operating_profit", "net_income", "pretax_income", "depreciation")


def _fiscal_cumulative(dart, row: dict, p) -> Optional[dict]:
    """결산월이 12월이 아닌 회사: 같은 사업연도의 직전 분기보고서에서 연초부터 누적 {col: 금액}. 못 구하면 None.
    p = 이번 분기의 fiscal_year.Period. 값이 None인 칸 = 연간과 기준이 달라(중단영업 재분류) 뺄 수 없음."""
    corp_code, fs_div, (py, pq) = row["corp_code"], row["fs_div"], p.prev
    pp = fiscal_year.period(corp_code, py, pq)
    if pp is None or not pp.reachable:
        return None
    try:
        df = dart.finstate_all(corp_code, bsns_year=py, reprt_code=pp.rc, fs_div=fs_div)
    except Exception as e:
        log.warning(f"[직전누적 조회실패] {row.get('corp_name')} {py} {pq}: {e}")
        return None
    if df is None or df.empty:
        return None

    def _cum(r):
        amt = parse_amount(str(r.get("thstrm_add_amount", "")))
        return amt if amt is not None else parse_amount(str(r.get("thstrm_amount", "")))
    res = {c: a for c, (a, _) in _pick_accounts(df, _cum, FLOW_COLS).items()}
    _abs_expenses(res)
    ccy = _df_currency(df)
    if ccy != "KRW":
        if not _to_krw(res, ccy, py, pq, cumulative=True, label=row.get("corp_name"), period=pp):
            return None
    else:
        ta = _pick_accounts(df[df["sj_div"] == "BS"], lambda r: parse_amount(str(r.get("thstrm_amount", ""))),
                            {"total_assets"}).get("total_assets", (None,))[0]
        div = _unit_divisor(corp_code, fs_div, py, pq, ta)
        if div > 1:
            _apply_divisor(res, div)
    ann = _Q4_ANNUAL.pop((corp_code, str(row["bsns_year"]), fs_div), None)
    if p.annual and ann:
        a, b = ann.get("revenue"), res.get("revenue")
        neg = a is not None and b is not None and a < b
        disc = bool(ann.get("disc")) and (neg or not _disc_ops(df, _cum))
        if disc or neg:
            rs = _restated_9m(dart, corp_code, py, fs_div, period=pp)
            if rs and not (a is not None and a < rs["revenue"]):
                res.update({c: rs.get(c) for c in _BASIS_COLS})
            elif disc:
                res.update(dict.fromkeys(_BASIS_COLS))
    return res


def to_single_fiscal(dart, row: dict, p) -> dict:
    """결산월이 12월이 아닌 회사의 행 → 분기 단독. 현금흐름은 늘, 손익은 사업보고서만 연초부터 누적이라 직전 분기 누적을
    뺀다. 뺄 값을 못 구한 칸은 비운다 — is_cumulative의 뜻('4분기 행 = 연간값')이 달력 이름에는 맞지 않으므로 늘 False."""
    out = dict(row)
    out["is_cumulative"] = False
    if p.prev is None:
        return out
    prev = _fiscal_cumulative(dart, row, p)
    for c in CASHFLOW_COLS + (INCOME_COLS if p.annual else []):
        cur = row.get(c)
        if cur is None:
            continue
        if prev is None or (c in prev and prev[c] is None) or (c not in prev and c in _FY_MUST):
            out[c] = None
        elif c in prev:
            out[c] = None if c == "depreciation" and cur < prev[c] else cur - prev[c]
    if p.annual:
        out.update(_flow_ratios(out))
    for c in DERIVED_CF_COLS:
        out.pop(c, None)
    out.update(calc_cashflow_derived(out))
    return out


def cumulative_prev_cf(sb, code, year, quarter, fs_div, cache_priors=None):
    """Q2/Q3 현금흐름 순분기 변환용 prev = '직전분기까지 누적' 현금흐름.

    현금흐름 thstrm_amount는 누적(YTD)이라 분기 단독 = 누적ₙ − 누적ₙ₋₁ 이고,
    누적ₙ₋₁ = 이미 저장된 단독(Q1..Qₙ₋₁)의 합이다. 종전 버그: prev로 직전 '한 분기'
    단독만 빼서 Q3가 정확히 Q1 금액만큼 과대(Q2는 Q1의 누적==단독이라 우연히 정상).
    income은 Q2/Q3에서 변환하지 않으므로 현금흐름 컬럼만 합산해 반환한다.

    cache_priors: {quarter: row_dict} — 배치 중 DB 미반영 분기를 위한 인메모리 우선조회.
    """
    priors = {"Q2": ["Q1"], "Q3": ["Q1", "Q2"]}.get(quarter)
    if not priors:
        return None
    code = str(code).split(".")[0]
    cache_priors = cache_priors or {}
    acc, blank = {}, False
    for pq in priors:
        src = cache_priors.get(pq)
        if src is None:
            try:
                r = (sb.table("financials")
                       .select(",".join(["quarter"] + CASHFLOW_COLS))
                       .eq("stock_code", code).eq("bsns_year", year)
                       .eq("quarter", pq).eq("fs_div", fs_div).limit(1).execute())
                src = r.data[0] if r.data else None
            except Exception:
                src = None
        if src:
            for col in CASHFLOW_COLS:
                v = src.get(col)
                if v is not None:
                    acc[col] = acc.get(col, 0) + v
            blank = blank or src.get("depreciation") is None
    if blank:                                 # 앞 분기 감가상각비를 모르면 그 누적도 모른다 — 두 분기 몫이 3분기에 들어가지 않게
        acc.pop("depreciation", None)
    return acc or None


def convert_to_pure_quarter(row: dict, prev_row: Optional[dict]) -> dict:
    """
    DART 제공 방식:
    - 손익계산서 (revenue, gross_profit, operating_profit, net_income, pretax_income):
        Q1/Q2/Q3 → 단독값 제공 (대부분), Q4 → 연간 누적
        Q2/Q3는 revenue 기준 자동 판별 후 누적이면 변환
    - 현금흐름 (operating/investing/financing_cashflow):
        Q1~Q4 모두 누적값 제공 → Q2/Q3/Q4 항상 변환
    - 재무상태표 (total_assets 등):
        특정 시점 잔액 → 변환 불필요
    """
    quarter = row.get("quarter", "Q1")
    converted = dict(row)

    # Q1: 손익은 단독, 현금흐름도 단독 → 전부 그대로
    if quarter == "Q1":
        converted["is_cumulative"] = False
        return converted

    if prev_row is None:
        log.warning(
            f"[누적변환] {row.get('corp_name')} {row.get('bsns_year')} {quarter} — "
            f"이전 분기 데이터 없음, 누적값 그대로 저장 (is_cumulative=True)"
        )
        converted["is_cumulative"] = True
        return converted

    # ── 현금흐름: Q2/Q3/Q4 항상 누적 → 변환 ──
    for col in CASHFLOW_COLS:
        cur  = row.get(col)
        prev = prev_row.get(col)
        if cur is not None and prev is not None:
            converted[col] = cur - prev
            if col == "depreciation" and cur < prev:
                converted[col] = None      # 보고서마다 담은 줄이 다르다(호텔신라 2021 — 연간에만 사용권자산이 없음) — 모르는 값
        elif cur is not None and col == "depreciation":
            converted[col] = None      # 앞 보고서에 줄이 없어 나눌 수 없다 — 누적을 그 분기 값으로 두지 않는다

    # ── 손익계산서 ──
    if quarter == "Q4":
        # Q4: 연간 누적 → Q3 빼서 단독값
        for col in INCOME_COLS:
            cur  = row.get(col)
            prev = prev_row.get(col)
            if cur is not None and prev is not None:
                converted[col] = cur - prev
            elif cur is not None and col in prev_row:
                # 3분기 누적이 '알 수 없음'(None — 연간과 기준이 다름, get_q3_cumulative)이면 4분기 단독도 모른다
                converted[col] = None
        # 손익 비율도 4분기 단독 금액으로 다시 — calc_ratios는 연간 행에서 계산돼 있다.
        # 2026-10-17 전에는 4분기 영업이익률·순이익률·ROE 등이 연간 값으로 저장됐다(4분기 행의 ~89%).
        converted.update(_flow_ratios(converted))
    else:
        # Q2/Q3: DART thstrm_amount는 당해 단독값 → 변환 불필요
        # (일부 금융사 누적 제공 케이스는 thstrm_amount도 단독값 제공)
        pass

    # ── 파생 현금흐름 재계산 ──
    # capex_total·da·ebitda·fcf 계열은 calc_ratios가 '원본(누적)' base로 1차 계산해 둔 값.
    # base를 순분기로 변환한 지금 다시 계산해야 분기 순액·연간 합산이 맞다.
    # (미변환 시 프론트 4분기 합산에서 FCF·CapEx가 최대 ~2배 과대집계됨)
    for c in DERIVED_CF_COLS:
        converted.pop(c, None)
    converted.update(calc_cashflow_derived(converted))

    converted["is_cumulative"] = False
    return converted



def parse_amount(val: str) -> Optional[int]:
    """문자열 금액 → 정수 (단위: 원)"""
    if not val or val.strip() in ("", "-", "－"):
        return None
    try:
        cleaned = val.replace(",", "").replace(" ", "").strip()
        if cleaned.startswith("(") and cleaned.endswith(")"):
            cleaned = "-" + cleaned[1:-1]
        return int(cleaned)
    except (ValueError, AttributeError):
        return None


def _clamp_ratio(v):
    # NUMERIC(8,2) 컬럼 오버플로(22003) 방지: |v| < 10^6 (분모≈0 종목의 극단 비율 캡)
    if v is None:
        return None
    if v > 999999.99:
        return 999999.99
    if v < -999999.99:
        return -999999.99
    return v


def calc_ratios(row: dict) -> dict:
    """재무 비율 계산 + 매출원가/판관비 교차 검증"""
    rev  = row.get("revenue")
    op   = row.get("operating_profit")
    gp   = row.get("gross_profit")
    cogs = row.get("cogs")
    sga  = row.get("sga")
    ta   = row.get("total_assets")
    tl   = row.get("total_liabilities")
    te   = row.get("total_equity")
    cl   = row.get("current_liabilities")
    ca   = row.get("current_assets")
    ni   = row.get("net_income")

    result = {}
    corp  = row.get("corp_name", "")
    year  = row.get("bsns_year", "")
    qtr   = row.get("quarter", "")

    try:
        # ── 부채총계 파생교정 ──
        # 일부 공시(부채총계 태그 부재)에서 '자본과부채총계(=자산총계)'가 total_liabilities로
        # 오매칭돼 tl==ta가 됨 → 부채비율이 자산/자본으로 부풀려짐. 자산·자본이 있으면
        # 부채 = 자산 − 자본으로 역산(자본잠식 등 정상 tl≈ta도 같은 식이라 안전).
        # 아래 debt_ratio도 교정된 tl을 사용한다.
        if ta is not None and te is not None and (
                tl is None or (tl and abs(tl - ta) < abs(ta) * 0.001)):
            tl = ta - te
            result["total_liabilities"] = tl
        # ── 매출원가/매출총이익 역산 ──
        if rev and rev != 0:
            # 매출원가 음수면 절댓값 사용
            if cogs is not None and cogs < 0:
                cogs = abs(cogs)
                result["cogs"] = cogs
            if cogs is None and gp is not None:
                # 매출원가 역산
                cogs = rev - gp
                if cogs > 0:
                    result["cogs"] = cogs
            elif cogs is not None and gp is None:
                # 매출총이익 역산
                if cogs > 0:
                    gp = rev - cogs
                    result["gross_profit"] = gp

        # ── 판관비 역산 ──
        # gross_profit 없는 구조(영업수익-영업비용)는 스킵
        if gp is None:
            pass
        elif op is not None and sga is None:
            rd  = row.get("rd_expense") or result.get("rd_expense") or 0
            ooi = row.get("other_operating_income") or 0
            ooe = row.get("other_operating_expense") or 0
            sga_calc = gp - rd + ooi - ooe - op
            if sga_calc > 0:
                result["sga"] = sga_calc
                log.debug(f"[역산] {corp} {year} {qtr} 판관비 = {sga_calc//int(1e8)}억")

        # ── 비율 계산 ──
        if rev and rev != 0:
            cogs_final = cogs if cogs is not None else result.get("cogs")
            gp_final   = gp   if gp   is not None else result.get("gross_profit")
            sga_final  = sga  if sga  is not None else result.get("sga")

            if cogs_final is not None:
                result["cogs_ratio"]   = round(cogs_final / rev * 100, 2)
            if gp_final is not None:
                result["gross_margin"] = round(gp_final   / rev * 100, 2)
            if sga_final is not None:
                result["sga_ratio"]    = round(sga_final  / rev * 100, 2)
            if ni is not None:
                result["net_margin"]   = round(ni          / rev * 100, 2)
            if op is not None:
                result["operating_margin"] = round(op      / rev * 100, 2)

        if te and tl and te != 0:
            result["debt_ratio"]    = round(tl / te * 100, 2)
        if cl and ca and cl != 0:
            result["current_ratio"] = round(ca / cl * 100, 2)
        if te and ni and te != 0:
            result["roe"] = round(ni / te * 100, 2)
        if ta and ni and ta != 0:
            result["roa"] = round(ni / ta * 100, 2)

        # ── D&A / CapEx합계 / EBITDA / FCF (원본 base 기준 1차 계산) ──
        # 순분기 변환 후 convert_to_pure_quarter가 재계산해 최종값을 확정한다.
        result.update(calc_cashflow_derived(row))

    except Exception as e:
        log.debug(f"calc_ratios 오류 {corp}: {e}")
    for _rk in ('cogs_ratio','gross_margin','sga_ratio','net_margin','operating_margin','debt_ratio','current_ratio','roe','roa'):
        if result.get(_rk) is not None:
            result[_rk] = _clamp_ratio(result[_rk])
    return result


# 손익 금액에서 나오는 비율 — 4분기를 단독으로 바꾸면 다시 계산해야 하는 것들 (부채비율·유동비율은 재무상태표라 그대로)
FLOW_RATIO_COLS = ('cogs_ratio', 'gross_margin', 'sga_ratio', 'net_margin', 'operating_margin', 'roe', 'roa')


def _flow_ratios(row: dict) -> dict:
    """calc_ratios와 같은 식으로 FLOW_RATIO_COLS 계산. 못 구하면 None — 4분기 단독 금액이 비면 비율도 비운다
    (연간 비율이 남으면 분기 비율처럼 보인다). scripts/recalc_q4_ratios.py가 저장된 행에도 같은 식을 쓴다."""
    rev, ni = row.get("revenue"), row.get("net_income")
    te, ta = row.get("total_equity"), row.get("total_assets")
    cogs, gp = row.get("cogs"), row.get("gross_profit")
    if cogs is None and gp is not None and rev:
        cogs = rev - gp        # calc_ratios처럼 — 매출 = 매출총이익이면 저장은 안 하지만 매출원가율 0

    def pct(a, b):
        return _clamp_ratio(round(a / b * 100, 2)) if a is not None and b else None

    return {
        "cogs_ratio":       pct(cogs, rev),
        "gross_margin":     pct(row.get("gross_profit"), rev),
        "sga_ratio":        pct(row.get("sga"), rev),
        "net_margin":       pct(ni, rev),
        "operating_margin": pct(row.get("operating_profit"), rev),
        "roe":              pct(ni, te) if ni else None,
        "roa":              pct(ni, ta) if ni else None,
    }


def calc_growth(new_val, old_val) -> Optional[float]:
    """성장률 계산 (%). old_val이 0이거나 None이면 None 반환"""
    try:
        if new_val is None or old_val is None or old_val == 0:
            return None
        return _clamp_ratio(round((new_val - old_val) / abs(old_val) * 100, 2))
    except Exception:
        return None


def get_prev_year_quarter(year: str, quarter: str) -> tuple:
    """전년 동기 반환 (year, quarter)"""
    return str(int(year) - 1), quarter


def _cache_entry(row: dict) -> dict:
    """성장률 캐시 항목 — 순수 분기값 + 누적 여부(4분기 누적은 연간값이라 비교 제외용)."""
    entry = {col: row.get(col) for col in FLOW_COLS}
    entry["is_cumulative"] = bool(row.get("is_cumulative"))
    return entry


def build_fin_cache(sb) -> dict:
    """
    기존 financials 데이터를 메모리에 로드.
    - 성장률 계산용 + 누적→단독 변환용으로 사용
    캐시 구조: {stock_code: {(year, quarter): {field: value}}}
    """
    # 페이지마다 재시도(db_utils.iter_pages) — 11-21 재무 백필이 여기서 연결 한 번 끊겨('175') 통째로 실패했다
    from db_utils import iter_pages
    cache = {}
    select_cols = "stock_code,bsns_year,quarter,fs_div,is_cumulative," + ",".join(FLOW_COLS)
    q = sb.table("financials").select(select_cols).order("id")
    for rows in iter_pages(q):
        for r in rows:
            code = r["stock_code"]
            key  = (r["bsns_year"], r["quarter"], r.get("fs_div", "CFS"))
            if code not in cache:
                cache[code] = {}
            cache[code][key] = _cache_entry(r)
    return cache


def calculate_growth_rates(cache: dict, row: dict) -> dict:
    """
    캐시 기반 YoY/QoQ 성장률 계산 (DB 추가 쿼리 없음)
    DB에 이미 순수 분기값이 저장되어 있으므로 캐시값을 직접 비교
    """
    stock_code = row['stock_code']
    year       = row['bsns_year']
    quarter    = row['quarter']
    fs_div     = row.get('fs_div', 'CFS')
    growth     = {}

    fields = [
        ('revenue',          'revenue_yoy',     'revenue_qoq'),
        ('operating_profit', 'op_profit_yoy',   'op_profit_qoq'),
        ('net_income',       'net_income_yoy',  'net_income_qoq'),
    ]

    # 4분기 누적 행은 손익이 연간값이다 (fin_rules 참고). 연간값과 분기값을 섞어 비교하면
    # 틀린다 — 종전엔 다음 해 1분기 QoQ가 연간 대비라 −60%↓ '거짓 급감'이 쌓였다(10-03 실측).
    #   YoY: 같은 종류끼리만(연간↔연간 — 매년 4분기 누적인 리츠 등 / 분기↔분기)
    #   QoQ: 자신이나 직전 분기가 연간값이면 낼 수 없다
    row_annual = is_annual_q4(row)

    # YoY: 전년 동기 순수 분기값과 비교 (캐시에 이미 순수값 저장)
    prev_y, prev_q_yoy = get_prev_year_quarter(year, quarter)
    yoy_data = cache.get(stock_code, {}).get((prev_y, prev_q_yoy, fs_div), {})
    if is_annual_q4(yoy_data, prev_q_yoy) != row_annual:
        yoy_data = {}
    for src, yoy_col, _ in fields:
        growth[yoy_col] = calc_growth(row.get(src), yoy_data.get(src))

    # QoQ: 이전 분기 순수값과 비교
    prev_y_q, prev_q = get_prev_quarter(year, quarter)
    prev_pure = {}
    if prev_y_q and prev_q and not row_annual:
        prev_pure = cache.get(stock_code, {}).get((prev_y_q, prev_q, fs_div), {})
        if is_annual_q4(prev_pure, prev_q):
            prev_pure = {}

    for src, _, qoq_col in fields:
        growth[qoq_col] = calc_growth(row.get(src), prev_pure.get(src))

    return growth


def _single_from_ytd(row: dict, period):
    """분기 칸에 누적을 적은 보고서(_ytd_in_quarter) → 저장된 앞 분기 단독 합을 빼서 분기 단독으로(제자리).
    앞 분기가 저장돼 있지 않으면 그대로 둔다 — 그 분기에 새로 생긴 회사(분할 신설)는 누적과 분기가 원래 같다."""
    y, q = str(row["bsns_year"]), row["quarter"]
    back = []
    for _ in range((period.n if period else int(q[-1])) - 1):
        y, q = get_prev_quarter(y, q)
        back.append((y, q))
    prev = _stored_income_sum(row["corp_code"], row["fs_div"], back, INCOME_COLS)
    log.warning(f"[분기 칸=누적] {row.get('corp_name')} {row['bsns_year']} {row['quarter']}: "
                + (f"앞 분기 {len(back)}개를 빼서 분기 단독으로" if prev is not None else "앞 분기가 없어 그대로 둠(새로 생긴 회사로 봄)"))
    if prev is None:
        return
    for c in INCOME_COLS:
        if row.get(c) is not None:
            row[c] = row[c] - prev[c] if c in prev else None


# ── 전년 같은 분기 (2026-12-29) ──
# 새로 상장한 회사는 상장 전 분기의 보고서가 DART에 없어 전년 대비를 낼 수 없었다(원본에는 값이 있음).
# 첫 분기보고서들의 비교 칸(전기 같은 분기, frmtrm_q_amount)에 그 값이 있다 → 손익만 담은 행으로 저장한다.
# 사업보고서의 전기는 연간이라 쓰지 않는다. report_type으로 구분하고, 재무상태표·현금흐름 칸은 비어 있다.
PRIOR_TYPE = "전년비교"
_PRIOR = {}   # (corp_code, 연도, 분기) → 저장할 전년 행. collect_one이 넣고 fill_prior_year가 꺼낸다


def _stash_prior_year(df, row: dict, ccy: str):
    if "frmtrm_q_amount" not in getattr(df, "columns", ()) or _ytd_in_quarter(df):
        return
    got = {c: a for c, (a, _) in _pick_accounts(
        df[df["sj_div"].isin(["IS", "CIS"])], lambda r: parse_amount(str(r.get("frmtrm_q_amount", ""))),
        set(INCOME_COLS)).items()}
    if got.get("revenue") is None and got.get("operating_profit") is None:
        return
    _abs_expenses(got)
    y, q = str(int(row["bsns_year"]) - 1), row["quarter"]
    shape = lambda p: p and (p.n, p.annual, p.start.month)
    if shape(fiscal_year.period(row["corp_code"], row["bsns_year"], q)) != shape(fiscal_year.period(row["corp_code"], y, q)):
        return          # 그사이 결산월을 바꿨으면 비교 칸이 다른 석 달이다(체시스 2024 반기 — 전기는 2023.07~12)
    if ccy != "KRW" and not _to_krw(got, ccy, y, q, period=fiscal_year.period(row["corp_code"], y, q)):
        return
    _PRIOR[(row["corp_code"], str(row["bsns_year"]), q)] = {
        **{k: row[k] for k in ("corp_code", "stock_code", "corp_name", "quarter", "fs_div", "currency")},
        "bsns_year": y, "report_type": PRIOR_TYPE, "is_cumulative": False, **got, **_flow_ratios(got)}


def fill_prior_year(sb, dart, rows: list) -> int:
    """방금 모은 행(rows) 가운데 전년 같은 분기가 어디에도 없는 회사 → 비교 칸으로 전년 행을 저장. 반환: 넣은 행 수.
    DART에 그 분기 보고서가 따로 있으면(우리가 아직 안 받은 것) 넣지 않는다 — 재무백필이 온전한 행으로 채운다."""
    from db_utils import fetch_all_pages
    cand = {}
    for r in rows:
        prior = _PRIOR.pop((r["corp_code"], str(r["bsns_year"]), r["quarter"]), None)
        if prior:
            cand.setdefault((prior["bsns_year"], prior["quarter"]), []).append(prior)
    add = []
    for (y, q), ps in cand.items():
        have = set()
        codes = sorted({p["corp_code"] for p in ps})
        for i in range(0, len(codes), 100):
            have |= {r["corp_code"] for r in fetch_all_pages(
                sb.table("financials").select("corp_code").in_("corp_code", codes[i:i + 100])
                  .eq("bsns_year", y).eq("quarter", q).order("id"))}
        for p in ps:
            if p["corp_code"] not in have and not _dart_has(dart, p["corp_code"], y, q):
                add.append(p)
    if add:
        batch_upsert(sb, "financials", add, "corp_code,bsns_year,quarter,fs_div", chunk=50, progress_label="전년 비교 행")
        log.info(f"[전년 비교 행] {len(add)}개: " + ", ".join(f"{p['corp_name']} {p['bsns_year']}{p['quarter']}" for p in add[:20]))
    return len(add)


def _dart_has(dart, corp_code: str, year: str, quarter: str) -> bool:
    """그 분기의 재무제표가 DART에 있는지. 확인하지 못하면 있다고 본다(덜 채우는 쪽)."""
    p = fiscal_year.period(corp_code, year, quarter)
    if p and not p.reachable:
        return False
    rc = fiscal_year.report_code(corp_code, year, quarter)
    for fs in ("CFS", "OFS"):
        try:
            df = dart.finstate_all(corp_code, bsns_year=year, reprt_code=rc, fs_div=fs)
        except Exception:
            return True
        if df is not None and not df.empty:
            return True
    return False


def separate_annual(dart, row: dict, period=None) -> Optional[dict]:
    """연결 사업보고서만 있고 그해 앞 분기 연결이 없어 마지막 분기를 떼어 내지 못한 행(row) → 별도 사업보고서에서 별도
    누적을 뺀 마지막 분기 행. 못 만들면 None. 자회사가 그해에 처음 생긴 회사(앞 분기는 별도만 있음) — 원본도 이 분기는
    별도 값이다(2026-12-29)."""
    y, q = str(row["bsns_year"]), row["quarter"]
    ofs = collect_one(dart, row["corp_code"], row["stock_code"], row["corp_name"], y, q, fs_order=("OFS",))
    if not ofs:
        return None
    if period:
        out = to_single_fiscal(dart, ofs, period)
        return out if out.get("revenue") is not None or out.get("operating_profit") is not None else None
    prev = get_q3_cumulative(dart, row["corp_code"], y, "OFS")
    if not prev:
        return None
    out = convert_to_pure_quarter(ofs, prev)
    return None if out.get("is_cumulative") else out


def with_separate_annual(dart, row: dict, period=None) -> list:
    """분기 단독으로 바꾼 행(row) → 저장할 행들(마지막이 그 분기의 대표 행). 마지막 분기를 떼어 내지 못한 연결 사업보고서면
    별도로 만든 행을 더한다: 12월 결산은 연결 연간 행(재무상태표가 쓰인다)과 함께, 그 밖의 결산은 연결 행의 손익이 비어 있으므로
    별도 행만(앞 분기들과 같은 기준)."""
    stuck = row["fs_div"] == "CFS" and (
        period.annual and row.get("revenue") is None and row.get("operating_profit") is None if period else is_annual_q4(row))
    single = separate_annual(dart, row, period) if stuck else None
    if not single:
        return [row]
    log.info(f"[별도 마지막 분기] {row['corp_name']} {row['bsns_year']} {row['quarter']}: 앞 분기 연결이 없어 별도로")
    return [single] if period else [single, row]


def collect_one(dart, corp_code: str, stock_code: str, corp_name: str,
                year: str, quarter: str, fs_order=("CFS", "OFS")) -> Optional[dict]:
    """단일 종목 재무제표 수집. (year, quarter)는 달력 분기 — 결산월이 12월이 아닌 회사는 그 기간의 보고서를 찾아 읽고,
    부르는 쪽은 convert_to_pure_quarter 대신 to_single_fiscal로 분기 단독을 만든다."""
    period = fiscal_year.period(corp_code, year, quarter)
    if period:
        if not period.reachable:
            log.debug(f"[SKIP] {corp_name} {year} {quarter}: 같은 해에 같은 종류 보고서가 또 있어 DART가 주지 않음")
            return None
        report_code, report_type = period.rc, fiscal_year.REPORT_TYPE[period.rc]
        annual = period.annual
    else:
        report_code, report_type = QUARTER_REPORT.get(quarter, ("11011", "사업보고서"))
        annual = report_code == "11011"

    # 종목코드 없는 대상(비상장 법인 — DART에 stock_code 없음)은 저장하지 않는다.
    # 모든 화면이 stock_code로 묶어 쓰므로 ''로 저장하면 아무도 못 읽는 고아 행이 된다.
    stock_code = (stock_code or "").split(".")[0].strip()
    if len(stock_code) != 6:
        log.info(f"[SKIP] {corp_name} ({corp_code}): 종목코드 없음(비상장) — 저장 안 함")
        return None

    try:
        # 연결재무제표 우선, 없으면 별도재무제표
        for fs_div in fs_order:
            try:
                df = dart.finstate_all(
                    corp_code,
                    bsns_year=year,
                    reprt_code=report_code,
                    fs_div=fs_div
                )
                if df is not None and not df.empty:
                    break
            except Exception:
                df = None

        if df is None or df.empty:
            log.debug(f"[SKIP] {corp_name}: 데이터 없음")
            return None

        row = {
            "corp_code":   corp_code,
            "stock_code":  stock_code,
            "corp_name":   corp_name,
            "bsns_year":   year,
            "quarter":     quarter,
            "report_type": report_type,
            "fs_div":      fs_div,
            "currency":    "KRW",
        }

        # 계정과목별 금액 추출 — get_q3_cumulative와 같은 _pick_accounts (매출은 합계 계정 우선)
        # Q1/Q2/Q3: thstrm_amount = 당해 단독값 → 그대로 사용
        # Q4(사업보고서): thstrm_amount = 연간 누적값 → 이후 convert_to_pure_quarter에서 변환
        picked = _pick_accounts(df, lambda r: parse_amount(str(r.get("thstrm_amount", ""))))
        for col, (amt, _) in picked.items():
            row[col] = amt
        _abs_expenses(row)
        if not _totals_ok(row):               # 합계 줄 이름이 달라 비었거나 다른 줄을 읽은 곳(휴온스 '자산계'·웅진 '분기말')
            row.update(_bs_totals(df))
        if row.get("total_equity") is None:   # 보고서의 세 합계가 서로 안 맞는 곳 — 자본만이라도 표준 계정으로
            row["total_equity"] = _std_total_equity(df)
        if _cash_cols_ok():   # 현금 버티기 칸 — 재무상태표 기말값이라 4분기 변환·누적 처리 대상 아님
            row.update(_pick_cash(df))
        if _parent_col_ok():  # 지배지분 — 같은 기말값(투자노트 목표PB)
            row.update(_pick_parent_equity(df, fs_div))

        # 외화 공시 → 원화 (금액 단위는 늘 원 — currency 칸은 KRW 그대로). 환율을 못 구하면 저장하지 않는다
        # (원화·외화가 섞인 행이 남으면 성장률·4분기 변환이 다 틀어진다 — 다음 수집·백필에서 다시 시도).
        ccy = _df_currency(df)
        if ccy != "KRW" and not _to_krw(row, ccy, year, quarter, period=period):
            return None

        # DART 금액 단위 오류(1,000배·100만 배) — 원화 보고서만, 저장된 이웃 분기 자산총계와 견줘 판정
        div = 1
        if ccy == "KRW":
            div = _unit_divisor(corp_code, fs_div, year, quarter, row.get("total_assets"))
            if div == 1 and not annual and (period.n if period else int(quarter[-1])) > 1 and _ytd_in_quarter(df):
                _single_from_ytd(row, period)
            if div > 1:
                log.warning(f"[단위오류] {corp_name} {year} {quarter} {fs_div}: DART 금액이 이웃 분기의 {div:,}배 → ÷{div:,}")
                _apply_divisor(row, div)

        # 파생 비율 계산
        # net_income이 없으면 pretax_income으로 fallback (제이엘케이 등 일부 기업)
        if row.get('net_income') is None and row.get('pretax_income') is not None:
            row['net_income'] = row['pretax_income']
            log.debug(f"[net_income fallback] {corp_name}: pretax_income → net_income")

        row.update(calc_ratios(row))

        if not annual and div == 1:           # 단위가 틀린 보고서는 비교 칸의 단위도 믿지 않는다
            _stash_prior_year(df, row, ccy)
        if annual:
            _Q4_ANNUAL[(corp_code, str(year), fs_div)] = {
                "disc": _disc_ops(df, lambda r: parse_amount(str(r.get("thstrm_amount", "")))),
                "revenue": row.get("revenue")}

        return row

    except Exception as e:
        log.error(f"[ERROR] {corp_name} ({corp_code}): {e}")
        return None


def run_by_corp_codes(corp_codes: list, year: str, quarter: str, max_workers: int = 3):
    """
    특정 corp_code 목록만 재무 수집 — DART 오늘 공시 기반 수집용
    returns: (ok_count, fail_count)
    """
    if not corp_codes:
        return 0, 0

    dart = OpenDartReader(DART_API_KEY)
    sb   = _get_sb()

    log.info(f"=== 공시 기반 재무 수집: {year} {quarter} — {len(corp_codes)}개 종목 ===")

    # companies 테이블에서 해당 corp_code 종목 정보 조회
    targets = []
    for i in range(0, len(corp_codes), 100):
        chunk = corp_codes[i:i+100]
        res = sb.table('companies').select('code,name,corp_code') \
            .in_('corp_code', chunk).eq('active', True).execute()
        targets.extend(res.data or [])

    # DB에 없는 corp_code는 DART에서 직접 corp_name 조회
    found_codes = {r['corp_code'] for r in targets}
    missing = [c for c in corp_codes if c not in found_codes]
    for corp_code in missing:
        try:
            info = dart.company(corp_code)
            if info is not None:
                targets.append({
                    'corp_code': corp_code,
                    'code':      info.get('stock_code', ''),
                    'name':      info.get('corp_name', corp_code),
                })
        except:
            pass

    # 리츠는 받지 않는다(collect_utils.is_reit) — companies에 없는 회사도 위에서 DART 이름으로 채워 넣으니 여기서 거른다.
    # 저녁 재무수집 잡이 먼저 빼지만, 보충 · 이력 수집 등 이 함수를 부르는 모든 길의 안전망.
    _reits = [t.get('name') for t in targets if is_reit(t.get('name'))]
    if _reits:
        log.info(f"[리츠 제외] {len(_reits)}곳: {', '.join(_reits[:10])}")
        targets = [t for t in targets if not is_reit(t.get('name'))]

    if not targets:
        log.warning("수집 대상 없음")
        return 0, 0


    _learn_new_companies(sb, dart, targets)

    ok, fail = 0, 0
    collected = []
    # 공시는 목록에 떴는데 DART 재무 API(fnlttSinglAcntAll)엔 아직 없는 회사(013) — 저장 안 됐으니 '성공'으로 세지 않는다.
    # 예전엔 ok에 넣어 '성공 809 / 실패 0'인데 실제 저장은 700이었다(2026-11-13; 11-16은 1,429 중 1,081).
    nodata = []
    for i, t in enumerate(targets, 1):
        corp_code  = t.get('corp_code', '')
        stock_code = (t.get('code', '') or '').replace('.KS', '').replace('.KQ', '')
        corp_name  = t.get('name', corp_code)
        for attempt in range(2):  # 최대 2회 시도 (원본 + 1회 retry)
            try:
                log.info(f"[{i}/{len(targets)}] {corp_name}" + (" (재시도)" if attempt else ""))
                row = collect_one(dart, corp_code, stock_code, corp_name,
                                  year=year, quarter=quarter)
                if not row:
                    nodata.append(corp_name)
                else:
                    # ── Q4 누적→단독 변환 ──────────────────────────
                    period = fiscal_year.period(corp_code, year, quarter)
                    if period:
                        row = to_single_fiscal(dart, row, period)   # 결산월이 12월이 아닌 회사
                    elif quarter == "Q4":
                        fs_div_row = row.get("fs_div", "CFS")
                        prev_row = get_q3_cumulative(dart, corp_code, year, fs_div_row)
                        if prev_row:
                            log.info(f"[Q3누적조회] {corp_name} {year} Q4 변환 완료")
                        else:
                            # 폴백: DB에서 Q1+Q2+Q3 합산
                            log.warning(f"[Q3누적조회실패] {corp_name} {year} — DB 합산 폴백")
                            try:
                                _fb = sb.table("financials") \
                                    .select(",".join(["quarter","fs_div"] + FLOW_COLS)) \
                                    .eq("stock_code", stock_code) \
                                    .eq("bsns_year", year) \
                                    .in_("quarter", ["Q1","Q2","Q3"]) \
                                    .eq("fs_div", fs_div_row).execute()
                                if _fb.data and len(_fb.data) == 3:
                                    prev_row = {}
                                    for col in FLOW_COLS:
                                        vals = [r.get(col) for r in _fb.data if r.get(col) is not None]
                                        if vals:
                                            prev_row[col] = sum(vals)
                            except Exception as _fe:
                                log.warning(f"[Q4폴백오류] {corp_name}: {_fe}")
                        row = convert_to_pure_quarter(row, prev_row)
                    elif quarter in ("Q2", "Q3"):
                        # Q2/Q3 현금흐름 누적 → 순분기 변환 (prev = 직전분기까지 누적)
                        fs_div_row = row.get("fs_div", "CFS")
                        prev_row = cumulative_prev_cf(sb, row.get("stock_code"), year, quarter, fs_div_row)
                        row = convert_to_pure_quarter(row, prev_row)
                    collected += with_separate_annual(dart, row, period)
                    ok += 1
                break
            except Exception as e:
                if attempt == 0:
                    log.warning(f"  ⚠️ {corp_name} 1차 실패, 2초 후 재시도: {e}")
                    time.sleep(2)
                else:
                    log.error(f"  ❌ {corp_name} 최종 실패: {e}")
                    fail += 1

    # DB upsert (50개씩 배치)
    if collected:
        try:
            fill_prior_year(sb, dart, collected)      # 성장률 계산 전에 — 새로 상장한 회사의 전년 대비
        except Exception as e:
            log.warning(f"[전년 비교 행] 실패(이번 수집은 계속): {e}")
        _PRIOR.clear()
        # YoY/QoQ 계산을 위한 이전 분기 데이터 조회
        stock_codes = [r['stock_code'] for r in collected]
        prev_y_q, prev_q_val = get_prev_quarter(year, quarter)
        prev_year = str(int(year) - 1)

        fin_cache = {}  # {stock_code: {(year, quarter, fs_div): row}}
        try:
            # 전년동기 + 직전 분기 — 100종목씩·페이지로. 2026-10-18 전에는 그날 종목 전부를 한 번에 조회해
            # 1,000행에서 잘렸다 → 마감일(08-14 등) 수백 종목 중 잘린 종목의 YoY·QoQ가 빈칸으로 저장됨
            # (2026Q2 매출 YoY 271행·QoQ 434행, 2026Q1 93·135행).
            from db_utils import fetch_all_pages
            quarters_to_fetch = [(prev_year, quarter)]
            if prev_y_q and prev_q_val:
                quarters_to_fetch.append((prev_y_q, prev_q_val))

            uniq = sorted(set(stock_codes))
            for (fy, fq), ci in [(f, c) for f in quarters_to_fetch for c in range(0, len(uniq), 100)]:
                for r in fetch_all_pages(sb.table('financials')
                        .select('stock_code,bsns_year,quarter,fs_div,is_cumulative,revenue,operating_profit,net_income')
                        .in_('stock_code', uniq[ci:ci + 100])
                        .eq('bsns_year', fy).eq('quarter', fq).order('id')):
                    sc = r['stock_code']
                    if sc not in fin_cache:
                        fin_cache[sc] = {}
                    fin_cache[sc][(r['bsns_year'], r['quarter'], r['fs_div'])] = r
        except Exception as e:
            log.warning(f"YoY/QoQ 캐시 조회 실패 (성장률 계산 스킵): {e}")

        # 성장률 계산 후 row 업데이트
        for row in collected:
            try:
                growth = calculate_growth_rates(fin_cache, row)
                row.update(growth)
            except Exception as e:
                log.debug(f"성장률 계산 실패 {row.get('corp_name')}: {e}")

        batch_upsert(sb, "financials", collected,
                     "corp_code,bsns_year,quarter,fs_div",
                     chunk=50, progress_label="DB 저장")

    if nodata:
        # 오후 늦게 낸 보고서는 그날 저녁엔 재무 API에 없고 다음 날쯤 들어온다(11-16 저녁 132곳 → 11-17 있음).
        # 이 실행은 다시 보지 않으니 이름을 남긴다 — 매일 07:30 재무 보충(run_catchup)이 최근 7일분을 다시 본다.
        log.warning(f"[DART 재무 없음] {year} {quarter} {len(nodata)}곳 — 공시는 떴지만 재무 API에 아직 없어 저장 못 함: "
                    + ", ".join(nodata[:40]) + (f" 외 {len(nodata) - 40}곳" if len(nodata) > 40 else ""))
    log.info(f"=== 공시 기반 수집 완료: 성공 {ok} / DART 재무 없음 {len(nodata)} / 실패 {fail} ===")
    return ok, fail


def run_by_corp_codes_all_history(corp_codes: list, from_year: int = 2023, max_workers: int = 2):
    """
    신규 모니터링 종목의 과거 재무 데이터 일괄 수집.
    from_year부터 최신 분기까지 모든 분기를 수집.
    """
    if not corp_codes:
        return

    from datetime import datetime as _dt
    now = _dt.now()
    current_year = now.year

    # 수집할 (year, quarter) 목록 생성
    quarters_to_collect = []
    for y in range(from_year, current_year + 1):
        for q in ['Q1', 'Q2', 'Q3', 'Q4']:
            # 미래 분기 제외
            if y == current_year:
                month = now.month
                if q == 'Q1' and month < 5: continue
                if q == 'Q2' and month < 8: continue
                if q == 'Q3' and month < 11: continue
                if q == 'Q4': continue  # Q4는 다음해 3월 제출
            quarters_to_collect.append((str(y), q))

    log.info(f"💰 [재무 히스토리] {len(corp_codes)}개 종목 × {len(quarters_to_collect)}개 분기 수집 시작")
    log.info(f"   대상 기간: {quarters_to_collect[0]} ~ {quarters_to_collect[-1]}")

    ok_total = 0
    for year, quarter in quarters_to_collect:
        try:
            ok, fail = run_by_corp_codes(corp_codes, year=year, quarter=quarter, max_workers=max_workers)
            ok_total += ok
            log.info(f"  {year} {quarter}: {ok}개 성공, {fail}개 실패")
        except Exception as e:
            log.error(f"  {year} {quarter}: 오류 — {e}")

    log.info(f"💰 [재무 히스토리] 완료: 총 {ok_total}건 수집")


def auto_detect_quarter() -> tuple:
    """현재 날짜 기준 최근 제출된 분기 자동 감지"""
    now = datetime.now()
    month = now.month
    year  = str(now.year)

    # 보고서 제출 시기 기준
    if month <= 3:
        # 1~3월: 전년도 Q3 (11월 제출)
        return str(now.year - 1), "Q3"
    elif month <= 5:
        # 4~5월: 당해 Q1 (1분기보고서, 5월 제출)
        return year, "Q1"
    elif month <= 8:
        # 6~8월: Q2/반기 (8월 제출)
        return year, "Q2"
    elif month <= 11:
        # 9~11월: Q3 (11월 제출)
        return year, "Q3"
    else:
        # 12월: 전년도 Q4 준비, Q3 기준
        return year, "Q3"


def _is_spac(name):
    """스팩(SPAC)은 표준 재무가 없어 재무수집 대상에서 제외."""
    return '스팩' in (name or '')


FIN_REPORT_TYPES = ('분기보고서', '반기보고서', '사업보고서')


def fin_report_rows(*frames):
    """재무수집을 일으키는 정기보고서 행 — DART 목록 여러 개(final=False 전체·final=True 최종본)를 합쳐
    원본 보고서만, 접수번호당 한 번. 반환은 원래 칸 그대로의 DataFrame(없으면 빈 DataFrame).

    정정본(기재정정·첨부정정 등)은 예전처럼 트리거로 쓰지 않는다. 다만 원본을 최종본 목록에서만 찾으면
    같은 날 정정이 올라온 회사는 최종본 목록에 정정본만 남아 그날 수집에서 통째로 빠진다
    (2026-11-16 종근당·한국가스공사·화승코퍼레이션 등 7곳 3분기 재무 없음) → 전체 목록의 원본도 함께 본다."""
    import pandas as pd
    parts = []
    for df in frames:
        if df is None or df.empty or 'report_nm' not in df.columns:
            continue
        nm = df['report_nm'].astype(str)
        parts.append(df[nm.str.contains('|'.join(FIN_REPORT_TYPES), na=False) & ~nm.str.contains('정정', na=False)])
    if not parts:
        return pd.DataFrame()
    out = pd.concat(parts, ignore_index=True)
    if 'rcept_no' in out.columns:
        out = out.drop_duplicates(subset='rcept_no', keep='first')
    return out.reset_index(drop=True)


def report_quarter(report_nm):
    """정기보고서 이름 → 달력 분기. '분기보고서 (2026.09)' → ('2026', 'Q3'). 매일 18:30 재무수집과 07:30 재무 보충이 같이 쓴다.
    기간이 끝난 달만 보므로 결산월과 상관없다 — 3월 결산의 '반기보고서 (2026.09)'도 ('2026', 'Q3')이고, 어느 DART
    보고서를 읽을지는 collect_one이 fiscal_year로 정한다. (2026-12-29 전에는 12월 결산이 아닌 회사를 버려
    11월 재무백필만 받았다 — 6월 결산 2분기·사업보고서가 몇 달씩 비었다.)"""
    p = fiscal_year.parse_report(report_nm)
    return fiscal_year.calendar_quarter(p[1], p[2]) if p else (None, None)


def learn_fiscal_months(rows, dart=None):
    """정기보고서 목록(DataFrame)에서 알고 있는 결산월과 어긋나는 회사를 찾아 fiscal_year에 남긴다.
    재무가 이미 있던 회사는 결산월을 바꾼 것(그 기말부터), 없던 회사는 처음부터 그 결산월로 본다. 반환: 남긴 회사 수."""
    if rows is None or getattr(rows, "empty", True):
        return 0
    n = 0
    for r in rows.to_dict("records"):
        cc = r.get("corp_code") or ""
        if not cc or r.get("corp_cls", "Y") not in ("Y", "K") or is_reit(r.get("corp_name")) or _is_spac(r.get("corp_name")):
            continue
        got = fiscal_year.implied_month(r.get("report_nm"), cc)
        if not got:
            continue
        month, since = got
        try:
            if not month:      # 분기보고서 이름만으로는 결산월을 모른다 → DART 기업개황
                month = _acc_month(dart or OpenDartReader(DART_API_KEY), cc)
                if not month or month == fiscal_year.fiscal_month(cc):
                    continue
            had = _get_sb().table("financials").select("corp_code").eq("corp_code", cc).limit(1).execute().data
            if had and not since:
                log.warning(f"[결산월] {r.get('corp_name')}({cc}): 결산월이 {month}월로 바뀐 듯 — 다음 사업·반기보고서에서 확정")
                continue
            fiscal_year.remember(cc, month, since if had else "")
            log.warning(f"[결산월] {r.get('corp_name')}({cc}): {month}월 결산으로 기록{f' ({since}부터)' if had else ''}")
            n += 1
        except Exception as e:
            log.warning(f"[결산월] {r.get('corp_name')}({cc}) 확인 실패: {e}")
    return n


def _acc_month(dart, corp_code: str) -> int:
    """DART 기업개황의 결산월. 못 구하면 0."""
    try:
        return int((dart.company(corp_code) or {}).get("acc_mt") or 0)
    except Exception:
        return 0


def _learn_new_companies(sb, dart, targets: list):
    """재무가 한 번도 없던 회사 → 결산월 확인. 6월 결산의 '분기보고서 (2026.09)'는 12월 결산과 이름이 같아
    이름만으로는 가려낼 수 없다."""
    from db_utils import fetch_all_pages
    codes = [t["corp_code"] for t in targets if t.get("corp_code") and not fiscal_year.segments(t["corp_code"])
             and len(str(t.get("code") or "").split(".")[0]) == 6]
    try:
        have = set()
        for i in range(0, len(codes), 50):
            have |= {r["corp_code"] for r in fetch_all_pages(
                sb.table("financials").select("corp_code").in_("corp_code", codes[i:i + 50]).order("id"))}
        for cc in codes:
            if cc not in have:
                m = _acc_month(dart, cc)
                if m and m != 12:
                    fiscal_year.remember(cc, m)
                    log.warning(f"[결산월] 새 회사 {cc}: {m}월 결산으로 기록")
    except Exception as e:
        log.warning(f"[결산월] 새 회사 확인 실패(12월로 봄): {e}")


CATCHUP_DAYS = 7     # 재무 보충이 다시 보는 기간(어제까지 며칠)
CATCHUP_MAX = 500    # 한 번에 다시 받는 회사 상한 — 넘으면 오래된 공시부터 이만큼, 나머지는 다음 날


def catchup_candidates(df, active):
    """재무 보충 후보 — DART 정기공시 목록(df)의 원본 정기보고서 중 상장(Y/K)·비스팩·active 회사를 결산 분기별로.
    active = companies.active인 corp_code 집합. 반환 {(연도, 분기): [corp_code, …]} — 오래된 공시 먼저, 회사당 한 번."""
    rows = fin_report_rows(df)
    out = {}
    if rows.empty:
        return out
    if 'rcept_no' in rows.columns:
        rows = rows.sort_values('rcept_no', kind='stable')
    has_cls = 'corp_cls' in rows.columns
    for r in rows.to_dict('records'):
        cc = r.get('corp_code') or ''
        if (cc not in active or (has_cls and r.get('corp_cls') not in ('Y', 'K'))
                or _is_spac(r.get('corp_name')) or is_reit(r.get('corp_name'))):
            continue
        y, q = report_quarter(r.get('report_nm'))
        if not q:
            continue
        lst = out.setdefault((y, q), [])
        if cc not in lst:
            lst.append(cc)
    return out


def run_catchup(days: int = CATCHUP_DAYS, max_corps: int = CATCHUP_MAX, today=None):
    """늦게 뜬 재무 보충 — 최근 days일(어제까지) 정기보고서 중 financials에 그 분기가 아직 없는 상장사만 다시 받는다.

    매일 18:30 재무수집은 그날 목록을 한 번만 본다. 오후 늦게 낸 보고서는 그날 저녁 DART 재무 API(fnlttSinglAcntAll)에
    아직 없고(013) 다음 날쯤 들어오며, 18:30 뒤에야 목록에 뜨는 보고서도 있다 → 3분기 마감 주간 139곳이 빈칸으로
    남았다(2026-11-12~16, 다음 안전망은 토요일 02:00 백필뿐이었다). 이미 있는 분기는 건드리지 않는다(정정 반영은 이 일이 아님).
    아직 DART에 없으면 다음 날 같은 기간을 다시 본다.
    반환 {'reports': 후보 회사 수, 'missing': 그 분기 재무가 없던 수, 'tried': 이번에 받은 수,
          'quarters': {(연도, 분기): (성공, 실패)}} — 성공·실패 밖의 나머지(tried 기준)는 'DART 재무 아직 없음'."""
    import datetime as _dt
    from db_utils import fetch_all_pages
    today = today or _dt.date.today()
    start = (today - _dt.timedelta(days=days)).isoformat()
    end = (today - _dt.timedelta(days=1)).isoformat()
    sb = _get_sb()
    df = OpenDartReader(DART_API_KEY).list(start=start, end=end, kind='A', final=False)
    active = {r['corp_code'] for r in fetch_all_pages(
        sb.table('companies').select('corp_code').eq('active', True).order('code')) if r.get('corp_code')}

    learn_fiscal_months(fin_report_rows(df))
    todo, n_cand = {}, 0
    for (y, q), ccs in catchup_candidates(df, active).items():
        n_cand += len(ccs)
        have = set()
        for i in range(0, len(ccs), 100):
            have |= {r['corp_code'] for r in fetch_all_pages(
                sb.table('financials').select('corp_code').in_('corp_code', ccs[i:i + 100])
                  .eq('bsns_year', y).eq('quarter', q).order('id'))}
        miss = [c for c in ccs if c not in have]
        if miss:
            todo[(y, q)] = miss
    n_miss = sum(len(v) for v in todo.values())
    log.info(f"=== [재무 보충] {start}~{end} 정기보고서 상장사 {n_cand}곳 · 그 분기 재무 없음 {n_miss}곳 ===")
    if n_miss > max_corps:
        log.warning(f"[재무 보충] 대상 {n_miss}곳 — 상한 {max_corps}곳만(오래된 공시부터), 나머지는 다음 날")

    out = {'reports': n_cand, 'missing': n_miss, 'tried': 0, 'quarters': {}}
    left = max_corps
    for (y, q), miss in todo.items():
        part = miss[:left]
        if not part:
            break
        left -= len(part)
        out['tried'] += len(part)
        out['quarters'][(y, q)] = run_by_corp_codes(part, y, q)
    return out


def run(year: str, quarter: str, all_listed: bool = False, max_workers: int = 3,
        monitored_only: bool = False, non_monitored_only: bool = False,
        corp_names: list = None):
    """메인 수집 함수"""
    if not DART_API_KEY or not SB_URL or not SB_SERVICE_KEY:
        log.error("DART_API_KEY, SB_URL, SB_SERVICE_KEY 환경변수 필요")
        sys.exit(1)

    dart = OpenDartReader(DART_API_KEY)
    sb   = _get_sb()

    log.info(f"=== 재무 데이터 수집 시작: {year} {quarter} ===")

    # 수집 대상 결정
    if all_listed:
        # 전체 상장사: collect_listed_companies.py 역할과 중복이므로
        # bridge를 통해 DB에서 active 종목 전체 로드
        log.info("전체 상장사 모드 — companies 테이블 전체 (active=True)")
        if _BRIDGE_OK:
            raw_all = _bridge.fetch_all_pages(
                sb.table("companies").select("name, code").eq("active", True)
            )
        else:
            raw_all = []
            page = 0
            while True:
                res = sb.table("companies").select("name, code").eq("active", True) \
                    .order("id").range(page * 1000, (page + 1) * 1000 - 1).execute()
                if not res.data: break
                raw_all.extend(res.data)
                if len(res.data) < 1000: break
                page += 1
        targets_raw = [t for t in raw_all if not _is_spac(t.get('name')) and not is_reit(t.get('name'))]
    else:
        # companies 테이블에서 로드
        q = sb.table("companies").select("name, code")
        if monitored_only:
            q = q.eq("is_monitored", True)
            log.info("모니터링 종목만 수집 (is_monitored=True)")
        elif non_monitored_only:
            q = q.eq("active", True).eq("is_monitored", False)
            log.info("비모니터링 종목만 수집 (is_monitored=False, active=True)")
        else:
            q = q.eq("active", True)

        if _BRIDGE_OK:
            targets_raw = _bridge.fetch_all_pages(q)
        else:
            targets_raw = []
            page = 0
            while True:
                res = q.order("id").range(page * 1000, (page + 1) * 1000 - 1).execute()
                if not res.data: break
                targets_raw.extend(res.data)
                if len(res.data) < 1000: break
                page += 1

        targets_raw = [t for t in targets_raw if not _is_spac(t.get('name')) and not is_reit(t.get('name'))]
        # DART 전체 기업 목록에서 corp_code 매핑 (종목코드 기준)
        # corp_names 필터 적용
        if corp_names:
            targets_raw = [t for t in targets_raw if t.get('name') in corp_names]
            log.info(f"종목명 필터 적용: {corp_names} → {len(targets_raw)}개")
        try:
            corp_df = dart.corp_codes  # 전체 기업 코드 DataFrame
            code_map = {}
            if corp_df is not None and not corp_df.empty:
                for _, row in corp_df.iterrows():
                    sc = str(row.get("stock_code", "")).strip()
                    cc = str(row.get("corp_code", "")).strip()
                    if sc and cc:
                        code_map[sc] = cc
            log.info(f"DART 기업코드 맵: {len(code_map)}개")
        except Exception as e:
            log.warning(f"corp_codes 로드 실패, 개별 조회로 대체: {e}")
            code_map = {}

        raw_targets = [
            {"code": (item.get("code") or "").split(".")[0], "name": item["name"]}
            for item in targets_raw
            if item.get("code")
        ]
        log.info(f"DB에서 {len(raw_targets)}개 종목 로드 — corp_code 일괄 조회 중...")

        targets = []
        for item in raw_targets:
            code = item["code"]
            corp_code = code_map.get(code)
            if not corp_code:
                # 개별 조회 fallback
                try:
                    info = dart.company(code)
                    if info is not None and not info.empty:
                        corp_code = str(info.iloc[0].get("corp_code", "")).strip()
                except Exception:
                    pass
                time.sleep(0.05)
            if corp_code:
                targets.append({
                    "corp_code":  corp_code,
                    "stock_code": code,
                    "corp_name":  item["name"],
                })
            else:
                log.debug(f"corp_code 없음: {item['name']} ({code})")

    log.info(f"수집 대상: {len(targets)}개 종목")

    # 기존 재무 데이터 캐시 로드 (성장률 계산용)
    log.info("기존 재무 데이터 캐시 로드 중...")
    fin_cache = build_fin_cache(sb)
    log.info(f"캐시 로드 완료: {sum(len(v) for v in fin_cache.values())}개 분기 데이터")

    # 순차 수집 (DART API 속도 제한 방지)
    collected = []
    skipped   = []  # DART 데이터 없음 (정상)
    failed    = []  # 오류 발생

    for i, t in enumerate(targets, 1):
        try:
            row = collect_one(dart, t["corp_code"], t["stock_code"], t["corp_name"], year, quarter)
            if row:
                # ── 누적→단독 변환 ──────────────────────────────
                # Q4: 연간 누적 → Q3 빼서 단독값 변환 (항상)
                # Q2/Q3: 대부분 단독값이나 누적 여부 자동 판별 후 변환
                fs_div   = row.get("fs_div", "CFS")
                prev_q_map = {"Q2": "Q1", "Q3": "Q2", "Q4": "Q3"}
                prev_q = prev_q_map.get(quarter)
                prev_row = None
                period = fiscal_year.period(t["corp_code"], year, quarter)
                if prev_q and not period:
                    if quarter == "Q4":
                        # Q4 변환: 반드시 DART Q3 누적값을 직접 조회
                        # (DB/캐시에는 Q3 단독값이 저장되어 있어 사용 불가)
                        prev_row = get_q3_cumulative(dart, t["corp_code"], year, fs_div)
                        if prev_row:
                            log.info(f"[Q3누적조회] {t['corp_name']} {year} Q4 변환용 Q3누적 조회 완료")
                        else:
                            # 폴백: DB에서 Q1+Q2+Q3 단독값 합산
                            log.warning(f"[Q3누적조회실패] {t['corp_name']} {year} — DB Q1+Q2+Q3 합산으로 폴백")
                            try:
                                _sb_fb = _get_sb()
                                _code_fb = t["stock_code"].split(".")[0]
                                _fb_res = _sb_fb.table("financials") \
                                    .select(",".join(["quarter","fs_div"] + FLOW_COLS)) \
                                    .eq("stock_code", _code_fb) \
                                    .eq("bsns_year", year) \
                                    .in_("quarter", ["Q1","Q2","Q3"]) \
                                    .eq("fs_div", fs_div).execute()
                                if _fb_res.data and len(_fb_res.data) == 3:
                                    prev_row = {}
                                    for col in FLOW_COLS:
                                        vals = [r.get(col) for r in _fb_res.data if r.get(col) is not None]
                                        if vals:
                                            prev_row[col] = sum(vals)
                                    log.info(f"[Q4폴백] {t['corp_name']} {year} Q1+Q2+Q3 합산 완료")
                                else:
                                    log.warning(f"[Q4폴백실패] {t['corp_name']} {year} Q1~Q3 데이터 부족 ({len(_fb_res.data)}개)")
                            except Exception as _fb_e:
                                log.warning(f"[Q4폴백오류] {t['corp_name']} {year}: {_fb_e}")
                    else:
                        # Q2/Q3 현금흐름은 누적 → prev = 직전분기까지 '누적'(저장 단독 Q1..Q_{n-1} 합).
                        # 캐시(배치 중 DB 미반영분) 우선, 헬퍼가 없으면 DB 조회.
                        normalized_code = t["stock_code"].split(".")[0]
                        _cp = {pq: fin_cache.get(normalized_code, {}).get((year, pq, fs_div))
                               for pq in ("Q1", "Q2")}
                        prev_row = cumulative_prev_cf(sb, normalized_code, year, quarter, fs_div, _cp)
                        if prev_row is None:
                            log.warning(
                                f"[변환prev없음] {t['corp_name']} {year} {quarter} — "
                                f"이전분기 데이터 없음, 현금흐름 미변환(누적 유지)"
                            )

                row = to_single_fiscal(dart, row, period) if period else convert_to_pure_quarter(row, prev_row)

                # 캐시에 현재 순수값 추가 (이후 종목의 성장률 계산에 활용)
                normalized_code_cache = t["stock_code"].split(".")[0]
                if normalized_code_cache not in fin_cache:
                    fin_cache[normalized_code_cache] = {}
                cache_val = _cache_entry(row)
                fin_cache[normalized_code_cache][(year, quarter, fs_div)] = cache_val
                log.debug(
                    f"[캐시저장] {t['corp_name']} {year} {quarter} "
                    f"revenue={cache_val.get('revenue')} op={cache_val.get('operating_profit')}"
                )
                # ────────────────────────────────────────────────

                # 성장률 계산 (DB에 이전 분기 데이터 있을 때만)
                try:
                    growth = calculate_growth_rates(fin_cache, row)
                    row.update(growth)
                except Exception as ge:
                    log.debug(f"성장률 계산 실패 {t['corp_name']}: {ge}")
                collected.append(row)
                # DEBUG: Q4 저장값 확인
                if quarter == 'Q4' and row.get('corp_name') in ['아미코젠','피엔티','클래시스','한화시스템','농심','오스코텍']:
                    rev = row.get('revenue')
                    log.info(f"[DEBUG Q4저장] {row.get('corp_name')} {year} Q4 revenue={rev//int(1e8) if rev else None}억 cumulative={row.get('is_cumulative')}")
                log.info(f"[{i}/{len(targets)}] ✅ {t['corp_name']} "
                         f"({'누적유지' if row.get('is_cumulative') else '단독변환'})")
            else:
                skipped.append(t["corp_name"])
                log.debug(f"[{i}/{len(targets)}] SKIP {t['corp_name']} (데이터 없음)")
        except Exception as e:
            failed.append(t)
            log.error(f"[{i}/{len(targets)}] ❌ {t['corp_name']}: {e}")

        time.sleep(0.1)  # API 속도 제한 방지 (분당 최대 600회, DART 제한 1000회 이내)

    # 실패 종목 1회 재시도
    if failed:
        log.info(f"=== 실패 {len(failed)}개 재시도 ===")
        time.sleep(3)
        retry_failed = []
        for t in failed:
            try:
                row = collect_one(dart, t["corp_code"], t["stock_code"], t["corp_name"], year, quarter)
                if row:
                    fs_div = row.get("fs_div", "CFS")
                    prev_row = None
                    period = fiscal_year.period(t["corp_code"], year, quarter)
                    if quarter != "Q1" and not period:
                        if quarter == "Q4":
                            prev_row = get_q3_cumulative(dart, t["corp_code"], year, fs_div)
                        else:
                            # 앞 분기들의 합을 뺀다 — 직전 한 분기만 빼면 3분기 현금흐름이 1분기만큼 커진다(9f0bf6d 때 이 길만 빠졌음)
                            code = t["stock_code"].split(".")[0]
                            _cp = {pq: fin_cache.get(code, {}).get((year, pq, fs_div)) for pq in ("Q1", "Q2")}
                            prev_row = cumulative_prev_cf(sb, code, year, quarter, fs_div, _cp)
                    row = to_single_fiscal(dart, row, period) if period else convert_to_pure_quarter(row, prev_row)
                    if t["stock_code"] not in fin_cache:
                        fin_cache[t["stock_code"]] = {}
                    fin_cache[t["stock_code"]][(year, quarter, fs_div)] = _cache_entry(row)
                    try:
                        growth = calculate_growth_rates(fin_cache, row)
                        row.update(growth)
                    except Exception:
                        pass
                    collected.append(row)
                    log.info(f"[재시도 ✅] {t['corp_name']}")
                else:
                    skipped.append(t["corp_name"])
            except Exception as e:
                retry_failed.append(t["corp_name"])
                log.error(f"[재시도 ❌] {t['corp_name']}: {e}")
            time.sleep(0.3)
        failed = retry_failed

    try:
        fill_prior_year(sb, dart, collected)
    except Exception as e:
        log.warning(f"[전년 비교 행] 실패(이번 수집은 계속): {e}")
    _PRIOR.clear()

    # Supabase upsert (50개씩 배치)
    batch_upsert(sb, "financials", collected,
                 "corp_code,bsns_year,quarter,fs_div",
                 chunk=50, progress_label="DB 저장")

    log.info(f"=== 완료: 수집 {len(collected)}개 / DART없음 {len(skipped)}개 / 실패 {len(failed)}개 ===")
    if failed:
        log.warning(f"최종 실패 종목: {', '.join(failed[:10])}" + ("..." if len(failed) > 10 else ""))
    if skipped:
        log.info(f"DART 데이터 없음 (정상): {', '.join(skipped[:10])}" + ("..." if len(skipped) > 10 else ""))

    return len(collected), len(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="DART 재무 데이터 수집")
    parser.add_argument("--year",         type=str, help="사업연도 (예: 2024)")
    parser.add_argument("--quarter",      type=str, help="분기 (Q1/Q2/Q3/Q4)")
    parser.add_argument("--all-listed",   action="store_true", help="전체 상장사 수집")
    parser.add_argument("--workers",      type=int, default=3, help="병렬 워커 수")
    parser.add_argument("--corp-name",    type=str, nargs="+", help="특정 종목명 지정 (예: --corp-name 삼성전자 SK하이닉스)")
    parser.add_argument("--monitored-only", action="store_true",
                        help="모니터링 종목만 수집 (full+news, ~306개)")
    parser.add_argument("--non-monitored-only", action="store_true",
                        help="비모니터링 종목만 수집 (is_monitored=False, ~2,352개) — 주말 배치용")
    parser.add_argument("--all-quarters", action="store_true",
                        help="지정 연도 전분기 수집 (--year와 함께 사용)")
    parser.add_argument("--from-year",    type=str,
                        help="시작 연도부터 현재까지 전분기 수집 (예: --from-year 2023)")
    args = parser.parse_args()

    auto_y, auto_q = auto_detect_quarter()
    all_quarters   = ["Q1", "Q2", "Q3", "Q4"]

    if args.from_year:
        # 예: --from-year 2023 → 2023 Q1 ~ 현재 분기
        start_year = int(args.from_year)
        end_year   = int(auto_y)
        targets = []
        for y in range(start_year, end_year + 1):
            for q in all_quarters:
                if y == end_year and all_quarters.index(q) > all_quarters.index(auto_q):
                    break
                targets.append((str(y), q))
        log.info(f"=== 다중 분기 수집: {len(targets)}개 분기 ({args.from_year} Q1 ~ {auto_y} {auto_q}) ===")
        for y, q in targets:
            log.info(f"\n{'='*50}\n▶ {y} {q} 수집 시작\n{'='*50}")
            run(y, q, all_listed=args.all_listed, max_workers=args.workers, monitored_only=args.monitored_only, non_monitored_only=args.non_monitored_only, corp_names=args.corp_name)

    elif args.all_quarters:
        # 예: --year 2024 --all-quarters → 2024 Q1~Q4
        year = args.year or auto_y
        qs = all_quarters if year != auto_y else all_quarters[:all_quarters.index(auto_q) + 1]
        log.info(f"=== {year}년 전분기 수집: {qs} ===")
        for q in qs:
            log.info(f"\n{'='*50}\n▶ {year} {q} 수집 시작\n{'='*50}")
            run(year, q, all_listed=args.all_listed, max_workers=args.workers, monitored_only=args.monitored_only, non_monitored_only=args.non_monitored_only, corp_names=args.corp_name)

    else:
        year    = args.year    or auto_y
        quarter = args.quarter or auto_q
        if not args.year and not args.quarter:
            log.info(f"자동 감지: {year} {quarter}")
        run(year, quarter, all_listed=args.all_listed, max_workers=args.workers, monitored_only=args.monitored_only, non_monitored_only=args.non_monitored_only, corp_names=args.corp_name)
