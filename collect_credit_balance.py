"""
collect_credit_balance.py
─────────────────────────
금융투자협회 신용공여 잔고 추이 → credit_balance_history 저장

수집 데이터 (시장 전체, 일별, 단위: 백만원):
  loan_total / loan_kospi / loan_kosdaq          : 신용거래융자 잔고
  stock_loan_total / stock_loan_kospi / _kosdaq  : 신용거래대주 잔고
  subscription_loan                              : 청약자금대출
  secured_loan                                   : 예탁증권담보융자

출처 — 앞에서부터 시도하고, 받은 게 있으면 거기서 멈춘다:
 1) 공공데이터포털 「금융위원회_금융투자협회종합통계정보」 신용공여잔고추이 (data.go.kr 15094809)
    GET https://apis.data.go.kr/1160100/service/GetKofiaStatisticsInfoService/getGrantingOfCreditBalanceInfo
    키 = .env DATA_GO_KR_KEY (수출 데이터와 같은 일반 인증키 — 활용신청은 API마다 따로 한다)
    금융투자협회 자료를 금융위원회가 받아 그대로 여는 것이다. 응답 금액은 '원' → 백만원으로 반올림해 저장.
    endBasDt는 '미만' 조건(그날은 빠진다), numOfRows 최대 10,000. 갱신 = 기준일 다음 영업일 13시 이후.
 2) KOFIA freesis (원 출처, exbuilder SPA 내부 JSON API — 2026-07 실측)
    POST https://freesis.kofia.or.kr/meta/getMetaDataList.do
    body: {"dmSearch":{"tmpV1":"D","tmpV45":시작일,"tmpV46":종료일,
                       "tmpV40":"1000000","OBJ_NM":"STATSCU0100000070BO"}}
    응답: {"ds1":[{"TMPV1":"YYYYMMDD","TMPV2":융자전체,...,"TMPV9":담보융자}]}  ※ tmpV40=1000000 → 백만원
    ※ 2026-11-27 저녁부터 서버(GCP 미국 IP)를 막는다 — 그날은 HTML 응답, 11-30부터 접속 타임아웃.
       한국 IP(사용자 PC)에선 그대로 된다(12-12 확인). 그래서 data.go.kr를 앞에 둔다.
 ※ 발표 시점: 직전 영업일분이 당일 오후(freesis 07-22 실측: 10:30엔 없고 18:18엔 있음 · data.go.kr 13시 이후)
    → 일일 잡은 19:00(+다음날 10:30 보정). 자료 날짜는 결제일 기준.

실패로 보는 것 — 예외로 올려 잡이 job_runs ok=False · 관리자 방 알림으로 남긴다:
  · 출처가 모두 실패하거나 최근 14일 응답이 0건
  · 값이 말이 안 됨 — 융자 전체가 1조~200조원 밖이거나 유가+코스닥과 안 맞음(단위 착오 방지, 저장 전에 멈춤)
  · 저장 뒤 최신 기준일이 멈춤 — 발표됐어야 할 거래일 자료가 2일 이상 없음(거래일 = fear_greed_daily)

실행:
  python3 collect_credit_balance.py                     # 최근 14일 (일일 잡)
  python3 collect_credit_balance.py --backfill 20240101 # 지정일부터 백필
  python3 collect_credit_balance.py --verify 20261101   # data.go.kr 값을 저장된 행과 대조(저장 안 함)
"""

import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import requests
from dotenv import load_dotenv
load_dotenv()

from logger_config import get_logger, mask_secrets
from collect_utils import batch_upsert
from db_client import get_supabase_client

log = get_logger(__name__)

TABLE = "credit_balance_history"
CAL_TABLE = "fear_greed_daily"   # 거래일마다 한 줄(18:22 잡) — 휴장일 판별용 달력

# ── 1) data.go.kr ────────────────────────────────────────────────────────────
DATAGO_URL = ("https://apis.data.go.kr/1160100/service/GetKofiaStatisticsInfoService"
              "/getGrantingOfCreditBalanceInfo")
DATAGO_ROWS = 1000   # 한 쪽 결과 수 (API 최대 10,000)
DATAGO_FIELDS = {    # 응답 항목 → 테이블 컬럼 (금액 단위 원)
    "crdTrFingWhl":    "loan_total",
    "crdTrFingScrs":   "loan_kospi",
    "crdTrFingKosdaq": "loan_kosdaq",
    "crdTrLndrWhl":    "stock_loan_total",
    "crdTrLndrScrs":   "stock_loan_kospi",
    "crdTrLndrKosdaq": "stock_loan_kosdaq",
    "sbscCapLn":       "subscription_loan",
    "dpsgScrtMogFing": "secured_loan",
}

