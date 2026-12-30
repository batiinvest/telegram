"""한국 상장 ETF 상대강도 순위 둘 → market_snapshot(kind='kr_etf_ranks')

[원본] 태린이아빠 코랩 코드 둘. '한국 ETF' 화면(collect_kr_etf_rs.py)의 업종 ETF 42개와는 목록도 식도 다르다.
  ① over '해외 etf(한국상장) 활용한 상대강도 추출(야후용)' — 해외에 투자하는 ETF 38개.
     63 · 126 · 252일 창마다 일간 수익률의 평균 ÷ 표준편차를 구해 셋을 평균, 최근 10거래일 각각의 상위 15.
     야후 1년치(배당 반영 종가)만 받으므로 252일 창은 사실상 '받은 기간 전부'다. 한 ETF라도 빈 날이 있으면 그날을 모두 뺀다.
  ② all  '일반 변동성조정 모멘텀 — 상대강도 코드(etf)' + 짝 엑셀 '상대강도(etf).xlsx'의 ETF 99개.
     200일 창의 누적수익 ÷ 일간 표준편차로 전부 줄 세운다. 최근 10거래일.
     엑셀의 101개 가운데 없어진 TIGER 방송통신(098560) · KOSEF Fn유전자혁신기술(460280)은 뺐다. 이름이 바뀐 것은 지금 이름으로 적는다.
[원본과 다른 점] ②의 종가는 원본이 유료 단말 엑셀, 여기는 야후 배당 반영 종가다(식은 원본 엑셀로 돌려 순위가 모두 같음).
[저장] 하루 한 줄, 지난 줄은 10일만. 평일 16:50 · 19:20(collect_kr_etf_rs 다음).

실행: python3 collect_kr_etf_ranks.py [--dry]
"""
import sys
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND, KEEP_DAYS = 'market_snapshot', 'kr_etf_ranks', 10
LAST_DAYS, TOP_OVER, ALL_DAYS = 10, 15, 200
OVER = {
    '371160': 'TIGER 차이나항셍테크', '371460': 'TIGER 차이나전기차SOLACTIVE', '442320': 'RISE 글로벌원자력', '481180': 'SOL 미국AI소프트웨어', '418670': 'TIGER 글로벌사이버보안INDXX',
    '371450': 'TIGER 글로벌클라우드컴퓨팅INDXX', '396520': 'TIGER 차이나반도체FACTSET', '478150': 'TIMEFOLIO 글로벌우주테크&방산액티브', '276000': 'TIGER 글로벌자원생산기업(합성 H)',
    '414270': 'ACE 글로벌자율주행액티브', '437370': 'RISE 글로벌농업경제', '487230': 'KODEX 미국AI전력핵심인프라', '453640': 'KODEX 미국S&P500헬스케어', '314250': 'KODEX 미국빅테크10(H)',
    '440910': 'WON 미국우주항공방산', '269420': 'KODEX S&P글로벌인프라(합성)', '460660': 'RISE 미국S&P배당킹', '483030': 'KIWOOM 미국블록버스터바이오테크의약품+',
    '488480': 'RISE 일본섹터TOP4Plus', '280930': 'KODEX 미국러셀2000(H)', '453630': 'KODEX 미국S&P500필수소비재', '480310': 'TIGER 글로벌온디바이스AI',
    '133690': 'TIGER 미국나스닥100', '476690': 'TIGER 글로벌비만치료제TOP2Plus', '396510': 'TIGER 차이나클린에너지SOLACTIVE', '469160': 'ACE 일본반도체',
    '474800': 'KIWOOM 미국원유에너지기업', '429000': 'TIGER 미국S&P500배당귀족', '473460': 'KODEX 미국서학개미', '489250': 'KODEX 미국배당다우존스',
    '415920': 'PLUS 글로벌희토류&전략자원생산기업', '390400': 'KODEX 미국스마트모빌리티S&P', '453950': 'TIGER TSMC파운드리밸류체인', '442580': 'PLUS 글로벌HBM반도체',
    '465580': 'ACE 미국빅테크TOP7 Plus', '390390': 'KODEX 미국반도체MV', '391600': 'ACE 미국친환경그린테마INDXX', '417450': 'RISE 글로벌수소경제',
}
ALL = {
    '305720': 'KODEX 2차전지산업', '364980': 'TIGER 2차전지TOP10', '449450': 'PLUS K방산', '305540': 'TIGER 2차전지테마', '228790': 'TIGER 화장품',
    '091160': 'KODEX 반도체', '411060': 'ACE KRX금현물', '396500': 'TIGER 반도체TOP10', '139250': 'TIGER 200 에너지화학', '143860': 'TIGER 헬스케어',
    '161510': 'PLUS 고배당주', '364970': 'TIGER 바이오TOP10', '461950': 'KODEX 2차전지핵심소재10', '091180': 'KODEX 자동차', '455860': 'SOL 2차전지소부장Fn',
    '244580': 'KODEX 바이오', '455850': 'SOL AI반도체소부장', '139230': 'TIGER 200 중공업', '132030': 'KODEX 골드선물(H)', '434730': 'HANARO 원자력iSelect',
    '441800': 'TIME Korea플러스배당액티브', '454320': 'HANARO CAPEX설비투자iSelect', '441540': 'HANARO Fn조선해운', '139260': 'TIGER 200 IT',
    '395290': 'HANARO Fn K-POP&미디어', '228810': 'TIGER 미디어컨텐츠', '414270': 'ACE 글로벌자율주행액티브', '388420': 'RISE 비메모리반도체액티브', '261070': 'TIGER 코스닥150바이오테크',
    '395160': 'KODEX AI반도체TOP2플러스', '266420': 'KODEX 헬스케어', '395270': 'HANARO Fn K-반도체', '138540': 'TIGER 현대차그룹플러스', '445290': 'KODEX 로봇액티브',
    '319640': 'TIGER 골드선물(H)', '140700': 'KODEX 보험', '364960': 'TIGER BBIG', '157490': 'TIGER 소프트웨어', '266160': 'RISE 고배당',
    '376410': 'TIGER 탄소효율그린뉴딜', '277630': 'TIGER 코스피', '102970': 'KODEX 증권', '227540': 'TIGER 200 헬스케어', '445150': 'KODEX 친환경조선해운액티브',
    '139220': 'TIGER 200 건설', '279530': 'KODEX 고배당주', '140710': 'KODEX 운송', '266360': 'KODEX K콘텐츠', '364990': 'TIGER 게임TOP10',
    '117460': 'KODEX 에너지화학', '102960': 'KODEX 기계장비', '211560': 'TIGER 배당성장', '401470': 'KODEX 메타버스액티브', '226980': 'KODEX 200 중소형',
    '213610': 'KODEX 삼성그룹밸류', '117700': 'KODEX 건설', '300950': 'KODEX 게임산업', '438900': 'HANARO Fn K-푸드', '210780': 'TIGER 코스피고배당',
    '385510': 'KODEX 신재생에너지액티브', '160580': 'TIGER 구리실물', '401170': 'RISE 메타버스', '367770': 'RISE 수소경제테마', '400970': 'TIGER Fn메타버스',
    '325020': 'KODEX 배당가치', '433500': 'ACE 원자력TOP10', '138520': 'TIGER 삼성그룹', '326240': 'RISE IT플러스', '385600': 'ACE 2차전지&친환경차액티브',
    '117680': 'KODEX 철강', '315960': 'RISE 대형고배당10TR', '446700': 'RISE 배터리 리사이클링', '377990': 'TIGER Fn신재생에너지', '266410': 'KODEX 필수소비재',
    '104530': 'KIWOOM 코리아고배당', '300610': 'TIGER K게임', '395150': 'KODEX 웹툰&드라마', '300640': 'RISE 게임테마', '139240': 'TIGER 200 철강소재',
    '157500': 'TIGER 증권', '139270': 'TIGER 200 금융', '359210': 'KODEX 코스피TR', '367740': 'HANARO Fn5G산업', '429740': 'PLUS K리츠', '139280': 'TIGER 경기방어',
    '227550': 'TIGER 200 산업재', '211900': 'KODEX 코리아배당성장', '395280': 'HANARO Fn K-게임', '367760': 'RISE 네트워크인프라', '410870': 'TIME K컬처액티브',
    '322400': 'HANARO e커머스', '307520': 'TIGER 지주회사', '385520': 'KODEX 자율주행액티브', '307510': 'TIGER 의료기기',
    '457990': 'PLUS 태양광&ESS', '404120': 'TIME K신재생에너지액티브', '244670': 'KODEX 밸류Plus', '147970': 'TIGER 모멘텀', '407300': 'HANARO Fn골프테마',
}


