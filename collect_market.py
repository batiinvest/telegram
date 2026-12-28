"""
collect_market.py
─────────────────
KIS API → Supabase market_data 테이블 수집기

실행:
    python collect_market.py              # companies 테이블 기준
    python collect_market.py --all-listed # 전체 상장사 (시간 오래 걸림)

스케줄 (run_all.py에서):
    토요일 오전 9시 (장 마감 후 데이터 기준)
"""

import os
import sys
import time
import logging
from logger_config import get_logger
log = get_logger(__name__)

from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

from dotenv import load_dotenv
load_dotenv()

from db_client import get_supabase_client
from db_utils import fetch_all_pages as _fetch_all_pages
from collect_utils import batch_upsert, batch_update_existing
import market_close

# 기존 managers 활용 + 시세는 kis_client (메시지 계층 stock_api 의존 제거)
try:
    from managers import kis_auth, safe_float, safe_int
    from kis_client import get_raw_price as _get_raw_price
except ImportError:
    print("managers.py, kis_client.py가 같은 폴더에 있어야 합니다.")
    sys.exit(1)


from format_utils import parse_date as _parse_date   # 중복 제거 — format_utils 통합

# SB_URL / SB_SERVICE_KEY: db_client.get_supabase_client()에서 검증
SB_URL         = os.getenv("SB_URL", "")
SB_SERVICE_KEY = os.getenv("SB_SERVICE_KEY", "")


def collect_market_one(code: str, name: str) -> Optional[dict]:
    """단일 종목 시장 데이터 수집 (KIS API)"""
    clean_code = code.split(".")[0]
    try:
        # 현재가 + 기본 정보
        raw = _get_raw_price(clean_code)
        if not raw:
            return None

        # get_raw_price는 output 없이 바로 딕셔너리 반환
        output = raw.get("output", raw)
        # 16시 뒤에 늦게 받았으면 종가 칸은 15:30 분봉의 공식 종가로 — 현재가는 장후 거래를 따라 움직인다
        output = market_close.late_close(clean_code, output)

        mkt_nm = output.get("rprs_mrkt_kor_name", "")
        if "KOSPI" in mkt_nm or "코스피" in mkt_nm:
            market = "KOSPI"
        else:
            market = "KOSDAQ"

        row = {
            "stock_code":        clean_code,
            "corp_name":         name,
            "market":            market,
            "base_date":         str(date.today()),
            # ── 현재가 / 등락 ──
            "price":             safe_int(output.get("stck_prpr"),            zero_as_none=True),
            "price_change":      safe_int(output.get("prdy_vrss")),
            "price_change_sign": output.get("prdy_vrss_sign") or None,
            "price_change_rate": safe_float(output.get("prdy_ctrt")),
            "volume_change_rate":safe_float(output.get("prdy_vrss_vol_rate"), zero_as_none=True),
            # ── OHLC + 가격 범위 ──
            "high_price":        safe_int(output.get("stck_hgpr"),            zero_as_none=True),
            "low_price":         safe_int(output.get("stck_lwpr"),            zero_as_none=True),
            # ── 거래량 / 시총 ──
            "volume":            safe_int(output.get("acml_vol"),             zero_as_none=True),
            "trading_value":     safe_int(output.get("acml_tr_pbmn"),         zero_as_none=True),
            "market_cap":        safe_int(output.get("hts_avls"),             zero_as_none=True),
            "listing_shares":    safe_int(output.get("lstn_stcn"),            zero_as_none=True),
            "vol_turnover":      safe_float(output.get("vol_tnrt"),           zero_as_none=True),
            # ── 밸류에이션 ──
            "per":               safe_float(output.get("per"),                zero_as_none=True),
            "pbr":               safe_float(output.get("pbr"),                zero_as_none=True),
            "eps":               safe_int(output.get("eps"),                  zero_as_none=True),
            "bps":               safe_int(output.get("bps"),                  zero_as_none=True),
            "fiscal_month":      output.get("stac_month") or None,
            # ── 수급 ──
            "foreign_hold_rate": safe_float(output.get("hts_frgn_ehrt"),      zero_as_none=True),
            "foreign_hold_qty":  safe_int(output.get("frgn_hldn_qty")),
            # foreign_net_buy / institution_net_buy 는 여기서 쓰지 않는다.
            #   inquire-price 의 frgn_ntby_qty 는 '장중 추정치'라 장 마감 후(17시) 대부분 0으로 비고,
            #   기관 순매수는 애초에 제공하지 않는다. → collect_investor_trend(inquire-investor)가
            #   종목별 확정치로 갱신한다. (여기서 0을 써버리면 그 값을 덮어쓰므로 의도적으로 제외)
            "program_net_buy":   safe_int(output.get("pgtr_ntby_qty")),
            "loan_balance_rate": safe_float(output.get("whol_loan_rmnd_rate"),zero_as_none=True),
            "short_sell_qty":    safe_int(output.get("last_ssts_cntg_qty"),   zero_as_none=True),
            # ── 52주 고저 (w52 = 정확한 52주) ──
            "w52_high":          safe_int(output.get("w52_hgpr"),             zero_as_none=True),
            "w52_low":           safe_int(output.get("w52_lwpr"),             zero_as_none=True),
            "w52_high_date":     _parse_date(output.get("w52_hgpr_date")),
            "w52_low_date":      _parse_date(output.get("w52_lwpr_date")),
            # ── 종목 상태 ──
            "market_warn_code":  output.get("mrkt_warn_cls_code") or None,
            "manage_issue_code": output.get("mang_issu_cls_code") or None,
            "is_short_over":     (output.get("short_over_yn") == "Y") or None,
            "is_liquidation":    (output.get("sltr_yn") == "Y") or None,
            "hgpr_cls_code":     output.get("new_hgpr_lwpr_cls_code") or None,
        }

        # 시가총액 단위 변환 (억 → 원), fallback: 현재가 × 상장주식수
        if row["market_cap"]:
            row["market_cap"] = row["market_cap"] * 100_000_000
        else:
            _price  = safe_int(output.get("stck_prpr"),  zero_as_none=True)
            _shares = safe_int(output.get("lstn_stcn"),  zero_as_none=True)
            if _price and _shares:
                row["market_cap"] = _price * _shares
        # hgpr_cls_code: KIS API가 '신고가'/'신저가' 텍스트로 반환
        # hgpr_cls: 동일 텍스트 그대로 사용 (세부구분 없음)
        hgpr_code = row.get("hgpr_cls_code")
        row["hgpr_cls"] = hgpr_code  # '신고가' or '신저가' or None
        # None이면 키 제거 → upsert 시 기존 값 보존
        if hgpr_code is None:
            row.pop("hgpr_cls_code", None)
            row.pop("hgpr_cls",      None)

        # 수익률 — DB 과거 데이터로 calculate_returns()에서 일괄 계산
        return row

    except Exception as e:
        log.error(f"[ERROR] {name} ({clean_code}): {e}")
        return None


def calculate_returns(sb, target_codes: list = None, target_date: str = None):
    """기간별 수익률 일괄 계산·업데이트 — 계산은 compute_returns, 쓰기는 _write_returns."""
    updates = compute_returns(sb, target_codes, target_date)
    if updates:
        updated = _write_returns(sb, updates)
        log.info(f"[수익률] 완료: {updated}개 종목 업데이트")


