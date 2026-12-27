"""
collect_short.py
────────────────
KIS 공매도 일별추이 → 당일 공매도 비중 수집 → short_selling_history 테이블 저장

수집 데이터 (종목별, 일별):
  short_ratio  : 당일 공매도 거래 비중 (%) — 당일 전체 거래량 대비 공매도 거래량
  short_volume : 당일 공매도 거래량 (주)

대상: companies.is_monitored=True 종목만 (약 300개)

[출처] KIS '국내주식 공매도 일별추이'(FHPST04830000), 시장 = UN(거래소 + 대체거래소). 종목마다 한 번, 최근 100거래일까지.
  2026-12-24까지는 KRX '전종목 공매도 거래'(로그인)였다. KRX가 회원 정보를 없애 로그인이 막혀 바꿨다.
  12-24 대조(306종목): 공매도 수량은 220종목이 같다. 비중은 KIS가 가운데값 0.33%p 낮다(나누는 거래량의 범위가 다름).
  그래서 바꾸면서 저장된 지난 날도 KIS 값으로 다시 채웠다(--refill) — 평소 비중(5일 평균)과 오늘을 같은 자로 잰다.

실행:
  python collect_short.py              # 오늘
  python collect_short.py --date 20260510
  python collect_short.py --refill 80  # 모니터링 종목의 최근 80일(달력일)을 다시 채우기
"""

import html
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from logger_config import get_logger
from collect_utils import batch_upsert, fetch_all_pages
log = get_logger(__name__)

from datetime import date, timedelta

from dotenv import load_dotenv
load_dotenv()

try:
    from db_client import get_supabase_client
except ImportError:
    print("pip install supabase 필요")
    sys.exit(1)


SB_URL         = os.getenv("SB_URL", "")
SB_SERVICE_KEY = os.getenv("SB_SERVICE_KEY", "")


def _last_business_day(d: date) -> str:
    """주말이면 직전 금요일로 조정 후 YYYYMMDD 반환"""
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


PROBE = "005930"      # 공매도가 없는 날이 없는 종목 — 그날 값이 올라왔는지 여기서 먼저 본다
BACK_DAYS = 14        # 날마다 함께 다시 적는 지난 날(달력일) — 뒤에 고쳐진 값 반영


def fetch_short_selling(codes: list[str], start: str, end: str, tries: int = 3) -> list[dict]:
    """종목들의 start~end(YYYYMMDD) 공매도 → [{'stock_code', 'base_date'(YYYY-MM-DD), 'short_ratio', 'short_volume'}, ...]
    거래가 없던 날은 뺀다."""
    from managers import kis_auth

    def one(code):
        for i in range(tries):
            d = kis_auth.call_api(tr_id="FHPST04830000", path="quotations/daily-short-sale", code=code,
                                  extra_params={"FID_COND_MRKT_DIV_CODE": "UN",
                                                "FID_INPUT_DATE_1": start, "FID_INPUT_DATE_2": end})
            if d is not None:
                return code, d.get("output2") or []
            time.sleep(0.5 * (i + 1))
        return code, None

    out, failed = [], 0
    with ThreadPoolExecutor(3) as ex:
        for code, rows in ex.map(one, codes):
            failed += rows is None
            for r in rows or []:
                day = r.get("stck_bsop_date") or ""      # 빈 줄이 섞여 온다
                try:
                    ratio, volume, traded = float(r["ssts_vol_rlim"]), int(r["ssts_cntg_qty"]), int(r["acml_vol"])
                except (KeyError, ValueError):
                    continue
                if len(day) == 8 and traded:
                    out.append({"stock_code": code, "base_date": f"{day[:4]}-{day[4:6]}-{day[6:]}",
                                "short_ratio": ratio, "short_volume": volume})
    if failed:
        log.warning(f"⚠️ [공매도] KIS 응답 없음 {failed}종목")
    return out


def _get_monitored_codes(sb) -> set:
    """companies.is_monitored=True 종목코드 세트 반환"""
    codes = set()
    for r in fetch_all_pages(sb.table("companies").select("code").eq("is_monitored", True)):
        code = (r.get("code") or "").split(".")[0]
        if code:
            codes.add(code)
    return codes


def _upsert_batch(sb, records: list[dict]) -> int:
    """short_selling_history에 배치 upsert. 저장 건수 반환."""
    return batch_upsert(sb, "short_selling_history", records, "stock_code,base_date", chunk=200)


def is_ready(rows: list[dict], day: str) -> bool:
    """day의 값이 다 올라왔나 — 공매도가 있는 종목 수가 바로 앞 거래일의 절반은 되어야 한다(빈 줄 · 일부만 온 때를 거른다)."""
    n = {}
    for r in rows:
        n[r["base_date"]] = n.get(r["base_date"], 0) + (r["short_volume"] > 0)
    prev = [n[d] for d in sorted(n) if d < day and n[d]]
    return n.get(day, 0) > 0 and (not prev or n[day] >= prev[-1] / 2)