def rank_over(data, last=LAST_DAYS, top=TOP_OVER) -> dict:
    """원본 calculate_risk_adjusted_momentum — {날짜: 코드 순위}."""
    out = {}
    for i in range(len(data) - min(last, len(data)), len(data)):
        s = 0
        for w in (63, 126, 252):
            r = data.iloc[max(0, i - w + 1):i + 1].pct_change(fill_method=None).dropna()
            s = s + r.mean() / r.std()
        out[data.index[i]] = (s / 3).nlargest(top).index.tolist()
    return out


def rank_all(data, last=LAST_DAYS, days=ALL_DAYS) -> dict:
    """원본 calculate_relative_strength_200_days_ranked — {날짜: 코드 순위}. 원본의 pct_change는 빈 칸을 앞 값으로 잇는다."""
    out = {}
    for i in range(len(data) - min(last, len(data)), len(data)):
        r = data.iloc[max(0, i - days + 1):i + 1].ffill().pct_change(fill_method=None).dropna()
        s = ((1 + r).prod() - 1) / r.std()
        out[data.index[i]] = s.rank(ascending=False, method='min').sort_values().index.tolist()
    return out


def fetch(codes, now_utc=None):
    """야후 1년치 배당 반영 종가(날짜 × 코드). 장 마감(15:45) 전이면 오늘 봉은 버린다."""
    import pandas as pd
    import yfinance as yf

    raw = yf.download([f'{c}.KS' for c in codes], period='1y', auto_adjust=True, progress=False, threads=False)
    if raw is None or raw.empty:
        raise RuntimeError('야후 일봉을 받지 못했습니다')
    px = raw['Close'].rename(columns=lambda c: c.split('.')[0]).sort_index()
    px.index = pd.DatetimeIndex(px.index).tz_localize(None).normalize()
    kst = (now_utc or datetime.now(timezone.utc)) + timedelta(hours=9)
    if px.index[-1].date() == kst.date() and (kst.hour, kst.minute) < (15, 45):
        px = px.iloc[:-1]
    return px[px.notna().mean(axis=1) >= .5]