def compute_returns(sb, target_codes: list = None, target_date: str = None) -> list:
    """
    DB에 쌓인 market_data 가격으로 기간별 수익률을 계산해 '고칠 행' 목록으로 돌려준다(쓰지 않는다)
    - 1주(5거래일), 1달(21거래일), 3달(63거래일), 1년(252거래일)

    [조회 전략] 종목별 전 이력을 읽지 않고 '필요한 거래일의 행'만 읽는다.
    구현은 종목 10개씩 끊어 그 종목의 모든 과거 행을 받았는데(= 사실상 테이블 전량),
    보존 기간을 늘리면 읽는 양이 그대로 비례해 커진다. 실제로 필요한 건
    기준일 + 각 기간의 과거 1일치뿐이라, 거래일 달력을 먼저 구해 그 날짜들만 조회한다.
    (실측 2026-09: 전량 읽기 373초 → 날짜 지정 방식으로 대폭 단축)

    수집 누락·거래정지로 해당 날짜에 행이 없을 수 있어 기간마다 최대 3거래일까지
    뒤로 물러나며 찾는다. 그래도 없으면 그 기간은 None.
    """
    import datetime
    PERIODS = {"week": 5, "month": 21, "quarter": 63, "year": 252}
    FALLBACK = 3          # 목표 거래일에 행이 없을 때 뒤로 물러나는 최대 일수

    # ── 1) 거래일 달력 ──────────────────────────────────────────────
    # market_data에서 DISTINCT base_date를 직접 못 뽑으므로(행이 종목수만큼 중복),
    # 이력이 가장 온전한 대형 모니터링 종목 몇 개의 날짜를 합집합으로 쓴다.
    cal = set()
    for ref in ("005930", "000660", "005380"):
        try:
            res = sb.table("market_data").select("base_date") \
                .eq("stock_code", ref).not_.is_("price", "null") \
                .order("base_date", desc=True).limit(400).execute()
            cal.update(r["base_date"] for r in (res.data or []))
        except Exception as e:
            log.warning(f"[수익률] 거래일 달력 조회 실패({ref}): {e}")
    cal = sorted(cal, reverse=True)
    if not cal:
        log.error("[수익률] 거래일 달력을 만들지 못함 — 중단")
        return []

    # ── 2) 기준일 ──────────────────────────────────────────────────
    if target_date:
        today_str = target_date
    else:
        today_str = datetime.date.today().isoformat()
        if today_str not in cal:
            today_str = cal[0]
            log.info(f"[수익률] 오늘 데이터 없음 — 최신 거래일 {today_str} 기준으로 계산")
    if today_str not in cal:
        log.error(f"[수익률] 기준일 {today_str}이 거래일 달력에 없음 — 중단")
        return []
    base_i = cal.index(today_str)

    # ── 3) 대상 종목 ───────────────────────────────────────────────
    if target_codes:
        codes = set(target_codes)
    else:
        # 전체 상장사. 계산은 이미 쌓인 가격만 쓰므로 KIS 호출은 늘지 않는다.
        # 주의: .execute()는 1000행에서 잘린다 → 2,500여 종목엔 페이지네이션 필수
        rows = _fetch_all_pages(
            sb.table("companies").select("code").eq("active", True).order("code")
        )
        codes = {r["code"].split(".")[0] for r in (rows or [])}
    if not codes:
        log.info("[수익률] 대상 종목 없음 — 스킵")
        return []

    # ── 4) 필요한 날짜만 추린다 ─────────────────────────────────────
    # 기간별 후보 날짜(목표일 + 폴백). 달력을 벗어나면 그 기간은 계산 불가.
    period_dates = {}
    for col, days in PERIODS.items():
        cands = [cal[base_i + days + k] for k in range(FALLBACK)
                 if base_i + days + k < len(cal)]
        if cands:
            period_dates[col] = cands
    need = {today_str}
    for v in period_dates.values():
        need.update(v)

    log.info(f"[수익률] {len(codes)}개 종목 / 기준 {today_str} / 조회 거래일 {len(need)}개 "
             f"(가능 기간: {', '.join(period_dates) or '없음'})")

    # ── 5) 해당 날짜 행만 조회 ──────────────────────────────────────
    # 상장주수도 함께 읽는다 — 액면병합·분할 보정용(아래 6 참조).
    price = {}            # {code: {date: (price, listing_shares)}}
    for d in sorted(need, reverse=True):
        rows = _fetch_all_pages(
            sb.table("market_data").select("stock_code,price,listing_shares")
              .eq("base_date", d).not_.is_("price", "null").order("stock_code")
        )
        for r in (rows or []):
            c = r["stock_code"]
            if c in codes:
                price.setdefault(c, {})[d] = (r["price"], r["listing_shares"])

    # ── 6) 계산 ────────────────────────────────────────────────────
    # 액면병합·분할·무상증자가 있으면 과거 주가를 그대로 비교할 수 없다.
    # KIS는 수정주가를 주지 않는다 — 전일대비(chg)만 기준가로 보정될 뿐 price는 미조정이라
    # 병합 전후를 직접 나누면 배수가 그대로 수익률로 튄다.
    # 실측 2026-09: 사조동아원 10:1 병합으로 1달 수익률이 +1043%, 신라섬유는 부호까지
    # 뒤집혀 +266%로 찍혔다(실제 -26.6%). 1달 구간 62종목 / 1주 10종목이 영향.
    # → 상장주수 비(과거/현재)로 과거가를 환산한다. 액면 변경·무상증자는 주수와 가격이
    #   정확히 반비례하므로 이 환산이 곧 수정주가다. 유상증자처럼 주수와 가격이
    #   반비례하지 않는 변동에 과보정하지 않도록 배수급 변동(1.5배 이상)만 보정한다.
    #   증자·감자는 주수가 변해도 가격이 반비례하지 않아 이 환산이 과보정된다
    #   (실측: 한국유니온제약 출자전환으로 주수 10배 → 보정 후 +792%). 액면 변경이라면
    #   보정 후 값이 정상 범위로 들어오므로, 보정했는데도 극단적이면 버린다(빈칸이 거짓값보다 낫다).
    ADJ_MIN = 1.5
    ADJ_MAX_PCT = 200
    updates, adjusted, dropped = [], 0, 0
    for code, by_date in price.items():
        cur = by_date.get(today_str)
        if not cur or not cur[0]:
            continue          # 기준일 행이 없으면 건너뛴다(upsert가 스켈레톤 행을 만들지 않도록)
        cur_px, cur_sh = cur
        # PostgREST 벌크는 행마다 컬럼 구성이 같아야 함 → 미달 기간은 None
        row = {"stock_code": code, "base_date": today_str,
               "week_return": None, "month_return": None,
               "quarter_return": None, "year_return": None}
        for col, cands in period_dates.items():
            past = next((by_date[d] for d in cands if by_date.get(d)), None)
            if not past or not past[0]:
                continue
            past_px, past_sh = past
            adj = False
            if cur_sh and past_sh:
                ratio = past_sh / cur_sh
                if ratio >= ADJ_MIN or ratio <= 1 / ADJ_MIN:
                    past_px *= ratio
                    adjusted += 1
                    adj = True
            pct = round((cur_px - past_px) / past_px * 100, 2)
            if adj and abs(pct) > ADJ_MAX_PCT:
                dropped += 1
                continue
            row[f"{col}_return"] = pct
        updates.append(row)
    if adjusted:
        log.info(f"[수익률] 액면 변경 보정 {adjusted}건 (과보정 의심 {dropped}건 제외)")
    return updates


def _write_returns(sb, updates: list) -> int:
    """수익률 쓰기 — RPC 일괄 UPDATE 우선, 없으면 행 단위로 폴백.

    부분 컬럼 upsert는 쓸 수 없다: PostgREST가 INSERT 후보를 먼저 만들어
    market_data.corp_name의 NOT NULL을 충돌 판정보다 먼저 검사해 23502로 실패한다.
    그래서 기존엔 행 단위 UPDATE를 돌았고 2,577종목에 약 317초가 걸렸다(행당 127ms).
    sql/bulk_update_returns.sql의 함수가 있으면 한 문장으로 끝난다.
    """
    if not updates:
        return 0
    try:
        res = sb.rpc("bulk_update_market_returns", {"payload": updates}).execute()
        n = res.data if isinstance(res.data, int) else None
        if n is not None:
            log.info(f"[수익률] RPC 일괄 갱신 {n}행")
            return n
    except Exception as e:
        # 함수 미설치(PGRST202) 등 — 조용히 기존 경로로
        log.info(f"[수익률] RPC 사용 불가 → 행 단위 폴백 ({str(e)[:80]})")
    return batch_update_existing(sb, "market_data", updates)

