"""KIS 종목 마스터 — 코스피 · 코스닥 전 종목의 이름 · 증권그룹 · 지수 편입 · 상장주식수.

KRX 정보데이터시스템이 회원 정보를 없애 로그인이 막혔다(2026-12-25, CD005). 거기서 받던 지수 구성종목과 ETF 상장좌수를
증권사가 공개로 나눠 주는 이 파일로 바꿨다. 로그인 없이 받고, 아침 6시쯤 새로 나온다.

[KRX와 대조 — 2026-12-27]
  지수 구성종목  코스피200 200 · 코스닥150 150 · 코스피대형주 100. 이 목록으로 다시 셈한 12-22 ~ 12-24 과매도 · 과매수 9칸이
                KRX 목록으로 낸 저장값과 모두 같다.
  ETF 상장좌수  12-24 KRX 값과 30 / 30 같다. ETF 1,207개, 이름도 KRX 약명과 같다.

자리(이름 뒤 고정 폭 부가정보, 0부터) — 코스피 227자 · 코스닥 221자:
  0~1 증권그룹(ST 주권 · EF ETF · RT 리츠 …) · 2 시가총액 규모(1 대형)
  코스피 18 KOSPI200 섹터업종(0 = 편입 아님) · 113~127 상장주식수(천 주) / 코스닥 35 KOSDAQ150 편입(Y)
  KRX300 편입(Y) 코스피 161 · 코스닥 156 — 2026-12-29 206 + 94 = 300종목
  시장경고 코드(두 자리) 코스피 63 · 코스닥 58, 바로 뒤 한 자리가 경고 예고(Y) — 경고 코드는 market_data의 market_warn_code와 같다
  상장일(YYYYMMDD) 코스피 105 · 코스닥 100 — 코넥스에서 옮겨 온 종목은 코스닥에 오른 날이다
"""
import io
import logging
import time
import zipfile
from collections import namedtuple

import requests

log = logging.getLogger(__name__)

Row = namedtuple('Row', 'market name isin group size k200 kq150 shares krx300 warn notice listed', defaults=(False, '', False, ''))
KRX300 = {'KOSPI': 161, 'KOSDAQ': 156}
WARN = {'KOSPI': 63, 'KOSDAQ': 58}
LISTED = {'KOSPI': 105, 'KOSDAQ': 100}
K200, KQ150, SHARES = 18, 35, slice(113, 128)
SIZE = {'k200': 200, 'kq150': 150, 'klarge': 100}      # 지수마다 있어야 할 종목 수
SLACK = 5                                              # 합병 · 거래정지로 잠깐 모자랄 수 있는 폭


def parse(text: str, market: str, tail: int) -> dict:
    """마스터 한 파일 → {종목코드: Row}. 상장주식수는 코스피 파일에서만 읽는다(ETF는 모두 코스피)."""
    from collect_listed_companies import _KIS_CODE_RE
    kospi, out = market == 'KOSPI', {}
    for row in text.splitlines():
        if len(row) <= tail:
            continue
        code, info = row[:9].strip(), row[-tail:]
        if not _KIS_CODE_RE.match(code):
            continue
        n = info[SHARES].strip() if kospi else ''
        out[code] = Row(market, row[21:-tail].strip(), row[9:21].strip(), info[:2], info[2],
                        kospi and info[K200] not in ' 0N', not kospi and info[KQ150] == 'Y',
                        int(n) * 1000 if n.isdigit() else None,
                        info[KRX300[market]] == 'Y', info[WARN[market]:WARN[market] + 2], info[WARN[market] + 2] == 'Y',
                        info[LISTED[market]:LISTED[market] + 8])
    return out


def load(tries: int = 3) -> dict:
    """코스피 + 코스닥 {종목코드: Row}."""
    from collect_listed_companies import _KIS_MASTER, _KIS_TAIL
    out = {}
    for market, url in _KIS_MASTER.items():
        for i in range(tries):
            try:
                r = requests.get(url, timeout=20)
                r.raise_for_status()
                with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                    text = zf.read(zf.namelist()[0]).decode('cp949', errors='replace')
                break
            except Exception as e:
                if i + 1 == tries:
                    raise RuntimeError(f'KIS 종목 마스터를 받지 못했습니다({market}): {e}') from e
                time.sleep(1.5)
        out.update(parse(text, market, _KIS_TAIL[market]))
    return out


def index_members(rows: dict | None = None) -> dict:
    """{'k200': [코드], 'kq150': [코드], 'klarge': [코드]} — 지금 구성종목.

    종목 수가 크게 어긋나면 파일 모양이 바뀐 것으로 보고 멈춘다(엉뚱한 목록으로 셈하지 않게)."""
    rows = rows or load()
    out = {'k200': sorted(c for c, r in rows.items() if r.k200),
           'kq150': sorted(c for c, r in rows.items() if r.kq150),
           'klarge': sorted(c for c, r in rows.items() if r.market == 'KOSPI' and r.size == '1')}
    bad = {k: len(v) for k, v in out.items() if abs(len(v) - SIZE[k]) > SLACK}
    if bad:
        raise RuntimeError(f'KIS 종목 마스터의 지수 구성종목 수가 이상합니다: {bad} (기대 {SIZE})')
    return out


def etfs(rows: dict | None = None) -> dict:
    """{ETF 코드: Row} — 상장좌수가 있는 것만."""
    out = {c: r for c, r in (rows or load()).items() if r.group == 'EF' and r.shares}
    if len(out) < 500:
        raise RuntimeError(f'KIS 종목 마스터의 ETF가 {len(out)}개뿐입니다')
    return out