# ── 2) KOFIA freesis ─────────────────────────────────────────────────────────
KOFIA_URL = "https://freesis.kofia.or.kr/meta/getMetaDataList.do"
OBJ_NM = "STATSCU0100000070BO"  # 신용공여 잔고 추이

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://freesis.kofia.or.kr/stat/FreeSIS.do",
    "Origin": "https://freesis.kofia.or.kr",
}

# freesis 응답 TMPV → 테이블 컬럼 (그리드 헤더 순서 기준, 금액 단위 백만원)
FREESIS_FIELDS = {
    "TMPV2": "loan_total",
    "TMPV3": "loan_kospi",
    "TMPV4": "loan_kosdaq",
    "TMPV5": "stock_loan_total",
    "TMPV6": "stock_loan_kospi",
    "TMPV7": "stock_loan_kosdaq",
    "TMPV8": "subscription_loan",
    "TMPV9": "secured_loan",
}

# ── 점검 기준 ────────────────────────────────────────────────────────────────
LOAN_MIN, LOAN_MAX = 1_000_000, 200_000_000   # 융자 전체 1조~200조원 (백만원). 2024~ 실값 15조~39조
SUM_TOL = 2          # 전체 − (유가+코스닥) 허용 차(백만원) — 시장별로 따로 반올림해 freesis도 ±1이 흔하다
STALE_LAG = 2        # 발표됐어야 할 거래일 자료가 이만큼 비면 실패 (하루 밀리는 발표는 봐준다)
PUBLISH_HOUR = 13    # 이 시각 전이면 직전 거래일 자료는 아직 안 나온 것으로 본다


def _ymd_to_iso(ymd) -> str:
    s = str(ymd or "").strip()
    if len(s) != 8 or not s.isdigit():
        return ""
    return "%s-%s-%s" % (s[:4], s[4:6], s[6:])