def run(all_listed: bool = False, max_workers: int = 5):
    """메인 수집 함수"""
    sb = get_supabase_client()  # 환경변수 미설정 시 RuntimeError 발생 (db_client에서 처리)

    log.info("=== 시장 데이터 수집 시작 ===")

    def load_companies(filter_col, filter_val):
        return _fetch_all_pages(
            sb.table("companies").select("name, code").eq(filter_col, filter_val)
        )

    if all_listed:
        log.info("전체 상장사 모드 — companies 테이블 전체 (active=True)")
        raw = load_companies("active", True)
    else:
        log.info("모니터링 종목 모드 — full+news (is_monitored=True)")
        raw = load_companies("is_monitored", True)

    seen = set()
    targets = []
    for item in raw:
        code = (item.get("code") or "").split(".")[0]
        if code and code not in seen:
            seen.add(code)
            targets.append({"code": code, "name": item["name"]})

    log.info(f"수집 대상: {len(targets)}개 종목")

    collected = []
    failed    = []

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(collect_market_one, t["code"], t["name"]): t
            for t in targets
        }

        for i, future in enumerate(as_completed(futures), 1):
            t = futures[future]
            try:
                row = future.result()
                if row:
                    collected.append(row)
                    log.info(f"[{i}/{len(targets)}] ✅ {t['name']} "
                             f"현재가:{row.get('price'):,}원" if row.get('price') else "")
                else:
                    failed.append(t["name"])
            except Exception as e:
                failed.append(t["name"])
                log.error(f"[{i}/{len(targets)}] ❌ {t['name']}: {e}")

            time.sleep(0.2)

    # Supabase upsert
    upserted = batch_upsert(sb, "market_data", collected, "stock_code,base_date", chunk=50)

    log.info(f"=== 완료: 저장 {upserted}개, 실패 {len(failed)}개 ===")
    return upserted, len(failed)


if __name__ == "__main__":
    import argparse, sys as _sys
    # --from/--to 가 있으면 backfill 모드 — backfill_market은 파일 하단에 정의됨
    # 아래 두 번째 __main__ 블록이 처리하므로 여기서는 일반 수집만 담당
    if '--from' not in _sys.argv and '--backfill' not in _sys.argv:
        parser = argparse.ArgumentParser(description="KIS 시장 데이터 수집")
        parser.add_argument("--all-listed", action="store_true")
        parser.add_argument("--workers",    type=int, default=5)
        args = parser.parse_args()
        run(all_listed=args.all_listed, max_workers=args.workers)


# ══════════════════════════════════════════════════════════
# 신고가 종목 수집
# ──────────────────────────────────────────────────────────
# 구 fetch_new_high_stocks(FHPST01870000 near-new-highlow 랭킹 API)는 07-10
# market_data 소스로 교체되며 죽은 코드가 되어 2026-07-11 제거.
# (고정 소량 페이지 + 거래량 0 가짜 종목 도배로 실제 신고가 누락 — collect_new_high
#  docstring의 구현 이력 참조)
# ══════════════════════════════════════════════════════════

def save_new_high_to_db(rows: list[dict], base_date: str, sb_client=None):
    """신고가 정보를 market_data.hgpr_cls_code 컬럼에 업데이트

    오전 run_market()이 FHKST01010100 기반으로 hgpr_cls_code를 설정했다가
    장중에 신고가에서 벗어나도 pop() 로직으로 기존값이 보존되는 문제 방지를 위해
    ① 오늘 전체 hgpr_cls_code를 null로 초기화
    ② near-new-highlow API 결과 종목만 재설정
    순서로 처리한다.
    """
    # sb_client 없으면 직접 생성
    if sb_client is None:
        sb_client = get_supabase_client()

    # ① 오늘 전체 초기화 — 오전 수집에서 잘못 설정된 stale 값 제거
    try:
        sb_client.table('market_data') \
            .update({'hgpr_cls_code': None, 'hgpr_cls': None}) \
            .eq('base_date', base_date) \
            .in_('hgpr_cls_code', ['신고가', '52주 신고가', '1']) \
            .execute()
        logging.info(f"[신고가] {base_date} hgpr_cls_code 초기화 완료")
    except Exception as e:
        logging.warning(f"[신고가] 초기화 실패 (이어서 진행): {e}")

    if not rows:   # 수정주가 재확인으로 후보가 전부 빠진 날도 15:45 수집이 남긴 원주가 기준 플래그는 지운다
        logging.info("[신고가] 오늘 신고가 없음 — 초기화만")
        return

    # ② near-new-highlow API 결과만 재설정 (존재 행만 배치 upsert — 행 단위 update 제거)
    records = []
    for r in rows:
        cls_code  = r.get('new_hgpr_code', '')
        cls_label = {'1': '신고가', '0': '신고가 근접'}.get(cls_code, cls_code)
        records.append({
            'stock_code':    r['code'].strip(),
            'base_date':     base_date,
            'hgpr_cls_code': cls_label,
            'hgpr_cls':      cls_label,
        })
    updated = batch_update_existing(sb_client, 'market_data', records)
    logging.info(f"[신고가] {updated}/{len(rows)}개 market_data 업데이트")


def annotate_new_high_streaks(rows: list[dict], sb_client=None, lookback: int = 40):
    """각 신고가 종목의 '연속 신고가 일수'(streak)를 계산해 rows에 in-place 기록.

    streak = 오늘부터 거래일 역순으로, 그날 52주 신고가를 새로 경신
             (w52_high_date == base_date)한 날이 연속된 일수.
        · streak == 1  → 신규 (오늘 처음 경신 — 어제는 신고가 아님)
        · streak >= 2  → N일 연속 경신

    실제 거래일 캘린더(005930 기준)에 맞춰 판정하므로 특정 거래일 행이
    누락(gap)돼도 연속성을 잘못 세지 않는다. lookback일을 초과하는 streak는
    lookback으로 상한 처리하고 rows[*]['streak_capped']=True로 표시한다.
    각 row에 'streak'(int, 최소 1), 'streak_capped'(bool) 키를 추가한다.
    row에 '_adj_bars'(filter_new_high_adjusted의 수정주가 일봉)가 있으면 그날 수정주가로도 신고가였는지
    함께 본다 — 원주가로만 신고가인 날(감자·병합 전 옛 가격 탓)에서 연속이 끊긴다.
    """
    if not rows:
        return rows
    if sb_client is None:
        sb_client = get_supabase_client()

    # 실제 거래일 캘린더 (오늘 → 과거, 유동 종목 005930 기준)
    try:
        cal_res = sb_client.table('market_data') \
            .select('base_date').eq('stock_code', '005930') \
            .order('base_date', desc=True).limit(lookback).execute()
        cal = [r['base_date'] for r in (cal_res.data or []) if r.get('base_date')]
    except Exception as e:
        logging.warning(f"[신고가] 거래일 캘린더 조회 실패 — streak 생략: {e}")
        cal = []
    if not cal:
        for r in rows:
            r['streak'] = 1
            r['streak_capped'] = False
        return rows

    codes = sorted({str(r['code']).strip() for r in rows if r.get('code')})
    earliest = cal[-1]

    # 종목별 {base_date: w52_high_date} — 종목수×거래일수가 1000행을 넘을 수 있어 페이지네이션
    hist: dict[str, dict] = {c: {} for c in codes}
    try:
        q = sb_client.table('market_data') \
            .select('stock_code,base_date,w52_high_date') \
            .in_('stock_code', codes) \
            .gte('base_date', earliest)
        hrows = _fetch_all_pages(q)
    except Exception as e:
        logging.warning(f"[신고가] streak 이력 조회 실패 — 전부 신규 처리: {e}")
        hrows = []
    for hr in hrows:
        c = (hr.get('stock_code') or '').strip()
        if c in hist:
            hist[c][hr.get('base_date')] = hr.get('w52_high_date')

    for r in rows:
        m = hist.get(str(r.get('code', '')).strip(), {})
        bars = r.get('_adj_bars')     # 없으면(조회 실패) 원주가 판정만
        streak = 0
        for d in cal:                 # 오늘 → 과거
            if m.get(d) != d:         # 그날 52주 신고가 경신 아님
                break
            if bars and not _adj_new_high_on(bars, d):   # 원주가로만 신고가 — 수정주가로는 아님
                break
            streak += 1
        r['streak'] = streak if streak > 0 else 1
        r['streak_capped'] = streak >= len(cal)
    return rows


