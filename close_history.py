"""종목별 1년치 수정종가 — 상대강도(collect_leading.stock_rs)가 250거래일 평균을 재는 데 쓴다.

market_data는 120일만 남기고 KIS 일봉은 한 번에 100거래일이라, 매일 받는 100일치에 지난 종가를 이어 붙여
파일(data/close_1y.json.gz) 하나로 들고 간다. 날마다 더 부르는 KIS 호출은 없다.
  - 액면분할 · 증자로 수정주가가 바뀌면 겹치는 날의 비율로 지난 종가를 같이 고친다.
  - 파일이 없거나 그 종목이 비어 있으면 그 종목만 앞 구간을 더 받아 채운다(처음 한 번, 새 종목 · 오래 멈춘 종목).
"""

import gzip
import json
import logging
import os
from array import array
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'close_1y.json.gz')
NEED = 300        # 이만큼은 채운다 — 상대강도 250일, 정배열은 260일선이 며칠째 이어졌는지까지(거래일)
KEEP = 320        # 남기는 거래일 — 정배열(stock_tables)이 이어진 날을 61일까지 센다
FULL_CALL = 100   # KIS 일봉 한 번에 주는 최대 개수


class CloseHistory:
    """{코드: {YYYYMMDD: 종가}}를 작게 들고 있는 것 — 서버 메모리가 1GB라 날짜 묶음은 종목끼리 나눠 쓴다(전 종목 약 6MB)"""

    def __init__(self):
        self._m, self._days = {}, {}

    def __len__(self):
        return len(self._m)

    def codes(self):
        return list(self._m)

    def get(self, code) -> dict | None:
        v = self._m.get(code)
        return dict(zip(*v)) if v else None

    def put(self, code, closes: dict):
        if closes:
            days = tuple(closes)
            self._m[code] = (self._days.setdefault(days, days), array('d', closes.values()))


def load() -> CloseHistory:
    """없거나 깨졌으면 빈 것(그날 새로 채운다). 한 줄에 한 종목."""
    h = CloseHistory()
    try:
        with gzip.open(PATH, 'rt') as f:
            for line in f:
                code, days, px = json.loads(line)
                h.put(code, dict(zip(days, px)))
        return h
    except FileNotFoundError:
        log.warning('[종가이력] 파일이 없어 새로 채웁니다')
    except Exception as e:
        log.warning(f'[종가이력] 읽기 실패 — 새로 채웁니다: {e}')
    return CloseHistory()


def save(hist: CloseHistory):
    """다 쓴 다음 바꿔치기 — 쓰다가 끊겨도 옛 파일이 남는다"""
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + '.tmp'
    with gzip.open(tmp, 'wt', compresslevel=5) as f:
        for code in hist.codes():
            closes = hist.get(code)
            f.write(json.dumps([code, list(closes), list(closes.values())]) + '\n')
    os.replace(tmp, PATH)
    log.info(f'[종가이력] {len(hist)}종목 저장')


def _back(day: str, n: int) -> str:
    return (datetime.strptime(day, '%Y%m%d') - timedelta(days=n)).strftime('%Y%m%d')


def extend(old: dict | None, day: list, fetch) -> dict:
    """지난 종가 + 오늘 받은 일봉(최근 → 과거) → 최근 KEEP거래일 {날짜: 종가} (날짜순)

    fetch(시작, 끝) → 일봉 목록. NEED일이 안 되면 앞 구간을 더 받는다 — 처음 채울 때와, 전에 받다가 끊겨
    짧게 남은 종목이 여기서 메워진다. 상장한 지 얼마 안 된 종목은 앞 구간이 비어 있어 한 번 묻고 끝난다.
    """
    new = {b['d']: b['c'] for b in day if b['c'] > 0}
    if not new:
        return old or {}
    first = min(new)
    out = dict(new)
    if old and old.get(first):
        k = new[first] / old[first]                      # 수정주가가 바뀌었으면 1이 아니다
        out.update({d: c * k if abs(k - 1) > 1e-9 else c for d, c in old.items() if d < first})
    for _ in range(3):
        if len(out) >= NEED or len(day) < FULL_CALL:     # 일봉이 100개가 안 되면 상장 뒤 전부를 받은 것
            break
        end = _back(min(out), 1)
        got = {b['d']: b['c'] for b in fetch(_back(end, 160), end) or [] if b['c'] > 0 and b['d'] < min(out)}
        if not got:
            break
        out.update(got)
    return {d: out[d] for d in sorted(out)[-KEEP:]}
