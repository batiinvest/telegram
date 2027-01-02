"""미국 52주 신고가 종목 — 업종별 목록과 한국어 사업 내용 → market_snapshot(kind='us_high')

[원본] 태린이아빠 코랩 코드 'S&P500 52주 신고가 업종별' · '나스닥100 52주 신고가 업종별'.
  오늘 종가가 최근 1년 최고와 같은 종목을 야후의 업종(sector)으로 묶고, 야후 사업 소개(longBusinessSummary)를 한국어로 옮겨 보인다.
  S&P500은 배당을 반영하지 않은 종가, 나스닥100은 반영한 종가로 본다 — 원본 두 코드가 서로 다르다. 명단은 원본처럼 한국경제 페이지에서 뽑는다(hankyung_list).
  '미국 가격 압력' 표의 신고가 표시(us_flow)는 위키백과 구성종목으로 따로 본다.
[원본과 다른 점] 번역은 원본이 구글 번역(googletrans), 여기는 Gemini다. 요약하지 않고 전문을 옮긴다. 번역이 안 된 날은 영어 그대로 보인다.
[저장] us_high 하루 한 줄(지난 줄은 5일만), lists = 그날 뽑은 명단. us_profile = 받아 둔 업종 · 소개 · 번역(PROFILE_DAY 한 줄에 쌓고, 1년 지난 것은 다시 받는다).

실행: python3 collect_us_high.py [--dry]     (따로 돌리면 시세를 새로 받는다, 약 1분 30초)
"""
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'us_high', 5
PROFILE, PROFILE_DAY, PROFILE_LIFE = 'us_profile', '2026-01-01', 365
LIMIT, BATCH = 60, 8                                            # 한 번에 새로 받을 종목, 번역 한 번에 묶는 종목
PROMPT = ('다음은 미국 상장사의 사업 소개입니다. 종목마다 요약하지 말고 전문을 자연스러운 한국어로 옮겨 주세요. '
          '회사 이름과 제품 이름은 영문 그대로 두고, 원문에 없는 말은 더하지 마세요. '
          '답은 {"티커": "번역문"} 모양의 JSON 하나만 주세요.\n\n')


def fetch_info(tickers) -> dict:
    """{티커: [업종, 영어 소개, 영문 이름]} — 잇달아 다섯 번 실패하면 멈춘다."""
    import yfinance as yf

    out, fails = {}, 0
    for t in tickers:
        try:
            i = yf.Ticker(t).get_info() or {}
            if not i.get('quoteType'):
                raise ValueError('빈 응답')
            out[t], fails = [i.get('sector') or '', (i.get('longBusinessSummary') or '').strip(), i.get('longName') or i.get('shortName') or ''], 0
        except Exception as e:
            fails += 1
            log.debug(f'[미국신고가] {t} 회사 정보를 받지 못함: {e}')
            if fails >= 5:
                log.warning(f'[미국신고가] 회사 정보가 잇달아 막혀 멈춤 — {e}')
                break
        time.sleep(.3)
    return out


def translate(texts: dict) -> dict:
    """{티커: 영어} → {티커: 한국어}. 못 옮긴 종목은 빠진다."""
    import ai_analyst

    out, keys = {}, [t for t in texts if texts[t]]
    for i in range(0, len(keys), BATCH):
        part = keys[i:i + BATCH]
        try:
            r = ai_analyst.client.models.generate_content(model=ai_analyst.AI_MODEL_ID, contents=PROMPT + json.dumps({t: texts[t] for t in part}, ensure_ascii=False))
            got = json.loads(re.search(r'\{.*\}', r.text or '', re.S).group(0))
            out.update({t: got[t].strip() for t in part if isinstance(got.get(t), str) and re.search('[가-힣]', got[t])})
        except Exception as e:
            log.warning(f'[미국신고가] 번역 실패({", ".join(part)}): {type(e).__name__} {str(e)[:120]}')
        time.sleep(1)
    return out