def compute(px) -> dict:
    """OVER · ALL 순위. 시세가 없거나 일주일 넘게 멈춘 ETF는 빼고 적어 둔다."""
    asof, miss = px.index[-1], []

    def pick(codes):
        ok = [c for c in codes if c in px.columns and px[c].last_valid_index() is not None and (asof - px[c].last_valid_index()).days <= 7]
        miss.extend(c for c in codes if c not in ok)
        return px[ok]

    pack = lambda r: {'dates': [d.date().isoformat() for d in r], 'ranks': list(r.values())}
    out = {'over': pack(rank_over(pick(OVER))), 'all': pack(rank_all(pick(ALL)))}
    return {'asof': asof.date().isoformat(), **out, 'names': {**ALL, **OVER}, 'n': [len(OVER), len(ALL)], 'missing': sorted(set(miss))}


def run(dry: bool = False) -> dict:
    p = compute(fetch(sorted({*OVER, *ALL})))
    if len(p['missing']) > 20:
        raise RuntimeError(f"야후 시세가 없는 ETF가 {len(p['missing'])}개입니다")
    if not dry:
        sb = get_supabase_client()
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': p['asof'], 'payload': p, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (datetime.fromisoformat(p['asof']) - timedelta(days=KEEP_DAYS)).date().isoformat())
    log.info(f"[ETF 순위] {p['asof']} 해외 {len(OVER)} · 전체 {len(ALL)}개 · 시세 없음 {p['missing']}")
    return {'date': p['asof'], 'payload': p}


if __name__ == '__main__':
    r = run('--dry' in sys.argv)['payload']
    print(r['asof'], r['missing'], *([r['names'][c] for c in r[k]['ranks'][-1][:8]] for k in ('over', 'all')), sep='\n')
