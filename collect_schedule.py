"""
collect_schedule.py — '주요일정'을 매일 저절로 채운다 → market_snapshot(kind='kr_schedule_live')

왜: '주요일정'은 원저자 엑셀을 사람이 올려야만 바뀌었다. 매번 받을 수 없다는 사용자 요청(2026-12-25)으로,
  마지막으로 올린 원저자 표(kind='kr_schedule')를 바탕에 두고 서버가 새 일정을 더하고 지난 일정을 내린다.

[모으는 곳]
  공식 — 미 연준(FOMC) · 유럽중앙은행 · 일본은행 · 한국은행 회의, 뉴욕 연은의 미국 지표 달력(물가 · 고용 · 소매판매 …,
         노동통계국은 서버 접속을 막아 이곳으로 대신한다), 뉴욕증시 휴장일(us_calendar 규칙)
  실적 — 야후 실적 발표일(한국 시각). 회사가 알린 날짜면 확정, 야후가 어림한 날짜면 전망. 대상은 미국 거래대금 상위 US_TOP종목(us_flow 표에 이미 있는 거래대금 · 한글 이름)
  공시 — daily_disclosures의 합병 · 분할 · 증자 · 공개매수(시총 1000억 이상), 임시주총 · 기업설명회 · 배당(1조 이상).
         날짜는 공시 원문의 정해진 칸에서 읽는다. 시총 기준은 dart_rules의 것을 그대로 쓴다.
  뉴스 — daily_news에서 앞날의 시기가 적힌 글만 골라 AI가 일정을 뽑는다. AI가 쓴 날짜는 쓰지 않는다:
         AI가 옮긴 '글에 적힌 시기'가 원문에 그대로 있고, 회사 이름도 원문에 있고, 우리가 읽은 날짜가 달 단위보다
         자세할 때만 넣는다. 내용 칸은 기사 제목 그대로다. 광고 · 방송 · 공연 · 인사 · 계약 종료일은 뺀다.
[겹침] 바탕(원저자)에 이미 있으면 더하지 않는다. 우리끼리는 공식 > 공시 > 뉴스.
[지난 일정] 끝나는 날이 지나면 내린다(미국 · 유럽 날짜는 하루 더 둔다). 바탕 표 자체는 지우지 않는다.
[저장] 하루 한 줄. rows = {연도, 시기, '관련종목 및 업종', 내용, d0, d1, src, sure, url, added}. 지난 줄은 14일만 남긴다.
  base_saved_at이 지금 바탕과 다르면(편집자가 새 엑셀을 막 올린 뒤) 화면은 바탕을 그대로 보여 준다.

실행: python3 collect_schedule.py [--dry] [--dump 경로] [--no-ai]
"""
import argparse
import calendar
import html as _html
import json
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

from db_client import get_supabase_client
from db_utils import prune_snapshot
from logger_config import get_logger

log = get_logger(__name__)

TABLE, KIND_BASE, KIND, KEEP_DAYS = 'market_snapshot', 'kr_schedule', 'kr_schedule_live', 14
COLS = ('연도', '시기', '관련종목 및 업종', '내용')
KST, NY = timezone(timedelta(hours=9)), ZoneInfo('America/New_York')
US_TOP = 40            # 실적 발표일을 볼 미국 종목 수(거래대금 순)
NEWS_DAYS, DISC_DAYS = 3, 4   # 며칠 전 것까지 다시 보나 — AI · 원문 받기가 하루 실패해도 다음 날 채운다
NEWS_MAX = 90          # AI 한 번에 보낼 기사 수
AHEAD_DAYS = 400       # 이보다 먼 일정은 넣지 않는다
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/143 Safari/537.36'}


# ── 날짜 읽기 ────────────────────────────────────────────
# 원저자 표의 시기는 자유 글이다: '1월 26~27일 (미국)', '12월 말~2027년 1월 초', '3~4월', '2분기', '하반기', '1월 20일까지'
_PARTS = {'초': (1, 10), '초순': (1, 10), '상순': (1, 10), '중순': (11, 20), '중': (1, 31), '하순': (21, 31), '말': (21, 31),
          '말일': (31, 31), '내': (1, 31)}
_YEAR_PARTS = {'연초': (1, 2), '초': (1, 2), '연말': (12, 12), '말': (12, 12), '중반': (5, 8), '중반기': (5, 8), '봄': (3, 5), '여름': (6, 8),
               '가을': (9, 11), '겨울': (12, 12)}
_PT = re.compile(
    r'(?:(?P<y>20\d\d)\s*[년.\-/]\s*)?'
    r'(?:(?P<q>[1-4])\s*분기|(?P<h>상반기|하반기)|(?P<ye>연초|연말|연내|연중|중반기?|봄|여름|가을|겨울)'
    r'|(?P<m>\d{1,2})\s*[월.\-/]\s*(?:(?P<d>\d{1,2})(?!\s*월|\d)\s*일?|(?P<p>초순|상순|중순|하순|말일|초|중|말|내)(?![가-힣]))?'
    r'|(?P<d2>\d{1,2})\s*일|(?P<p2>초순|상순|중순|하순|말일|초|말)(?![가-힣]))?')
_AFTER = re.compile(r'부터|이후|이래')


def _eom(y, m):
    return calendar.monthrange(y, m)[1]


def _day(y, m, d):
    return date(y, m, min(max(d, 1), _eom(y, m)))