def annotate_new_high_sectors(rows: list[dict], sb_client=None):
    """각 신고가 종목에 broad 섹터 버킷을 in-place 부여.

    companies.sector(DART 표준산업분류, 전 상장사 채워짐)를 조회해
    sector_classify.classify_sector로 ~20개 broad 섹터로 매핑한다.
    각 row에 'sector_group'(버킷명)·'sector_raw'(원문 sector) 키를 추가한다.
    companies에 없거나 sector 미기재면 '기타'.
    """
    if not rows:
        return rows
    if sb_client is None:
        sb_client = get_supabase_client()

    from sector_classify import classify_sector

    # code 정규화(.KS/.KQ 접미사 방어) 후 companies.sector 일괄 조회
    codes = sorted({str(r.get('code', '')).split('.')[0].strip()
                    for r in rows if r.get('code')})
    sec_by_code: dict = {}
    if codes:
        try:
            res = sb_client.table('companies') \
                .select('code,sector').in_('code', codes).execute()
            for c in (res.data or []):
                sec_by_code[(c.get('code') or '').split('.')[0].strip()] = c.get('sector')
        except Exception as e:
            logging.warning(f"[신고가] 섹터 조회 실패 — 전부 기타 처리: {e}")

    for r in rows:
        raw = sec_by_code.get(str(r.get('code', '')).split('.')[0].strip())
        r['sector_raw']   = raw or ''
        r['sector_group'] = classify_sector(raw)
    return rows


def _adjusted_daily_bars(code: str, today: date, windows: int = 4) -> Optional[list]:
    """KIS 수정주가 일봉 [(YYYY-MM-DD, 고가, 저가), ...] 오름차순, 오늘 행 제외. 조회 실패면 None.

    한 번에 최대 100행이라 130일 창을 거꾸로 이어 붙인다. 4창(520일) = 오늘의 직전 52주 +
    연속 배지 lookback(40거래일) 각 날짜의 직전 52주까지.
    ※ 오늘 행은 쓰지 않는다 — 저녁엔 장 마감 뒤 체결이 섞인다(오늘 고가는 market_data 정규장 값).
      과거 봉에도 그날 장 마감 뒤 체결이 남아 있다(10-08 한국철강 정규장 9,410 → 일봉 12,090).
    """
    today_s = today.strftime('%Y%m%d')
    bars = {}
    end = today
    for _ in range(windows):
        start = end - timedelta(days=129)
        data = kis_auth.kis_get('FHKST03010100', 'quotations/inquire-daily-itemchartprice', {
            'FID_COND_MRKT_DIV_CODE': 'J',
            'FID_INPUT_ISCD':         code,
            'FID_INPUT_DATE_1':       start.strftime('%Y%m%d'),
            'FID_INPUT_DATE_2':       end.strftime('%Y%m%d'),
            'FID_PERIOD_DIV_CODE':    'D',
            'FID_ORG_ADJ_PRC':        '0',   # 수정주가 (감자·병합·분할·무상증자 보정)
        }, custtype='P')
        if not data or data.get('rt_cd') != '0':
            return None
        for r in data.get('output2') or []:
            d = r.get('stck_bsop_date') or ''
            hi = safe_int(r.get('stck_hgpr'), zero_as_none=True)
            if len(d) != 8 or d >= today_s or not hi:
                continue
            bars[f"{d[:4]}-{d[4:6]}-{d[6:]}"] = (hi, safe_int(r.get('stck_lwpr'), zero_as_none=True))
        end = start - timedelta(days=1)
    return [(d, hi, lo) for d, (hi, lo) in sorted(bars.items())]


def _prior_52w(bars: list, day: str, weeks: int = 52) -> tuple:
    """day(YYYY-MM-DD) 직전 52주 수정주가 (최고가, 최저가). 그 구간 봉이 없으면 (None, None)."""
    cutoff = (date.fromisoformat(day) - timedelta(weeks=weeks)).isoformat()
    win = [(hi, lo) for d, hi, lo in bars if cutoff <= d < day]
    if not win:
        return None, None
    lows = [lo for _, lo in win if lo]
    return max(hi for hi, _ in win), (min(lows) if lows else None)


def _adj_new_high_on(bars: list, day: str) -> bool:
    """수정주가 일봉상 day 고가가 직전 52주 최고가를 넘었는지. day 봉·직전 봉이 없으면 판단 보류(True)."""
    hi = next((h for d, h, _ in bars if d == day), None)
    if hi is None:
        return True
    prior_high, _ = _prior_52w(bars, day)
    return prior_high is None or hi > prior_high


def filter_new_high_adjusted(rows: list[dict], today: date) -> list[dict]:
    """수정주가 기준으로 진짜 52주 신고가만 남긴다.

    market_data.w52_high(KIS inquire-price w52_hgpr)는 원주가 기준이라, 1년 안에 감자·주식병합한
    종목은 옛 가격이 작게 남아 고점 한참 아래인데도 '신고가'로 잡힌다(2026-10-08 알림 20개 중 5개:
    HLB바이오스텝·더라미·시그네틱스 5:1, 웰킵스하이텍·MSDI 2:1). 후보마다 수정주가 일봉으로 직전 52주
    최고가를 다시 구해 오늘 고가가 넘었는지 본다 — 네이버 수정 52주 최고가와 5/5 일치 확인.
    오늘 고가·저가는 market_data(15:45 정규장 확정) 값을 쓴다. 조회 실패 종목은 원주가 판정대로 둔다.
    통과 종목엔 일봉을 '_adj_bars'로 붙여 연속 배지(annotate_new_high_streaks)가 재사용한다.
    """
    today_s = today.isoformat()
    kept, dropped, failed, first_day = [], [], [], []
    for r in rows:
        bars = _adjusted_daily_bars(r['code'], today)
        if bars is not None and not bars:
            first_day.append(r['name'])   # 오늘이 상장 첫날 — 견줄 이전 고가가 없어 공모가보다 오르기만 하면 '신고가'가 된다
            continue
        prior_high, prior_low = _prior_52w(bars, today_s) if bars else (None, None)
        if prior_high is None:
            failed.append(r['name'])
            kept.append(r)
            continue
        # w52_high_date == 오늘인 후보라 d52_high(w52_high) = 오늘 정규장 고가
        if r['d52_high'] > prior_high:
            lows = [v for v in (prior_low, r.get('day_low')) if v]
            if lows:
                r['d52_low'] = min(lows)   # 알림의 52주 저가도 수정주가로
            r['_adj_bars'] = bars
            kept.append(r)
        else:
            dropped.append(f"{r['name']}({r['d52_high']:,}≤{prior_high:,})")
    if dropped:
        logging.info(f"[신고가] 수정주가 기준 신고가 아님 {len(dropped)}개 제외: {', '.join(dropped)}")
    if first_day:
        logging.info(f"[신고가] 상장 첫날이라 제외 {len(first_day)}개: {', '.join(first_day)}")
    if failed:
        logging.warning(f"[신고가] 수정주가 조회 실패 {len(failed)}개 — 원주가 판정 유지: {', '.join(failed)}")
    return kept