def run(trd_date: str = None) -> str:
    """
    당일 공매도 비중 수집 → short_selling_history upsert (모니터링 종목).

    Returns: 'saved' 새로 저장 · 'have' 이미 저장돼 있음 · 'wait' KIS에 아직 그날 값이 없음
    """
    trd_date = (trd_date or _last_business_day(date.today())).replace("-", "")
    day = f"{trd_date[:4]}-{trd_date[4:6]}-{trd_date[6:]}"
    sb = get_supabase_client()
    codes = sorted(_get_monitored_codes(sb))
    if not codes:
        raise RuntimeError("[공매도] 모니터링 종목이 없습니다")
    n = sb.table("short_selling_history").select("stock_code", count="exact").eq("base_date", day).limit(1).execute().count or 0
    if n >= len(codes) * 0.9:
        log.info(f"📉 [공매도] {day} 이미 저장했습니다({n}종목)")
        return "have"

    probe = fetch_short_selling([PROBE], trd_date, trd_date)
    if not probe or not probe[0]["short_volume"]:
        log.info(f"📉 [공매도] {day} KIS에 아직 값이 없습니다")
        return "wait"
    since = (date.fromisoformat(day) - timedelta(days=BACK_DAYS)).strftime("%Y%m%d")
    rows = fetch_short_selling(codes, since, trd_date)
    if not is_ready(rows, day):
        log.info(f"📉 [공매도] {day} KIS에 일부 종목만 올라왔습니다")
        return "wait"
    # 그날 줄을 맨 뒤에 — 도중에 끊기면 '이미 저장'으로 보지 않고 다음 실행이 다시 받는다
    rows.sort(key=lambda r: r["base_date"])
    saved = _upsert_batch(sb, rows)
    log.info(f"📉 [공매도] 완료 — {day} {sum(r['base_date'] == day for r in rows)}종목 (지난 날 포함 {saved}행)")
    return "saved"


def refill(days: int) -> int:
    """모니터링 종목의 최근 days일(달력일)을 KIS 값으로 다시 채운다(한 종목에 100거래일까지). 반환: 저장 행 수."""
    sb = get_supabase_client()
    today = date.today()
    rows = fetch_short_selling(sorted(_get_monitored_codes(sb)), (today - timedelta(days=days)).strftime("%Y%m%d"), today.strftime("%Y%m%d"))
    saved = _upsert_batch(sb, rows)
    log.info(f"📉 [공매도] 다시 채움 — {len({r['base_date'] for r in rows})}일 · {saved}행")
    return saved


MIN_SHORT_WON = 1_000_000_000   # 급증 알림에 싣는 최소 공매도 금액(10억원) — 최근 10거래일 하루 5~18종목
SURGE_SHOWN   = 10              # 글에 싣는 종목 수. 넘치면 '이 밖에 N종목'으로 알린다