def _point(s: str, y, m):
    """한 시점 → (첫날, 끝날, 연, 월, 자세함) 또는 None. 자세함: 2 날 · 1 달 안 · 0 분기 이상."""
    for g in _PT.finditer(s):
        if not g.group(0).strip():
            continue
        y2 = int(g['y']) if g['y'] else y
        if y2 is None:
            return None
        if g['q']:
            a = int(g['q']) * 3 - 2
            return date(y2, a, 1), date(y2, a + 2, _eom(y2, a + 2)), y2, a, 0
        if g['h']:
            a = 1 if g['h'] == '상반기' else 7
            return date(y2, a, 1), date(y2, a + 5, _eom(y2, a + 5)), y2, a, 0
        if g['ye']:
            a, b = _YEAR_PARTS.get(g['ye'], (1, 12))
            return date(y2, a, 1), date(y2, b, _eom(y2, b)), y2, a, 0
        m2 = int(g['m']) if g['m'] else m
        d, p = g['d'] or g['d2'], g['p'] or g['p2']
        if g['m'] or d or p:
            if not m2 and p in _YEAR_PARTS and g['y']:       # '2027년 초' · '2027년 말'
                a, b = _YEAR_PARTS[p]
                return date(y2, a, 1), date(y2, b, _eom(y2, b)), y2, a, 0
            if not m2 or not 1 <= m2 <= 12:
                continue
            if d:
                if not 1 <= int(d) <= 31:
                    continue
                x = _day(y2, m2, int(d))
                return x, x, y2, m2, 2
            a, b = _PARTS.get(p, (1, 31))
            return _day(y2, m2, a), _day(y2, m2, b), y2, m2, 1
        return date(y2, 1, 1), date(y2, 12, 31), y2, None, 0
    return None


def parse_when(text: str, year=None):
    """'시기' 글 → (첫날, 끝날, 자세함) 또는 None. year = 연도 칸(글 안에 연도가 있으면 그것이 이긴다)."""
    s = re.sub(r'\([^)]*\)|（[^）]*）|\[[^\]]*\]', ' ', str(text or ''))
    s = re.sub(r'[∼〜～–—]', '~', s)
    s = re.sub(r'\s*부터\s*(?=(?:20\d\d|\d{1,2}\s*[월일]))', '~', s)      # '11일부터 14일까지'
    s = re.sub(r'\d{1,2}\s*:\s*\d{2}|(?:오전|오후)?\s*\d{1,2}\s*시(?:\s*\d{1,2}\s*분)?', ' ', s)
    ym = re.search(r'20\d\d', str(year or ''))
    y = int(ym[0]) if ym else None
    parts = [p.strip() for p in s.split('~')]
    if len(parts) > 1 and not parts[0]:          # '~12월 24일' = 그날까지
        parts = parts[1:]
    left, right = parts[0], (parts[1] if len(parts) > 1 else '')
    # '26~29일' · '3~4월'처럼 앞쪽에 단위가 없는 것
    if right:
        if re.fullmatch(r'(?:20\d\d\s*년)?\s*\d{1,2}', left) and re.match(r'\d{1,2}\s*월', right):
            left += '월'
        elif re.fullmatch(r'.*\d{1,2}\s*월\s*\d{1,2}', left):
            left += '일'
    a = _point(left, y, None)
    if not a:
        return None
    d0, d1, y1, m1, prec = a
    if right:
        if re.match(r'\d{1,2}\s*$', right) and prec == 2:
            right += '일'
        b = _point(right, y1, m1)
        if b:
            if b[1] < d0 and not re.search(r'20\d\d', right):     # '12월 말~1월 초'
                b = _point(right, y1 + 1, m1) or b
            if b[1] >= d0:
                d1, prec = b[1], min(prec, b[4])
    elif _AFTER.search(left):
        d1 = max(d1, _day(d0.year, d0.month, 31))
    else:                                        # '1월 5일 · 8일' · '2월 3일, 2월 10일'
        for t in re.split(r'[·,및]|\s-\s', left)[1:]:
            b = _point(t, y1, m1)
            if b and b[4] == 2 and b[1] > d1:
                d1 = b[1]
    return d0, d1, prec


_REL = re.compile(r'내후년|내년|새해|올해|금년|다음\s*달|내달|이달|이번\s*달|오는')


def parse_news_when(text: str, ref: date):
    """기사에 적힌 시기 → (첫날, 끝날, 자세함) 또는 None. '내년 1월 7일' · '다음 달 4일' · '오는 29일' · '1월 25일'."""
    s = str(text or '').strip()
    y, m = ref.year, None
    rel = _REL.search(s)
    word = re.sub(r'\s', '', rel[0]) if rel else ''
    if word in ('다음달', '내달'):
        y, m = (ref.year + 1, 1) if ref.month == 12 else (ref.year, ref.month + 1)
        s = s.replace(rel[0], f'{y}년 {m}월 ', 1)
    elif word in ('이달', '이번달'):
        s = s.replace(rel[0], f'{y}년 {ref.month}월 ', 1)
    elif word in ('내년', '새해', '내후년'):
        y += 2 if word == '내후년' else 1
        s = s.replace(rel[0], f'{y}년 ', 1)
    elif word in ('올해', '금년'):
        s = s.replace(rel[0], f'{y}년 ', 1)
    else:
        s = s.replace('오는', ' ')
        if re.match(r'\s*\d{1,2}\s*일', s):      # '오는 29일' — 이미 지난 날이면 다음 달
            d = int(re.search(r'\d+', s)[0])
            if d < ref.day:
                y, m = (y + 1, 1) if ref.month == 12 else (y, ref.month + 1)
            s = f'{y}년 {m or ref.month}월 {s.strip()}'
    w = parse_when(s, y)
    # 연도 없이 '1월 25일' — 두 달 넘게 지난 날로 읽히면 내년 이야기다
    if w and not word and not re.search(r'20\d\d', str(text)) and w[1] < ref - timedelta(days=60):
        w = parse_when(s, y + 1)
    return w


# ── 줄 만들기 ────────────────────────────────────────────
def when_text(a: date, b: date = None, tail: str = '') -> str:
    b = b or a
    if a == b:
        t = f'{a.month}월 {a.day}일'
    elif (a.year, a.month) == (b.year, b.month):
        t = f'{a.month}월 {a.day}~{b.day}일'
    elif a.year == b.year:
        t = f'{a.month}월 {a.day}일~{b.month}월 {b.day}일'
    else:
        t = f'{a.month}월 {a.day}일~{b.year}년 {b.month}월 {b.day}일'
    return f'{t} {tail}'.strip()


def event(src, key, d0, d1, subj, body, sure='예정', url='', when=None, tail='', cat='', names=()):
    return {'연도': f'{d0.year}년', '시기': when or when_text(d0, d1, tail), '관련종목 및 업종': subj, '내용': body,
            'd0': d0.isoformat(), 'd1': d1.isoformat(), 'src': src, 'sure': sure, 'url': url, 'key': key,
            'cat': cat, 'names': [n for n in names if n]}