def _won_to_mil(v):
    """data.go.kr 금액(원) → 백만원, 0.5는 올림 — freesis 백만원 값과 같은 단위·반올림."""
    if v is None or isinstance(v, bool):
        return None
    s = str(v).replace(",", "").strip()
    if not s:
        return None
    try:
        won = Decimal(s)
    except InvalidOperation:
        return None
    return int((won / 1_000_000).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _datago_items(body) -> list:
    """body.items.item — 여러 건이면 list, 한 건이면 dict, 0건이면 items가 ''로 온다."""
    items = (body or {}).get("items") if isinstance(body, dict) else None
    if not isinstance(items, dict):
        return []
    item = items.get("item") or []
    return [item] if isinstance(item, dict) else list(item)


def parse_datago_items(items: list) -> list:
    """data.go.kr item 목록 → upsert 레코드 (원 → 백만원)."""
    records = []
    for it in items:
        base = _ymd_to_iso(it.get("basDt"))
        if not base:
            continue
        rec = {"base_date": base}
        for src, col in DATAGO_FIELDS.items():
            rec[col] = _won_to_mil(it.get(src))
        records.append(rec)
    return records


def parse_freesis_rows(rows: list) -> list:
    """freesis ds1 목록 → upsert 레코드 (이미 백만원)."""
    records = []
    for row in rows:
        base = _ymd_to_iso(row.get("TMPV1"))
        if not base:
            continue
        rec = {"base_date": base}
        for tmpv, col in FREESIS_FIELDS.items():
            v = row.get(tmpv)
            rec[col] = int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        records.append(rec)
    return records


def _datago_error(r) -> str:
    """키 오류 등 게이트웨이 응답(JSON·XML 둘 다 온다)에서 사유만 뽑는다 — URL(키)은 넣지 않는다."""
    try:
        j = r.json()
    except ValueError:
        j = None
    if isinstance(j, dict):
        h = (j.get("OpenAPI_ServiceResponse") or {}).get("cmmMsgHeader") or {}
        if h:
            return "%s(%s)" % (h.get("errMsg") or "", h.get("returnAuthMsg") or h.get("returnReasonCode") or "")
    txt = r.text or ""
    tags = {}
    for t in ("errMsg", "returnAuthMsg", "resultMsg"):
        m = re.search(r"<%s>([^<]+)<" % t, txt)
        if m:
            tags[t] = m.group(1).strip()
    if tags.get("errMsg") or tags.get("returnAuthMsg"):
        return "%s(%s)" % (tags.get("errMsg", ""), tags.get("returnAuthMsg", ""))
    return tags.get("resultMsg") or txt[:120].strip()


def fetch_datago(start_ymd: str, end_ymd: str) -> list:
    """data.go.kr 신용공여잔고추이 — start~end(둘 다 포함) → 레코드(백만원)."""
    key = (os.environ.get("DATA_GO_KR_KEY") or "").strip()
    if not key:   # 봇이 뜬 뒤 .env에 넣은 키도 재시작 없이 읽는다 — os.environ에 올라가 로그 가리기 대상도 된다
        load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
        key = (os.environ.get("DATA_GO_KR_KEY") or "").strip()
    if not key:
        raise RuntimeError(".env에 DATA_GO_KR_KEY(공공데이터포털 일반 인증키)가 없음")
    end_excl = (datetime.strptime(end_ymd, "%Y%m%d").date() + timedelta(days=1)).strftime("%Y%m%d")
    items, page = [], 1
    while True:
        q = {"serviceKey": key, "resultType": "json", "numOfRows": DATAGO_ROWS, "pageNo": page,
             "beginBasDt": start_ymd, "endBasDt": end_excl}   # endBasDt는 '미만'
        try:
            r = requests.get(DATAGO_URL, params=q, timeout=30)
        except requests.RequestException as e:
            raise RuntimeError("접속 실패 %s: %s" % (type(e).__name__, mask_secrets(e)[:120])) from None
        if r.status_code != 200:
            raise RuntimeError("HTTP %d %s" % (r.status_code, _datago_error(r)))
        try:
            resp = r.json().get("response") or {}
        except ValueError:
            raise RuntimeError("JSON 아님: %s" % _datago_error(r)) from None
        head = resp.get("header") or {}
        if str(head.get("resultCode", "")) not in ("00", "0"):
            raise RuntimeError("결과 %s %s" % (head.get("resultCode"), head.get("resultMsg")))
        body = resp.get("body") or {}
        got = _datago_items(body)
        items.extend(got)
        try:
            total = int(body.get("totalCount") or 0)
        except (TypeError, ValueError):
            total = 0
        if not got or len(items) >= total:
            break
        page += 1
        time.sleep(0.2)
    return parse_datago_items(items)


def fetch_freesis(start_ymd: str, end_ymd: str) -> list:
    """KOFIA freesis 신용공여 잔고 — start~end(둘 다 포함) → 레코드(백만원)."""
    payload = {"dmSearch": {
        "tmpV1": "D", "tmpV45": start_ymd, "tmpV46": end_ymd,
        "tmpV40": "1000000", "OBJ_NM": OBJ_NM,
    }}
    # 서버 IP가 막힌 동안엔 접속 단계에서 끝난다 — 30초씩 기다리지 않게 접속 제한은 짧게
    r = requests.post(KOFIA_URL, json=payload, headers=HEADERS, timeout=(10, 30))
    r.raise_for_status()
    try:
        rows = r.json().get("ds1") or []
    except ValueError:
        raise RuntimeError("JSON 아님(차단 화면?): %s" % (r.text or "")[:80].strip()) from None
    return parse_freesis_rows(rows)


SOURCES = (("data.go.kr", fetch_datago), ("freesis", fetch_freesis))


def check_sane(records: list, src: str = "") -> None:
    """단위 착오·빈 값이 표에 들어가지 않게 — 하나라도 이상하면 RuntimeError (저장 전에 부른다)."""
    for rec in records:
        d = rec.get("base_date")
        t, k, q = rec.get("loan_total"), rec.get("loan_kospi"), rec.get("loan_kosdaq")
        if t is None or k is None or q is None:
            raise RuntimeError("%s %s 신용거래융자 값이 비었음" % (src, d))
        if not LOAN_MIN <= t <= LOAN_MAX:
            raise RuntimeError("%s %s 융자 전체 %s백만원 — 1조~200조원 밖(단위 확인)" % (src, d, format(t, ",")))
        if abs(t - k - q) > SUM_TOL:
            raise RuntimeError("%s %s 융자 전체 %s ≠ 유가 %s + 코스닥 %s"
                               % (src, d, format(t, ","), format(k, ","), format(q, ",")))


def fetch_credit_balance(start_ymd: str, end_ymd: str):
    """출처를 차례로 시도 → (레코드, 출처 이름). 모두 안 되면 RuntimeError(출처별 사유)."""
    errors = []
    for name, fn in SOURCES:
        try:
            records = fn(start_ymd, end_ymd)
            if not records:
                raise RuntimeError("%s~%s 0건" % (start_ymd, end_ymd))
            check_sane(records, name)
        except Exception as e:
            # requests 오류는 종류만 — 전체 문구(URL·커넥션 객체)는 길기만 하고 알림·job_runs에서 잘린다
            why = type(e).__name__ if isinstance(e, requests.RequestException) else mask_secrets(e)[:160]
            errors.append("%s: %s" % (name, why))
            log.warning("[신용잔고] %s 실패 — %s", name, mask_secrets(e)[:300])
            continue
        return records, name
    raise RuntimeError(" · ".join(errors))


def missing_trading_days(latest: str, trading_days: list, now: datetime) -> list:
    """발표됐어야 하는데 표에 없는 거래일. latest = 표 최신 기준일, trading_days = 거래일 목록(ISO).
    D일 자료는 D+1 영업일 오후에 나온다 — 오후 1시 전이면 직전 거래일 자료는 아직 아니므로 뺀다."""
    today = now.date().isoformat()
    days = sorted(d for d in trading_days if latest < d < today)
    if days and now.hour < PUBLISH_HOUR:
        days = days[:-1]
    return days


def check_fresh(sb, now: datetime = None) -> str:
    """저장 뒤 최신 기준일이 멈췄으면 RuntimeError. 정상이면 최신 기준일을 돌려준다."""
    now = now or datetime.now()
    rows = sb.table(TABLE).select("base_date").order("base_date", desc=True).limit(1).execute().data or []
    if not rows:
        raise RuntimeError("%s가 비었음" % TABLE)
    latest = rows[0]["base_date"]
    cal = (sb.table(CAL_TABLE).select("base_date")
             .gt("base_date", latest).lt("base_date", now.date().isoformat())
             .order("base_date").execute().data or [])
    missing = missing_trading_days(latest, [r["base_date"] for r in cal], now)
    if len(missing) >= STALE_LAG:
        raise RuntimeError("최신 기준일 %s에서 멈춤 — 발표됐어야 할 %d거래일(%s~%s)이 비었음"
                           % (latest, len(missing), missing[0], missing[-1]))
    return latest


def run(days: int = 14) -> int:
    """일일 수집 — 최근 days일 윈도 upsert (발표 지연·휴장 여유분 포함, 멱등).
    출처 실패·0건·값 이상·최신일 멈춤은 RuntimeError로 올린다(잡이 실패로 기록)."""
    end = date.today()
    start = end - timedelta(days=days)
    records, src = fetch_credit_balance(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))
    sb = get_supabase_client()
    n = batch_upsert(sb, TABLE, records, "base_date", raise_on_error=True)
    dates = sorted(r["base_date"] for r in records)
    log.info(f"[신용잔고] {src} {dates[0]}~{dates[-1]} {n}건 upsert")
    latest = check_fresh(sb)
    log.info(f"[신용잔고] 표 최신 기준일 {latest}")
    return n


