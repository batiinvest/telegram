# -*- coding: utf-8 -*-
"""
db_trim.py — DB 용량 자동 정리 (매일 04:10, run_all → jobs_collect.job_db_trim)
──────────────────────────────────────────────────────────────────────────────
Supabase 무료 한도는 500MB다. 2026-12-28에 한도를 넘겨 손으로 비웠고(351MB), 그대로 두면 한 달에 약 45MB씩
다시 쌓여 같은 기준으로 날마다 정리한다(사용자 결정 2026-12-29). 따로 백업하지 않는다.

  ① market_data의 판정값 두 칸(lead_flags · flow_gauge) — 최근 10거래일만. 줄은 지우지 않고 두 칸만 비운다.
     한 줄 크기의 약 65%인데, 앱(_loadFlowVerdicts)과 서버(collect_leading)는 판정일 하루만 읽는다.
     ⚠️ 지난 날의 판정값을 읽는 기능을 새로 만들려면 LEAD_KEEP_DAYS부터 늘릴 것.
  ② notice_history(발송 기록) — 30일. 서버는 최근 이틀, 앱은 최근 20건만 읽는다.
  ③ daily_news(보낸 뉴스) — 60일.

시세 · 수급 등 market_data의 줄 자체는 토요일 00:30 job_cleanup_market_data가 120일로 관리한다(여기서 안 건드림).

[하루씩 하는 까닭] market_data에는 날짜만으로 찾는 색인이 없어 '비울 것이 있나'를 표 전체에서 찾으면 14초가 걸리고
(하루만 보면 0.2초), 한꺼번에 수만 줄을 고치면 DB 전체가 1~2분 느려진다(12-28 실측).
"""
import logging
import time
from datetime import date, datetime, timedelta, timezone

log = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
LEAD_KEEP_DAYS = 10       # 판정값을 남길 거래일 수
LEAD_SWEEP_DAYS = 15      # 그 앞으로 며칠(거래일)을 살피나 — 봇이 며칠 쉬어도 따라잡게
NOTICE_KEEP_DAYS = 30     # 달력일
NEWS_KEEP_DAYS = 60       # 달력일
MAX_WINDOWS = 40          # 한 번에 지울 날 수 상한 — 나머지는 다음 날
PAUSE_SEC = 0.5           # 문장 사이 쉼

# 거래일 달력 — 거래정지로 한 종목이 빠져도 되게 셋을 합친다
CALENDAR_CODES = ('005930', '000660', '035420')
HAS_LEAD = 'lead_flags.not.is.null,flow_gauge.not.is.null'


def trading_days(sb, n: int) -> list:
    """market_data에 있는 최근 거래일 n개 — 최근부터."""
    days = set()
    for code in CALENDAR_CODES:
        rows = (sb.table('market_data').select('base_date').eq('stock_code', code)
                .order('base_date', desc=True).limit(n).execute().data or [])
        days |= {r['base_date'] for r in rows}
    return sorted(days, reverse=True)[:n]


def trim_lead(sb) -> int:
    """최근 LEAD_KEEP_DAYS 거래일보다 앞선 날의 판정값 두 칸을 비운다 → 비운 줄 수."""
    days = trading_days(sb, LEAD_KEEP_DAYS + LEAD_SWEEP_DAYS)
    if len(days) < LEAD_KEEP_DAYS:
        raise RuntimeError(f'거래일을 {len(days)}일밖에 못 찾아 판정값을 비우지 않음')
    done = 0
    for d in days[LEAD_KEEP_DAYS:]:
        res = (sb.table('market_data')
               .update({'lead_flags': None, 'flow_gauge': None}, count='exact', returning='minimal')
               .eq('base_date', d).or_(HAS_LEAD).execute())
        done += res.count or 0
        time.sleep(PAUSE_SEC)
    return done


def _trim_rows(sb, table: str, col: str, cutoff: date, bound) -> int:
    """col이 cutoff보다 앞선 줄을 오래된 날부터 하루씩 지운다 → 지운 줄 수. bound(날짜) = 그 칸과 견줄 값."""
    done = 0
    for _ in range(MAX_WINDOWS):
        first = (sb.table(table).select(col).lt(col, bound(cutoff)).order(col).limit(1).execute().data or [])
        if not first:
            break
        d = _kst_date(first[0][col])
        end = min(d + timedelta(days=1), cutoff)
        res = (sb.table(table).delete(count='exact', returning='minimal')
               .gte(col, bound(d)).lt(col, bound(end)).execute())
        if not res.count:      # 있다고 나온 줄이 안 지워짐 — 같은 날을 되풀이하지 않고 알린다
            raise RuntimeError(f'{table} {d} 줄이 지워지지 않음')
        done += res.count
        time.sleep(PAUSE_SEC)
    return done


def _kst_date(v: str) -> date:
    """'2026-10-29' 또는 '2026-11-27T15:12:40.07+00:00'(UTC) → 한국 날짜."""
    if len(v) == 10:
        return date.fromisoformat(v)
    # 소수 초 자릿수가 줄마다 달라 파이썬 3.10의 fromisoformat이 못 읽는다 → 초까지만. DB는 UTC로 준다
    return datetime.fromisoformat(v[:19]).replace(tzinfo=timezone.utc).astimezone(KST).date()


def _kst_midnight(d: date) -> str:
    return f'{d.isoformat()}T00:00:00+09:00'


def run(sb, today: date = None) -> dict:
    """세 가지를 차례로 정리 → {'lead', 'notice', 'news', 'errors'}. 하나가 실패해도 나머지는 한다."""
    today = today or datetime.now(KST).date()
    steps = {
        'lead': lambda: trim_lead(sb),
        'notice': lambda: _trim_rows(sb, 'notice_history', 'created_at',
                                     today - timedelta(days=NOTICE_KEEP_DAYS), _kst_midnight),
        'news': lambda: _trim_rows(sb, 'daily_news', 'base_date',
                                   today - timedelta(days=NEWS_KEEP_DAYS), date.isoformat),
    }
    out = {'errors': []}
    for name, step in steps.items():
        try:
            out[name] = step()
        except Exception as e:
            out[name] = None
            out['errors'].append(f'{name}: {e}')
            log.error(f'[DB정리] {name} 실패 — 다음 날 이어서 정리: {e}')
    log.info(f"[DB정리] 판정값 비움 {out['lead']}줄 · 발송 기록 삭제 {out['notice']}건 · 뉴스 삭제 {out['news']}건")
    return out