# ── 공식 달력 ────────────────────────────────────────────
def _get(url, timeout=20) -> str:
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read().decode('utf-8', 'replace')


def _plain(t: str) -> str:
    t = re.sub(r'(?s)<(script|style).*?</\1>', ' ', t)
    t = re.sub(r'(?i)</(tr|li|p|h\d|div|td|th)>|<br\s*/?>', '\n', t)
    t = _html.unescape(re.sub(r'<[^>]+>', ' ', t))
    return '\n'.join(x for x in (re.sub(r'\s+', ' ', l).strip() for l in t.split('\n')) if x)


_MON = {m: i for i, m in enumerate(('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'), 1)}
URL_FED = 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm'
URL_ECB = 'https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html'
URL_BOJ = 'https://www.boj.or.jp/en/mopo/mpmsche_minu/index.htm'
URL_BOK = 'https://www.bok.or.kr/portal/singl/crncyPolicyDrcMtg/listYear.do?mtgSe=A&menuNo=200755&pYear={}'
URL_NYF = 'https://www.newyorkfed.org/research/calendars/i-{}{:02d}.html'


def parse_fed(page: str) -> list:
    out = []
    heads = [(m.start(), int(m[1])) for m in re.finditer(r'(20\d\d) FOMC Meetings', page)]
    for i, (pos, y) in enumerate(heads):
        sec = page[pos:heads[i + 1][0] if i + 1 < len(heads) else None]
        for mon, day in re.findall(r'fomc-meeting__month[^>]*>\s*(?:<strong>)?\s*([A-Za-z/]+).*?fomc-meeting__date[^>]*>\s*([^<]+)<', sec, re.S):
            ms = [_MON.get(x[:3].lower()) for x in mon.split('/')]
            g = re.match(r'(\d{1,2})\s*-\s*(\d{1,2})(\*?)', day.strip())
            if not g or not all(ms):
                continue
            a, b = date(y, ms[0], int(g[1])), date(y, ms[-1], int(g[2]))
            out.append(event('공식', f'fomc:{b}', a, b, '미국 FOMC 정례회의',
                             '미 연준 기준금리 결정' + (' · 점도표와 경제 전망도 함께 발표' if g[3] else ''),
                             '확정', URL_FED, tail='(미국)', cat='fomc'))
    return out


def parse_ecb(text: str) -> list:
    out = []
    for d, m, y, what in re.findall(r'(\d\d)/(\d\d)/(20\d\d)\s+([^\n]+)', re.sub(r'(20\d\d)\n', r'\1 ', text)):
        what = re.split(r'\d\d/\d\d/20\d\d', what)[0]
        if 'non-monetary' in what or 'monetary policy meeting' not in what or 'Day 1' in what:
            continue
        x = date(int(y), int(m), int(d))
        out.append(event('공식', f'ecb:{x}', x, x, 'ECB 유럽중앙은행 기준금리 결정', '기준금리 결정과 기자회견', '확정', URL_ECB,
                         tail='(유럽)', cat='ecb'))
    return out


def parse_boj(text: str) -> list:
    out, one = [], re.sub(r'\s+', ' ', text)
    for g in re.finditer(r'Table : (20\d\d)(.*?)(?=Table : 20\d\d|$)', one):
        y = int(g[1])
        # 회의 칸만 'Jan. 22 (Thurs.), 23 (Fri.)'처럼 이틀이 붙어 있다(의견 요지 · 의사록은 하루)
        for m1, a, m2, b in re.findall(r'([A-Z][a-z]{2,8})\.? (\d{1,2}) \([A-Z][a-z]+\.?\), (?:([A-Z][a-z]{2,8})\.? )?(\d{1,2}) \(', g[2]):
            p, q = _MON.get(m1[:3].lower()), _MON.get((m2 or m1)[:3].lower())
            if p and q:
                x, z = date(y, p, int(a)), date(y, q, int(b))
                out.append(event('공식', f'boj:{z}', x, z, 'BOJ 일본은행 금융정책결정회의', '일본은행 기준금리 결정', '확정', URL_BOJ,
                                 tail='(일본)', cat='boj'))
    return out


def parse_bok(text: str, year: int) -> list:
    i = text.find('회의일자')
    sec = text[i:text.find('주 :', i)] if i >= 0 else ''
    days = sorted({(int(m), int(d)) for m, d in re.findall(r'(\d{1,2})월\s*(\d{1,2})일\s*\(', sec)})
    return [event('공식', f'bok:{date(year, m, d)}', date(year, m, d), date(year, m, d), '한국은행 금융통화위원회 금리결정',
                  '한국은행 기준금리 결정', '확정', URL_BOK.format(year), cat='bok') for m, d in days]


# 뉴욕 연은 달력의 이름 → (한글, 분류). 원저자 표에 나오는 지표와 같은 급만
NYF = [(r'Employment Situation', '미국 {}월 고용보고서(비농업고용·실업률)', 'jobs', 1), (r'Consumer Price Index', '미국 {}월 소비자물가지수(CPI) 발표', 'cpi', 1),
       (r'Producer Price Index', '미국 {}월 생산자물가지수(PPI) 발표', 'ppi', 1), (r'Advance Retail Sales', '미국 {}월 소매판매 발표', 'retail', 1),
       (r'JOLTS', '미국 {}월 JOLTS 구인건수 발표', 'jolts', 2), (r'Personal Income', '미국 {}월 개인소득·PCE 물가 발표', 'pce', 1),
       (r'GDP|Gross Domestic', '미국 GDP 발표', 'gdp', 0), (r'ISM Manufacturing', '미국 {}월 ISM 제조업지수 발표', 'ism', 1),
       (r'ISM (?:Non-Manufacturing|Services)', '미국 {}월 ISM 서비스업지수 발표', 'ism2', 1)]