def backfill(start_ymd: str) -> int:
    """지정일부터 오늘까지 1년 단위 청크로 백필"""
    sb = get_supabase_client()
    start = datetime.strptime(start_ymd, "%Y%m%d").date()
    end = date.today()
    total = 0
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=364), end)
        try:
            records, src = fetch_credit_balance(cur.strftime("%Y%m%d"), chunk_end.strftime("%Y%m%d"))
        except RuntimeError as e:
            if "0건" not in str(e):
                raise
            records, src = [], "-"     # 휴장만 있는 짧은 구간
        n = batch_upsert(sb, TABLE, records, "base_date", raise_on_error=True)
        log.info(f"[신용잔고 백필] {cur}~{chunk_end}: {src} {len(records)}건 조회 → {n}건 upsert")
        total += n
        cur = chunk_end + timedelta(days=1)
        time.sleep(1)
    return total


def verify(start_ymd: str) -> int:
    """data.go.kr 값을 표(그동안 freesis로 채운 값)와 날짜별로 대조 — 저장하지 않는다. 다른 날 수를 돌려준다."""
    end = date.today().strftime("%Y%m%d")
    api = {r["base_date"]: r for r in fetch_datago(start_ymd, end)}
    sb = get_supabase_client()
    db = {r["base_date"]: r for r in
          (sb.table(TABLE).select("*").gte("base_date", _ymd_to_iso(start_ymd)).execute().data or [])}
    cols = list(DATAGO_FIELDS.values())
    same, diff = 0, 0
    for d in sorted(set(api) & set(db)):
        bad = {c: (db[d][c], api[d][c]) for c in cols if db[d][c] != api[d][c]}
        if bad:
            diff += 1
            print(f"  다름 {d}: " + ", ".join(f"{c} 표 {a} / API {b}" for c, (a, b) in bad.items()))
        else:
            same += 1
    print(f"겹치는 날 {same + diff}일: 같음 {same} · 다름 {diff}")
    print(f"API에만 있는 날 {sorted(set(api) - set(db))}")
    print(f"표에만 있는 날 {sorted(set(db) - set(api))}")
    return diff


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--backfill":
        print(f"백필 완료: {backfill(sys.argv[2])}건")
    elif len(sys.argv) >= 3 and sys.argv[1] == "--verify":
        sys.exit(1 if verify(sys.argv[2]) else 0)
    else:
        print(f"수집 완료: {run()}건")