def collect_new_high():
    """장 마감 확정 데이터(market_data) 기준으로 오늘 52주 신고가 갱신 종목 조회.

    ⚠️ 반드시 장마감 확정 수집(job_collect_market_closing, 15:45) 이후 실행할 것.

    구현 이력: 과거엔 KIS near-new-highlow 랭킹 API(FHPST01870000)를 소스로 썼으나,
    이 API는 고정 소량 페이지(코스피 ~17·코스닥 ~30행)만 반환하고 그 페이지가 거래량 0
    (거래정지·관리종목이 전일가에 멈춰 near_rate=0)인 가짜 종목으로 도배돼, 장중 신고가를
    찍고 고가 아래로 마감한 실제 신고가 종목(KB금융·신한지주·티에스이 등)이 페이지에 아예
    포함되지 못하고 대부분 누락됐다(2026-07-10: 실제 신고가 6종목 중 상한가급 2종목만 통과).
    → market_data 소스로 교체: 전체 상장사(≈2,658) 커버 + 장마감 확정 종가 기준.

    판정: base_date == 오늘 AND w52_high_date == 오늘(장중 52주 신고가 갱신)
          AND volume > 0(실거래) AND price_change_rate > 0(상승 마감)
          AND 오늘 고가 > 수정주가 기준 직전 52주 최고가(filter_new_high_adjusted — 감자·병합 오탐 제거).
    ※ 장중 신고가를 찍고 급반락 마감한 종목(예: -14%)은 '신고가 갱신'으로 보지 않아 제외.
    """
    today = date.today().isoformat()
    sb_client = get_supabase_client()

    res = sb_client.table('market_data') \
        .select('stock_code,corp_name,price,price_change_rate,w52_high,w52_low,low_price,volume') \
        .eq('base_date', today) \
        .eq('w52_high_date', today) \
        .gt('volume', 0) \
        .gt('price_change_rate', 0) \
        .order('price_change_rate', desc=True) \
        .execute()

    result = []
    for r in (res.data or []):
        code = (r.get('stock_code') or '').strip()
        if not code:
            continue
        result.append({
            'code':          code,
            'name':          r.get('corp_name') or code,
            'price':         int(r.get('price') or 0),
            'chg_pct':       float(r.get('price_change_rate') or 0),
            'volume':        int(r.get('volume') or 0),
            'new_hgpr_cls':  '신고가',
            'new_hgpr_code': '1',
            'd52_high':      int(r.get('w52_high') or 0),
            'd52_low':       int(r.get('w52_low') or 0),
            'day_low':       int(r.get('low_price') or 0),
        })

    logging.info(f"[신고가] market_data 기준 {len(result)}개 (오늘 갱신·상승마감·실거래)")
    result = filter_new_high_adjusted(result, date.today())   # 수정주가 재확인 — 감자·병합 오탐 제거
    annotate_new_high_streaks(result, sb_client)   # 각 종목에 연속 신고가 일수(streak) 부여
    for r in result:
        r.pop('_adj_bars', None)                   # 연속 배지 계산용 일봉 — 알림·저장엔 불필요
    annotate_new_high_sectors(result, sb_client)   # 각 종목에 broad 섹터(sector_group) 부여
    save_new_high_to_db(result, today, sb_client)
    return result


# ══════════════════════════════════════════════════════════
# 기관/외국인 매매종목 가집계 (FHPTJ04400000)
# ══════════════════════════════════════════════════════════

def fetch_foreign_institution(
    market_code: str = '0000',   # 0000:전체, 0001:코스피, 1001:코스닥
    sort_cls:    str = '0',      # 0:순매수상위, 1:순매도상위
    etc_cls:     str = '0',      # 0:전체, 1:외국인, 2:기관계, 3:기타
    div_cls:     str = '1',      # 0:수량정렬, 1:금액정렬
) -> list[dict]:
    """기관/외국인 매매종목 가집계 조회
    장중 집계 시간: 외국인 09:30/11:20/13:20/14:30 / 기관 10:00/11:20/13:20/14:30
    """
    params = {
        "FID_COND_MRKT_DIV_CODE":  "V",
        "FID_COND_SCR_DIV_CODE":   "16449",
        "FID_INPUT_ISCD":          market_code,
        "FID_DIV_CLS_CODE":        div_cls,
        "FID_RANK_SORT_CLS_CODE":  sort_cls,
        "FID_ETC_CLS_CODE":        etc_cls,
    }
    data = kis_auth.kis_get("FHPTJ04400000", "quotations/foreign-institution-total",
                            params, custtype="P")
    if not data:
        logging.warning("[수급] KIS 응답 없음 (토큰/네트워크)")
        return []
    if data.get('rt_cd') != '0':
        logging.warning(f"[수급] API 오류: {data.get('msg1')}")
        return []

    try:
        result = []
        for row in (data.get('output') or []):
            code = row.get('mksc_shrn_iscd', '').strip()
            if not code:
                continue
            result.append({
                'code':         code,
                'name':         row.get('hts_kor_isnm', '').strip(),
                'price':        int(float(row.get('stck_prpr', 0) or 0)),
                'chg_pct':      float(row.get('prdy_ctrt', 0) or 0),
                'volume':       int(float(row.get('acml_vol', 0) or 0)),
                # 수량 기준
                'frgn_net_buy': int(float(row.get('frgn_ntby_qty', 0) or 0)),
                'orgn_net_buy': int(float(row.get('orgn_ntby_qty', 0) or 0)),
                'ivtr_net_buy': int(float(row.get('ivtr_ntby_qty', 0) or 0)),  # 투자신탁
                'fund_net_buy': int(float(row.get('fund_ntby_qty', 0) or 0)),  # 기금
                # 금액 기준 (백만원)
                'frgn_net_buy_amt': int(float(row.get('frgn_ntby_tr_pbmn', 0) or 0)),
                'orgn_net_buy_amt': int(float(row.get('orgn_ntby_tr_pbmn', 0) or 0)),
            })

        logging.info(f"[수급] {market_code}/etc={etc_cls} → {len(result)}개")
        return result

    except Exception as e:
        logging.error(f"[수급] 조회 오류: {e}")
        return []