def parse_nyfed(text: str, y: int, m: int, url: str) -> list:
    """달력 칸: '08' 다음 줄에 'Employment Situation (08:30) … (10:00)'. 시각은 뉴욕 → 한국으로 바꾼다.
    정부 지표(물가 · 고용 …)는 그달이 시작될 무렵에야 채워진다 — 그 전엔 바탕(원저자) 줄이 있으면 그것뿐이다."""
    out, day = [], 0
    for ln in re.sub(r'\s*\n\s*\((?=\d{1,2}:)', ' (', text).split('\n'):      # 이름과 시각이 줄이 나뉘어 있다
        ln = ln.strip()
        g = re.match(r'(\d{2})(?:\s+(.*))?$', ln)
        if g and day < int(g[1]) <= day + 4:         # 평일만 있는 달력 — 주말 · 달 첫 주를 건너뛰어도 나흘 안
            day, ln = int(g[1]), g[2] or ''
        if not day or not ln or day > _eom(y, m):
            continue
        for name, hh, mm in re.findall(r'(.+?)\s*\((\d{1,2}):(\d{2})\)', ln):
            for pat, ko, cat, lag in NYF:
                if re.search(pat, name):
                    k = datetime(y, m, day, int(hh), int(mm), tzinfo=NY).astimezone(KST)
                    ref = (m - lag - 1) % 12 + 1
                    out.append(event('공식', f'{cat}:{y}-{m:02d}-{day:02d}', k.date(), k.date(), ko.format(ref), '뉴욕 연은 달력에 오른 공식 발표 시각',
                                     '확정', url, tail=f'{k:%H:%M} (한국)', cat=cat))
                    break
    return out


_HOL = {1: '신정', 2: '대통령의 날', 3: '성금요일', 4: '성금요일', 5: '메모리얼 데이', 6: '준틴스', 7: '독립기념일', 9: '노동절', 11: '추수감사절', 12: '성탄절'}


def us_holidays(today: date) -> list:
    import us_calendar
    out = []
    for y in (today.year, today.year + 1):
        for d in sorted(us_calendar.nyse_holidays(y)):
            name = '마틴 루서 킹의 날' if d.month == 1 and d.day > 3 else '신정' if (d.month, d.day) == (12, 31) else _HOL.get(d.month, '')
            out.append(event('공식', f'nyse:{d}', d, d, f'미국 뉴욕증시 {name} 휴장', '뉴욕증권거래소 정규 휴장일', '확정',
                             'https://www.nyse.com/markets/hours-calendars', tail='(미국)', cat='nyse'))
    return out


