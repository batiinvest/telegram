"""시가총액 상위 1,400종목 — 원본 「1400종목 수급오실레이터」가 보는 범위(우선주 · 리츠 포함, 코스피+코스닥).

우리 market_data에는 우선주 · 리츠가 없어 우리 표 안에서만 줄을 세우면 작은 종목 50여 개가 더 들어온다.
그래서 KIS 종목 마스터의 전일 시가총액(억원)을 더해 함께 줄을 세운다 — 2026-12-23 원본 목록과 1,394/1,400 일치
(나머지 여섯은 코넥스).
"""
import io
import logging
import zipfile

import requests

log = logging.getLogger(__name__)

CAP_TOP = 1400
GROUPS = ('ST', 'RT', 'FS', 'IF', 'DR', 'MF')    # 주권 · 리츠 · 외국주권 · 인프라 · 예탁증권 · 뮤추얼(맵스리얼티). ETF·ETN(EF·EN) 제외
_CAP = slice(-15, -6)                             # 고정 폭 부가정보 안 '전일기준 시가총액(억)' 9자리


def parse_master(text: str, tail: int) -> dict:
    """종목 마스터 한 파일 → {종목코드: 시가총액(원)}"""
    from collect_listed_companies import _KIS_CODE_RE
    out = {}
    for row in text.splitlines():
        if len(row) <= tail:
            continue
        code, info = row[:9].strip(), row[-tail:]
        cap = info[_CAP].strip()
        if _KIS_CODE_RE.match(code) and info[:2] in GROUPS and cap.isdigit():
            out[code] = int(cap) * 10 ** 8
    return out


def master_caps() -> dict:
    from collect_listed_companies import _KIS_MASTER, _KIS_TAIL
    out = {}
    for market, url in _KIS_MASTER.items():
        r = requests.get(url, timeout=20)
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            out.update(parse_master(zf.read(zf.namelist()[0]).decode('cp949', errors='replace'), _KIS_TAIL[market]))
    return out


def cap_universe(caps: dict) -> set:
    """caps = {종목코드: 판정일 시가총액(원)}(우리 종목) → 시가총액 상위 1,400의 종목코드 집합."""
    try:
        m = master_caps()
        if len(m) < 2000:
            raise RuntimeError(f'종목 마스터가 {len(m)}종목뿐')
    except Exception as e:
        log.warning(f'[시총 1400] 종목 마스터를 못 읽어 우리 종목끼리만 줄을 세웁니다(우선주 · 리츠 빠짐): {e}')
        m = {}
    m.update({c: v for c, v in caps.items() if v})
    return set(sorted(m, key=lambda c: (-m[c], c))[:CAP_TOP])