def collect_foreign_institution() -> dict:
    """외국인/기관 동시 순매수 상위 수집 (오늘의 시황용)
    반환: { 'frgn_buy': [...], 'orgn_buy': [...], 'both_buy': [...] }
    """
    # 외국인 순매수 상위 (금액 기준)
    frgn = fetch_foreign_institution(market_code='0000', sort_cls='0', etc_cls='1')
    time.sleep(0.3)
    # 기관 순매수 상위
    orgn = fetch_foreign_institution(market_code='0000', sort_cls='0', etc_cls='2')

    # 외국인/기관 동시 순매수 종목
    frgn_codes = {r['code'] for r in frgn if r['frgn_net_buy_amt'] > 0}
    both = [r for r in orgn if r['code'] in frgn_codes and r['orgn_net_buy_amt'] > 0]

    # Supabase에 저장 (market_data에 기관 순매수 업데이트)
    today = date.today().isoformat()
    if SB_URL and SB_SERVICE_KEY:
        sb_client = get_supabase_client()
        updated = 0
        # frgn 코드 집합 (외국인 기준 API로 조회된 종목 — 수급 신뢰 가능)
        frgn_codes_set = {r['code'] for r in frgn}

        # 외국인 + 기관 병합
        all_rows = {r['code']: r for r in frgn}
        for r in orgn:
            if r['code'] in all_rows:
                all_rows[r['code']]['orgn_net_buy'] = r['orgn_net_buy']
                all_rows[r['code']]['orgn_net_buy_amt'] = r['orgn_net_buy_amt']
            else:
                all_rows[r['code']] = r

        # foreign_net_buy: 외국인 기준 API(frgn)에 포함된 종목만 갱신.
        # 기관 기준 API(orgn)의 frgn_ntby_qty는 부정확(0)할 수 있어 덮어쓰지 않음.
        # PostgREST 벌크는 컬럼 구성이 같아야 하므로 두 그룹으로 나눠 배치.
        rec_both, rec_orgn_only = [], []
        for code, r in all_rows.items():
            if code in frgn_codes_set and r.get('frgn_net_buy') is not None:
                rec_both.append({
                    'stock_code': code, 'base_date': today,
                    'foreign_net_buy':     r['frgn_net_buy'],
                    'institution_net_buy': r.get('orgn_net_buy'),
                })
            elif r.get('orgn_net_buy') is not None:
                rec_orgn_only.append({
                    'stock_code': code, 'base_date': today,
                    'institution_net_buy': r['orgn_net_buy'],
                })
        updated += batch_update_existing(sb_client, 'market_data', rec_both)
        updated += batch_update_existing(sb_client, 'market_data', rec_orgn_only)
        logging.info(f"[수급] {updated}개 market_data 수급 업데이트")

    return {
        'frgn_buy': frgn[:20],
        'orgn_buy': orgn[:20],
        'both_buy': both[:10],
        'collected_at': date.today().isoformat(),
    }


# ══════════════════════════════════════════════════════════
# 종목별 투자자 순매수 (FHKST01010900 inquire-investor)
# ──────────────────────────────────────────────────────────
# 외국인·기관 순매수를 '종목별 확정치'로 집계해 market_data 수급을 채운다.
# 배경: 일별 수집(collect_market_one→inquire-price)의 frgn_ntby_qty 는 장중 추정치라
#       장 마감 후엔 대부분 0으로 비고, 기관 순매수는 애초에 제공하지 않는다.
#       inquire-investor 는 한 번 호출로 외국인·기관·개인 순매수(수량)를 모두 반환하며
#       output[0] 이 최신 거래일 → market_data 수급의 신뢰 소스.
#       (get_investor_trend / get_investor_trend_cumulative 가 이미 쓰는 검증된 경로)
# ══════════════════════════════════════════════════════════

def fetch_investor_one(code: str) -> Optional[dict]:
    """단일 종목 최신 거래일 투자자 순매수(수량) 조회.
    반환: {'code','base_date','foreign','institution','personal'} 또는 None
    """
    try:
        data = kis_auth.call_api(
            tr_id="FHKST01010900",
            path="quotations/inquire-investor",
            code=code,
        )
        if not data or not data.get('output'):
            return None
        # output[0]은 저녁이면 다음 거래일(빈값)로 롤오버됨 → 값이 있는 최신 거래일 행 선택
        #   (장중=당일 잠정치 / 저녁=당일 확정치 → 같은 거래일 행을 정산)
        out = None
        for _row in data['output']:
            _f = (str(_row.get('frgn_ntby_qty') or '')).strip()
            _o = (str(_row.get('orgn_ntby_qty') or '')).strip()
            if _f != '' or _o != '':
                out = _row
                break
        if out is None:
            return None
        bsop = (out.get('stck_bsop_date') or '').strip()
        base_date = f"{bsop[:4]}-{bsop[4:6]}-{bsop[6:8]}" if len(bsop) == 8 else None
        return {
            'code':        code,
            'base_date':   base_date,
            'foreign':     safe_int(out.get('frgn_ntby_qty')),
            'institution': safe_int(out.get('orgn_ntby_qty')),
            'personal':    safe_int(out.get('prsn_ntby_qty')),
        }
    except Exception as e:
        log.debug(f"[투자자수급] {code} 조회 실패: {e}")
        return None


def collect_investor_trend(all_listed: bool = False, max_workers: int = 5,
                           extra_turnover_min: int = None) -> tuple:
    """종목별 외국인·기관 순매수(수량)를 inquire-investor 로 확정 수집 →
    market_data.foreign_net_buy / institution_net_buy 갱신.

    - all_listed=False(기본): 모니터링 종목만(is_monitored). 산업별 수급동향·
      sector_daily_summary 가 모니터링 종목 기준이라 충분하고, 전체 상장사(2600+)는
      호출량이 커서 기본 제외.
    - extra_turnover_min: 지정 시 비모니터링 종목 중 최신 거래일 거래대금(종가×거래량)이
      이 값 이상인 종목을 추가 수집. |순매수대금| ≤ 거래대금 이므로 마감 브리핑
      순매수 Top 랭킹에서 이 값 이상의 종목은 누락되지 않는다(전 종목 수집 대비 저비용).
    - 갱신 대상 거래일은 KIS 가 반환한 stck_bsop_date 로 매칭 → 호출 시점(장중/마감직후)에
      관계없이 올바른 행만 갱신(해당 행 없으면 스킵).
    반환: (updated, failed)
    """
    sb = get_supabase_client()

    filter_col, filter_val = ("active", True) if all_listed else ("is_monitored", True)
    raw = _fetch_all_pages(
        sb.table("companies").select("code").eq(filter_col, filter_val)
    )
    seen, codes = set(), []
    for r in raw:
        c = (r.get("code") or "").split(".")[0]
        if c and c not in seen:
            seen.add(c)
            codes.append(c)

    base_n = len(codes)
    extra_n = 0
    if extra_turnover_min and not all_listed:
        try:
            dres = (sb.table("market_data").select("base_date")
                      .order("base_date", desc=True).limit(1).execute())
            latest = dres.data[0]["base_date"] if dres.data else None
            if latest:
                rows = _fetch_all_pages(
                    sb.table("market_data").select("stock_code,price,volume").eq("base_date", latest)
                )
                for r in rows:
                    c = (r.get("stock_code") or "").split(".")[0]
                    if not c or c in seen:
                        continue
                    if (r.get("price") or 0) * (r.get("volume") or 0) >= extra_turnover_min:
                        seen.add(c)
                        codes.append(c)
                        extra_n += 1
        except Exception as e:
            log.warning(f"[투자자수급] 거래대금 상위 종목 확장 실패 — 모니터링 종목만 수집: {e}")

    if not codes:
        log.info("[투자자수급] 대상 종목 없음 — 스킵")
        return 0, 0

    if extra_n:
        log.info(f"[투자자수급] 모니터링 {base_n} + 거래대금 상위 {extra_n} = {len(codes)}개 종목 "
                 f"외국인·기관 순매수 수집 시작")
    else:
        log.info(f"[투자자수급] {len(codes)}개 종목 외국인·기관 순매수 수집 시작")

    results, failed = [], 0
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(fetch_investor_one, c): c for c in codes}
        for fut in as_completed(futures):
            r = fut.result()
            if r and r.get('base_date'):
                results.append(r)
            else:
                failed += 1
            time.sleep(0.1)   # KIS rate limit 완화

    records = [{
        "stock_code":          r['code'],
        "base_date":           r['base_date'],
        "foreign_net_buy":     r['foreign'],
        "institution_net_buy": r['institution'],
    } for r in results]
    # 존재 행만 배치 upsert — KIS 반환 거래일에 해당 행이 없으면 스킵 (기존 update no-op과 동일)
    updated = batch_update_existing(sb, "market_data", records)

    log.info(f"[투자자수급] 완료: {updated}개 갱신 / 조회·미매칭 {failed}개")
    return updated, failed

def flow_of(row):
    """inquire-investor 행 → (외국인, 기관) 순매수 수량"""
    return safe_int(row.get('frgn_ntby_qty')), safe_int(row.get('orgn_ntby_qty'))