def official(today: date) -> dict:
    """{곳: [줄]} — 못 읽은 곳은 뺀다(그 곳의 앞 회차 줄을 그대로 쓴다)."""
    months = [((today.year * 12 + today.month - 1 + i) // 12, (today.year * 12 + today.month - 1 + i) % 12 + 1) for i in range(3)]

    def nyf():
        out = []
        for y, m in months:
            url = URL_NYF.format(list(_MON)[m - 1], y % 100)
            try:
                out += parse_nyfed(_plain(_get(url)), y, m, url)
            except urllib.error.HTTPError as e:
                if e.code != 404:          # 아직 안 나온 달
                    raise
        return out
    jobs = {'연준': lambda: parse_fed(_get(URL_FED)), 'ECB': lambda: parse_ecb(_plain(_get(URL_ECB))), 'BOJ': lambda: parse_boj(_plain(_get(URL_BOJ))),
            '한국은행': lambda: [e for y in (today.year, today.year + 1) for e in parse_bok(_plain(_get(URL_BOK.format(y))), y)],
            '지표': nyf, '휴장': lambda: us_holidays(today)}

    def one(k):
        for i in range(2):
            try:
                return k, jobs[k]()
            except Exception as e:
                err = e
                time.sleep(1)
        log.warning(f'[주요일정] {k} 달력을 읽지 못해 앞 회차 것을 씁니다: {err}')
        return k, None
    with ThreadPoolExecutor(3) as ex:
        got = dict(ex.map(one, jobs))
    for k, v in got.items():
        if v is not None and not v:
            log.warning(f'[주요일정] {k} 달력에서 일정을 하나도 못 찾았습니다 — 페이지 모양이 바뀌었을 수 있어 앞 회차 것을 씁니다')
    far = (today + timedelta(days=AHEAD_DAYS)).isoformat()
    return {k: [e for e in v if e['d0'] <= far] for k, v in got.items() if v}


# ── 미국 실적 발표일 ──────────────────────────────────────
def us_earnings(sb, today: date) -> list:
    r = sb.table(TABLE).select('items:payload->items').eq('kind', 'us_flow').order('base_date', desc=True).limit(1).execute().data
    top = sorted((x for x in (r[0]['items'] if r else []) if x['t'] != 'GOOG'), key=lambda x: -(x.get('dv') or 0))[:US_TOP]
    import yfinance as yf

    def one(x):
        try:
            i = yf.Ticker(x['t']).info
            a, b = (datetime.fromtimestamp(i[k], KST) for k in ('earningsTimestampStart', 'earningsTimestampEnd'))
        except Exception:
            return None
        if b.date() < today:                     # 막 발표했고 다음 날짜가 아직 없다
            return None
        name = re.sub(r'\s*\([^)]*\)|\s+[A-C]$', '', x.get('n') or x.get('en') or x['t'])
        guess = i.get('isEarningsDateEstimate') is not False or a.date() != b.date()
        # 야후의 시각은 '장 마감 뒤 06:00' · '개장 전 22:30'처럼 어림한 것이라 시각 대신 앞뒤만 적는다
        when = when_text(a.date(), b.date(), '(한국)' if guess else f"(한국·미국 {'장 마감 뒤' if a.astimezone(NY).hour >= 16 else '개장 전'})")
        return event('실적', f"earn:{x['t']}", a.date(), b.date(), f"{name}({x['t']}) 실적 발표",
                     '회사 발표 전 — 야후가 지난 발표 간격으로 어림한 날짜' if guess else '회사가 알린 날짜(야후 확인)', '전망' if guess else '확정',
                     f"https://finance.yahoo.com/quote/{x['t']}", when=when, cat='earn', names=(name, x['t']))
    with ThreadPoolExecutor(4) as ex:
        return [e for e in ex.map(one, top) if e]


# ── 공시 ─────────────────────────────────────────────────
_D = re.compile(r'(20\d\d)\s*[-.년/]\s*(\d{1,2})\s*[-.월/]\s*(\d{1,2})')
BIG, MID = 'CAP_LARGE', 'CAP_MAIN'
# (공시 이름, 시총 기준, [(이름표, 원문 칸 이름)]) — 칸 이름은 국문 · 영문 원문 둘 다. 뒤에 적힌 것은 앞 칸이 비었을 때만
DISC = [
    (r'회사합병결정', MID, [('합병기일', r'^합병기일|^Merger date')]),
    (r'회사분할(?:합병)?결정', MID, [('주주총회(회사 분할)', r'주주총회\s*예정일|general meeting of shareholders'), ('분할기일', r'^분할기일|^Date of (?:split|division|spin)')]),
    (r'유상증자결정', MID, [('유상증자 새 주식 상장 예정', r'신주의?\s*상장\s*예정일|listing date of new'), ]),
    (r'무상증자결정', MID, [('무상증자 새 주식 상장 예정', r'신주의?\s*상장\s*예정일|listing date of new')]),
    (r'주주총회소집결의.*임시', BIG, [('임시주주총회', r'^날짜$|^Date$')]),
    (r'기업설명회', BIG, [('기업설명회(IR)', None)]),
    (r'^(?:\[[^\]]*\])?\s*현금ㆍ현물배당결정', BIG, [('배당기준일', r'배당기준일')]),
    (r'^(?:\[[^\]]*\])?\s*공개매수신고서', MID, [('공개매수 마감', r'공개매수\s*기간')]),
]


def disc_dates(rule, kv: dict) -> list:
    """[(이름표, 첫날, 끝날)] — 원문 칸에서."""
    out = []
    for label, pat in rule[2]:
        if pat is None:                          # 기업설명회 — 날짜가 칸 이름 자리에 온다(값 = 끝날 또는 시각)
            ds = [(k, v) for k, v in kv.items() if re.fullmatch(r'\s*20\d\d-\d\d-\d\d\s*', k)]
            if ds:
                a = date(*map(int, _D.search(ds[0][0]).groups()))
                g = _D.search(str(ds[0][1]))
                b = date(*map(int, g.groups())) if g else a
                out.append((label, a, b if a <= b <= a + timedelta(days=30) else a))
            continue
        for k, v in kv.items():
            k = re.sub(r'^\s*(?:\d+\.|-|\(\d+\))\s*', '', k)
            if re.search(pat, k, re.I):
                g = _D.findall(str(v))
                if g:
                    ds = [date(*map(int, x)) for x in g[:2]]      # '공개매수기간 2026.12.24. ~ 2027.01.22 (결제일: …)'
                    d = ds[-1] if label == '공개매수 마감' else ds[0]
                    out.append((label, d, d))
                    break
    return out


def disclosures(sb, today: date, seen: set) -> tuple:
    """→ ([줄], {본 접수번호}, {철회한 회사}). 이미 본 공시는 다시 받지 않는다."""
    import dart_doc
    import dart_rules
    rows, since = [], (today - timedelta(days=DISC_DAYS)).isoformat()
    for a in range(0, 8000, 1000):
        d = sb.table('daily_disclosures').select('id,base_date,corp_code,corp_name,report_nm,rcept_no').gte('base_date', since) \
            .order('id').range(a, a + 999).execute().data or []
        rows += d
        if len(d) < 1000:
            break
    pick, gone = [], set()
    for x in rows:
        nm = re.sub(r'\s+', ' ', x['report_nm'] or '').strip()
        if x['rcept_no'] in seen or re.search(r'자회사|종속회사|첨부정정', nm):
            continue
        if '철회' in nm:
            gone.add(x['corp_code'])
            continue
        rule = next((r for r in DISC if re.search(r[0], nm)), None)
        if rule:
            pick.append((x, nm, rule))
    if not pick:
        return [], set(), gone
    codes = {}
    cc = sorted({x['corp_code'] for x, _, _ in pick if x['corp_code']})
    for i in range(0, len(cc), 100):
        for c in sb.table('companies').select('code,name,corp_code').in_('corp_code', cc[i:i + 100]).execute().data or []:
            codes[c['corp_code']] = (c['code'], c['name'])
    day = sb.table('market_data').select('base_date').eq('stock_code', '005930').not_.is_('market_cap', 'null') \
        .order('base_date', desc=True).limit(1).execute().data[0]['base_date']
    caps, sc = {}, sorted({v[0] for v in codes.values()})
    for i in range(0, len(sc), 100):
        for c in sb.table('market_data').select('stock_code,market_cap').eq('base_date', day).in_('stock_code', sc[i:i + 100]).execute().data or []:
            caps[c['stock_code']] = c['market_cap'] or 0
    out, done = [], set()
    for x, nm, rule in pick:
        code, name = codes.get(x['corp_code'], (None, x['corp_name']))
        if caps.get(code, 0) < getattr(dart_rules, rule[1]):
            done.add(x['rcept_no'])
            continue
        try:
            page = dart_doc.fetch_original(x['rcept_no'])
            if not page:
                continue                         # 아직 원문이 없다 — 다음 날 다시
            got = disc_dates(rule, dart_doc._build_kv(page))
        except Exception as e:
            log.warning(f"[주요일정] 공시 원문 실패 {name} {x['rcept_no']}: {e}")
            continue
        done.add(x['rcept_no'])
        d, title = date.fromisoformat(x['base_date']), re.sub(r'주요사항보고서\((.+)\)', r'\1', nm)
        for label, a, b in got:
            if b >= today:
                out.append(event('공시', f'disc:{x["corp_code"]}:{label}', a, b, f'{name} {label}', f'{d.month}월 {d.day}일 공시 — {title}',
                                 '예정', f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={x['rcept_no']}", cat='disc', names=(name,)))
        time.sleep(0.3)
    return out, done, gone


# ── 뉴스 ─────────────────────────────────────────────────
_AHEAD = re.compile(r'(내년|내후년|새해|오는|다음\s?달|내달|이달|20\d\d년|\d{1,2}월).{0,16}(\d{1,2}일|예정|착수|착공|발표|개최|상장|완공|준공|승인|시행|결정|공개|미팅|허가|양산|가동)')
KINDS = {'임상·허가', '공장·착공·완공', '합병·분할·상장', '정책·규제', '학회·전시', '제품·기술 공개', '수주·입찰', '실적·배당·주총'}
PROMPT = """오늘은 {today}이다. 아래 한국 증시 뉴스에서 '앞으로 일어날, 시기가 글에 적힌 일정'만 뽑아라.
- when: 글에 적힌 시기를 한 글자도 바꾸지 말고 그대로 옮긴다(예: "내년 1월 7일", "다음달 4일"). 글에 없으면 뽑지 않는다.
- corp: 그 일정의 주인공인 회사 · 기관 이름을 글에 적힌 그대로.
- what: 일정 이름을 20자 안팎으로(회사 이름 빼고).
- kind: {kinds} 가운데 하나. 어디에도 안 맞으면 "기타".
- sure: 날짜가 정해졌으면 "확정", 회사 · 기관이 계획이라고 했으면 "예정", 증권가 · 언론의 짐작이면 "전망".
- "기타"로 둘 것: 방송 · 공연 · 판촉 · 할인 행사 · 인사 발령 · 사회공헌 · 전시장 부스 홍보 · 계약(납품) 종료일 · 채권 만기 · 임직원 주식 지급.
- 이미 끝난 일과 막연한 전망은 뽑지 않는다.
JSON 배열만 답한다: [{{"i":번호,"when":"","corp":"","what":"","kind":"","sure":""}}]

"""


# 납품 · 공급계약의 끝나는 날, 소각 뒤 변경상장은 주가 일정이 아니다 — AI가 '기타'로 두지 않아도 뺀다
_SKIP = re.compile(r'공급\s*계약|납품|계약\s*(?:연장|종료|만료|기한)|변경\s*상장|취임|만기')


def _squash(s):
    return re.sub(r'\s+', '', str(s or ''))


def _named(corp: str, text: str) -> bool:
    """회사 이름이 낱말로 있는가 — '웍스피어' 기사가 '스피어' 일정이 되지 않게."""
    return bool(corp) and bool(re.search(r'(?<![가-힣A-Za-z0-9])' + re.escape(corp.strip()), text))


def check_news(x: dict, art: dict, today: date):
    """AI가 뽑은 것 하나를 원문과 맞춰 본다 → 줄 또는 (None, 뺀 까닭)."""
    text = f"{art.get('title') or ''} {art.get('description') or ''}"
    when, corp, what = str(x.get('when') or '').strip(), str(x.get('corp') or '').strip(), str(x.get('what') or '').strip()
    if x.get('kind') not in KINDS:
        return None, '종류'
    if not when or _squash(when) not in _squash(text):
        return None, '시기가 원문에 없음'
    if not _named(corp, text):
        return None, '회사 이름이 원문에 없음'
    if _SKIP.search(what) or (x['kind'] == '수주·입찰' and _SKIP.search(art.get('title') or '')):
        return None, '계약 종료일 따위'
    ref = date.fromisoformat(str(art.get('base_date'))[:10])
    if not _REL.search(when) and not re.search(r'20\d\d', when):   # AI가 '새해 12월'에서 '12월'만 옮긴 때 — 글에서 바로 앞 낱말을 되찾는다
        flat = _squash(text)
        g = re.search(r'(내후년|내년|새해|올해|20\d\d년)$', flat[:flat.index(_squash(when))])
        if g:
            when = f'{g[1]} {when}'
    w = parse_news_when(when, ref)
    if not w or w[2] == 0 or (w[1] - w[0]).days > 62:
        return None, '달보다 자세하지 않음'
    if w[2] == 1 and w[0] <= ref and not re.search(r'올해|이달|이번|20\d\d', when):
        return None, '올해인지 내년인지 모름'       # 12월 기사 속 '12월'
    if w[1] < today or w[0] > today + timedelta(days=AHEAD_DAYS):
        return None, '지났거나 너무 멂'
    if not what:
        return None, '이름 없음'
    d0, d1, prec = w
    subj = what if _squash(corp) in _squash(what) else f'{corp} {what}'
    shown = when_text(d0, d1) if prec == 2 else f'{d0.month}월' if (d0.day, d1.day) == (1, _eom(d1.year, d1.month)) and d0.month == d1.month \
        else re.sub(r'^\s*(내년|새해|내후년|올해|오는|20\d\d년)\s*', '', when) if re.search(r'\d+\s*월', when) else when_text(d0, d1)
    if re.search(r'까지\s*$', when) and d0 == d1:
        shown += '까지'
    title = _html.unescape(re.sub(r'<[^>]+>', '', art.get('title') or '')).strip()
    return event('뉴스', f"news:{corp}:{d0}:{d1}", d0, d1, subj, title, x.get('sure') if x.get('sure') in ('확정', '예정', '전망') else '예정',
                 art.get('link') or '', when=shown, cat='news', names=(corp, art.get('corp_name'))), ''


def ask_ai(arts: list, today: date) -> list:
    import ai_analyst
    from daily_summary import EVENING_AI_MODEL
    if not getattr(ai_analyst, 'client', None):
        raise RuntimeError('Gemini 키가 없습니다')
    q = PROMPT.format(today=today.isoformat(), kinds=' · '.join(sorted(KINDS))) + '\n'.join(
        f"{i}. [{a['base_date']}] {a.get('corp_name') or ''} | {a.get('title') or ''} | {(a.get('description') or '')[:260]}" for i, a in enumerate(arts))
    err = None
    for model in (EVENING_AI_MODEL, ai_analyst.AI_MODEL_ID):      # 하루 몫이 모델마다 따로라 한쪽이 막히면 다른 쪽
        try:
            t = ai_analyst.client.models.generate_content(model=model, contents=q).text or ''
            g = re.search(r'\[.*\]', t, re.S)
            got = json.loads(g[0]) if g else []
            return [x for x in got if isinstance(x, dict) and isinstance(x.get('i'), int) and 0 <= x['i'] < len(arts)]
        except Exception as e:
            err = e
            log.warning(f'[주요일정] AI {model} 실패: {str(e)[:150]}')
            time.sleep(3)
    raise RuntimeError(f'AI 두 모델 모두 실패: {str(err)[:120]}')


def _link_id(u) -> str:
    import hashlib
    return hashlib.md5(str(u).encode()).hexdigest()[:10]


def news(sb, today: date, seen: set) -> tuple:
    rows, since = [], (today - timedelta(days=NEWS_DAYS)).isoformat()
    for a in range(0, 6000, 1000):
        d = sb.table('daily_news').select('id,base_date,corp_name,title,description,link').gte('base_date', since).order('id') \
            .range(a, a + 999).execute().data or []
        rows += d
        if len(d) < 1000:
            break
    arts = [x for x in rows if _link_id(x['link']) not in seen and _AHEAD.search(f"{x['title'] or ''} {x['description'] or ''}")]
    out, done, why = [], set(), {}
    for i in range(0, min(len(arts), NEWS_MAX * 3), NEWS_MAX):
        part = arts[i:i + NEWS_MAX]
        try:
            got = ask_ai(part, today)
        except Exception as e:
            log.warning(f'[주요일정] 뉴스 {len(part)}건은 다음 회차에 다시 봅니다: {e}')
            break
        done |= {_link_id(x['link']) for x in part}
        for x in got:
            ev, no = check_news(x, part[x['i']], today)
            if ev:
                out.append(ev)
            else:
                why[no] = why.get(no, 0) + 1
    log.info(f"[주요일정] 뉴스 {len(rows)}건 중 앞날이 적힌 새 글 {len(arts)}건 → 일정 {len(out)}개, 뺀 것 {why}")
    return out, done


# ── 합치기 ───────────────────────────────────────────────
CAT = {'fomc': r'FOMC(?!.*의사록)|연준.*(?:금리|회의)', 'ecb': r'ECB', 'boj': r'BOJ|일본은행', 'bok': r'금융통화위원회|금통위|한국은행.*금리',
       'jobs': r'고용보고서|비농업', 'cpi': r'CPI|소비자물가', 'ppi': r'PPI|생산자물가', 'retail': r'소매판매', 'jolts': r'JOLTS', 'pce': r'PCE|개인소득',
       'gdp': r'GDP', 'ism': r'ISM.*제조', 'ism2': r'ISM.*서비스', 'nyse': r'(?:뉴욕|미국).*휴장'}
_ABROAD = re.compile(r'미국|유럽|현지|영국|독일|프랑스|네덜란드|스페인')


def _span(r):
    return (date.fromisoformat(r['d0']), date.fromisoformat(r['d1'])) if r.get('d0') else None


_GUESS = re.compile(r'예상|전망|미확정|미정|미확인|목표|계획|잠정|추정|조건부|제안|최조기|대기|불확실|전후')
_FIXED = re.compile(r'확정|시행|효력|법정|법률|공식|마감|기한|시한|완료')


def base_sure(when: str, body: str) -> str:
    """원저자 줄의 확실함 — 시기 칸 괄호에 적힌 말 그대로('일자 미확정' → 전망, '확정' → 확정). 적힌 말이 없으면 내용 맨 앞 [ ]를 본다."""
    for s in (' '.join(re.findall(r'\(([^)]*)\)', when)), (re.match(r'\s*\[([^\]]*)\]', body) or ['', ''])[1]):
        if _GUESS.search(s):
            return '전망'
        if '예정' in s:
            return '예정'
        if _FIXED.search(s):
            return '확정'
    return '예정'


def base_rows(rows: list) -> list:
    """바탕(원저자) 줄에 날짜를 붙인다. 못 읽은 줄은 d0 없이 — 순서는 바로 앞 줄을 따라가고 저절로 내려가지 않는다."""
    out = []
    for r in rows:
        w = parse_when(r.get('시기'), r.get('연도'))
        x = {c: r.get(c) or '' for c in COLS}
        x.update(src='원저자', sure=base_sure(x['시기'], x['내용']), **({'d0': w[0].isoformat(), 'd1': w[1].isoformat(), 'prec': w[2]} if w else {}))
        out.append(x)
    return out


def alive(r: dict, today: date) -> bool:
    s = _span(r)
    return not s or s[1] + timedelta(days=1 if _ABROAD.search(r.get('시기') or '') else 0) >= today


def same(e: dict, r: dict) -> bool:
    """새 줄 e가 이미 있는 줄 r과 같은 일정인가."""
    a, b = _span(e), _span(r)
    if not a or not b:
        return False
    text, cat = f"{r['관련종목 및 업종']} {r['내용'] if r['src'] == '원저자' else ''}", e['cat']
    if cat in CAT:
        return bool(re.search(CAT[cat], r['관련종목 및 업종'])) and a[0] <= b[1] + timedelta(days=1) and b[0] <= a[1] + timedelta(days=1)
    if not any(_named(n, text) for n in e['names'] if len(n) > 1):
        return False
    # 있는 줄이 '1월 말' · '2월 중'처럼 두루뭉술하고 새 줄은 날짜가 있으면 둘 다 둔다 — 새 줄이 더 알려 주는 것이 있다
    if (b[1] - b[0]).days >= 9 and (a[1] - a[0]).days <= 4:
        return False
    if cat == 'earn':
        return '실적' in text and abs((a[0] - b[0]).days) <= 20
    if (b[1] - b[0]).days > 31:                  # '연중' · '하반기' 줄은 회사 이름만 같을 뿐 다른 일일 수 있다
        return False
    return a[0] <= b[1] and b[0] <= a[1]


def merge(base: list, prev: list, fresh: dict, today: date) -> list:
    """base = 바탕 줄, prev = 앞 회차에 우리가 더한 줄, fresh = {곳: [줄]}(곳마다 통째로 바꾼다) → 화면 순서의 줄."""
    ours, got = {}, {k: v for k, v in fresh.items() if v is not None}
    was = {(r['key'], r['d0'], r['d1']): r.get('added') for r in prev}
    whole = {e['cat'] for k, v in got.items() if k not in ('공시', '뉴스', '실적') for e in v}
    for r in prev:                                # 공식 달력은 새로 읽은 것으로 통째로 갈아 끼운다(날짜가 바뀌면 옛 날짜는 사라져야 한다)
        if r.get('cat') not in whole:
            ours[r['key']] = r
    for k in sorted(got, key=lambda k: {'공시': 1, '실적': 1, '뉴스': 2}.get(k, 0)):
        for e in got[k]:
            old = ours.get(e['key'])
            e['added'] = old.get('added') if old and (old['d0'], old['d1']) == (e['d0'], e['d1']) else was.get((e['key'], e['d0'], e['d1']), today.isoformat())
            ours[e['key']] = e
    rank = {'공식': 0, '실적': 1, '공시': 1, '뉴스': 2}
    keep = [r for r in base if alive(r, today)]
    seen_rows = [r for r in base if r.get('d0')]
    out = []
    # 같은 순위면 더 자세한(좁은) 날짜가 먼저 — '1월'과 '1월 7일'이 둘 다 있으면 날짜 있는 쪽을 남긴다
    for e in sorted(ours.values(), key=lambda r: (rank.get(r['src'], 3), date.fromisoformat(r['d1']) - date.fromisoformat(r['d0']), r.get('added') or '', r['key'])):
        if alive(e, today) and not any(same(e, r) for r in seen_rows) and not any(same(e, r) for r in out):
            out.append(e)
    # 순서: 날짜가 있으면 그날, '1월 말' · '2분기'처럼 폭이 있으면 그 끝. 못 읽은 줄은 앞줄 자리
    last, order = '', []
    for i, r in enumerate(keep):
        last = (r['d0'] if r['prec'] == 2 else r['d1']) if r.get('d0') else last
        order.append((last, 0, i, r))
    order += [(r['d0'] if (_span(r)[1] - _span(r)[0]).days < 15 else r['d1'], 1, i, r) for i, r in enumerate(out)]
    return [x[3] for x in sorted(order, key=lambda x: x[:3])]


# ── 실행 ─────────────────────────────────────────────────
def _latest(sb, kind) -> dict:
    r = sb.table(TABLE).select('base_date,payload').eq('kind', kind).order('base_date', desc=True).limit(1).execute().data
    return r[0] if r else {}


def run(dry: bool = False, ai: bool = True, today: date = None) -> dict:
    today = today or datetime.now(KST).date()
    sb = get_supabase_client()
    base = _latest(sb, KIND_BASE).get('payload') or {}
    last = _latest(sb, KIND).get('payload') or {}
    prev = [r for r in last.get('rows') or [] if r.get('src') != '원저자']
    seen = last.get('seen') or {}
    fresh, fails = {}, []
    fresh.update(official(today))
    see_d, see_n = set(), set()
    for name, fn in (('실적', lambda: (us_earnings(sb, today), None)), ('공시', lambda: disclosures(sb, today, set(seen.get('disc') or []))),
                     ('뉴스', (lambda: news(sb, today, set(seen.get('news') or []))) if ai else None)):
        if not fn:
            continue
        try:
            fresh[name], done, *gone = fn()
            if name == '공시':
                see_d = done
                prev = [r for r in prev if r['cat'] != 'disc' or r['key'].split(':')[1] not in gone[0]]
            elif name == '뉴스':
                see_n = done
        except Exception as e:                   # 한 곳이 안 돼도 나머지는 저장한다
            fails.append(name)
            log.warning(f'[주요일정] {name} 수집 실패 — 앞 회차 것을 씁니다: {e}')
    rows = merge(base_rows(base.get('rows') or []), prev, fresh, today)
    if not rows:
        raise RuntimeError('일정이 한 줄도 없습니다 — 저장하지 않습니다')
    if not last:                                 # 첫 회차는 모두 처음 보는 것이라 '새로'가 뜻이 없다
        for r in rows:
            r.pop('added', None)
    count = {}
    for r in rows:
        count[r['src']] = count.get(r['src'], 0) + 1
    payload = {'rows': rows, 'asof': today.isoformat(), 'saved_at': datetime.now(KST).strftime('%Y-%m-%d %H:%M'), 'base_saved_at': base.get('saved_at'),
               'count': count, 'new': sum(r.get('added') == today.isoformat() for r in rows), 'dropped': len(base.get('rows') or []) - count.get('원저자', 0),
               # 다시 볼 기간(며칠)의 몇 배만 남긴다
               'seen': {'disc': (list(seen.get('disc') or []) + sorted(see_d))[-1500:], 'news': (list(seen.get('news') or []) + sorted(see_n))[-1500:]}}
    if not dry:
        sb.table(TABLE).upsert({'kind': KIND, 'base_date': today.isoformat(), 'payload': payload, 'updated_at': datetime.now(timezone.utc).isoformat()},
                               on_conflict='kind,base_date', returning='minimal').execute()
        prune_snapshot(sb, TABLE, KIND, (today - timedelta(days=KEEP_DAYS)).isoformat())
    log.info(f"[주요일정] {'dry-run ' if dry else ''}{today} 전체 {len(rows)}줄 {count} · 새 일정 {payload['new']} · 바탕에서 내린 지난 줄 {payload['dropped']}"
             f"{' · 실패 ' + ', '.join(fails) if fails else ''}")
    return {'date': today.isoformat(), 'n': len(rows), 'count': count, 'new': payload['new'], 'fails': fails, 'payload': payload}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='쓰지 않고 계산만')
    ap.add_argument('--dump', help='결과를 이 경로에 JSON으로 저장')
    ap.add_argument('--no-ai', action='store_true', help='뉴스(AI)는 건너뛴다')
    a = ap.parse_args()
    r = run(dry=a.dry, ai=not a.no_ai)
    if a.dump:
        with open(a.dump, 'w', encoding='utf-8') as f:
            json.dump(r['payload'], f, ensure_ascii=False)
    print({k: v for k, v in r.items() if k != 'payload'})