def check_surge(sb, n_days: int = 5, multiplier: float = 2.0) -> list[dict]:
    """
    당일 공매도 비중이 최근 n_days 거래일 평균 대비 multiplier배 이상인 종목 탐지.

    short_selling_history 테이블에서 최신 base_date(당일) + 직전 n_days일 데이터를 읽어
    종목별로 평균 대비 급증 여부를 판단.

    공매도 금액(수량 × 종가)이 MIN_SHORT_WON 이상인 종목만, 금액이 큰 순서로 돌려준다(2026-12-24).
    배율로만 줄 세우던 때는 0.1억원짜리가 위에 오고 한화에어로스페이스 140억이 10위 밖으로 밀려
    글에서 빠졌다(12-23, 30종목 중 23종목이 10억 미만).

    Returns: 급증 종목 리스트 (base_date, today_ratio, avg_ratio, surge_ratio, amount(원), corp_name 포함)
    """
    try:
        # 최신 날짜 조회
        date_res = sb.table("short_selling_history") \
                     .select("base_date") \
                     .order("base_date", desc=True) \
                     .limit(1).execute()
        if not (date_res.data):
            log.warning("[공매도급증] 데이터 없음")
            return []
        latest_date = date_res.data[0]["base_date"]

        # 최근 n_days+1거래일치 전체 조회 (당일 포함) — 달력 3주로 넉넉히 잡고 페이지네이션.
        # 예전 limit((n_days+1)*500)은 PostgREST 1,000행 상한에 잘려 311종목×6일(1,866행) 중
        # 3일치만 와서 '비교 데이터 3일 미만'으로 전 종목이 빠졌다.
        ld = str(latest_date).replace("-", "")[:8]
        cutoff = (date(int(ld[:4]), int(ld[4:6]), int(ld[6:])) - timedelta(days=21)).isoformat()
        rows = fetch_all_pages(
            sb.table("short_selling_history")
              .select("stock_code,base_date,short_ratio,short_volume")
              .gte("base_date", cutoff)
              .order("base_date", desc=True)
        )
        if not rows:
            return []

        # 종목별 날짜 정렬된 리스트 구성
        from collections import defaultdict
        by_code = defaultdict(list)
        for r in rows:
            by_code[r["stock_code"]].append(r)
        # 날짜 내림차순 정렬 보장
        for code in by_code:
            by_code[code].sort(key=lambda x: x["base_date"], reverse=True)

        # 종목명·종가 조회 (market_data 최신)
        # PostgREST 1000행 한도 -> 전체 상장종목(~2,600개) 페이지네이션
        name_rows = fetch_all_pages(
            sb.table("market_data").select("stock_code,corp_name,price").eq("base_date", latest_date)
        )
        name_map = {r["stock_code"]: r["corp_name"] for r in name_rows}
        price_map = {r["stock_code"]: r["price"] for r in name_rows if r.get("price")}
        if not price_map:
            log.error(f"❌ [공매도급증] {latest_date} 종가가 없어 금액을 셈할 수 없음 — 알림 생략")
            return []

        surges, small = [], 0
        for code, hist in by_code.items():
            if not hist or hist[0]["base_date"] != latest_date:
                continue  # 당일 데이터 없는 종목 스킵
            today_ratio = hist[0]["short_ratio"]
            if today_ratio is None or today_ratio < 1.0:
                continue  # 비중 1% 미만 노이즈 제외

            prev = [r["short_ratio"] for r in hist[1:n_days + 1] if r["short_ratio"] is not None]
            if len(prev) < 3:
                continue  # 비교 데이터 3일 미만이면 스킵

            avg_ratio = sum(prev) / len(prev)
            if avg_ratio < 0.5:
                continue  # 평균이 너무 낮으면 배율 의미 없음

            if today_ratio >= avg_ratio * multiplier:
                amount = (hist[0].get("short_volume") or 0) * price_map.get(code, 0)
                if amount < MIN_SHORT_WON:
                    small += 1
                    continue
                surges.append({
                    "stock_code":  code,
                    "base_date":   str(latest_date),
                    "amount":      amount,
                    "corp_name":   name_map.get(code, code),
                    "today_ratio": round(today_ratio, 2),
                    "avg_ratio":   round(avg_ratio, 2),
                    "surge_ratio": round(today_ratio / avg_ratio, 1),
                })

        surges.sort(key=lambda x: x["amount"], reverse=True)
        log.info(f"📉 [공매도급증] 탐지 {len(surges)}개 (기준: {n_days}일 평균 × {multiplier}배 · "
                 f"{MIN_SHORT_WON // 100_000_000}억원 이상, 금액이 작아 뺀 {small}개)")
        return surges

    except Exception as e:
        log.error(f"❌ [공매도급증] check_surge 실패: {e}")
        return []


def format_surge_msg(surges: list[dict], n_days: int = 5, multiplier: float = 2.0) -> str:
    """공매도 급증 알림 — 무엇의 %인지, 어떤 종목만 골랐는지를 글 안에서 말한다."""
    day = str(surges[0]["base_date"]).replace("-", "")
    lines = [
        f"📉 <b>공매도가 갑자기 늘어난 관심종목</b> {day[4:6]}/{day[6:8]}",
        f"거래 중 공매도 비중이 평소({n_days}일 평균)의 {multiplier:g}배 이상, "
        f"{MIN_SHORT_WON // 100_000_000}억원 이상만",
        "",
    ]
    lines += [f"<b>{html.escape(s['corp_name'], quote=False)}</b> {s['amount'] / 1e8:,.0f}억"
              f" · 비중 {s['avg_ratio']:.1f}% → {s['today_ratio']:.1f}%" for s in surges[:SURGE_SHOWN]]
    if len(surges) > SURGE_SHOWN:
        lines.append(f"이 밖에 {len(surges) - SURGE_SHOWN}종목")
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="KIS 공매도 거래 비중 수집")
    parser.add_argument("--date", type=str, default=None,
                        help="조회일 YYYYMMDD (기본: 오늘 또는 직전 거래일)")
    parser.add_argument("--refill", type=int, metavar="DAYS",
                        help="모니터링 종목의 최근 DAYS일(달력일)을 다시 채우기")
    args = parser.parse_args()

    if args.refill:
        refill(args.refill)
    else:
        print(run(trd_date=args.date))