def fetch_investor_history(code):
    """단일 종목 inquire-investor 응답(최대 ~30거래일)을 {base_date:(foreign,institution)} 로 반환. (수급 백필용)"""
    return {d: flow_of(r) for d, r in fetch_investor_rows(code).items()}


def fetch_investor_rows(code):
    """단일 종목 inquire-investor 원자료(최대 ~30거래일) {base_date: 행}. 값 없는(빈) 행 제외.
    fetch_investor_one 과 같은 API, 전체 행 사용. 산 · 판 수량까지 필요할 때(그날 거래가 없던 투자자 가리기)."""
    try:
        data = kis_auth.call_api(
            tr_id="FHKST01010900",
            path="quotations/inquire-investor",
            code=code,
        )
    except Exception as e:
        log.debug(f"[수급백필] {code} 조회 실패: {e}")
        return {}
    if not data or not data.get('output'):
        return {}
    hist = {}
    for row in data['output']:
        bsop = (row.get('stck_bsop_date') or '').strip()
        if len(bsop) != 8:
            continue
        f = (str(row.get('frgn_ntby_qty') or '')).strip()
        o = (str(row.get('orgn_ntby_qty') or '')).strip()
        if f == '' and o == '':
            continue
        bd = f"{bsop[:4]}-{bsop[4:6]}-{bsop[6:8]}"
        hist[bd] = row
    return hist


def backfill_investor_trend(start_date, end_date=None, all_listed=False, max_workers=5):
    """과거 외국인·기관 순매수를 inquire-investor 30일치 응답으로 일괄 백필.
    [start_date, end_date] 범위 거래일만 market_data 갱신 (end_date None=상한없음).
    반환: (updated_rows, stocks_done)."""
    sb = get_supabase_client()
    filter_col, filter_val = ("active", True) if all_listed else ("is_monitored", True)
    raw = _fetch_all_pages(
        sb.table("companies").select("code").eq(filter_col, filter_val)
    )
    seen, codes = set(), []
    for r in raw:
        c = (r.get("code") or "").split(".")[0]
        if c and c not in seen:
            seen.add(c); codes.append(c)
    log.info(f"[수급백필] {len(codes)}개 종목 {start_date}~{end_date or 'inf'} 백필 시작")

    def _work(code):
        hist = fetch_investor_history(code)
        n = 0
        for bd, (f, i) in hist.items():
            if bd < start_date:
                continue
            if end_date and bd > end_date:
                continue
            try:
                res = sb.table("market_data").update({
                    "foreign_net_buy": f, "institution_net_buy": i,
                }).eq("stock_code", code).eq("base_date", bd).execute()
                if res.data:
                    n += 1
            except Exception as e:
                log.debug(f"[수급백필] {code} {bd} 실패: {e}")
        return n

    updated, done = 0, 0
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(_work, c): c for c in codes}
        for fut in as_completed(futs):
            updated += fut.result(); done += 1
            time.sleep(0.05)
    log.info(f"[수급백필] 완료: {updated}개 행 갱신 / {done}개 종목")
    return updated, done


# ══════════════════════════════════════════════════════════
# 90일 백필 (FHKST03010100 일별시세 + FHKST01010100 보완)
# ══════════════════════════════════════════════════════════

def backfill_market(days: int = 90, max_workers: int = 3,
                    from_date: str = None, to_date: str = None):
    """
    과거 N일치 market_data 백필
    Step1: FHKST03010100으로 종목별 일별 OHLCV + 기본 밸류 수집
    Step2: FHKST01010100(오늘)의 수급/52주/종목상태 등 오늘값을 전 날짜에 공통 적용

    from_date/to_date: 'YYYY-MM-DD' 형식으로 날짜 범위 지정 가능
    """
    import datetime

    if not SB_URL or not SB_SERVICE_KEY:
        log.error("[백필] 환경변수 없음")
        return

    sb_client = get_supabase_client()
    if not kis_auth.get_token():   # 대량 작업 전 fast-fail (호출은 kis_get이 처리)
        log.error("[백필] 토큰 없음")
        return

    # 수집 대상: 전체 상장사 (active=True)
    all_res = _fetch_all_pages(sb_client.table('companies').select('code,name').eq('active', True))
    targets = [{'code': r['code'].split('.')[0], 'name': r['name']}
               for r in all_res if r.get('code')]

    if from_date and to_date:
        log.info(f"[백필] 대상: {len(targets)}개 종목, {from_date} ~ {to_date}")
        date_from = from_date.replace('-', '')
        date_to   = to_date.replace('-', '')
    else:
        log.info(f"[백필] 대상: {len(targets)}개 종목 (전체 상장사), {days}일치")
        end_dt   = datetime.date.today()
        start_dt = end_dt - datetime.timedelta(days=days + 30)  # 여유있게
        date_from = start_dt.strftime('%Y%m%d')
        date_to   = end_dt.strftime('%Y%m%d')

    # Step1: 종목별 일별 시세 수집
    def fetch_daily(t):
        code, name = t['code'], t['name']
        params = {
            'FID_COND_MRKT_DIV_CODE': 'J',
            'FID_INPUT_ISCD':         code,
            'FID_INPUT_DATE_1':       date_from,
            'FID_INPUT_DATE_2':       date_to,
            'FID_PERIOD_DIV_CODE':    'D',
            'FID_ORG_ADJ_PRC':        '1',  # 원주가 — market_data 원주가 관행 통일(일일·stock_api·backfill_market_90d)
        }
        try:
            data = kis_auth.kis_get('FHKST03010100',
                                    'quotations/inquire-daily-itemchartprice',
                                    params, custtype='P')
            if not data or data.get('rt_cd') != '0':
                return code, name, []

            output2 = data.get('output2', []) or []

            rows = []
            for r in output2:
                d = r.get('stck_bsop_date', '')
                if not d or len(d) != 8:
                    continue
                base_date = f"{d[:4]}-{d[4:6]}-{d[6:]}"
                price = safe_int(r.get('stck_clpr'), zero_as_none=True)
                if not price:
                    continue

                rows.append({
                    'stock_code':    code,
                    'corp_name':     name,
                    'base_date':     base_date,
                    # 시세
                    'price':         price,
                    'high_price':    safe_int(r.get('stck_hgpr'),   zero_as_none=True),
                    'low_price':     safe_int(r.get('stck_lwpr'),   zero_as_none=True),
                    'volume':        safe_int(r.get('acml_vol'),    zero_as_none=True),
                    'trading_value': safe_int(r.get('acml_tr_pbmn'),zero_as_none=True),
                    'vol_turnover':  safe_float(r.get('vol_tnrt'),  zero_as_none=True),
                    # 밸류 (output2에도 포함)
                    'market_cap':    safe_int(r.get('hts_avls'),    zero_as_none=True),
                    'per':           safe_float(r.get('per'),        zero_as_none=True),
                    'eps':           safe_float(r.get('eps'),        zero_as_none=True),
                    'pbr':           safe_float(r.get('pbr'),        zero_as_none=True),
                    'loan_balance_rate': safe_float(r.get('itewhol_loan_rmnd_ratem'), zero_as_none=True),
                    'listing_shares':safe_int(r.get('lstn_stcn'),   zero_as_none=True),
                })

            # 시총 단위 변환
            for row in rows:
                if row.get('market_cap'):
                    row['market_cap'] = row['market_cap'] * 100_000_000

            return code, name, rows
        except Exception as e:
            log.error(f"[백필] {name}({code}) 오류: {e}")
            return code, name, []

    all_rows = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(fetch_daily, t): t for t in targets}
        for i, fut in enumerate(as_completed(futures), 1):
            code, name, rows = fut.result()
            log.info(f"[백필] [{i}/{len(targets)}] {name}: {len(rows)}일치")
            all_rows.extend(rows)
            time.sleep(0.3)

    if not all_rows:
        log.warning("[백필] 수집 데이터 없음")
        return

    # Step2: 오늘 FHKST01010100 값으로 수급/52주/종목상태 보완
    # → 모니터링 종목만 (전체 상장사 수천 종목 API 호출 방지)
    log.info("[백필] Step2: 모니터링 종목만 수급/52주/종목상태 보완")
    mon_res2 = sb_client.table('companies')         .select('code,name').eq('is_monitored', True).execute()
    mon_targets = [{'code': r['code'].split('.')[0], 'name': r['name']}
                   for r in (mon_res2.data or []) if r.get('code')]
    supplement = {}  # code → 오늘 row
    for t in mon_targets:
        today_row = collect_market_one(t['code'], t['name'])
        if today_row:
            supplement[t['code']] = today_row
        time.sleep(0.2)

    SUPPLEMENT_FIELDS = [
        'market', 'price_change_sign',
        'foreign_hold_rate', 'foreign_hold_qty', 'foreign_net_buy',
        'program_net_buy', 'short_sell_qty',
        'w52_high', 'w52_low', 'w52_high_date', 'w52_low_date',
        'market_warn_code',
        'manage_issue_code', 'is_short_over', 'is_liquidation',
        'hgpr_cls_code', 'hgpr_cls', 'fiscal_month',
        'bps',
    ]
    for row in all_rows:
        sup = supplement.get(row['stock_code'], {})
        for field in SUPPLEMENT_FIELDS:
            if field in sup and row.get(field) is None:
                row[field] = sup[field]

    # Step3: price_change_rate 계산 (백필 API는 전일대비율 미제공)
    # 종목별로 날짜 정렬 후 연속 price 값으로 계산
    log.info("[백필] Step3: price_change_rate 계산")
    from collections import defaultdict
    stock_rows = defaultdict(list)
    for row in all_rows:
        stock_rows[row['stock_code']].append(row)

    calc_count = 0
    for code, rows in stock_rows.items():
        rows.sort(key=lambda r: r['base_date'])
        for i, row in enumerate(rows):
            if row.get('price_change_rate') is not None:
                continue  # 이미 값 있으면 스킵
            if i == 0:
                continue  # 첫 행은 전일 없음
            prev_price = rows[i - 1].get('price')
            cur_price  = row.get('price')
            if prev_price and cur_price and prev_price > 0:
                row['price_change_rate'] = round((cur_price - prev_price) / prev_price * 100, 2)
                calc_count += 1
    log.info(f"[백필] price_change_rate 계산 완료: {calc_count}건")

    # DB upsert
    log.info(f"[백필] DB upsert 시작: {len(all_rows)}건")
    upserted = batch_upsert(sb_client, 'market_data', all_rows, 'stock_code,base_date', chunk=100)

    log.info(f"[백필] 완료: {upserted}/{len(all_rows)}건 저장")
    return upserted