def refresh(cache: dict, tickers, today) -> dict:
    """cache = {티커: [업종, 영어, 한국어 또는 '', 받은 날, 영문 이름(없을 수 있음)]} — 없거나 오래된 것을 받고, 번역이 빈 것을 채운다."""
    old = (today - timedelta(days=PROFILE_LIFE)).isoformat()
    out = dict(cache)
    for t, (sec, en, name) in fetch_info([t for t in tickers if t not in out or out[t][3] < old][:LIMIT]).items():
        same = t in out and out[t][1] == en
        out[t] = [sec, en, out[t][2] if same else '', today.isoformat(), name]
    for t, ko in translate({t: out[t][1] for t in tickers if t in out and out[t][1] and not out[t][2]}).items():
        out[t][2] = ko
    return out


def highs(close, tickers) -> list:
    """close: 날짜 × 티커 → 마지막 값이 최근 1년 최고와 같은 티커(명단 차례 그대로)."""
    import numpy as np
    import pandas as pd

    out = []
    for t in tickers:
        s = close[t].dropna() if t in close.columns else []
        if len(s) and np.isclose(s.iloc[-1], s[s.index > s.index[-1] - pd.DateOffset(years=1)].max()):
            out.append(t)
    return out


def build(asof: str, sp: list, nd: list, names: dict, prof: dict) -> dict:
    """업종 이름 순(원본 groupby), 업종 안은 명단 차례. names = {티커: [한글 이름, 영문 이름]} — 모르면 야후 이름."""
    def group(ts):
        by = {}
        for t in ts:
            by.setdefault((prof.get(t) or [''])[0] or 'No sector information', []).append(t)
        return [[s, by[s]] for s in sorted(by)]

    info = {}
    for t in [*sp, *nd]:
        p = [*(prof.get(t) or []), '', '', '', '', '']
        ko, en = names.get(t) or ['', p[4]]
        info[t] = [ko or en or t, en or t, p[2] or p[1]]
    return {'asof': asof, 'sp': group(sp), 'nd': group(nd), 'info': info}


def run(px: dict = None, universe: list = None, lists: dict = None, dry: bool = False) -> dict:
    """px · universe: collect_us_flow.run이 돌려준 것, lists: hankyung_list.load의 결과. 없으면 새로 받는다."""
    import collect_us_flow
    import hankyung_list

    sb = get_supabase_client()
    if px is None or not universe:
        universe = collect_us_flow._last(sb).get('uni') or collect_us_flow.fetch_universe()
        px = collect_us_flow.fetch_prices([u[0] for u in universe])
    lists = lists or hankyung_list.load(sb, px)
    asof = px['Close'].index[-1].date().isoformat()
    sp, nd = highs(lists['px']['Close'], [t for t in lists['sp'] if len(t) <= 6]), highs(lists['px']['Adj'], [t for t in lists['nd'] if len(t) <= 6])
    last = sb.table(TABLE).select('payload').eq('kind', PROFILE).eq('base_date', PROFILE_DAY).limit(1).execute().data
    cache = last[0]['payload'] if last else {}
    prof = refresh(cache, list(dict.fromkeys(sp + nd)), datetime.now(timezone.utc).date())
    p = {**build(asof, sp, nd, {u[0]: [u[1], u[2]] for u in universe}, prof), 'n': [len(lists['sp']), len(lists['nd'])], 'lists': lists['raw']}
    if not dry:
        now = datetime.now(timezone.utc).isoformat()
        if prof != cache:
            sb.table(TABLE).upsert({'kind': PROFILE, 'base_date': PROFILE_DAY, 'payload': prof, 'updated_at': now}, on_conflict='kind,base_date', returning='minimal').execute()
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': asof, 'payload': p, 'updated_at': now}, on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (datetime.fromisoformat(asof) - timedelta(days=KEEP_DAYS)).date().isoformat())
    log.info(f"[미국신고가] {asof} S&P500 {len(sp)}/{p['n'][0]} · 나스닥100 {len(nd)}/{p['n'][1]}종목 · 소개 {sum(bool(i[2]) for i in p['info'].values())}/{len(p['info'])}")
    return {'date': asof, 'payload': p}


if __name__ == '__main__':
    r = run(dry='--dry' in sys.argv)['payload']
    print(r['asof'], r['sp'], r['nd'], sep='\n')