if __name__ == '__main__':
    # 직접 실행:
    #   python3 collect_market.py --backfill 90
    #   python3 collect_market.py --from 2026-06-09 --to 2026-06-12
    import argparse, sys
    parser = argparse.ArgumentParser()
    parser.add_argument('--backfill', type=int, default=0)
    parser.add_argument('--from', dest='from_date', default=None)
    parser.add_argument('--to',   dest='to_date',   default=None)
    args, _ = parser.parse_known_args()
    if args.from_date and args.to_date:
        backfill_market(from_date=args.from_date, to_date=args.to_date)
    elif args.backfill:
        backfill_market(days=args.backfill)


# ══════════════════════════════════════════════════════════
# 증권사 투자의견 수집 (FHKST663300C0)
# ══════════════════════════════════════════════════════════

def fetch_analyst_opinions(stock_code: str, corp_name: str,
                           from_date: str = None, to_date: str = None) -> list[dict]:
    """
    종목별 증권사 투자의견 조회
    from_date/to_date: 'YYYYMMDD' 형식, 기본값 오늘
    """
    today = date.today().strftime('%Y%m%d')
    from_date = from_date or today
    to_date   = to_date   or today

    params = {
        'FID_COND_MRKT_DIV_CODE': 'J',
        'FID_COND_SCR_DIV_CODE':  '16633',
        'FID_INPUT_ISCD':         stock_code,
        'FID_INPUT_DATE_1':       from_date,
        'FID_INPUT_DATE_2':       to_date,
    }
    data = kis_auth.kis_get('FHKST663300C0', 'quotations/invest-opinion',
                            params, custtype='P')
    if not data:
        return []
    if data.get('rt_cd') != '0':
        logging.warning(f"[투자의견] {corp_name}({stock_code}) API 오류: {data.get('msg1')}")
        return []

    try:
        result = []
        for row in (data.get('output') or []):
            d = row.get('stck_bsop_date', '')
            if not d:
                continue
            opinion_date = f"{d[:4]}-{d[4:6]}-{d[6:]}"
            tp = row.get('hts_goal_prc', '0').strip()
            gr = row.get('dprt', '').strip()
            result.append({
                'stock_code':        stock_code,
                'corp_name':         corp_name,
                'opinion_date':      opinion_date,
                'firm_name':         row.get('mbcr_name', '').strip(),
                'opinion':           row.get('invt_opnn', '').strip(),
                'opinion_code':      row.get('invt_opnn_cls_code', '').strip(),
                'prev_opinion':      row.get('rgbf_invt_opnn', '').strip(),
                'prev_opinion_code': row.get('rgbf_invt_opnn_cls_code', '').strip(),
                'target_price':      int(tp) if tp.lstrip('-').isdigit() else None,
                'gap_rate':          float(gr) if gr else None,
            })
        return result

    except Exception as e:
        logging.error(f"[투자의견] {corp_name}({stock_code}) 오류: {e}")
        return []


def collect_analyst_opinions(from_date: str = None, to_date: str = None) -> int:
    """
    모니터링 종목 전체 투자의견 수집 후 DB 저장
    기본값: 오늘 하루치
    """
    if not SB_URL or not SB_SERVICE_KEY:
        logging.error("[투자의견] 환경변수 없음")
        return 0

    sb_client = get_supabase_client()
    today = date.today().strftime('%Y%m%d')
    # report is not published daily -> 30d rolling window (upsert key dedupes)
    from_date = from_date or (date.today() - timedelta(days=30)).strftime('%Y%m%d')
    to_date   = to_date   or today

    # 모니터링 종목 조회
    res = sb_client.table('companies') \
        .select('code,name').eq('is_monitored', True).execute()
    targets = [{'code': r['code'].split('.')[0], 'name': r['name']}
               for r in (res.data or []) if r.get('code')]

    logging.info(f"[투자의견] {len(targets)}개 종목 수집 시작 ({from_date}~{to_date})")

    all_rows = []
    for t in targets:
        rows = fetch_analyst_opinions(t['code'], t['name'], from_date, to_date)
        all_rows.extend(rows)
        time.sleep(0.2)

    if not all_rows:
        logging.info("[투자의견] 수집 데이터 없음")
        return 0

    # upsert (중복 방지)
    saved = batch_upsert(sb_client, 'analyst_opinions', all_rows, 'stock_code,opinion_date,firm_name', chunk=50)

    logging.info(f"[투자의견] {saved}/{len(all_rows)}건 저장 완료")

    # 새 의견 감지 (오늘 날짜 데이터 중 신규 목표가 변경 건)
    if from_date == today:
        changed = [r for r in all_rows
                   if r.get('target_price') and r.get('target_price') != r.get('base_price')
                   and r.get('opinion_code') in ('1','2')]
        if changed:
            logging.info(f"[투자의견] 오늘 매수의견 {len(changed)}건 감지")
            for r in changed[:5]:
                logging.info(f"  {r['corp_name']} | {r['firm_name']} | {r['opinion']} | 목표가:{r['target_price']:,}원 | 괴리율:{r['gap_rate']}%")

    return saved
