"""
dart_layout.py — 공시 원문(dart_form.Form)을 텔레그램에서 읽기 좋게 배치

[왜] 2026-12-22 사용자 지적 "공시 메시지가 가독성이 안 좋다, 내용도 다 포함되면 좋겠다".
  예전 파서(dart_parsers*.py)는 유형마다 고른 항목만 적어 빠지는 내용이 있었고(참고사항·상대방 매출·유보 사유 등),
  '이름: 값' 줄이 한 덩어리로 이어져 눈에 들어오지 않았다.

[방식] 원문 항목을 모두 읽어 둔 뒤(dart_form) 유형별 배치가 앞자리를 정하고, 배치에 쓰지 않은 항목은
  원문 순서대로 뒤에 이어 적는다. 그래서 모르는 서식·새 항목이 와도 내용이 빠지지 않는다.
  일부러 뺀 항목은 DROP 한 곳에 모아 둔다(이사 참석 인원·담당자 전화번호·'해당 없음' 같은 답).

[모양] 굵은 이름 + 값, 여럿이면 이름 아래 '• ' 줄. 본문에 이모지를 넣지 않는다.
  굵은 글자는 B…E 제어문자로 표시하고 main._build_msg가 HTML 이스케이프 뒤 <b>…</b>로 바꾼다.
"""
import difflib
import re
from collections import Counter
from datetime import date

from dart_form import HANGUL_NO as _ORDER, Grid, Item, Text, apart, is_blank, read_form

__all__ = ['render', 'dress', 'quarters', 'results', 'announced', 'B', 'E']

B, E = '\x02', '\x03'


def bold(s: str) -> str:
    return f'{B}{s}{E}'


# ══════════════════════════════════════════════
#  값 다듬기 — 금액 · 날짜 · 단위
# ══════════════════════════════════════════════

_NUMERIC = re.compile(r'^[△▲\-(]?\s*\d[\d,]*(?:\.\d+)?\s*\)?$')
_DATE = re.compile(r'(?<!\d)((?:19|20)\d{2})\s*(?:년|[.\-/])\s*(\d{1,2})\s*(?:월|[.\-/])\s*(\d{1,2})(?!\d|\s*분기)(?:\s*일)?\.?')
_YMD = re.compile(r'^((?:19|20)\d{2})(\d{2})(\d{2})$')


def num(s: str):
    """'1,234.5' · '△1,234' · '(1,234)' → 숫자. 숫자만 있는 글자가 아니면 None."""
    s = (s or '').strip()
    if not _NUMERIC.match(s):
        return None
    t = re.sub(r'[,\s]', '', s)
    neg = t[0] in '△▲-('
    t = t.strip('△▲-()')
    v = float(t) if '.' in t else int(t)
    return -v if neg else v


def won(v) -> str:
    """원 단위 금액 → 읽을 금액. 반올림한다(버리면 정정 전후가 같아 보인다)."""
    n, sign = abs(v), '-' if v < 0 else ''
    if n < 1_000_000:
        return f'{sign}{_plain(n)}원'
    if round(n / 1e4) < 10000:
        return f'{sign}{round(n / 1e4):,}만원'
    if n < 999.95e8:
        return f'{sign}{_plain(round(n / 1e8, 1))}억원'
    jo, eok = divmod(round(n / 1e8), 10000)
    return sign + (f'{jo:,}조' + (f' {eok:,}억원' if eok else '원') if jo else f'{eok:,}억원')


def _plain(v) -> str:
    """천 단위 쉼표, 소수는 원문 자리 그대로(끝의 0만 뺀다)."""
    if isinstance(v, float) and v != int(v):
        a, b = f'{v:,.4f}'.rstrip('0').split('.')
        return f'{a}.{b}'
    return f'{int(v):,}'


def dates(s: str) -> str:
    """날짜 표기를 2026-12-22로 맞춘다."""
    s = s.strip()
    m = _YMD.match(s)
    if m:
        return '-'.join(m.groups())
    s = _DATE.sub(lambda m: f'{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}', s)
    s = re.sub(r'(\d{4}-\d{2}-\d{2})(?=\d{1,2}:\d{2}|오전|오후)', r'\1 ', s)
    return re.sub(r'(\d{4}-\d{2}-\d{2})\s*[-~∼～–]+\s*(?=\d{4}-\d{2}-\d{2})', r'\1 ~ ', s)


def _as_date(s: str):
    m = re.match(r'^((?:19|20)\d{2})-(\d{2})-(\d{2})$', dates(s or ''))
    try:
        return date(*map(int, m.groups())) if m else None
    except ValueError:
        return None


def period(a: str, b: str) -> str:
    """시작 ~ 종료 (기간). 한쪽이 비면 있는 쪽만."""
    a, b = ('' if is_blank(x) else dates(x) for x in (a or '', b or ''))
    if not a and not b:
        return ''
    if not b:
        return f'{a}부터'
    if not a:
        return f'{b}까지'
    if a == b:
        return a
    x, y = _as_date(a), _as_date(b)
    if not x or not y or y < x:
        return f'{a} ~ {b}'
    days = (y - x).days + 1
    if days < 45:
        return f'{a} ~ {b} ({days}일)'
    yr, mo = divmod(round(days / 30.4375), 12)
    return f"{a} ~ {b} ({' '.join(p for p in (yr and f'{yr}년', mo and f'{mo}개월') if p)})"


# 항목 이름 끝의 단위 — '계약금액(원)' → 이름 '계약금액', 단위 '원'
_UNIT_LINE = re.compile(r'^(?:\[[^\]]{4,30}현재\s*\]\s*)?[(\[<]?\s*단위\s*[:：]\s*(.{1,30}?)[)\]>]?$')
_MONEY = re.compile(r'금액|가액|매출액|보증금|임대료|임차료|총액|보험료|한도|잔액|출자액|이자$|대금|자금$|총계|자본금|순손익|순이익|영업이익|영업손익')
_UNITS = '원|주|%|％|천원|백만원|억원|십억원|USD|US\\$|달러|EUR|유로|JPY|엔|CNY|위안|명|건|좌|배|년|개월|일'
_UNIT = re.compile(rf'\s*[(\[<]\s*(?:단위\s*[:：]?\s*)?({_UNITS})\s*(?:[,/·ㆍ][^)\]>]*)?[)\]>]')
_NUMBER = re.compile(rf'^\s*(?:\d{{1,2}}(?:-\d{{1,2}})?\s*[.)](?!\d)|\d{{1,2}}\s+(?=(?:취득|처분|거래|계약|발행|이사회|기타|투자|양수|양도|출자)[가-힣]*\s)|[Ⅰ-Ⅻ]\s*[.)]?|\(\d{{1,2}}\)|[①-⑳]|[{_ORDER}]\s*[.)]\s*(?=\S{{2}})|[-·•※○●▶□■*]+)\s*')


def _units(text: str) -> str:
    """단위 줄에서 단위만 — '백만 원, 주' → '백만원,주'. 단위 줄이 아니면 ''."""
    m = _UNIT_LINE.match(text)
    return re.sub(r'\s+', '', m.group(1)) if m else ''


_SCALE = {'천원': 10**3, '백만원': 10**6, '억원': 10**8, '십억원': 10**9, '조원': 10**12, '원': 1}
_CURRENCY = {'USD': '달러', 'US$': '달러', '달러': '달러', 'EUR': '유로', '유로': '유로', 'JPY': '엔', '엔': '엔',
             'CNY': '위안', '위안': '위안'}
# 한 주·한 좌 값은 줄여 적지 않는다('1주당 1,250,000원')
_PER_SHARE = re.compile(r'주당|1주|발행가|전환가|행사가|교환가|취득가|처분가|인수가|단가|액면가|기준주가|가액\s*\(?원/주|종가|매수가격')


_AMOUNT = re.compile(r'(?:금액|잔액|총액|대금|자본금|자기자본|매출액|차입금)$')


# '(주)'가 주식 수의 단위일 때 앞에 오는 말 — 없으면 회사 이름의 '(주)'
_SHARES = re.compile(r'주식|주수|수량|총수|증권등?의?수$|물량|신주|구주|잔고|잔량|주권|취득|처분|보유|소유|계정|합계|총계|소계|^계$|기타|거래량|증감|변동|부여|배정|발행|청약|소각|행사|전환|교환|'
                     r'콜옵션|매수|매도|매매|체결|주문|권리|예탁|담보|인수|잔여|누계|한도|보상|적수|상장|대여|대차|차입|반환|병합|분할|감자|\d년|(?:^|보유|소유|특정|유가|대상|지분|취득|처분|발행)증권$')


def _counts_shares(s: str, m) -> bool:
    before = re.sub(r'\s+', '', s[:m.start()])
    return not re.match(r'[가-힣A-Za-z]', s[m.end():]) and (not before or bool(_SHARES.search(before)))


def split_label(name: str) -> tuple:
    """원문 항목 이름 → (읽을 이름, 단위). 번호·글머리와 단위 괄호를 뗀다."""
    s = re.sub(r'(?<=[가-힣)])\s*\*{1,3}$', '', re.sub(r'\s+', ' ', (name or '').replace('ㆍ', '·')).strip())      # '취득가격 산정근거**'
    while True:
        m = _NUMBER.match(s)
        if not m or not s[m.end():].strip():
            break
        s = s[m.end():]
    unit = ''
    m = next((m for m in _UNIT.finditer(s) if m.group(1) != '주' or _counts_shares(s, m)), None)
    if m:
        unit = m.group(1).replace('％', '%')
        s = (s[:m.start()] + s[m.end():]).strip()
    return re.sub(r'\s+', ' ', s).strip(' :：'), unit


def _named_rows(value: str) -> str:
    """'1차: 2027.01.05 / 2차: 2027.01.26'처럼 줄마다 이름을 단 값은 쉼표로 잇는다"""
    rows = [re.sub(r'^\s*[-·•]\s*', '', x).strip() for x in value.split('\n') if x.strip()]
    return ', '.join(rows) if len(rows) > 1 and all(re.match(r'^[^:：]{1,14}\s?[:：]\s*\S.{0,30}$', x) and x[-1] not in ',(' for x in rows) else value


def fmt(value: str, unit: str = '', label: str = '') -> str:
    """항목 값 하나 → 읽을 글. 숫자에는 단위를 붙이고 날짜는 표기를 맞춘다."""
    v = re.sub(r'\s+', ' ', _named_rows(value or '').replace('ㆍ', '·')).strip()
    m = re.match(r'^([\d,.]+)\s*([A-Z]{3})\s*:\s*[A-Za-z][A-Za-z\s-]+$', v)      # '1,189,707,879 KRW : South-Korean Won'
    if m:
        return won(num(m.group(1))) if m.group(2) == 'KRW' else f'{m.group(1)}{_CURRENCY.get(m.group(2), " " + m.group(2))}'
    if re.search('[가-힣]{2}', v):
        v = _strip_mark(v)
    m = re.match(r'^(\d[\d,]*)\s*원$', v)
    if m and num(m.group(1)) >= 1e8:             # '80,679,515,291원'
        return won(num(m.group(1)))
    m = re.fullmatch(r'(\d[\d,]{4,}) (\d[\d,]{4,})', v)
    if m and '변동' in label and unit in _SCALE:     # 감자 전·후를 한 칸에 적은 '자본금 변동(원)'
        return ' → '.join(won(num(x) * _SCALE[unit]) for x in m.groups())
    n = num(v)
    if n is None:
        return dates(v) if len(v) <= 60 else v
    if _YMD.match(v) and not unit:
        return dates(v)
    if not unit and ',' in v and abs(n) >= 1e8 and _AMOUNT.search(re.sub(r'\s+|\([^)]*\)', '', label)):
        unit = '원'                              # 단위를 빠뜨린 금액('상장잔액 238,157,518,000')
    if not unit and ',' in v:
        unit = '원' if re.search(r'(?:전환|행사|교환|발행|액면|상환)가액$', label) else '주' if re.search(r'주식(?:의\s*)?수$|주식\s*총수$', label) else ''
    if unit in ('', '주') and re.fullmatch(r'\d{1,4}', v) and re.search(r'계약\s*건수$', label):
        unit = '건'
    if not unit and re.fullmatch(r'\d{1,4}', v) and re.search(r'(?:사망|부상|실종|피해|재해)자\s*수$', label):
        unit = '명'
    if unit in _SCALE:
        n *= _SCALE[unit]
        return f'{_plain(n)}원' if _PER_SHARE.search(label) and abs(n) < 1e8 else won(n)
    if unit == '%':
        return f"{v.strip('() ')}%"
    if unit in _CURRENCY:
        return f'{_plain(n)}{_CURRENCY[unit]}'
    if unit:
        return f'{_plain(n)}{unit}'
    return _plain(n) if ',' in v or abs(n) >= 10000 and len(v) > 5 else v


# ══════════════════════════════════════════════
#  긴 글 → 줄
# ══════════════════════════════════════════════

_MARKS = (
    ('num', re.compile(r'^\d{1,2}\s*(?:[.)](?!\d|(?:에|의|을|를|은|는|과|와|에서|까지|내지|항|호)\s)|\)(?=\d{1,2}차|\d{4}[년.]))\s*')),
    ('paren', re.compile(rf'^\(\s*(?:\d{{1,2}}|[{_ORDER}])\s*\)\s*')),
    ('circle', re.compile(r'^[①-⑳]\s*')),
    ('round', re.compile(r'^[ⓐ-ⓩ㉠-㉻]\s*')),
    ('roman', re.compile(r'^\((?:i{1,3}|iv|vi{0,3}|ix|x)\)\s*')),
    ('hangul', re.compile(rf'^[{_ORDER}]\s*[.)]\s*(?=\S)')),
    ('star', re.compile(r'^주\s*\d{0,2}\s*\)\s*|^\(\s*주\s*\d{1,2}\s*\)\s*|^[※*＊]+\s*(?:\d{1,2}\s*[.)]\s*)?')),
    ('box', re.compile(r'^[□■○●◎◇◆▶►ㅇ]\s*')),
    ('check', re.compile(r'^[√✓✔]\s*')),
    ('state', re.compile(r'^(?=\((?:기존|향후|종전|당초|변경\s*[전후]|정정\s*[전후])\)\s*\S)')),
    ('dash', re.compile(r'^[-–—·•ㆍ∙‧]\s*(?:\.\s+)?(?=\S)|^\.\s+(?=\S)')),
)
# 줄이 이런 말로 끝나면 다음 줄로 이어지는 글이다('…주식은' / '모든 주주권이 …')
_GOES_ON = re.compile(r'(?:[을를은는와,~∼～]|(?<=[A-Za-z)㈜])[가의]|(?<![결성효초통부학])과|에|에서|으로|(?<![결협동회합정논])의|(?:하|되|이|으)(?:여|며|면서)|[하되]고|되어|및|또는|위한|따른|대한|관한|인한|통한|의한|따라|있는|없는|환산한|예정이나|부터|까지)$')
_SUBJECT = re.compile(r'(?:^|\s)\S*(?:[가-힣)\]\'’”"](?<![같많높낮받얻맺])은|[가-힣)\]\'’”"](?<![또되하있없르받갖않])(?<!미치)는)\s(?!.*[:：]\s*\S)')
_NOUN_END = re.compile(r'(?:별도|기준|예정|동일|포함|제외|무관|미정|해당|참조|금액|수준|비율|대비|없음|있음|[:：])$|'
                       r'[을를]\s+\S{0,6}(?:획득|체결|취득|결정|완료|승인|신청|제출|발행|변경|종료|개시|진행|실시|추진|확보|수령|지급|납품|공급|이전|확정|부여|평가|확인)$')
_NAMED_ROW = re.compile(r'^(?:[A-Za-z]\s*\.\s*[^:：]{2,30}|[가-힣A-Za-z\d][^:：]{0,15})\s?[:：]\s*(?:\S.{0,40})?[\d원주%일)차]$')
# 장기계속계약의 차수별 기간과 금액 — '장기1차 / 계약기간 : … / 계약금액 : …' 세 줄을 한 줄로
_YEARLY = re.compile(r'(?:^|(?<=\n))[^\S\n]*-?[^\S\n]*((?:장기|제)?\s*\d{1,2}차(?:년도)?)\s*계약기간\s*[:：]\s*([^\n~]{2,14}~[^\n]{6,14}?)\s*\n\s*-?\s*계약금액\s*[:：]\s*([\d,]{5,}\s*원?)(?=\s|$)')
_TITLE = re.compile(r'^[1-9]차\s*(?:목적|평가|유효성|안전성)')      # 임상시험의 '1차 목적' — 번호 없는 소제목
_SENT_END = re.compile(r'(?:[.。;!?)\]」』”"\']|[다음임함됨름봄짐]|(?<![개중주필수소])요)$')
# '상기 2. 계약내역의 …' — 메시지에는 항목 번호가 없으므로 번호 가리킴을 뗀다
_REF_Q = re.compile(r'^(?:\d{1,2}\s+)?(?:상기|위)\s*[\'"‘“「]\s*\d{1,2}(?:-\d+)?(?!\d|\s*(?:주당|주\s|회|차|개|년|월|일|분기|단계))\s*[.)]?\s*([^\'"’”」]{1,24})[\'"’”」]\s*')
_QUOTED_NO = re.compile(rf'[\'‘“「"]\s*(?:\d{{1,2}}(?:-\d+)?|[{_ORDER}])\s*\.(?!\s*\d)\s*([^\'’”」"]{{1,30}})[\'’”」"]')      # '10. 이사회결의일' → '이사회결의일'
# 항목 번호가 아니라 글의 뜻인 숫자 — '제1항 및 제2항에도 불구하고'(계약·정관 조항), '위 1) 내지 3)에 의하여', '위 1번 계약은', '1번째', '1주당'
_CLAUSE = re.compile(r'^(?:상기|위)?\s*(?:제\s*\d|\d{1,2}\s*(?:번째|주당|번\s*계약(?:[은의이을에]|\s)|(?:번|항|호|[.)])?\s*(?:내지|에도|에\s|각\s|기재\s|규정|(?:및|또는|[과와])\s*(?:제\s*)?\d{1,2}\s*(?:항|호)에)))')
_NTH = r'\d{1,2}(?:[-.]\d+)?\s*(?:번|항|호)?'
_REF = re.compile(rf'^(?:상기|위)\s*{_NTH}(?:\.?\s*(?:및|과|와|,|~)\s*{_NTH})*(?!차|회차|개|건|명|년|월|일|분기|단계|배|(?:회|사|인|주)\s)\s*(?:[.,:)]\s*(?:의\s+)?|의\s+|(?=[가-힣]))(?:항(?:목)?의?\s+)?(?:[{_ORDER}]\s*[.)]\s*)?'
                  rf'|^\d{{1,2}}\s*(?:번|항)\s*(?:의\s+)?(?:[{_ORDER}]\s*[.)]\s*)?(?=[가-힣\'‘"“])')
_REF_BOX = re.compile(r'\[\s*\d{1,2}(?:-\d+)?\s*\.\s*([^\]\n]{2,40})\]')      # '[4. 변경일자] 및 [5. 변경확인일자]는'
_REF_MID = re.compile(r"(?:(?<=[\s'‘(])(?:상기|위)\s*|(?<=및\s)|(?<=[과와]\s))\d{1,2}\s*(?:\.\s*|의\s+)(?=[가-힣])|(?<=\s)\d{1,2}\s*항의\s+(?=['‘])"
                      r"|(?<=[\s(])상기\s*\d{1,2}\s*(?:항|번)(?:의\s*|\s+)(?=(?:계약|최근|담보|채권|채무|취득|처분|발행|투자|거래|양수|양도|금액)[가-힣]*)")


def _nth(line: str) -> int:
    """줄 머리 번호가 몇 번째인가 — '2)' → 2, '나.' → 2, '②' → 2"""
    m = re.match(rf'\W*(\d{{1,2}}|[{_ORDER}]|[①-⑳])', line)
    return 0 if not m else int(m[1]) if m[1].isdecimal() else _ORDER.find(m[1]) + 1 or ord(m[1]) - ord('①') + 1


def _mark(line: str, last: str = None):
    """줄 머리의 번호·글머리 → (종류, 나머지 글). last = 앞서 나온 한글 번호('다.'가 '…습니/다.'의 꼬리인지 가린다)."""
    if re.match(r'^-\d[\d,.]*\s*(?:%|원|천원|백만원|억원|주)?$', line):      # 음수
        return '', line
    for name, rx in _MARKS:
        m = rx.match(line)
        if m and line[m.end():].strip():
            if name == 'hangul' and last is not None and line[0] != '가' and _ORDER.find(line[0]) != _ORDER.find(last) + 1 and \
                    (line[0] in '다사자' or _ORDER.find(line[0]) < _ORDER.find(last)):      # 사이의 번호를 덜어 낸 '나. … 라. …'은 번호다
                continue
            return name, line[m.end():].strip()
    return '', line


# 줄바꿈 없이 붙어 온 글('…입니다.나. …합니다. ② …') — 문장 끝 바로 뒤의 번호 앞에서 나눈다
_GLUED = re.compile(rf'(?<=[다요음임함됨]\.)\s*(?=\d{{1,2}}\)\s*\S|\(?주\s*\d{{1,2}}\s?\)|(?:[{_ORDER}]|\d{{1,2}})[.)]\s*[가-힣\'"‘“(\[]|\(\d{{1,2}}\)\s*\S|[①-⑳※▶■□]|-\s*[가-힣])|(?<=[음임함됨])(?=-\s?[가-힣])')


# 번호 목록의 n번째 머리 — 앞 글자가 낱말의 일부면('…한다.' '발행회사.' '절차.') 번호가 아니다
_SAFE = {'다': r'(?<![한된있없이하니됐했였는은인진른])', '사': r'(?<![회이감공])', '자': r'(?<![투증이주당대가])', '차': r'(?<![절\d])', '라': r'(?<![하])'}
_SEQ = (
    lambda n: rf'{n}\s*\.\s*(?=[가-힣㈜\'"‘“(「\[])',
    lambda n: rf'{n}\)(?!(?:에|의|을|를|과|와|은|는|에서|항|호)\s)\s*(?=\S)',
    lambda n: rf'\({n}\)(?!(?:에|의|을|를|과|와|은|는|에서|항|호)\s)\s*(?=\S)',
    lambda n: f"{_SAFE.get(_ORDER[n - 1], '')}{_ORDER[n - 1]}\\s*\\.\\s*(?=[가-힣A-Z(「\\[\\d])",
)


def _unglue(text: str) -> str:
    """'1.최대주주 변동2.질권 해지'처럼 한 줄로 붙어 온 번호 목록을 줄로 나눈다(번호가 차례로 이어질 때만)."""
    text = re.sub(r'(?<=[가-힣]로부)\s+(?=터(?:[\s,.)]|$))', '', text)      # '일자로부⏎터 120일' — 칸 폭에 맞춰 끊긴 토씨
    text = re.sub(r'\\\s?(?=\d[\d,]{2,})', '₩', text)        # 한글 글꼴에서 원화 기호로 보이는 역슬래시
    share = r'[가-힣]{2,8}\s?\d{1,3}\s?%\s*[:：]'
    if len(re.findall(share, text)) > 1:        # '선수금 10%: PO후 즉시 T/T- 잔금 90%: …'
        text = re.sub(rf'^\s*(?={share})', '- ', re.sub(rf'(?<=[^\s-])-\s(?={share})', '\n- ', text))
    if len(re.findall(r'(?<=[가-힣\d)])-\s(?=[가-힣\'‘(])', text)) > 1:      # '…사항- 신주의 청약일 : …- 신주의 납입일 : …'
        text = re.sub(r'(?<=[가-힣\d)])-\s(?=[가-힣\'‘(])', '\n- ', text)
    text = re.sub(r'(?<=[가-힣.)])(?=\d{1,2}[.)]\s*기타\s*사항)', '\n', text)
    text = re.sub(r'(?<=[.%)])-\s?(?=(?:상기|본|당사|동)\s)', '\n- ', text)
    text = re.sub(r'(?<=[^\s(])[^\S\n]+※\s*(?=\S)', '\n※ ', text)
    text = re.sub(r'(?<=건)[^\S\n]+(?=제\s*\d+(?:-\d+)?\s*호\s*의안)', '\n', text)
    text = re.sub(r'(?<=[가-힣)\s])(있음|없음)(?=[가-힣]{2})(?!으로|을|이|에|은|과|의|시)', r'\1. ', text)
    text = re.sub(r"(?<=[가-힣A-Za-z)\]])[^\S\n]+(?=['‘’]\d\d(?:\.\d{1,2})?\s*[~∼])", '\n', text)      # "'08~'17.12 … 변호사 '18.04~'19.06 …"
    if '①' in text:                            # '…나머지 사업부문② 분할신설회사'
        text = re.sub(r'(?<=[가-힣)])(?<![과와및의은는이가을를중])(?=[②-⑳]\s*(?:[가-힣]{2}|제\d))', '\n', text)
    if re.search(r'(?:^|\n)\s*A\.\s', text) and re.search(r'\n\s*B\.\s', text):
        for a, b in zip('BCDEFGHIJ', 'CDEFGHIJK'):
            if re.search(rf'\n\s*{a}\.\s', text):
                text = re.sub(rf'(?<=[^\s\n])[^\S\n]+(?={b}\.\s[가-힣])', '\n', text, count=1)
    first = re.search(r'(?:^|\n)\s*\(i\)', text)      # '(ii) … 2,480,350주(iii) …' — 줄 첫머리의 (i) 뒤에서만(글 가운데의 '(i) … 및 (ii) …'는 그대로)
    if first:
        text = text[:first.end()] + re.sub(r'(?<=[가-힣\d.)])(?<!및)(?<!또는)[^\S\n]*(?=\((?:ii|iii|iv|v|vi|vii)\)\s)', '\n', text[first.end():])
    text = re.sub(r'(?<=[가-힣)])\s*-\s*(?=(?:존속|소멸|분할|신설|합병|피합병)[가-힣]{0,6}\s*[:：])', '\n- ', text)
    text = re.sub(r'(미치는\s*(?:중요\s*)?영향(?:\s*및\s*효과)?)(?=(?:본|당사|상기|금번|[가-힣(])[가-힣)]*\s*[가-힣])(?!에|를|을|은|는|이|가|의|으로|과|와|도)', r'\1: ', text)
    text = re.sub(r'(?<=[가-힣])(?=(?:19|20)\d{2}년\s?\d)', ' ', text)
    text = re.sub(r'(^|\n|(?<=[.)다]))[^\S\n]*(\[[^\]\n]{4,60}\])[^\S\n]*(?=[^\s.,)]|$)', lambda m: m.group(0) if re.search(
        rf'(?:^|\n)\W*(?:\d{{1,2}}|[{_ORDER}])\s*[.)]\s*$', m.string[max(0, m.start() - 8):m.start(2)]) else f'\n{m.group(2)}\n', _GLUED.sub('\n', text))
    for seq in _SEQ:
        head = re.compile(r'(?:^|\n|(?<=[.)\]」:])|(?<=[한하]다)(?=1))[^\S\n]*' + seq(1))
        m, n = head.search(text), 2
        if not m:                                # 앞 번호는 다른 칸에 있고 '2)…3)…'만 붙어 온 글
            n, m = next(((k + 1, x) for k in range(2, 10) for x in [re.match(r'\s*' + seq(k), text)] if x), (2, None))
        while m and n <= len(_ORDER):
            pos, again = m.end(), head.search(text, m.end())
            m = re.compile(r'(?<=[^\s(\'"‘“「\[<])[^\S\n]*(?<![\d(])(?<!\d\.)(?<!\d\.\s)(?<!상기\s)(?<!하기\s)(?<!아래\s)(?<!위\s)(?<!및\s)(?<!또는\s)(?=' + seq(n) + ')|(?<=\n)(?=' + seq(n) + ')').search(text, pos)
            if again and n > 2 and (not m or again.start() < m.start()):      # '…1) 발행일 … 2) 만기일 …' — 다시 1)부터 시작하는 둘째 목록
                m, n = again, 2
                continue
            if m:
                if m.start() and text[m.start() - 1] != '\n':
                    text = text[:m.start()] + '\n' + text[m.end():]
                m = re.compile(seq(n)).search(text, m.start())
            n += 1
    return text


_CAREER = re.compile(r"^['‘’]?(?:19|20)?\d{2}\s*(?:[./년]\s*\d{0,2}\.?\s*월?)?\s*[~∼–]")
_REGION = re.compile(r'^(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충청?[북남]|충북|충남|전[북남]|전라[북남]도|경[북남]|경상[북남]도|제주)\S*\s\S+[시군구읍면동]\s')


def _tight(s: str) -> str:
    """'( 단 , 차입금 상환 제외 )' → '(단, 차입금 상환 제외)'"""
    return re.sub(r'(?<=[가-힣)])\s+,\s*(?=\S)', ', ', re.sub(r'\s+\)', ')', re.sub(r'\(\s+(?=\S)', '(', s)))


def _open(s: str) -> bool:
    """닫히지 않은 괄호·따옴표가 있는가"""
    return any(s.count(a) > s.count(b) for a, b in ('()', '[]', '“”', '‘’', '「」')) or s.count('"') % 2 == 1 or len(re.findall(r"'(?!\d\d(?:년|\.|/|\s))", s)) % 2 == 1


def _width(s: str) -> int:
    """화면 폭(한글 2, 영숫자 1)."""
    return sum(2 if ord(c) > 0x1100 else 1 for c in s)


# 사람의 생년월일과 전화번호는 적지 않는다
_PRIVATE = re.compile(r'\s*\(\s*(?:19|20)?\d{2}\s*[.년]\s*\d{1,2}\s*[.월]\s*\d{1,2}\s*[.일]?\s*생\s*\)|\s*\(\s*(?:생년월일|전화\s*(?:번호)?|연락처|TEL)\s*[:：]?\s*\d[^()]*\)|\s*(?:생년월일|전화\s*(?:번호)?|연락처|TEL)\s*[:：]\s*[\d][\d.\-~,/() 년월일]*\d(?:일)?')


_LABEL = re.compile(r'^[^:：]{1,30}(?<![다음같이])\s*[:：]$')
_BARE = re.compile(r'\s*\((?:주|원|명|건|%)\)$')      # 제목 끝의 단위


# 읽는 데 쓸 데가 없는 안내 — '관련공시 : 해당사항 없음', '상기 표의 금액 단위는 원 기준입니다'
_STOP = '\x1e'                                  # 글을 줄로 나눌 때 표시 줄 앞에 붙이는 제어문자
# 줄 하나로 적은 표시 — '1) ~ 3) 좌동'·'<변경없음>'·'…(중략)…'은 그대로라는 뜻, '(삭제)'는 그 자리의 글을 뺐다는 뜻
_KEPT = re.compile(rf'^(?:[{_ORDER}]\s*[.)])?' r'[\W\d①-⑳]*(?:좌\s*동|상\s*동|(?:현행|종전|기존)(?:과|와)?\s*(?:같\s*음|동\s*일)(?:함)?|(?:연번|번호|항\s*번호|조항)\s*(?:수정|변경|이동)|(?:이하|이후|이전)?\s*(?:생\s*략|동\s*일)|[전중후]\s*략|(?:변경|변동)\s*(?:사항)?\s*없음|(?:기존|종전|정정\s*전)\S{0,4}\s*동일(?:함|합니다)?)\W*$')
_TAKEN = re.compile(rf'^(?:[{_ORDER}]\s*[.)])?' r'[\W\d①-⑳]*(?:(?:문구\s*)?삭\s*제|추\s*가|신\s*설)\W*$')
_CHAFF = re.compile(r"^\W*(?:(?:주\s*\d*\s*\)|\d{1,2}\s*[.)])\s*)?(?:관련\s*공시(?:일)?\s*[:：]\s*(?:해당\s*사항\s*)?없음\W*$|(?:상기|위|본)?\s*표의?\s*금액\s*단위는\s*\S+\s*(?:기준)?\s*(?:입니다|임)\W*$"
                    r"|(?:상세\s*(?:내용|사항)은|자세한\s*(?:내용|사항)은)?\s*(?:하기|상기|아래)?\s*(?:\d{1,2}\s*\.)?\s*['\"‘“]?\s*(?:\d{1,2}\s*\.)?\s*기타\s*투자\s*판단에?\s*참고할\s*사항\s*['\"’”]?\s*을?\s*참(?:조|고)[^.]{0,14}\W*$"
                    r"|\S{2,60}_p-?\d{1,3}\s*$"      # 붙임 그림의 파일 이름('겜플리트_합병계약서_v2_p-1')
                    r"|\(?\s*(?:전\s*화|팩\s*스|홈\s*페이지|FAX|TEL)\s*(?:번\s*호)?\s*\)?\s*[:：]?\s*(?:[\d()\-–.~\s]+|(?:https?://|www\.)\S+)$"
                    r"|(?:법인|사업자)\s*등록\s*번호?\s*[:：]?\s*[\d-]+$|(?:\S.{0,80}\.(?:jpe?g|png|gif|bmp)\s*)+$"
                    r"|(?:이?라는|와\s*같은|과\s*같은)?\s*(?:판결|결정|재판)을\s*구(?:합니다|함|한다)\W*$"
                    r"|\(?\s*작성\s*(?:예시|요령)\s*\)|주요사항보고서\s*/\s*거래소\s*신고의무\s*사항$|주권상장법인이\s*증권시장에서\s*시가가\s*형성되어\s*있지\s*않은\s*종목을.{0,40}추가\s*기재\W*$|상장회사는\s*독립이사,\s*비상장회사는\s*사외이사에\s*해당\W*$)")


_NTH_OF = re.compile(r'(?:^|(?<=[\s(]))(상기|위)[^\S\n]*\d{1,2}[^\S\n]*(?:번|항)?[^\S\n]*의[^\S\n]*(?=(?:계약금액|내용)[은는이을의])')      # '상기2의 계약금액은'


def paragraphs(text: str) -> list:
    """긴 글을 [(깊이, 글)]로 — 서식 폭에 맞춰 끊긴 줄은 잇고, 번호·글머리는 깊이로 바꾼다.

    다음 줄의 첫 낱말이 앞줄에 들어갈 자리가 있었는데도 줄이 바뀌었으면 일부러 바꾼 줄이다('1. 배당기준일 안내' 다음 줄).
    """
    text = _YEARLY.sub(lambda m: f'- {re.sub(chr(32), "", m[1])}: {m[2].strip()}, {m[3].strip()}', text or '')
    text = _NTH_OF.sub(r'\1 ', _PRIVATE.sub('', text).replace('ㆍ', '·'))
    lines = [ln.strip() for ln in _unglue(text).split('\n')]
    lines = [re.sub(r'^(?:[-=]+\s*>|⇒|▷|➔|➡)\s*(?=\S)', '→ ', ln) for ln in lines]
    lines = [re.sub(r'^\(\s*((?:변경|정정|개정)\s*[전후])\s*\)$', r'\1 :', ln) for ln in lines]      # 앞줄에 붙이면 '… 매 결산기말(12월 31일) (변경 후)'처럼 뜻이 뒤집힌다
    lines = [_STOP + ln if _KEPT.match(ln) or _TAKEN.match(ln) else ln for ln in lines]
    lines = [re.sub(r'(?<=[다음임함됨]\.)\s*\(\s*단위\s*[:：][^)]*\)$', '', ln) for ln in lines]      # 다음 표의 단위가 문장 끝에 붙은 것
    lines = [ln for i, ln in enumerate(lines) if not _CHAFF.match(ln) and not (i and (re.search(r'[다음임함됨]\.$', lines[i - 1]) or _CHAFF.match(lines[i - 1])) and re.match(r'^\(\s*단위\s*[:：][^)]*\)$', ln))]
    lines = [ln for ln in lines if ln and not re.match(r'^\(\d{1,2}\)$|^\d{1,2}\)$|^[-–—=_.·*\s]+$|^[-–=<(\[\s]*(?:아\s*래|다\s*음)[-–=>)\]\s]*$|^\(한국거래소\)$|^[\W\d]*(?:좌\s*동|상\s*동)\W*$', ln)]
    widths = sorted(_width(ln) for ln in lines if ln[0] != _STOP)
    usual = widths[int(len(widths) * 0.8)] * 1.6 if widths else 0      # 끊지 않고 길게 쓴 문단 몇 개는 폭을 잴 때 뺀다
    full = max((w for w in widths if w <= usual), default=0) * 0.85
    out, last, prev = [], '', ''
    stack, seen = [], {}                        # 지금 줄 위에 열려 있는 번호 종류들, 종류마다 마지막 번호
    tails = next((i for i in range(len(lines), 0, -1) if _mark(lines[i - 1])[0]), 0)      # 뒤에 번호 줄이 더 없는 첫 줄
    refers = {k for k, r in (('circle', '①-⑳'), ('round', 'ⓐ-ⓩ㉠-㉻')) if re.search(rf'[(+,]\s*[{r}]|[{r}]\s*(?:의\s|[+,×/)-]\s*[{r}(\d]|[+×/])', text or '')}
    last_no, lead = max((i for i, x in enumerate(lines) if _mark(x)[0] in ('num', 'hangul')), default=0), False
    stop = False                                 # 바로 앞이 '(중략)' 같은 표시 줄이었다
    for at, ln in enumerate(lines):
        if ln[0] == _STOP:
            if out and '략' in ln and re.search(r'(?:[,、은는이가을를의에와과로며고]|및|또는|에서|하여|되어|[가-힣]해)$', out[-1][1]):
                out[-1][1] += ' ' + ln[1:]       # '…까지 계산하며, (후략)' — 문장을 끊은 자리
            stop = True
            if re.match(rf'^[{_ORDER}]\s*[.)]', ln[1:]):
                last = ln[1]                     # '나. (삭제)' 다음은 '다.'
            elif last and '삭' in ln:            # 번호를 떼고 '(삭제)'만 남은 줄도 한 자리를 차지한다
                last = _ORDER[_ORDER.find(last) + 1:][:1] or last
            continue
        broke, stop = stop, False
        if out and not broke and re.match(r'^\([^()]{2,40}\)\.?$', ln) and not re.match(r'^\(.{1,2}\)$', ln):
            out[-1][1] += ' ' + ln               # '…지정되었습니다.' 다음 줄의 '(코스닥시장 상장규정 제53조)'
            prev = ln
            continue
        if re.match(r'^\[[^\]]{4,60}\]$|^\[\s*[가-힣][가-힣\s]{1,8}\]$', ln):     # 글 안의 소제목
            out.append([0, ln.strip('[] '), True])
            stack, last, prev = ['title'], '', ln
            continue
        if re.match(r'^<[^<>]{4,60}>$', ln):
            out.append([out[-1][0] if out and stack not in ([], [''], ['title']) else 0, ln.strip('<> '), True])
            stack, prev = stack if stack not in ([], ['']) else ['title'], ln
            continue
        if out and re.match(r'^(?:니다|습니다|입니다|합니다|다)\s*\.', ln) and not (ln[0] == '다' and (last == '나' or apart(prev, ln))) and not _SENT_END.search(out[-1][1]):
            out[-1][1] += ln
            prev = ln
            continue
        if out and re.match(r'^(?:은|는|을|를|의|와|과|로|으로|에서|에게)\s+\S', ln) and re.search(r'[\'"’”」』)\]]$', prev):
            out[-1][1] += ln
            prev = ln
            continue
        if out and not broke and re.fullmatch(r'(?:[-·•※*]\s*)?「[^「」]+」', prev) and ln[0] != '「' and not _mark(ln)[0]:
            out[-1][1] += ' ' + ln
            prev = ln
            continue
        if out and re.match(r'^(?:간|등|및|또는|혹은|을|를|의|와|과|로|으로|에서|에게|까지|부터)\s+\S', ln) and not _SENT_END.search(re.sub(r'\([^()]*\)$', '', out[-1][1])):
            out[-1][1] += ('' if re.match(r'^(?:을|를|의|와|과|로|으로|에서|에게|까지|부터)\s', ln) else ' ') + ln
            prev = ln
            continue
        if out and ln[0] in ':：→' and len(ln) > 1:      # '피고인 서00' 다음 줄의 ': 징역 10월', '결과 : …' 다음 줄의 '→ …'
            out[-1][1] += f' {ln}'
            prev = ln
            continue
        m = re.match(r'^(\d{1,2})\s+(?=[가-힣A-Z\'‘“\[(])', ln)
        if m and out and int(m.group(1)) == seen.get('num.', 0) + 1 > 2 and _SENT_END.search(prev):      # '4. … 5 오메가7 유한회사는' — 점을 빠뜨린 번호
            ln = f'{m.group(1)}. {ln[m.end():]}'
        mark, body = _mark(ln, last if out else None)
        if mark == 'hangul':
            last = ln[0]
        if not mark and _LABEL.match(ln) and not _GOES_ON.search(prev):      # '기성부분금 :' — 번호 없이 이름만 적은 소제목
            mark = 'label'
            if stack == ['']:
                stack = []
        elif not mark and out and _LABEL.match(out[-1][1]) and not re.match(r'^[^:：]{1,30}\s?[:：]\s*\S', ln):      # '접수기간 :' 다음 줄의 '2026년 9월 9일 ~ …'
            out[-1][1:] = [f'{out[-1][1]} {ln}', False]
            prev = ln
            continue
        if out and not mark and not _TITLE.match(ln) and not _CAREER.match(ln) and not re.match(r'^\(순번\s*\d', ln) and not (_REGION.match(ln) and _REGION.match(prev)):
            wrapped = _width(prev) + 1 + _width(ln.split()[0]) > full or _GOES_ON.search(prev) or re.match(r'^\([^()]+\)\s*[가-힣]', ln) or \
                _open(out[-1][1]) or _SUBJECT.search(out[-1][1]) and not _NOUN_END.search(out[-1][1])
            if _NAMED_ROW.match(prev) and _NAMED_ROW.match(ln) and not _open(out[-1][1]):
                wrapped = None                   # '선금 : 7,234,080,000' 다음 줄의 '중도금(1차) : 3,778,762,600'
            cut = wrapped is not None and _width(prev) + 1 + _width(ln.split()[0]) > full and re.search(r'(?<![다요음임함됨])\s?\([^()]*\)$', prev) and re.match(r'^[가-힣]+(?:을|를|은|는|이|가|의|에|와|과|로)\s', ln)
            if apart(prev, ln) and not _GOES_ON.search(prev) and not _open(out[-1][1]):
                broke = True                     # 원문에 빈 줄이 있던 자리 — 폭에 맞춰 끊은 줄이 아니다
            if not broke and (cut or wrapped and not _SENT_END.search(out[-1][1]) and not re.search(r'개\s?요$', out[-1][1])):
                out[-1][1] += ' ' + body
                prev = ln
                continue
        up, titled = (out[-1][0], out[-1][2]) if out else (0, False)
        if mark == 'num':                       # '1.'과 '1)'은 다른 단계 — '1. … 2) …'처럼 번호가 이어지면 같은 단계
            m = re.match(r'(\d+)\s*([.)])', ln)
            no, mark, other = int(m.group(1)), 'num' + m.group(2), 'num' + ').'[m.group(2) == ')']
            if mark not in stack and other in stack and no > 1 and seen.get(other) == no - 1:
                mark = other
            if no > 1 and not {'num.', 'num)'} & set(seen) and stack and stack[0] not in ('', 'title', 'label'):
                stack = []                       # '가. … 나. … 2. …' — 앞의 1번을 잘라 낸 토막. 2번은 가·나보다 윗단계다
            seen[mark] = no
        if mark in ('num.', 'num)', 'hangul', 'paren', 'circle', 'round') and mark not in stack and stack[-1:] == ['dash']:
            kind = mark[:3] if mark[:3] == 'num' else mark
            same = [i for i in range(at, len(lines) - 1) if _mark(lines[i], last)[0] == kind]
            then = [_mark(lines[i + 1], last)[0] for i in same]
            if then[:2] == ['dash'] * 2 and kind not in then and _nth(lines[same[1]]) == _nth(ln) + 1:
                stack.pop()
        if mark == 'star':
            then = next((m for m, _ in (_mark(x, last) for x in lines[at + 1:]) if m and m != 'star'), '')      # 별표 다음에 같은 목록이 이어지는가
            depth = min(up + 1, 2) if then and then in stack[1:] and out else 0
            if re.search(r'\(\s*단위\s*[:：][^)]*\)$', ln) and at + 1 < len(lines) and _mark(lines[at + 1])[0] == 'dash':
                stack = ['star', 'dash']
        elif mark == 'dash' and not out and _SENT_END.search(body) and any(_mark(a)[0] == 'hangul' and _mark(b)[0] == 'dash' for a, b in zip(lines, lines[1:])) and _mark(lines[min(at + 1, len(lines) - 1)])[0] == 'num':
            depth, lead = 0, True                # '- 본 공시는 …입니다. / 1. … / 가. … / - …' — 맨 앞 줄은 뒤의 목록과 다른 단계
        elif mark == 'dash' and lead and at >= last_no and _SENT_END.search(body) and stack.index('dash') if 'dash' in stack else False:
            stack, depth = ['dash'], 0           # 번호 목록이 끝난 뒤의 '- 상기 …입니다.'
        elif mark == 'dash' and stack == [''] and at == len(lines) - 1 and _SENT_END.search(prev) and _SENT_END.search(body):
            depth = 0                            # 번호 없는 문장들 끝에 하나만 붙은 '- 상기 …있습니다.'
        elif mark:                              # 번호 없는 글로 시작하면 뒤의 번호·글머리 목록은 한 단계 아래
            if mark in stack:
                del stack[stack.index(mark) + 1:]
            else:
                stack.append(mark)
            depth = min(len(stack) - 1, 2)
        else:                                   # 번호 없는 줄 — 제목 같은 짧은 줄 밑이면 한 단계 아래, 아니면 앞줄과 같은 단계
            if not stack:
                stack.append('')
            if stack == [''] or at >= tails and not titled and re.match(r'^(?:상기|본\s?(?:공시|건|계약)|위\s|동\s|기타|향후)', ln):
                depth = 0
            elif titled:
                depth = min(up + 1, 2)
            elif _CAREER.match(ln) and _CAREER.match(prev.lstrip('-·• ')):
                depth = up
            elif up > 1 and re.match(r'^[^:：]{1,20}\s*[:：]\s*\S', prev) and _width(prev) < 80 < _width(body) and re.search(r'[다음임함]\.$', body) and not re.match(r'^[^:：]{1,20}\s*[:：]', body):
                depth = up - 1                   # '현금납입금액 : …' 목록 다음의 '제3자배정 대상자인 …할 예정입니다.'
            else:
                depth = 0 if stack[0] == '' and _SENT_END.search(body) else up
            if depth == 0 and stack[0] == '':
                del stack[1:]
        titled = bool(mark) and re.fullmatch(r'\[[^\]]{2,60}\]', body)      # '(1) [미국 현지 채용 인력]'
        body = body.strip('[]') if titled else body
        if mark in refers:
            body = f'{ln[0]} {body}'
        if mark in ('dash', 'box', 'star', 'check'):
            body = re.sub(r'^\d{1,2}\s*\.\s*(?=[가-힣])', '', body)      # '- 4. 재평가내역의 장부가액'
        body = re.sub(r"^상기\s*표\s*(?:의|에서|중)?\s*(?:\d{1,2}\s*번\s*의?\s*)?(?=['‘“])", '', body)
        body = re.sub(r"(?<=['‘])\s*\d{1,2}\s*번\s*의?\s+(?=[가-힣])", '', body)
        body = re.sub(r'^(?:상기|위)\s*\d{1,2}(?:-\d+)?\s*[.)]?\s*(?=[\'"‘“「])', '상기 ', body)      # "상기 2 '금전대여내역' 중"
        body = _REF_Q.sub(lambda m: m.group(1) + (' ' if re.match(r'(?:및|중|관련|내역|항목|또는)', body[m.end():]) else ''), body)
        body = _QUOTED_NO.sub(r"'\1'", _REF_BOX.sub(r"'\1'", body))
        body = (body if _CLAUSE.match(body) else _REF.sub('', body)).strip()
        body = body if '연번' in body else _REF_MID.sub('', body).strip()      # '연번 16과 17의 담보계약'의 숫자는 항목 번호가 아니다
        body = re.sub(r"^([^'‘“\"]{2,30}(?:및|또는)) ['‘]([^'’]{2,30})['’]", r'\1 \2', body)      # 앞 이름에서 뗐으면 뒤 이름에서도
        body = re.sub(r'^\d{1,2}\s*\.\s*(?=[가-힣(][^.]{2,40}\s(?:중|내역)\s)', '', body)
        body = re.sub(rf'(?<=내역)\s*-?\s*[{_ORDER}]\s*\.\s*(?=[가-힣])', ' ', body)      # '출자내역 가. 출자일자는'
        body = re.sub(r'^의\s+(?=\S)', '', body)      # '상기 2. 의 자기자본은'
        body = re.sub(r'(?<=아래)\s*\d{1,2}\s*\.\s*의\s+(?=[가-힣])', '의 ', body)
        body = re.sub(r"(?:하기|아래)\s*\d{1,2}\s*(?:번|항)?\s*의\s+(?=['‘“\"])", '아래 ', body)      # "하기 19의 '기타 투자판단과 관련한 …'"
        body = re.sub(r'(?<=[니한된있없]다\.)(?=[가-힣(])', ' ', body)      # '…공시합니다.본건'
        body = re.sub(r"^([^'‘’\"“”]{2,40})['’](?=(?:은|는|이|가|을|를|의|에|란|과|와|으로|로)\s)", r"'\1'", body)
        body = _tight(body)
        body = re.sub(r'^((?:[가-힣]\s){1,5}[가-힣])\s*(?::|\s[-–]\s)\s*(?=\S)', lambda m: m[1].replace(' ', '') + ': ', body)      # '세 대 수 - 아파트 …'
        if body and not re.fullmatch(r'(?:상기|위|아래|하기)\W*', body):
            out.append([depth, body, bool(mark) and _width(body) < 60 and not _SENT_END.search(_BARE.sub('', body))])
        prev = ln
    for i, p in enumerate(out):                 # 여러 줄을 '<'와 '>'로 감싼 글
        j = next((j for j in range(i + 1, len(out)) if out[j][1].endswith('>') and '<' not in out[j][1]), None) if re.match(r'<[^<>]+$', p[1]) else None
        if j is not None and not any(c in q[1] for q in out[i + 1:j] for c in '<>'):
            p[1], out[j][1] = p[1][1:].strip(), out[j][1][:-1].strip()
    done, i = [], 0
    while i < len(out):                         # 제목 아래 줄이 하나뿐이면 '제목: 내용' 한 줄로
        d, t, title = out[i]
        title = title and not _SENT_END.search(_BARE.sub('', t))      # 뒤에 이어 붙인 글로 문장이 된 줄은 제목이 아니다
        if title and i + 1 < len(out) and out[i + 1][0] == d + 1 and (i + 2 == len(out) or out[i + 2][0] <= d) and \
                not re.search(r'[:：]|\d$', t) and not re.match(r'^[^:：]{1,30}\s[:：]|^[^:：]{1,20}[:：]\s', out[i + 1][1]):
            t = _BARE.sub('', t)
            glue = ' ' if _SUBJECT.search(t + ' ') or re.search(r'[을를]$|[가-힣](?:하여|하며|되어|이며|으며|므로),\s', t) else ': '      # '본 공시는 당사의 자회사인 ○○㈜' 다음 줄은 제목 밑의 내용이 아니라 이어지는 글
            t, i = f'{t}{glue}{out[i + 1][1]}', i + 1
        i += 1
        if t.endswith((':', '：')) and _width(t) < 60:      # '잔금 :'만 있고 내용이 없는 줄, '계획 실행 방안 :' 아래에 목록이 있는 줄
            if _LABEL.match(t) and (i == len(out) or out[i][0] <= d):
                continue
            t = t.rstrip(' :：')
        done.append((d, t))
    return _nested([(d, _SPACED.sub(lambda m: m[0].replace(' ', ''), t)) for d, t in done if not _NOISE.match(t) and not _CHAFF.match(t)])


_SPACED = re.compile(r'(?<![가-힣])(?:비 고|구 분|성 명|금 액|합 계|종 류|수 량|단 가|내 용|이 유|직 위|관 계|비 율|총 액|사 유)(?=\s*[:：]|$)')      # 칸을 채우려고 벌려 쓴 이름
_NUMS = re.compile(r'^([^\d:：][^:：]*?)((?:\s+[-△▲]?\(?\d[\d,]*(?:\.\d+)?\)?%?){3,8})$')      # '2023. 04. 25.'은 숫자 셋이 아니라 날짜다
_PAIR = re.compile(r'^[^:：]{2,25}\s?[:：]\s*\S')


def _nested(ps: list) -> list:
    """번호도 글머리도 없이 적은 목록의 단계 — 글로 적은 표('한국 중국 합계' 아래 '총매출 * 1,089 1,346 2,435')는 숫자마다 열 이름을 붙이고,
    '○○ 내역' 다음에 이어지는 '이름: 값' 줄은 그 아래로 내린다."""
    out, i = [], 0
    while i < len(ps):
        d, t = ps[i]
        rows = []
        for _, x in ps[i + 1:]:
            m = _NUMS.match(x)
            if not m or rows and len(m[2].split()) != len(rows[0][1]):
                break
            rows.append((m[1].strip(' *'), m[2].split()))
        words, k = t.split(), len(rows[0][1]) if rows else 0
        i += 1
        if len(rows) > 1 and len(words) >= k and not re.search(r'[\d:：]', ''.join(words[-k:])) and not _SENT_END.search(t):
            title = ' '.join(words[:-k])
            if title:
                out.append((d, title))
            out += [(min(d + bool(title), 2), f'{name}: ' + ', '.join(f'{h} {v}' for h, v in zip(words[-k:], vs))) for name, vs in rows]
            i += len(rows)
            continue
        out.append((d, t))
        n = next((j for j, (e, x) in enumerate(ps[i:], i) if e != d or not _PAIR.match(x) or ps[j + 1:] and ps[j + 1][0] > d), len(ps)) - i      # 제 아래 줄이 있는 줄('양도인2: …')부터는 다른 묶음
        if n > 2 and d < 2 and len(t) <= 40 and re.search(r'(?:내역|내용|사항|현황|개요|일정|당사자|양도인|양수인)$', t) and not re.search(r'[\d:：]', t):
            out += [(d + 1, x) for _, x in ps[i:i + n]]
            i += n
    return out


# 서식 때문에 적은 말 — 알릴 내용이 아니다
_NOISE = re.compile(r'^\W*(?:후략|중략|이하\s*생략|생략)\W*$|^.{0,25}공시\s*책임자\s+대표이사.{0,12}$|^\(?\s*공시\s*책임자\s*\)?.{0,40}$|^.{0,60}(?:사외|독립)\S{0,6}이사.{0,40}참석\s*(?:여부|인원).{0,60}$|^\(?(?:상기\s*)?\W?신주권\s*교부.{0,80}생략\S*$|^상기\s*(?:비율|취득\s*수량|수량)은 .{0,60}(?:비율|수량)입니다\.?$|^최대주주 및 특수관계자의 보유주식 내역의 합계를 기준으로 작성.*$')


# ══════════════════════════════════════════════
#  항목 찾기
# ══════════════════════════════════════════════

class Field:
    """항목 하나 — top: 큰 이름, sub: 그 아래 이름들, key: 찾을 때 쓰는 이름(공백 없음)."""
    __slots__ = ('top', 'sub', 'unit', 'value', 'item', 'key', 'extra')

    def __init__(self, top, sub, unit, item):
        self.top, self.sub, self.unit, self.item, self.value = top, tuple(sub), unit, item, item.value
        self.key = re.sub(r'\s+', '', '>'.join((top,) + self.sub))
        self.extra = ''                          # 값 뒤에 덧붙일 비율(' (자기자본 …의 …%)')

    blank = property(lambda self: is_blank(self.value))
    name = property(lambda self: ' '.join(self.sub) or self.top)

    @property
    def used(self):
        return self.item.used

    def text(self):
        return self.extra and self._text() + self.extra or self._text()

    def _text(self):
        return fmt(self.value, self.unit, self.top + ' ' + ' '.join(self.sub))


_ELSEWHERE = re.compile(r'^[(※*\s]*(?:상기|하기|아래|별첨|첨부)?\s*[\'‘“"「\[]?\s*(?:\d{1,2}\s*\.|기타|상세|자세|세부|하단|아래|첨부|별첨|【)[^\n]{0,70}?(?:참조|참고)\s*(?:하시기\s*바랍니다|바랍니다|바람|요망|하여\s*주시기\s*바랍니다)?[.)\s]*$')


class Doc:
    """원문 한 건에서 항목을 찾아 쓰는 창구. 쓴 항목은 used로 표시한다."""

    def __init__(self, nodes, report_nm='', kind=''):
        self.nodes, self.report_nm, self.kind = nodes, report_nm, kind
        self.tables = []                         # 원문 표의 행 그대로(Form.tables)
        self.form = None
        self.fields, self.dropped, self.left, self.unit = [], [], [], ''
        for n in nodes:
            if isinstance(n, Item) and _ELSEWHERE.match(n.value.strip()):
                n.used = True                    # "'24. 기타 투자판단에 참고할 사항' 참조" — 내용은 그 자리에 적힌다
            elif isinstance(n, Item) and re.search(r'주\s?\d{1,2}\s?\)\W*$', n.value):
                bare = re.sub(r'\s*\(?주\s?\d{1,2}\s?\)\W*$', '', n.value)      # '28,607 주2)' — 설명은 아래에 따로 적힌다
                n.value = bare if num(bare) is not None else n.value
            elif isinstance(n, Text) and not _UNIT_LINE.match(n.text):
                n.text = re.sub(r'\s*\(\s*단위\s*[:：][^)]*\)\s*$', '', n.text) if len(n.text) > 60 else n.text
        self.tail = None                         # 맨 끝에 적을 것(안내 문구)
        self.gone = False                        # 앞서 낸 공시를 통째로 거둬들인 정정
        self.last = None                         # grid()가 마지막으로 꺼낸 표
        self.more = []                           # 메시지에 싣지 않은 긴 조항의 이름('원문에 더 있는 내용')
        parent = scale = ''
        for n in nodes:
            if isinstance(n, Text) and (re.match(r'^[\[【][^\]】]{2,50}[\]】]\s*(?:\(\s*단위[^)]*\))?$|^※\s*[가-힣\s]{2,20}관한 사항$', n.text)
                                        or split_label(n.text)[0] in RENAME and len(n.text) > 6):
                n.level = 1                      # '[세부변경내역]' 같은 짧은 괄호 글은 구역 제목
            if isinstance(n, Text) and n.level:
                parent = ''
            if isinstance(n, Text) and (n.level or _UNIT_LINE.match(n.text)):
                scale = _units(n.text).split(',')[0] or split_label(n.text)[1]
            if not isinstance(n, Item):
                continue
            if n.path and re.sub(r'[\W_]+', '', n.path[-1]) == '영문' and self.fields:
                was, n.used = self.fields[-1], True
                if not n.blank and n.value.strip().lower() not in was.value.lower():
                    was.value = was.item.value = f'{was.value} ({n.value.strip()})' if not was.blank else n.value.strip()
                continue
            parts, unit = [], ''
            for p in n.path:
                name, u = split_label(p)
                unit = u or unit
                if name:
                    parts.append(name)
            if not parts:
                parts = ['']
            if re.sub(r'\W+', '', parts[-1]) in ('관련공시', '관련공시일'):
                parts = ['관련공시']
            if n.path and re.match(r'^\s*[-·]\s*\S', n.path[0]) and parent:      # '- 회사와의 관계'는 바로 위 항목의 아래
                parts.insert(0, parent)
            else:
                parent = parts[0]
            if not unit and scale in _SCALE and _MONEY.search(parts[-1]) and num(n.value) is not None:
                unit = scale
            self.fields.append(Field(parts[0], parts[1:], unit, n))

    def find(self, pat: str, blank=False):
        rx = re.compile(pat)
        for f in self.fields:
            if not f.used and (blank or not f.blank) and rx.search(f.key):
                return f
        return None

    def take(self, pat: str):
        """항목을 꺼내 쓴다(쓴 것으로 표시). 없으면 None."""
        f = self.find(pat)
        if f:
            f.item.used = True
        return f

    def val(self, pat: str) -> str:
        """항목 값(다듬은 글). 없으면 ''."""
        f = self.take(pat)
        return f.text() if f else ''

    def raw(self, pat: str) -> str:
        f = self.take(pat)
        return f.value if f else ''

    def grid(self, *cols):
        """머리행에 cols가 모두 있는 첫 표 → [{열 이름(공백 없음): 값}]. 쓴 것으로 표시한다."""
        for n in self.nodes:
            if isinstance(n, Grid) and not n.used:
                head = [re.sub(r'\s+', '', h.replace('ㆍ', '·')) for h in n.head]
                if all(any(re.search(c, h) for h in head) for c in cols):
                    n.used, self.last = True, n
                    return [dict(zip(head, r)) for r in n.rows]
        return []

    def scale_of(self, g) -> int:
        """표 바로 위 단위 줄의 금액 단위('(단위 : 주, 억원, %)' → 1억)"""
        i = self.nodes.index(g)
        for t in reversed(self.nodes[max(0, i - 4):i]):
            if isinstance(t, Grid):
                break
            if isinstance(t, Text) and _units(t.text):
                return next((_SCALE[u] for u in _units(t.text).split(',') if u in _SCALE), 1)
        return 1

    def unit_of(self, g) -> str:
        """표 바로 위에 적힌 단위('(단위 : 백만원, 주, %)') — 첫 단위만"""
        i = self.nodes.index(g)
        for t in reversed(self.nodes[max(0, i - 4):i]):
            if isinstance(t, Grid):
                break
            if isinstance(t, Text) and _units(t.text):
                return _units(t.text).split(',')[0]
        return ''

    def cut(self, pat: str):
        """제목이 맞는 구역을 다음 같은 높이의 제목 앞까지 뺀다."""
        rx, high = re.compile(pat), None
        for n in self.nodes:
            if isinstance(n, Text) and n.level:
                k = _lead(n.text)
                if high is not None and k <= high:
                    high = None
                if high is None and rx.search(n.text):
                    high = k
            if high is not None:
                n.used = True

    def note(self, label: str):
        if label not in self.more:
            self.more.append(label)

    def hide(self, pat: str):
        """본문이 아닌 글(서식의 표지·소제목)을 뺀다."""
        rx = re.compile(pat)
        for n in self.nodes:
            if isinstance(n, Text) and not n.used and rx.search(n.text):
                kept = [ln for ln in n.text.split('\n') if ln.strip() and not rx.search(ln)]      # 여러 줄이 든 글은 그 줄만
                n.used = not kept
                n.text = '\n'.join(kept) or n.text

    def close(self):
        """남은 항목을 모두 쓴 것으로 — 표 서식이 커서 필요한 것만 골라 적는 유형에서만 쓴다."""
        for n in self.nodes:
            if not n.used and not n.blank:
                n.used = True
                self.left.append(n)

    def drop(self, pat: str):
        rx = re.compile(pat)
        for f in self.fields:
            if not f.used and rx.search(f.key):
                tell = next((t for t in _TELL if re.search(t[0], f.key)), None)
                if tell and re.match(r'^(?:해당|예|여|유|O)\W*$', f.value.strip()):
                    f.top, f.sub, f.key, f.value = tell[1], (), tell[1], tell[2]
                    continue
                f.item.used = True
                if not f.blank:
                    self.dropped.append(f)


# ══════════════════════════════════════════════
#  줄 쓰기
# ══════════════════════════════════════════════

# 값 없이 이름만 적은 줄의 끝말 — '지급시기' '양도인별 내역'
_HEADING = re.compile(r'(?:내역|사항|조건|내용|시기|일정|현황|방법|개요|계획|구조|대상|사유|목적|안내|구분|절차|관련|기준)$')


def _unsaid(ps: list, shown: set) -> list:
    """이미 적은 문단을 뺀다 — 아래 글이 모두 빠진 소제목도 함께."""
    gone = [re.sub(r'\W+', '', t) in shown for _, t in ps]
    small = lambda t: not _SENT_END.search(t) and _width(t) < 60
    for i in range(len(ps) - 2, -1, -1):
        d, t = ps[i]
        j = i + 1
        while j < len(ps) and gone[j] and ps[j][0] >= d:
            j += 1
        title = ps[i + 1][0] > d or _HEADING.search(t) and not re.search(r'[:：]', t)      # '계약금: 1억원' 다음의 '잔금: …'만 바뀌었으면 계약금 줄은 남는다
        if not gone[i] and small(t) and title and j > i + 1 and (j == len(ps) or ps[j][0] < d or ps[j][0] == d and (small(ps[j][1]) or ps[i + 1][0] > d)):
            gone[i] = True
        elif gone[i] and not gone[i + 1] and ps[i + 1][0] > d and not _SENT_END.search(t):      # 아래 글이 남았는데 빼면 그 글이 앞 소제목 것으로 읽힌다
            gone[i] = False
    i = 0
    while i < len(ps):                           # 소제목 아래 줄이 일부만 빠지면 남은 줄의 뜻이 달라진다 — 묶음은 통째로 남긴다
        j = i + 1
        while j < len(ps) and ps[j][0] > ps[i][0]:
            j += 1
        if j > i + 1 and not all(gone[i + 1:j]):
            gone[i:j] = [False] * (j - i)
        i = j
    return [p for p, g in zip(ps, gone) if not g]


_COLON = re.compile(r'^(\s*[•\-·]\s[^:：]{0,40}?(?:[가-힣A-Za-z)\]%]|[가-힣]\d{1,2}))\s*[:：]\s*(?=[^\s/])')


# 각주 표시 — '(주1)' · '주1)' · '(*)' · '(*1)'. '(주)'(회사)는 아니다
_TAG = r'(?:\(\s*주\s?\d{1,2}\s*\)|\[\s*주\s?\d{1,2}\s*\)?\s*\]|(?<![가-힣(])주\s?\d{1,2}\s?\)|\(\s*\*{1,3}\s?\d{0,2}\s*\))'
_TAG_HEAD = re.compile(rf'^(\s*[•·-]\s+)?\*?({_TAG})\s*[:：]?\s*(?=\S)')
_TAG_LOOSE = re.compile(rf'(?<!아래)(?<!상기)(?<!하기)(?<!위)\s*({_TAG})(?=\s*(?:$|[,.;)\]→/:]|\s(?!참[조고]|항|기재)))')


class Out:
    def __init__(self):
        self.lines = []
        self.cuts = []           # rest()가 적은 덩어리의 시작 줄과 이름 — 너무 길 때 덜어 낼 단위
        self.trims = []          # 정관 조문마다 바뀐 글의 자리 (시작, 끝, 먼저 뺄 것인가) — 너무 길면 조문 이름과 까닭만 남긴다
        self.shown = set()       # 이미 적은 문단(정정에서 바뀐 문단) — 참고사항에서 되풀이하지 않는다

    def gap(self):
        if self.lines and self.lines[-1] != '':
            self.lines.append('')

    def kv(self, label: str, value: str):
        """굵은 이름 + 값 한 줄."""
        line = f'{bold(label)} {value}' if label else value
        if value and not (label in ('기타', '참고사항') and line in self.lines):      # 거래 상대마다 되풀이한 같은 말
            self.lines.append(line)

    def head(self, label: str, tail: str = ''):
        last = next((x for x in reversed(self.lines) if x), '')
        if last == bold(label) and not tail:     # 구역 제목과 표 제목이 같은 서식
            while self.lines[-1] == '':
                self.lines.pop()
            return
        self.gap()
        self.lines.append(bold(label) + (f' {tail}' if tail else ''))

    def bullet(self, text: str, depth: int = 0):
        self.lines.append(('• ', '  - ', '    · ')[min(depth, 2)] + text)

    def more(self, text: str):
        """같은 소제목 아래 이어지는 줄 — 앞 표·묶음이 남긴 빈 줄을 지운다."""
        if len(self.lines) > 1 and self.lines[-1] == '' and self.lines[-2].startswith(('• ', '  - ', '    · ')):
            self.lines.pop()
        self.bullet(text)

    def prose(self, label: str, text: str):
        """긴 글 — 한 문단이면 이름 옆에, 여럿이면 이름 아래 글머리 줄로."""
        ps = _unsaid(paragraphs(text), self.shown)
        if len(ps) > 1 and ps[0][0] == 0 and ps[1][0] and re.match(r'^(?:기타\s*)?(?:참고\s*)?사항\W*$', ps[0][1]):
            ps = ps[1:]                          # '참고사항' 아래의 '4. 기타 참고사항'
        if not ps:
            return
        lead = next((i for i, (d, _) in enumerate(ps) if not d), len(ps))
        low = min((d for d, _ in ps[:lead]), default=0)
        ps = [(d - low, t) for d, t in ps[:lead]] + ps[lead:]
        if len(ps) == 1 and len(ps[0][1]) <= 120:
            self.kv(label, ps[0][1])
            return
        self.head(label) if label else self.gap()
        for d, t in ps:
            self.bullet(t, d)
        self.gap()

    def _one_note(self):
        """참고사항이 두 군데로 나뉘어 있으면 앞 것에 모으고, 글머리 줄 다음에 글머리 없이 남은 줄에는 글머리를 붙인다."""
        marks, title = ('• ', '  - ', '    · '), bold('참고사항')
        for i, ln in enumerate(self.lines):
            if i and ln and not ln.startswith(marks + (B,)) and self.lines[i - 1].startswith(marks):
                self.lines[i] = ln = '• ' + re.sub(r'^[-–·•]\s*', '', ln)
            if ln.startswith(marks):             # 원문마다 다른 '이름 : 값'·'이름:값'을 '이름: 값'으로
                self.lines[i] = re.sub(r'(?<=\S) +,(?= )', ',', _COLON.sub(r'\1: ', ln))
        spots = [i for i, ln in enumerate(self.lines) if ln == title or ln.startswith(title + ' ')]
        for i in reversed(spots[1:]):
            j = i + 1
            while j < len(self.lines) and self.lines[j] and not self.lines[j].startswith(B):
                j += 1
            own = [self.lines[i][len(title) + 1:]] * (self.lines[i] != title) + self.lines[i + 1:j]
            own = [x if x.startswith(marks) else '• ' + re.sub(r'^[-–·•]\s*', '', x) for x in own if x.strip()]
            del self.lines[i:j]
            k = spots[0] + 1
            while k < len(self.lines) and self.lines[k] and not self.lines[k].startswith(B):
                k += 1
            self.lines[k:k] = own
            if self.lines[spots[0]] != title:    # '참고사항 …' 한 줄로 적은 것
                self.lines[spots[0]:spots[0] + 1] = [title, '• ' + self.lines[spots[0]][len(title) + 1:]]

    def _settle(self):
        """각주 표시 '(주1)'·'(*)' — 가리킬 설명이 없는 표시와, 아무 데서도 가리키지 않는 설명 앞의 표시를 지운다."""
        key = lambda s: re.sub(r'[^\d*주]', '', s)
        heads = {i: m for i, ln in enumerate(self.lines) if ln for m in [_TAG_HEAD.match(ln)] if m}
        told, seen = {key(m[2]) for m in heads.values()}, set()
        for i, ln in enumerate(self.lines):
            body = (ln or '')[heads[i].end() if i in heads else 0:]
            seen |= {key(m[0]) for m in re.finditer(_TAG, body)}
        for i, ln in enumerate(self.lines):
            if not ln or not re.search(_TAG, ln):
                continue
            lead = ''
            if i in heads:
                lead, ln = (heads[i][1] or '') + (f'{heads[i][2]} ' if key(heads[i][2]) in seen else ''), ln[heads[i].end():]
            ln = re.sub(rf',?\s*[^,:→]{{1,20}}\s(?:없음\s→\s{_TAG}|{_TAG}\s→\s없음)(?=$|,)', '', ln)      # '비고 없음 → (주3)'
            self.lines[i] = lead + _TAG_LOOSE.sub(lambda m: m[0] if key(m[1]) in told else '', ln)

    def text(self) -> str:
        self._settle()
        self._one_note()
        i = len(self.lines) - 1
        while i >= 0:                            # 아래에 적힌 것이 없는 이름만 있는 줄
            ln = self.lines[i]
            if ln.startswith(B) and ln.endswith(E) and ln.count(B) == 1 and (i + 1 == len(self.lines) or self.lines[i + 1] == ''):
                del self.lines[i]
            i -= 1
        text = '\n'.join(ln if re.search(r'=\s*[\d.]+\s*:', ln) else re.sub(r'(?<=[가-힣)\]]) :\s*(?=\S)', ': ', ln) for ln in self.lines)      # 'A : B = 1 : 0.5'는 비율
        return re.sub(r'\n{3,}', '\n\n', text).strip()


# ══════════════════════════════════════════════
#  공통 배치 — 배치에 쓰지 않은 항목을 원문 순서대로
# ══════════════════════════════════════════════

# 알리지 않는 항목(이름) — 이사 참석 인원, 서식용 분류, 담당자 연락처 등
# 답이 '해당'·'예'일 때는 빼지 않고 이렇게 적는다
_TELL = (('조건부계약여부', '조건부 계약', '해당'), ('교체요구여부$', '공시책임자 교체 요구', '해당'), ('외부평가여부$', '외부평가', '받음'),
         ('공정거래위원회신고대상여부$', '공정거래위원회 신고 대상', '해당'), ('증권신고서제출대상여부$', '증권신고서 제출 대상', '해당'), ('우회상장해당여부$', '우회상장', '해당'))
DROP = (
    r'대규모법인여부|대기업(?:해당)?여부|우편번호$|참석여부|사외이사참석|감사\(?감사위원\)?참석|불참\(?명?\)?$|참석\(?명?\)?$',
    r'관련\S{0,2}법규|전화번호|담당자|담당부서|작성책임자|작성자|공시책임자|홈페이지|^본점소재지$|^대표이사$|^회사명$|귀중$',
    r'주소\(|\(주소\)$|생년월일|등록번호',
)
_NEGATIVE = re.compile(r'^(?:미\s*해당|아니[오요]|무|부|없음|해당\s*없음|해당\s*사항\s*없음|N|No|×|X)\.?$', re.I)
RENAME = {
    '기타 투자판단과 관련한 중요사항': '참고사항', '기타 투자판단에 참고할 사항': '참고사항',
    '기타 투자판단과 관련한 참고사항': '참고사항', '기타 투자판단에 참고할 중요사항': '참고사항',
    '기타 투자판단과 관련된 중요사항': '참고사항', '기타': '기타',
    '기업집단명': '기업집단', '거래의 목적': '거래 목적', '결정(확인)일자': '결정일',
    '특정인에 대한 대상자별 사채발행내역': '발행 대상 참고', '제3자배정 대상자별 선정경위, 거래내역, 배정내역 등': '배정 대상 참고',
    '사채발행 대상 법인 또는 단체가 권리 행사로 주주가 되는 경우': '사채를 사는 회사 참고', '제3자배정 대상자 중 법인 또는 단체가 포함된 경우': '배정받는 회사 참고',
    '미상환 주권 관련 사채권에 관한 사항': '남은 사채 참고', '채무상환자금의 경우': '채무상환자금 참고', '시설자금의 경우': '시설자금 참고',
    '운영자금·기타자금의 경우': '운영자금 참고', '타법인 증권 취득자금의 경우': '타법인 증권 취득자금', '제3자배정 근거, 목적 등': '제3자배정 근거',
    '이사회결의일(결정일)': '이사회 결의일', '이사회결의일': '이사회 결의일', '관련공시': '관련 공시',
}


def _name(s: str) -> str:
    return RENAME.get(s, s)


def _unbox(s: str) -> str:
    """겉을 통째로 싼 괄호만 벗긴다 — '【자기주식 취득금액 한도】'는 벗기고 '[합병등] 전·후의 …'는 둔다"""
    s = s.strip(' ※')
    while len(s) > 2 and s[0] in '[【<' and s[-1] in ']】>' and not re.search(r'[\]】>]', s[1:-1]):
        s = s[1:-1].strip()
    return s if s.count('[') == s.count(']') and s.count('【') == s.count('】') and s.count('<') == s.count('>') else s.strip('[]【】<> ')


def _is_prose(v: str) -> bool:
    return '\n' in v or len(v) > 120 or len(v) > 40 and len(paragraphs(v)) > 1


def _hollow(n) -> bool:
    """이름만 찍혀 있고 값이 없는 표('경쟁입찰 - -' …)"""
    return isinstance(n, Grid) and len(n.head) > 1 and all(sum(not is_blank(c) for c in dict.fromkeys(r)) <= 1 for r in n.rows)


_STOCKS = re.compile(r'^(?:보통|기타|종류|우선|전환|상환전환우선|의결권\s*있는|의결권\s*없는)\s*주(?:식|권)?\s*(?:\(.*\))?$')


def _stock(name: str) -> str:
    return re.sub(r'\s*주(?:식|권)', '주', name, count=1)


def _pairs(subs: list) -> list:
    """하위 항목 → [(이름, 글, 긴 글인가)]. 시작일·종료일은 기간 한 줄로, 주식 종류별 수량은 한 줄로 모은다."""
    out, i = [], 0
    while i < len(subs):
        f = subs[i]
        nxt = subs[i + 1] if i + 1 < len(subs) else None
        m = re.match(r'^(.*?)\s*\(?시작일자?\)?$', f.name)
        if m and nxt and re.match(r'^(.*?)\s*\(?종료일자?\)?$', nxt.name):
            out.append((m.group(1).strip(' -'), period(f.value, nxt.value), False))
            i += 2
            continue
        if f.sub and _STOCKS.match(f.sub[-1]):
            same = [f]
            while i + 1 < len(subs) and subs[i + 1].sub[:-1] == f.sub[:-1] and _STOCKS.match(subs[i + 1].sub[-1]):
                i += 1
                same.append(subs[i])
            vals = [f'{_stock(g.sub[-1])} {g.text()}' for g in same if num(g.value) != 0]
            if vals:
                out.append((' '.join(f.sub[:-1]), ', '.join(vals), False))
            i += 1
            continue
        out.append((f.name, f.value if _is_prose(f.value) else f.text(), _is_prose(f.value)))
        i += 1
    if len(out) > 1:                             # 공정위 서식 — '거래내역 임대기간' · '거래내역 거래금액'
        out = [(re.sub(r'^거래내역\s+(?=\S)', '', name), text, long) for name, text, long in out]
    return out


def _rank(text: str) -> int:
    """소제목·항목의 높이 — 작을수록 위('[…]' 0 · '1.' 1 · '가.' 2 · '(1)' 3 · '-' 4 · 그 밖 5)"""
    t = text.strip()
    for i, rx in enumerate((r'[\[【]|제\s*\d+\s*부', r'\d{1,2}\s*\.', rf'[{_ORDER}]\s*\.', r'\(?\d{1,2}\)', r'[-·ㅇ○]')):
        if re.match(rx, t):
            return i
    return 5


def _drop_empty_heads(doc: Doc):
    """아래에 적을 것이 남지 않은 소제목을 뺀다(뒤에서부터 — 겹친 소제목도 함께 빠진다)."""
    nodes = doc.nodes
    for i in range(len(nodes) - 1, -1, -1):
        h = nodes[i]
        if not isinstance(h, Text) or not h.level or h.used:
            continue
        rank, alive = _rank(h.text), False
        for n in nodes[i + 1:]:
            if isinstance(n, Text) and n.level and _rank(n.text) <= rank:
                break
            if isinstance(n, Item) and n.path and rank and _rank(n.path[0]) == 1:
                break                            # 소제목 다음의 '7. 기타'는 같은 높이의 새 항목
            if not n.used and not n.blank and not (isinstance(n, Text) and _UNIT_LINE.match(n.text)):
                alive = True
                break
        h.used = not alive


class Ready:
    """배치 함수가 이미 적을 모양으로 만든 줄 묶음 — rest()가 제자리에 그대로 싣는다"""
    __slots__ = ('lines', 'used')

    def __init__(self, lines):
        self.lines, self.used = lines, False

    blank = property(lambda self: not self.lines)


def rest(doc: Doc, out: Out):
    """쓰지 않은 항목·표·글을 원문 순서대로 이어 적는다."""
    by_item = {id(f.item): f for f in doc.fields}
    nodes = [n for n in doc.nodes if not n.used and not n.blank]
    for i, n in enumerate(nodes):                # '주1) = 상기 …은 별도재무제표 기준' — 표 아래의 주석이 이름·값 두 칸으로 온 것
        if isinstance(n, Item) and len(n.path) == 1 and re.fullmatch(r'\W*주\s*\d{0,2}\s*\)?\W*', n.path[0]) and re.search(r'[다음임함됨]\W*$', n.value):
            nodes[i], n.used = Text(f'{n.path[0].strip()} {n.value.strip()}'), True
            doc.nodes[doc.nodes.index(n)] = nodes[i]
    if doc.kind == 'fss':                       # 금감원 서식은 문단마다 따로 온다 — 이어진 글을 한 덩어리로
        joined = []
        for n in nodes:
            prev = joined[-1] if joined else None
            head = isinstance(n, Text) and len(n.text) < 40 and re.match(rf'^\s*(?:\d{{1,2}}|[{_ORDER}])\s*[.)]\s*[가-힣][^\n.]*$', n.text) and \
                isinstance(next((x for x in nodes[nodes.index(n) + 1:] if not (isinstance(x, Text) and _UNIT_LINE.match(x.text))), None), Grid)
            if isinstance(n, Text) and isinstance(prev, Text) and not n.level and not prev.level and not _units(n.text) and not _units(prev.text) and not head:
                prev.text += '\n' + n.text
                n.used = True
            else:
                joined.append(n)
        nodes = joined
        for n, nxt in zip(nodes, nodes[1:]):     # 표 바로 위의 '1. 거래의 개요'는 소제목
            if isinstance(n, Text) and isinstance(nxt, Grid) and not n.level:
                m = re.search(rf'(?:^|\n)\s*((?:\d{{1,2}}|[{_ORDER}])\s*[.)]\s*[가-힣][^\n.]{{1,30}})\s*$', n.text)
                if m and not m.start(1) and not re.search(r'[:：]\s*\S', n.text):
                    n.level = 1
    # 답이 '미해당'뿐인 항목은 빼고 시작한다(그래야 속 빈 소제목도 가려진다)
    quiet = lambda n: isinstance(n, Item) and _NEGATIVE.match(n.value.strip())
    for n in nodes:
        n.used = bool(quiet(n)) or _hollow(n) or isinstance(n, Text) and not n.level and bool(re.match(r'^[\d\s.년월일-]{8,20}$|^\W*(?:해당\s*사항\s*없음|해당\s*없음|미해당|없음)\W*$', n.text))
        m = re.fullmatch(r'(?:\s*[\[【][^\]】]{2,60}[\]】])*\s*([\[【][^\]】]{2,60}[\]】])\s*(?:\(\s*단위[^)]*\))?\s*', n.text) if isinstance(n, Text) and not n.level else None
        if m and '\n' in n.text.strip():        # 소제목만 두 줄 겹쳐 적은 글
            n.text, n.level = m.group(1), 1
    _drop_empty_heads(doc)
    nodes = [n for n in nodes if not n.used]
    i, unit, section = 0, doc.unit, ''          # section = 지금 적는 소제목(그 아래 항목은 글머리 줄로)
    while i < len(nodes):
        n, nxt = nodes[i], nodes[i + 1] if i + 1 < len(nodes) else None
        n.used = True
        i += 1
        name = n.text if isinstance(n, Text) and n.level else n.path[0] if isinstance(n, Item) and n.path else section
        out.cuts.append((len(out.lines), _name(_unbox(split_label(_unbox(name.replace('\n', ' ')))[0])) or '참고 글'))
        if isinstance(n, Text):
            if not n.level and isinstance(nxt, Grid) and len(n.text) < 40 and '\n' not in n.text and not _UNIT_LINE.match(n.text) and not re.search(r'[.:：]$|[다요함임음]$', n.text) and doc.kind == 'krx':
                n.level = 1
            tail = re.search(r'\s*\(\s*단위\s*[:：]\s*([^)]{1,20})\)\s*$', n.text)
            if _UNIT_LINE.match(n.text):
                unit = _units(n.text)
            elif tail and not n.level and len(n.text) < 60 and isinstance(nxt, Grid):
                unit = re.sub(r'\s+', '', tail.group(1))
                out.head(_name(_unbox(split_label(_unbox(n.text[:tail.start()]))[0])))
            elif not (n.level and isinstance(nxt, Text) and nxt.level and _rank(n.text) and not _UNIT_LINE.match(nxt.text)):
                _text(n, out)                   # 소제목이 겹치면 아래 것만(구역 제목 '[…]'은 남긴다)
                section = n.text if n.level else section
                unit = split_label(n.text)[1] or unit if n.level else unit
            continue
        if isinstance(n, Ready):
            out.lines += n.lines
            out.gap()
            continue
        if isinstance(n, Grid):
            _pin(doc, n)
            _grid(n, out, unit, bool(section))
            total = by_item[id(nxt)] if isinstance(nxt, Item) else None
            if total and re.fullmatch(r'[소합총]?계', re.sub(r'\W+', '', total.key)) and unit in _SCALE and num(total.value) is not None:
                out.more(f"{re.sub(chr(32), '', total.top)} {fmt(total.value, unit, '금액')}")
                nxt.used, i = True, i + 1
            unit = doc.unit
            continue
        f = by_item[id(n)]
        numbered = bool(re.match(r'^\s*\d{1,2}\s*\.', n.path[0] if n.path else ''))
        if section and numbered and not section.startswith(('[', '【')):
            section = ''
        run = [f]
        while _FIN.match(run[-1].key) and i < len(nodes) and isinstance(nodes[i], Item) and _FIN.match(by_item[id(nodes[i])].key):
            run.append(by_item[id(nodes[i])])
            i += 1
        if len(run) > 3:
            _finance(run, out, bool(section))
            continue
        i -= len(run) - 1
        group = [f]
        while i < len(nodes) and isinstance(nodes[i], Item) and by_item[id(nodes[i])].top == f.top:
            nodes[i].used = True
            group.append(by_item[id(nodes[i])])
            i += 1
        if f.top == '관련공시':
            out.gap()
            _related('\n'.join(g.value for g in group), doc, out)
            out.gap()
        else:
            _group(group, out, bool(section) and not numbered)


def fit(doc: Doc, out: Out, limit: int = 3400):
    """금감원 서식은 수천~수만 자라 그대로 보내면 읽을 수 없다 — 배치에 쓰지 않은 긴 덩어리부터 앞부분만 남기고 이름을 알린다.
    (거래소 공시는 줄이지 않는다. 4,000자를 넘으면 나눠 보낸다.)"""
    size = lambda xs: sum(len(x) + 1 for x in xs if x is not None)
    if size(out.lines) <= limit or not (out.cuts or out.trims):
        return
    for s, e_, _ in sorted(out.trims, key=lambda t: (not t[2], -size(out.lines[t[0]:t[1]]))):
        if size(out.lines) <= limit:
            break
        out.lines[s:e_] = [None] * (e_ - s)
        doc.note('정관 조문 전문')
    ends = [s for s, _ in out.cuts[1:]] + [len(out.lines)]
    blocks = sorted(((s, e_, name) for (s, name), e_ in zip(out.cuts, ends) if e_ > s), key=lambda b: -size(out.lines[b[0]:b[1]]))
    for share in (0.35, 0):                      # 먼저 큰 덩어리의 앞부분만 남기고, 그래도 길면 뺀다
        for s, e_, name in blocks:
            over, whole = size(out.lines) - limit, size(out.lines[s:e_])
            if over <= 0:
                break
            if whole < (400 if share else 40):
                continue
            room, cut = max(whole - over, whole * share), False
            for i in range(s, e_):
                if out.lines[i] is None:
                    continue
                w = len(out.lines[i]) + 1
                if room >= w and not cut:
                    room -= w
                elif not cut and share and out.lines[i]:
                    keep = ''
                    for part in re.split(r'(?<=[다음함임됨]\.)\s*(?=\S)', out.lines[i]):
                        if len(keep) + len(part) > room:
                            break
                        keep += part + ' '
                    out.lines[i], cut = keep.strip() or None, True
                else:
                    out.lines[i], cut = None, True
            kept = [i for i in range(s, e_) if out.lines[i]]
            bare = lambda ln: ln.startswith(B) and ln.endswith(E) or len(ln) < 40 and not re.search(r'[:：]|[다요음임함됨]\.?$|\d', ln)
            while kept and bare(out.lines[kept[-1]]):
                out.lines[kept.pop()] = None     # 아래 내용이 잘려 나가 이름만 남은 소제목
            doc.note(name + (' 나머지' if kept else ''))
        blocks.sort(key=lambda b: -b[0])         # 두 번째에는 문서 뒤쪽 덩어리부터 뺀다
    blocks.sort()
    for (s, e_, _), (s2, e2, _) in zip(blocks, blocks[1:]):
        if e_ == s2 and not any(out.lines[s:e_]) and 0 < size(out.lines[s2:e2]) < 60 and not all(re.match(r'^• .{4,}', x) for x in out.lines[s2:e2] if x):
            out.lines[s2:e2] = [None] * (e2 - s2)      # 앞 덩어리가 통째로 빠져 뜻을 알 수 없게 된 짧은 줄
    left, out.lines, out.cuts = [x for x in out.lines if x is not None], [], []
    for x in left:
        if x.startswith(B) and x.endswith(E):    # 앞줄이 빠지며 붙은 소제목
            out.gap()
        out.lines.append(x)


# 회사 재무 요약(주요 재무사항) — 항목 여남은 개를 한 줄로
_FIN = re.compile(r'^(?:해당사업연도|해당회계연도|회계연도|결산기|자산총계|부채총계|자본총계|자본금|매출액|영업이익|영업손익|당기순손익|당기순이익|외부감사인|감사의견|휴업여부|폐업여부)$')


def _finance(run: list, out: Out, child: bool = False):
    year, text = _finance_text(run)
    if not text:
        return
    if child:
        out.more((f'{year} ' if year else '') + text)
    else:
        out.kv('재무 현황' + (f' ({year})' if year else ''), text)


def _true_unit(values: list, unit: str) -> str:
    """표에 적힌 단위대로면 1,000조원이 넘는 회사 재무 — 원 단위 숫자에 '백만원'이라고 적은 것"""
    return '원' if unit in _SCALE and any(abs(num(v) or 0) * _SCALE[unit] >= 1e15 for v in values) else unit


def _finance_text(run: list) -> tuple:
    for u in {f.unit for f in run if f.unit in _SCALE}:
        real = _true_unit([f.value for f in run if f.unit == u], u)
        for f in run if real != u else []:
            f.unit = real if f.unit == u else f.unit
    got = {re.sub(r'^.*>', '', f.key): f for f in run}
    for f in run:
        f.item.used = True
    parts = [f'{f.top} {f.text()}' for k in ('매출액', '영업이익', '영업손익', '당기순손익', '당기순이익', '자산총계', '부채총계', '자본총계', '자본금',
                                             '감사의견', '외부감사인') for f in [got.get(k)] if f and not f.blank]
    parts += [name for k, name in (('휴업여부', '휴업 중'), ('폐업여부', '폐업')) if k in got and not got[k].blank and not _NEGATIVE.match(got[k].value)]
    year = next((got[k].text() for k in ('해당사업연도', '해당회계연도', '회계연도') if k in got and not got[k].blank), '')
    return (f'{year}년' if re.fullmatch(r'\d{4}', year) else year), ', '.join(parts)


_BASES = (('자기자본', '자기자본대비'), ('최근매출액', '매출액대비'), ('최근매출총액', '매출총액대비'), ('최근사업연도매출액', '매출액대비'),
          ('최근사업연도말자산총액', '자산총액대비'), ('총자산', '총자산대비'))


def _ratio(group: list) -> list:
    """'차입금액 · 자기자본 · 자기자본대비' 세 줄 → '차입금액 2,300억원 (자기자본 4,459억원의 51.58%)' 한 줄"""
    last = lambda f: re.sub(r'\s+|\([A-C](?:/[A-C])?\)', '', f.sub[-1] if f.sub else f.top)
    for base, pct in _BASES:
        b, p = (next((f for f in group if last(f) == k and not f.blank), None) for k in (base, pct))
        if not b or not p or num(p.value) is None:
            continue
        main = next((f for f in reversed(group[:group.index(b)]) if num(f.value) and (f.unit in _SCALE or _MONEY.search(f.name)) and last(f) not in dict(_BASES)), None)
        if main:                                 # 둘이면 '(총자산 426억원의 12.55%, 자기자본 326억원의 16.39%)'
            main.extra = (main.extra[:-1] + ', ' if main.extra else ' (') + f'{b.name.split("(")[0].strip()} {b.text()}의 {p.text()})'
            group = [f for f in group if f not in (b, p)]
    return group


def _group(group: list, out: Out, child: bool = False):
    """이름이 같은 항목 묶음 — 하나면 한 줄, 여럿이면 이름 아래 글머리 줄. child: 소제목 아래 항목(굵은 이름 대신 글머리 줄)."""
    top = _name(group[0].top)
    group = _ratio(group)
    own = [f for f in group if not f.sub]
    subs = _pairs([f for f in group if f.sub])
    if not subs:
        vals = [f for f in own if not _NEGATIVE.match(f.value.strip())]
        for f in vals:
            out.prose(top, f.value) if _is_prose(f.value) else out.more(f'{top} {f.text()}'.strip()) if child else out.kv(top, f.text())
        return
    if len(subs) == 1 and not own:
        name, text, long = subs[0]
        label = top if name == '발생금액' and top.endswith('금액') else name if name.startswith(top) or re.search(r'(?:내역|내용)$', top) and len(name) > 3 else ' '.join(x for x in (top, name) if x)
        out.prose(label, text) if long else out.more(f'{label} {text}') if child else out.kv(label, text)
        return
    if len(own) == 1 and len(subs) == 1 and not subs[0][2] and re.fullmatch(r'(?:회사|당사)와의\s*관계', subs[0][0]) and not _is_prose(own[0].value):
        who, rel = own[0].text(), subs[0][1]      # '코스맥스 인도네시아 (PT COSMAX INDONESIA)' + '회사와의 관계 계열회사'
        out.kv(top, who[:-1] + f', {rel})' if who.endswith(')') and not who.endswith('(주)') else f'{who} ({rel})')
        return
    if len(own) == 1 and _is_prose(own[0].value) and len(paragraphs(own[0].value)) > 1:      # 소제목 칸에 바로 적은 여러 줄 — 글을 먼저 적고 아래 항목을 잇는다
        out.prose(top, own[0].value)
        while out.lines and out.lines[-1] == '':
            out.lines.pop()
    else:
        out.head(top, ' / '.join(f.text() for f in own))
    for name, text, long in subs:
        ps = paragraphs(text) if long else [(0, text)]
        if len(ps) == 1:                         # 값이 문장이면 이름 뒤에 쌍점 — '채무재조정의 사유: 발행회사가 …'
            t = ps[0][1]
            out.bullet((f'{name}: {t}' if name and len(t) > 30 and len(re.findall(r'[가-힣]{2,}(?:은|는|이|가|을|를|에|의|로|한|된|및)\s', t)) > 1 else f'{name} {t}').strip())
        elif ps:
            out.bullet(name)
            low = min(d for d, _ in ps)
            for d, t in ps:
                out.bullet(t, d - low + 1)
    out.gap()


def _related(value: str, doc: Doc, out: Out):
    """'※ 관련공시'의 지난 공시 목록. 모두 이번 공시와 같은 이름이면 날짜만 적는다."""
    got = re.findall(r'(\d{4}-\d{2}-\d{2})\s*(.*?)(?=\s*\d{4}-\d{2}-\d{2}|$)', dates(re.sub(r'\s+', ' ', value.replace('ㆍ', '·'))))
    if not got or len(got) == 1 and not got[0][1]:      # '엔켐/주요사항보고서(회생절차개시신청)/2026-12-09'처럼 이름을 앞에 적은 것도
        out.kv('관련 공시', dates(re.sub(r'\s+', ' ', value).strip(' -·')))
        return
    bare = lambda s: re.sub(r'\([^)]*\)|\[[^\]]*\]|[\W_]+', '', s)
    if all(bare(n) == bare(doc.report_nm.replace('ㆍ', '·')) for _, n in got):
        out.kv('이전 공시', ', '.join(dict.fromkeys(d for d, _ in got)))
    elif len(got) == 1:
        out.kv('관련 공시', ' '.join(got[0]))
    else:
        out.head('관련 공시')
        for d, n in got:
            out.bullet(f"{d} {re.sub(r'[ -]+$', '', n)}")
        out.gap()


# 표에서 빼는 열 — 순번과 개인정보·등록번호
_NO_COL = re.compile(r'^(?:순번|연번|번호)$|주소|생년월일|등록번호|본점소재지')


def _columns(g: Grid, row: list, unit: str) -> list:
    """표 한 행 → [(열 이름, 글)]. 빈칸·'미해당'은 빼고, 시작일·종료일 두 열은 기간 하나로."""
    out, skip = [], set()
    heads = [split_label(h) for h in g.head]
    own = split_label(row[0])[1] if row else ''  # '수익(원) | 332,819,970,055' — 단위가 행 이름에
    for i, ((h, u), c) in enumerate(zip(heads, row)):
        if i and num(c) is not None and (own == '%' or not u and own in _SCALE):
            u = own
        if i and len(c) > 1 and c == row[0] and num(c) is None:      # 이름 칸이 옆 칸까지 이어진 행
            continue
        if i in skip or is_blank(c) or i and _NEGATIVE.match(c.strip()) or _NO_COL.search(re.sub(r'\s+', '', h)):
            continue
        m = re.match(r'^(.*?)\s*\(?시작일자?\)?$', h)
        if m and i + 1 < len(row) and re.search(r'종료일자?\)?$', heads[i + 1][0]):
            skip.add(i + 1)
            out.append((m.group(1).strip() or '기간', period(c, row[i + 1])))
            continue
        if not u and re.search(r'[(,/]\s*%\s*\)|비\s*율\s*\([A-Z]\s*/\s*[A-Z]\)\s*$', g.head[i]):
            u = '%'
        if not u and unit:
            many, hn = unit.split(','), re.sub(r'\s+', '', h)
            if '%' in many and num(c) is not None and re.search(r'비율$|(?<!환)율$', hn):
                u = '%'                          # '신탁계약금액 대비 취득비율'
            elif '주' in many and num(c) is not None and re.search(r'(?:수량|주식수|증권수|주수)$', hn):
                u = '주'                         # '실제 조달금액 | 수량'처럼 묶음 이름에 '금액'이 든 열
            elif many[0] in _SCALE and (_MONEY.search(hn) or re.search(r'가액|금액|총가|단가', hn) if len(many) > 1
                                      else not re.search(r'율|비율|일자|일$|수량|주식수|구분|명$|비고|번호|년도|종류', hn)):
                u = many[0]
            elif '%' in unit and re.search(r'비율|율$|율\(', hn) and num(c) is not None:
                u = '%'
            elif many[0] in ('주', '명', '건') and num(c) is not None and not re.search(r'율|비율|일자|번호|년도|금액|대금|가액|주가|단가', hn):
                u = many[0]
        if h == '국적' and c.strip() in ('대한민국', '한국'):
            continue
        h = re.sub(r'\s+', '', h) if len(re.sub(r'\s+', '', h)) < 6 else re.sub(r'^([가-힣](?:\s+[가-힣])+)(?=\s*\([^()]*\)$)', lambda m: re.sub(r'\s+', '', m.group(1)), h)
        out.append((h, fmt(c, u, h)))            # '비 고', '공정 가치', '비 율(B/A)'
    return out


def _before_after(g: Grid, out: Out, unit: str, child: bool = False) -> bool:
    """'구분 | 병합 전 | 병합 후' 표 → '보통주 2억 주 → 2천만 주' 줄. 그런 표가 아니면 False"""
    heads = [split_label(h) for h in g.head]
    names = [re.sub(r'\s+|\([^)]*\)', '', h) for h, _ in heads]
    i = next((k for k in range(len(names) - 1) if '전' in names[k] and names[k].replace('전', '후', 1) == names[k + 1]
              or '전' in names[k] and re.sub(r'^(.{1,3})전', r'\1후', names[k]) == names[k + 1]), None)
    k = next((k for k in range(len(names) - 2) if re.search(r'전$', names[k]) and names[k + 2] == names[k][:-1] + '후' and re.match(r'증가|증감|변동', names[k + 1])), None)
    if k is not None and i is None:              # 가운데 '증가(감소)' 칸은 빼고(전·후로 알 수 있다) 앞뒤만 견준다
        cut = lambda xs: xs[:k + 1] + xs[k + 2:]
        g.head, g.rows = cut(g.head), [cut(r) for r in g.rows]
        return _before_after(g, out, unit, child)
    if i is None or i > 2 or len(names) > i + 3:
        return False
    title, u = split_label(g.title)
    what = re.sub(r'^.{1,3}전', '', names[i])                                    # '조정전 가액' → '가액'
    lines = []
    for r in g.rows:
        name, own = split_label(' '.join(x for x in r[:1] if not is_blank(x))) if i else (title, '')
        if i and names[0] == '회차' and re.match(r'^[\d-]+$', name):
            name = f'제{name}회'
        more = [f'{heads[k][0]} {fmt(r[k], heads[k][1], heads[k][0])}' for k in list(range(1, i)) + list(range(i + 2, len(names))) if not is_blank(r[k])]
        a, b = (fmt(r[k], heads[k][1] or own or u or unit, name + ' ' + what) for k in (i, i + 1))
        if is_blank(r[i]) and is_blank(r[i + 1]) or not name:
            continue
        text = f'{b} (그대로)' if a == b else f'{"없음" if is_blank(r[i]) else a} → {"없음" if is_blank(r[i + 1]) else b}'
        lines.append((re.sub(r'(발행주식\s?총수)\s*', r'\1 ', name).strip(), text + (f" ({', '.join(more)})" if more else '')))
    if title and i and (len(lines) > 1 or names[0] == '회차'):
        out.head(_name(_unbox(title)))
        for name, t in lines:
            out.bullet(f'{name} {t}')
        out.gap()
    else:
        for name, t in lines:
            out.more(f'{name} {t}') if child and len(lines) > 1 else out.kv(name, t)
        if child:
            out.gap()
    return True


def _grid(g: Grid, out: Out, unit: str = '', child: bool = False):
    if _before_after(g, out, unit, child):
        return
    title, u = split_label(g.title)
    if not u and g.head and split_label(g.head[0])[1] in _SCALE:
        u = split_label(g.head[0])[1]            # '구분(단위 : 억원) | 전망 | 실적'
    rows = [cs for cs in (_columns(g, r, u or unit) for r in g.rows) if cs]
    first = split_label(g.head[0])[0] if g.head else ''
    if len(g.head) > 1:                          # 이름만 있고 값이 없는 행은 뺀다
        rows = [cs for cs in rows if len(cs) > 1 or cs[0][0] != first]
    if not rows:
        return
    if len(rows) > 1 and len({cs[0][1] for cs in rows}) == 1 and all(len(cs) > 2 and not cs[1][0] for cs in rows):
        title, rows = title or split_label(rows[0][0][1])[0], [cs[1:] for cs in rows]
    if title:
        out.head(_name(_unbox(title)))
    elif not (out.lines and out.lines[-1].endswith(E)):
        out.gap()
    if len(rows) == 1 and len(rows[0]) > 2 and all(re.fullmatch(r'[A-Z][A-Z+-]{0,2}|\d{4}년?', h) for h, _ in rows[0][1:]):
        out.bullet(f"{rows[0][0][1]}: {', '.join(f'{h} {t}' for h, t in rows[0][1:])}")
        out.gap()
        return
    if len(rows) == 1 and not title and not child:
        for h, t in rows[0]:
            out.kv(h, t)
        out.gap()
        return
    bare = len(g.head) == 2 and re.match(r'^(?:내용|내역|값|비고|상세내용|주요내용|기재내용|일자|일정|날짜|예정일자?)$', re.sub(r'\s+', '', g.head[1]))
    for cs in rows:
        if cs[0][0] and len(cs) > 1 and re.fullmatch(r'-?[\d,.]+(?:조 [\d,]+억|조|억|만)?(?:원|주)', cs[0][1]):
            out.bullet(', '.join(_phrase(cs)))
            continue
        more = [t for _, t in cs[1:]] if bare else _phrase(cs[1:])
        out.bullet(_despace(cs[0][1]) + (': ' + ', '.join(more) if more else ''))
    out.gap()


def _despace(s: str) -> str:
    """'발 행 회 사' → '발행회사'"""
    return re.sub(r'\s+', '', s) if re.fullmatch(r'(?:[가-힣]\s+)+[가-힣]', s.strip()) else s


def _phrase(cells: list) -> list:
    """[('성명', '유명훈'), ('주식수', '10,038,870주'), ('지분율', '35.59%')] → ['유명훈 10,038,870주 (35.59%)']"""
    out = []
    for h, t in cells:
        k = re.sub(r'\s+', '', h)
        if re.fullmatch(r'(?:성명|이름)(?:\((?:법인명|명칭)\))?', k) and not out:
            out.append(t)
        elif re.fullmatch(r'(?:소유|보유)?주식수', k) and len(out) == 1:
            out[0] += f' {t}'
        elif re.fullmatch(r'지분율|(?:소유|지분|보유)?비율', k) and len(out) == 1 and re.search(r'\d주$', out[0]):
            out[0] += f' ({t})'
        elif re.search(r'와의관계$', k) and len(out) == 1:
            out[0] += f' ({h} {t})'
        elif re.fullmatch(r'일자|날짜|일시|년월일', k) and re.match(r'^\d{4}-\d\d', t):
            out.append(t)
        elif k in ('비고', '비고사항') and out and len(t) < 40 and not re.search(r'[()]', t):
            out[-1] += f' ({t})'
        else:
            out.append(f'{h} {t}'.strip())
    return out


def _text(t: Text, out: Out):
    m = re.match(r'^([가-힣][가-힣\s]{1,12}[일자])\s+(\d{4}-\d\d-\d\d)$', t.text)      # '사유발생일 2026-02-06'
    if m:
        out.kv(*m.groups())
        return
    if t.level:
        name = _unbox(split_label(_unbox(t.text.replace('\n', ' ')))[0])
        if name:
            out.head(_name(name))
        return
    ps = paragraphs(t.text)
    for d, p in ps:
        out.bullet(p, d) if len(ps) > 1 else out.lines.append(re.sub(r'^주\s*\)\s*', '', p))


# ══════════════════════════════════════════════
#  정정 공시 — 사유와 바뀐 것만 앞에
# ══════════════════════════════════════════════

_NONE = re.compile(r'^[<(\[]?\s*(?:신규|추가|신설|미기재|기재\s*없음|삭제|없음|해당\s*없음|해당\s*사항\s*없음|[-–—]*)\s*[>)\]]?$')
_CONTAINER = re.compile(r'^(?:계약\s*내역|계약\s*금액|주요\s*계약\s*조건|공시\s*유보\s*관련\s*내용|판매\S*공급\s*방식|담보제공\s*내역|'
                        r'계약\s*상대방?|담보제공자\S*\s*관련\s*사항)\s*(?:中|중|내|[-_>/:(])\s*')


def _head_leaf(names: list) -> tuple:
    """정정항목 칸의 여러 줄 → (묶음 이름들, [(항목 이름, 단위)…]). '2. 계약내역 / - 계약금액(원) / - 매출액대비(%)'"""
    heads, leaves, span = [], [], ''             # span = 시작일·종료일 위의 이름('담보제공기간') — 뒤따르는 날짜에만 붙인다
    for i, raw in enumerate(names):
        nxt = names[i + 1] if i + 1 < len(names) else ''
        is_date = re.compile(r'^\W*(?:시작일|종료일|시작|종료)\W*$')
        dated = bool(nxt and is_date.match(nxt) and not is_date.match(raw))
        if dated and leaves and not re.match(r'^\s*(?:\[|순번|【|\d{1,2}\s*[.)])', raw):
            span = split_label(raw)[0]
        elif nxt and (re.match(r'^\s*(?:\[|순번|【)', raw)
                      or (re.match(r'^\s*\d{1,2}\s*[.)]', raw) and not re.match(r'^\s*\d{1,2}\s*[.)]', nxt)) or dated):
            heads.append(split_label(raw)[0])
            span = ''
        else:
            leaf = split_label(raw.strip().strip('()') if is_date.match(raw) else raw)
            span = span if is_date.match(raw) else ''
            leaves.append((f'{span} {leaf[0]}', leaf[1]) if span else leaf)
    return heads, leaves


def _same(a: str, b: str) -> bool:
    return re.sub(r'\W+', '', a) == re.sub(r'\W+', '', b)


def _arrow(old: str, new: str, unit: str, label: str) -> str:
    """짧은 값의 전 → 후. 줄여 적은 금액이 같아 보이면 원 단위까지 적는다."""
    minus = re.search(r'이익|손익|손실|증감|총계|자본|현금|율|률', label)      # 손실은 음수 — '-'를 글머리로 떼지 않는다
    old, new = (re.sub(r'^(?:-\s+|[·:]\s*)(?=\d)' if minus else r'^[-·:]\s*(?=\d)', '', x) for x in (old, new))
    if all(re.fullmatch(r'\d[\d,]*\s*원', x.strip()) for x in (old, new)):
        old, new, unit = old.strip(' 원'), new.strip(' 원'), '원'
    if re.search(r'유무|여부', label):
        old, new = ({'유': '있음', '무': '없음'}.get(x.strip(), x) for x in (old, new))
    m = re.match(r'^([가-힣][가-힣\s()]*?(?:\([^)]*\))?)\s*(?=\d)', new)      # '보통주식(주)1,732,549'처럼 이름까지 적은 칸
    if m and old.startswith(m.group(1)) and num(new[m.end():].strip('원주 ')) is not None and num(old[m.end():].strip('원주 ')) is not None:
        name, u = split_label(m.group(1))
        return f'{name} {_arrow(old[m.end():].strip(), new[m.end():].strip(), u or unit, label)}'
    a, b = fmt(old, unit, label), fmt(new, unit, label)
    if a == b and num(old) is not None and num(new) is not None:
        a, b = f'{_plain(num(old))}{unit}', f'{_plain(num(new))}{unit}'
    if _NONE.match(old):
        return f'{b} (새로 적음)' if not _NONE.match(new) else ''
    if _NONE.match(new):
        return f'{a} → 삭제'
    return f'{a} → {b}'


def _strip_mark(s: str) -> str:
    return ' '.join(t for _, t in paragraphs(s)) or s


def _tokens(s: str) -> list:
    return re.findall(r'(?:19|20)\d{2}\s?[-./년]\s?\d{1,2}\s?[-./월]\s?\d{1,2}일?|\d[\d,.]*\d|\d|[A-Za-z]+|[가-힣]+|\s+|[^\w\s]', s)


_ONE = set('그이저본각총약및등외내중후전시수것바때간제주월년원명건회위할한또즉단동당타양매별')      # 한 글자로도 쓰는 말


def _respace(text: str, other: str) -> str:
    """한쪽에서만 띄어쓰기가 깨진 낱말을 성한 쪽에 맞춘다 — '당사 지 분은' → '당사 지분은', '202 6 년 12월 1 8 일' → '2026년 12월 18일'"""
    have = set(_tokens(text))
    join = lambda w, m: w if any(len(p) == 1 and p not in _ONE for p in m.group(0).split()) else m.group(0)
    for w in dict.fromkeys(_tokens(other)):
        if w not in have and 1 < len(w) < 24 and re.search('[가-힣]', w):
            text = re.sub(r'(?<![가-힣\d])' + r'\s?'.join(re.escape(c) for c in w if not c.isspace()) + r'(?![가-힣\d])', lambda m, w=w: join(w, m), text)
    return text


def _inline(old: str, new: str) -> str:
    """비슷한 두 문장 → 바뀐 자리만 '전 → 후'. 바뀐 곳이 많으면 ''(호출한 쪽이 새 문장을 통째로 적는다)."""
    old, new = _respace(old, new), _respace(new, old)
    a, b = _tokens(old), _tokens(new)
    ops, bare = [], lambda ts: re.sub(r'\s+', '', re.sub(r'(?<!\d)0(?=\d)', '', ''.join(ts)))      # '09월' = '9월'
    figures = lambda ts: re.fullmatch(r'[\d,.%\s]+', ''.join(ts))
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        tag = 'equal' if bare(a[i1:i2]) == bare(b[j1:j2]) else tag      # 띄어쓰기만 다른 낱말
        if tag != 'equal' and len(ops) > 1 and ops[-1][0] == 'equal' and ops[-2][0] == 'replace' == tag and not bare(b[ops[-1][3]:ops[-1][4]]) \
                and not (figures(a[i1:i2]) and figures(a[ops[-2][1]:ops[-2][2]])):
            ops[-2:] = [(tag, ops[-2][1], i2, ops[-2][3], j2)]          # '경기도 → 서울특별시 화성시에 → 내에' → '경기도 화성시에 → 서울특별시 내에'
        else:
            ops.append((tag, i1, i2, j1, j2))
    changed = [o for o in ops if o[0] != 'equal']
    words = lambda ts: sum(len(t) for t in ts if not t[0].isdigit())       # 숫자만 바뀐 것은 길어도 짝으로 본다
    size = sum(words(a[i1:i2]) + words(b[j1:j2]) for _, i1, i2, j1, j2 in changed)
    kept = sum(len(t) for tag, i1, i2, _, _ in ops if tag == 'equal' for t in a[i1:i2])
    if len(changed) == 1 and changed[0][0] in ('insert', 'delete'):
        pass                                     # 한 곳에 글을 더하거나 뺀 것뿐이면 아무리 길어도 그 자리만 적는다
    elif len(changed) > max(2, min(6, len(new) // 25)) or size > 0.5 * (len(old) + len(new)) / 2 + 20 and (len(changed) > 2 or kept < 0.7 * len(old)):
        return ''
    out = []
    for tag, i1, i2, j1, j2 in ops:
        x, y = ''.join(a[i1:i2]), ''.join(b[j1:j2])
        if tag == 'equal' or not x.strip() and not y.strip():
            out.append(y)
        elif tag == 'replace' and x.strip() and y.strip():
            out.append(f'{x.strip()} → {bold(y.strip())}' + (' ' if y[-1:].isspace() else ''))
        elif y.strip():
            lead = y[:len(y) - len(y.lstrip())]
            out.append(lead + bold(y.strip()) + y[len(y.rstrip()):])
        else:
            out.append(f' (삭제: {x.strip()}) ')
    return re.sub(r'[^\S\n]+', ' ', ''.join(out)).strip()


_NAMED = re.compile(r'^(?:[-·]\s*)?(?!\S{0,6}http)([^:：]{2,45}?)\s*[:：]\s*(\S.{0,70})$')
_STAGE = re.compile(r'\s*\(\s*(예정|확정|잠정|변경\s*전|변경\s*후)\s*\)')


def _named_pair(old: str, new: str) -> str:
    """'모집가액(예정): 13,000원 ~ 16,500원'과 '모집가액(확정): 16,500원' → '모집가액 13,000원 ~ 16,500원(예정) → 16,500원(확정)'"""
    a, b = _NAMED.match(old), _NAMED.match(new)
    if not a or not b or re.search(r'[다요음임함됨]\.?$', new) or not _same(_STAGE.sub('', a[1]), _STAGE.sub('', b[1])) or _open(b[1]) or b[1].count('(') != b[1].count(')'):
        return ''
    part = _inline(old, new)                     # 여러 값 가운데 하나만 바뀐 줄은 그 자리만 적는 편이 짧다
    one = re.compile(r'\D{0,14}\d[\d,.\s년월일~∼/-]*\D{0,10}')
    if part and part.count(' → ') < 2 and ('(삭제' not in part or len(new) > 45) and not all(one.fullmatch(m[2]) for m in (a, b)):
        return ''
    big = lambda s: re.sub(r'(?<![\d,])(\d[\d,]{10,})\s*원', lambda m: won(num(m[1])), s)
    was, now = (next(iter(_STAGE.findall(m[1])), '') for m in (a, b))
    label, unit = split_label(b[1] if was == now else _STAGE.sub('', b[1]))
    x, y = ((a[2], b[2]) if big(a[2]) == big(b[2]) else (big(a[2]), big(b[2])))
    if was != now:
        x, y = (f'{v}({s})' if s else v for v, s in ((x, was), (y, now)))
    line = _arrow(x, y, unit, label)
    return f'{label} {line}' if line else ''


def _bracket(s: str, i: int) -> int:
    """i번째 글자 '('와 짝인 ')'의 다음 자리 — 짝이 없으면 끝"""
    depth = 0
    for j in range(i, len(s)):
        depth += (s[j] == '(') - (s[j] == ')')
        if not depth:
            return j + 1
    return len(s)


def _changed(line: str) -> str:
    """긴 문단이면 바뀐 문장만 — 나머지 문장은 아래 본문이나 원문에 그대로 있다. 여러 문장을 한꺼번에 넣거나 뺀 곳은 통째로."""
    whole = [m.span() for m in re.finditer(f'{B}[^{E}]*{E}', line)] + [(m.start(), _bracket(line, m.start())) for m in re.finditer(r'\(삭제: ', line)]
    cuts = [m for m in re.finditer(rf'(?:(?<=[다요음임함됨]\.)|(?<=[다요음임함됨]\.[{E})]))\s+', line) if not any(a < m.start() < b for a, b in whole)]
    parts = [line[a:b] for a, b in zip([0] + [m.end() for m in cuts], [m.start() for m in cuts] + [len(line)])]
    keep = [p for p in parts if re.search('→|' + B + r'|\(삭제: ', p)]
    return ' '.join(keep) if len(line) > 240 and keep and len(parts) > 1 else line


def _kin(a: str, b: str) -> bool:
    """같은 문단을 고친 것인가 — 한쪽에 긴 설명을 끼워 넣은 것도"""
    if difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() > 0.6 or _named_pair(a, b) and not re.search(r'\d', a.partition(':')[0]):
        return True
    a, b = (re.sub(r'[\d.,]+', '', x) for x in (a, b))       # 숫자는 바뀌기 마련이라 글만 견준다
    short = min(len(a), len(b))
    if short > 20 and (a.strip() in b or b.strip() in a):      # 앞이나 뒤에 글을 더 붙이거나 뗀 것
        return True
    if a[:5] != b[:5] or a[-5:] != b[-5:]:       # 앞뒤가 같고 가운데에 끼워 넣은 것만
        return False
    return short > 12 and sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks() if m.size > 2) > 0.8 * short


def _pair(old: str, new: str) -> list:
    """짝지은 두 문단 — 바뀐 자리만 적을 수 없으면 전·후를 모두 적는다."""
    line = _named_pair(old, new) or _inline(old, new)
    if line:
        return [line]
    if len(old) + len(new) < 160:
        return [f'{old} → {bold(new)}']
    return [f'전: {old}\n후: {new}']


def _same_cut(a: list, b: list, key) -> list:
    """한쪽은 '소제목: 글' 한 문단, 한쪽은 '소제목'과 '글' 두 문단 — a가 나눈 모양에 맞춰 b를 합치거나 나눈다. [(깊이, 글, 원래 문단)]"""
    whole, out = {key(p[1]): p[1] for p in a}, []
    heads = {key(p[1]) for p, q in zip(a, a[1:]) if q[0] > p[0]}
    for d, t in b:
        m = re.match(r'^([^:：]{2,60}?)\s*[:：]\s+(\S.*)$', t, re.S)
        if out and key(out[-1][1]) not in whole and key(out[-1][1]) + key(t) in whole:
            t = whole[key(out[-1][1]) + key(t)]
            out[-1] = (out[-1][0], t, t)
        elif m and key(t) not in whole and (key(m[1]) in heads or key(m[2]) in whole):
            out += [(d, m[1], ''), (d + 1, m[2], t)]
        else:
            out.append((d, t, t))
    return out


_SKIP = re.compile(r'[<(\[…·.\s]*(?:중\s*략|생\s*략)[>)\]…·.\s]*')


def _above(ps: list) -> list:
    """문단마다 바로 위 소제목의 자리(없으면 None)"""
    out, stack = [], []
    for i, p in enumerate(ps):
        while stack and ps[stack[-1]][0] >= p[0]:
            stack.pop()
        out.append(stack[-1] if stack else None)
        stack.append(i)
    return out


def _prose_changes(old: str, new: str, label: str = '') -> list:
    """긴 글의 바뀐 문단만 — [(표시할 글, 새 문단 원래 글)]. 어느 소제목 아래의 일이면 소제목 줄('이름\\t')을 앞에 두고 한 단계 들여 쓴다."""
    signs = lambda text, rx: sum(bool(rx.match(ln)) for ln in text.split('\n'))
    old, new = (_FROM_TO.sub(lambda m: f'{m[1].strip()} ~ {m[2]}', x) for x in (old, new))
    new = re.sub(rf'(?:\(\s*\d{{1,2}}\s*\)|(?<!\d)\d{{1,2}}\s*[.)]|[①-⑳ⓐ-ⓩ㉠-㉻]|(?<![가-힣])[{_ORDER}]\s*[.)])\s*[\[(<]\s*(?:문구\s*)?삭\s*제\s*[\])>]', '\n(삭제)\n', new)      # 번호만 두고 글을 뺀 자리
    more_kept, cut_said = signs(new, _KEPT) > signs(old, _KEPT), any('삭' in ln and _TAKEN.match(ln) for ln in new.split('\n'))
    a, b = paragraphs('' if _NONE.match(old) else old), paragraphs('' if _NONE.match(new) else new)
    key = lambda t: re.sub(r'\W+', '', t)
    a = _same_cut(b, a, key)
    b = _same_cut(a, b, key)
    whole = key(''.join(p[1] for p in a))
    brief = [t for _, t, _ in b if _SKIP.search(t) and all(key(x) in whole for x in _SKIP.split(t))]      # '치료제 <중략> 총4건을 체결함' — 옛 문단을 줄여 적은 것
    b = [p for p in b if p[1] not in brief]
    if whole == key(''.join(p[1] for p in b)):   # 줄만 다르게 나눈 같은 글
        return []
    same_left = (more_kept or brief) and not cut_said      # '좌동'이라고 줄여 적었으면 새 글에 없다고 빠진 것이 아니다
    ka, kb, ua, ub = [key(p[1]) for p in a], [key(p[1]) for p in b], _above(a), _above(b)

    def under(i, keys, ups, others):             # 두 글에 모두 있는 가장 가까운 윗 소제목
        i = ups[i]
        while i is not None and keys[i] not in others:
            i = ups[i]
        return None if i is None else keys[i]
    ga, gb = [under(i, ka, ua, kb) for i in range(len(a))], [under(j, kb, ub, ka) for j in range(len(b))]
    out, gone = [], []                           # out = [(새 글인가, 자리, 표시할 글, 새 문단 원래 글)]
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ka, kb, autojunk=False).get_opcodes():
        if tag == 'equal':
            continue
        olds, left, got = list(range(i1, i2)), [], []
        for j in range(j1, j2):
            t = b[j][1]
            mates = [i for i in olds if ga[i] == gb[j]] if gb[j] in ga and gb[j] is not None else olds
            best = max(mates, key=lambda i: difflib.SequenceMatcher(None, a[i][1], t, autojunk=False).ratio(), default=None)
            near = best is not None and _kin(a[best][1], t)
            if near:
                olds.remove(best)
            else:
                left.append(j)
            was = a[best][1] if near else ''
            got.append(((_named_pair(was, t) or _inline(was, t)) if near else '', j, was))
        one_group = len({ga[i] for i in range(i1, i2)} | {gb[j] for j in range(j1, j2)}) == 1
        if len(got) > 2 and one_group and max(len(b[j][1]) for _, j, _ in got) < 60 and sum(not ln for ln, _, _ in got) * 3 >= len(got):
            # 짧은 줄 목록이 통째로 바뀐 것(대금 지급 일정 등) — 줄끼리 짝지으면 헷갈리니 전·후를 따로
            if i1 < i2:
                out.append((False, i1, f"전: {' / '.join(p[1] for p in a[i1:i2])}", ''))
            out.append((True, j1, ('후: ' if i1 < i2 else '(추가) ') + ' / '.join(p[1] for p in b[j1:j2]), ''))
            out += [(True, j, '', b[j][2]) for _, j, _ in got]
            continue
        olds = [i for i in olds if len(ka[i]) < 15 or not any(ka[i] in k for k in kb[j1:j2])]      # 다른 문단에 합쳐 적은 것은 빠진 것이 아니다
        for _, j, was in got:
            t = b[j][1]
            added = '(추가) ' if a and not was and not any(ga[i] == gb[j] for i in olds) else ''      # 옛 글은 모두 짝이 있는데 더 적힌 문단
            for ln in '\n'.join(_pair(was, t)).split('\n') if was else [added + t]:
                cut = _changed(ln)
                out.append((True, j, cut, b[j][2] if cut == ln else ''))
        gone += [i for i in olds if not any(gb[j] == ga[i] for j in left)]      # 새 글로 바뀐 것이 아니라 빠지기만 한 문단
    if not same_left:
        out += [(False, i, f'(삭제) {a[i][1]}', '') for i in gone]
    lines, last, deep = [], None, {}             # last = 바로 앞에 적은 소제목, deep = 적은 줄의 (단계, '(삭제)'·'(추가)')
    for fresh, at, text, raw in out:
        if not text:
            lines.append(('', raw))
            continue
        ps, up = (b, ub[at]) if fresh else (a, ua[at])
        d, sign = 0, text[:5] if text.startswith(('(삭제) ', '(추가) ')) else ''
        if (fresh, up) in deep:                  # 윗줄도 바뀌어 이미 적었다 — '(삭제)'는 윗줄에 한 번만
            d = 1
            text = text[5:] if sign and sign == deep[fresh, up][1] else text
        elif up is not None and _width(ps[up][1]) < 80 and not _SENT_END.search(ps[up][1]) and key(ps[up][1]) not in key(label):
            if last != key(ps[up][1]):
                lines.append((ps[up][1] + '\t', ''))
            last, d = key(ps[up][1]), 1
        last = last if d else None
        deep[fresh, at] = (d, sign)
        lines.append(('\t' * d + text, raw))
    return lines


def _fix_name(name: str) -> str:
    name = re.sub(r'(?<![가-힣])(?:비 고|구 분|성 명|금 액|합 계|종 류|수 량|단 가|내 용|직 위|관 계|비 율|총 액)(?![가-힣])', lambda m: m[0].replace(' ', ''), name)
    s = re.sub(rf'(?<=[가-힣])[{_ORDER}]\s*\.\s*(?=[가-힣])', ' ', re.sub(r'(?<=\d)\s*\.\s*\.\s*(?=[가-힣])', '. ', re.sub(r'\s+', ' ', name))).strip(' -·:')
    inner = _CONTAINER.sub('', s).strip(' -·:')
    s, _ = split_label(re.sub(rf'^\([{_ORDER}]\)\s*(?=\S)', '', inner if inner.strip('()') else s))
    if s.count('(') != s.count(')'):
        s = s.strip('() ')
    s = re.sub(r'\s*(?:中|(?<=\s)중)\s+', ' ', s)
    s = re.sub(rf'(?:(?<=\s)|(?<=[가-힣\])]))(?:[{_ORDER}]\s*\.|\(\d{{1,2}}\)|\d{{1,2}}\s*[.)](?!\d)|[-·](?=\s))\s*(?=\S)', ' ', s)
    s = re.sub(r'\s+', ' ', re.sub(r'\s-(?=[,\s]|$)', ' ', re.sub(r'[【】]|(?<=[가-힣)])\s*(?:-|\s:)\s*(?=[가-힣])', ' ', s))).strip()
    for k, v in RENAME.items():
        if len(k) > 4 and s.replace(' ', '').startswith(k.replace(' ', '')):
            n, i = 0, 0
            while i < len(s) and n < len(k.replace(' ', '')):
                n += s[i] != ' '
                i += 1
            s = (v + ' ' + s[i:].strip(' -·:()')).strip()
            break
    return s


# '주1)' · '(주2) 정정 후' · '정정 전 3)' — 바뀐 내용을 표 아래에 따로 적었다는 표시
_POINTER = re.compile(r'^(?:주\d{0,2})?정정[전후]|^주\d{1,2}(?!\d)$|^정정[전후]\d{0,2}$|^주\d{1,2}(?=\D{0,30}$)')


def _pkey(text: str) -> str:
    """가리킴 표시의 이름 — '(주1) 정정 전' → '주1', '정정 후 2)' → '정정후2'. 아니면 ''."""
    k = re.sub(r'^(?:첨부|별첨|붙임)(\d{1,2})(?=정정[전후])', r'주\1', re.sub(r'\W+', '', text))
    m = _POINTER.match(k)
    if not m or len(k) > 40:
        return ''
    m = re.match(r'^(주\d{1,2})|^(?:주)?(정정[전후]\d{0,2})', k)
    return m.group(1) or m.group(2) if m else ''


class _Row:
    """정정 전·후 전문 속 표의 한 행 — 첫 칸 이름과 나머지 칸"""

    def __init__(self, cols):
        self.name, self.cols = cols[0][1], dict(cols[1:])

    key = property(lambda self: re.sub(r'[\W\d]+', '', self.name + str(self.cols.get('관 계') or self.cols.get('관계') or '')))

    def text(self):
        cols = {re.sub(r'\s+', '', h): t for h, t in self.cols.items()}
        get = lambda pat: next((t for h, t in cols.items() if re.search(pat, h)), '')
        qty = num(re.sub(r'주$', '', get(r'증감$')))
        if qty is not None and get(r'^변동일'):   # 지분 변동 한 건 — '김승수 2025-08-29 장내매도 -449주, 2,250원'
            price = num(re.sub(r'\D+$', '', get(r'단가')))
            way = re.sub(r'\s*\([+-]\)$', '', get(r'취득/처분방법|취득방법|보고사유'))
            return ' '.join(x for x in (re.sub(r'\s*\([+-]\)$', '', self.name), get(r'^변동일'), way) if x) + f" {_signed(qty, '주')}" + (f', {_plain(price)}원' if price else '')
        cols = ', '.join(f'{h} {t}'.strip() for h, t in self.cols.items())
        return f'{self.name}: {cols}' if self.name and cols else self.name + cols


# 정기보고서 정정 — 글로 풀려 온 재무제표 줄에서 먼저 볼 계정('영업손실 (8,039,740,274) (9,180,588,408)')
_ACCOUNT = re.compile(r'^(매출액|영업수익|순영업수익|영업(?:이익|손실|손익)|(?:당기|분기|반기)순(?:이익|손실|손익)|자산총계|부채총계|자본총계)(?:\(손실\)|\(이익\))?((?:\s+\(?-?[\d,]{4,}\)?){1,4})$')


def _account_row(text: str, unit: str):
    m = _ACCOUNT.match(text.strip())
    if not m or unit not in _SCALE:
        return None
    vals = [num(x) for x in m.group(2).split()]
    if '손실' in m.group(1):                     # '당기순손실 (22,594,600,824)' — 이름이 이미 손실이다
        vals = [abs(v) for v in vals]
    return _Row([('', m.group(1))] + [(h, won(v * _SCALE[unit])) for h, v in zip(('당기', '전기', '전전기', ''), vals)])


_FROM_TO = re.compile(r'시작일\s*[:：]?\s*(\d{4}\D{1,3}\d{1,2}\D{1,3}\d{1,2}\s*일?)[\s,]*종료일\s*[:：]?\s*(\d{4}\D{1,3}\d{1,2}\D{1,3}\d{1,2}\s*일?)')


def _parts_of(n, unit: str) -> list:
    if isinstance(n, Grid):                      # 첫 칸이 날짜·숫자면 이름이 아니라 값이다('청약기일 | 납입기일')
        rows = [cs for cs in (_columns(n, r, unit) for r in n.rows) if cs]
        for cs in rows:                          # '할증률 | 158.33%' — 위 행들의 열 이름('거래정지전 최종종가')은 이 행의 것이 아니다
            if len(cs) == 2 and re.search(r'[률율]$', cs[0][1]) and cs[1][1].endswith('%'):
                cs[1] = ('', cs[1][1])
        return [_Row([('', '')] + cs if cs[0][0] and re.match(r'^[\d\s.,~%:-]+$', cs[0][1]) else cs) for cs in rows]
    if isinstance(n, Item):
        return [] if n.blank else [_Row([('', split_label(' '.join(n.path))[0]), ('', fmt(n.value, split_label(n.path[-1])[1] if n.path else ''))])]
    return [] if n.level else [t for _, t in paragraphs(_FROM_TO.sub(lambda m: _days(f'{m[1]} ~ {m[2]}'), n.text))]


def _head_change(old: str, new: str) -> str:
    """열 이름에 든 날짜만 고친 것 — '전환(행사) 가능기간 A ~ B - C ~ D -'처럼 여럿이 이어져 있으면 바뀐 것만"""
    a, b = ([t.strip() for t in re.split(r'\s+-(?=\s|$)', s) if t.strip()] for s in (old, new))
    if len(a) != len(b) or len(a) < 2:
        return _inline(old, new) or f'{old} → {new}'
    name = re.match(r'\D*', b[0])[0].strip()
    bare = lambda s: dates(s[len(name):] if s.startswith(name) else s).strip()
    return f'{name} ' + ', '.join(f'{bare(x)} → {bare(y)}' for x, y in zip(a, b) if not _same(x, y))


def _block_changes(old: list, new: list) -> list:
    """정정 전·후 전문에서 바뀐 것만 — 표는 행끼리 견줘 바뀐 칸만, 글은 바뀐 문단만."""
    digits = lambda s: re.findall(r'\d+', s)
    trivial = lambda a, b: digits(a) == digits(b) and difflib.SequenceMatcher(None, re.sub(r'\W+', '', a), re.sub(r'\W+', '', b), autojunk=False).ratio() > 0.9
    if len(old) + len(new) > 240:                # 재무제표가 통째로 붙은 정정 — 똑같은 줄은 비교하기 전에 덜어 낸다
        dup = Counter(t for t in old if isinstance(t, str)) & Counter(t for t in new if isinstance(t, str))
        def fresh(parts):
            seen = Counter()
            for t in parts:
                seen[t if isinstance(t, str) else None] += 1
                if not isinstance(t, str) or seen[t] > dup[t]:
                    yield t
        old, new = list(fresh(old)), list(fresh(new))
    full = lambda r: (r.name, tuple(r.cols.items()))
    both = Counter(full(r) for r in old if isinstance(r, _Row)) & Counter(full(r) for r in new if isinstance(r, _Row))
    def odd(parts):
        seen = Counter()
        for r in parts:
            if isinstance(r, _Row):
                seen[full(r)] += 1
                if seen[full(r)] <= both[full(r)]:
                    continue
            yield r
    old, new = list(odd(old)), list(odd(new))
    left, out = [r for r in old if isinstance(r, _Row)], []
    texts = [t for t in old if isinstance(t, str)]
    for at, r in enumerate(new):
        if isinstance(r, _Row):                 # 한쪽은 표, 한쪽은 글로 적은 같은 내용
            twin = next((t for t in texts if _same(t, r.name + ''.join(r.cols.values())) or _same(t, r.text())), None)
            if twin:
                texts.remove(twin)
                continue
        if isinstance(r, str):
            if any(_same(r, t) or trivial(r, t) for t in texts):
                texts = [t for t in texts if not (_same(r, t) or trivial(r, t))]
                continue
            near = max(texts, key=lambda t: difflib.SequenceMatcher(None, t, r, autojunk=False).ratio(), default='')
            if near and _kin(near, r):
                texts.remove(near)
                out += [_changed(ln) for ln in _pair(near, r)]
            else:
                out.append(f'(새로 적음) {r}')
            continue
        bare = lambda h: re.sub(r'\s+', '', h)
        was = next((x for x in left if x.key == r.key and (x.key or set(map(bare, x.cols)) == set(map(bare, r.cols)))), None) or \
            next((x for x in left if x.cols and [re.sub(r'\D', '', t) for t in x.cols.values()] == [re.sub(r'\D', '', t) for t in r.cols.values()] and re.search(r'\d{3}', ''.join(r.cols.values()))
                  and not any(isinstance(y, _Row) and y.key == x.key for y in new[at + 1:])), None)      # 이름만 고쳐 적은 행
        if was is None:
            out.append(f'(새로 적음) {r.text()}')
            continue
        left.remove(was)
        a, b = ({bare(h): t for h, t in x.cols.items()} for x in (was, r))      # 열 이름은 빈칸만 다르게 적기도 한다
        for h in [h for h in a if h not in b]:   # 열 이름에 든 날짜만 고친 표 — 값은 그대로다
            to = next((k for k in b if k not in a and k[:6] == h[:6] and _same(a[h], b[k])), None)
            if to:
                x, y = (next(k for k in v.cols if bare(k) == key) for v, key in ((was, h), (r, to)))
                a[to] = a.pop(h)
                was.cols = {(y if k == x else k): v for k, v in was.cols.items()}
                out.append(_head_change(x, y))
        shown = {bare(h): '' if re.fullmatch('내용|금액|일자|날짜|세부내용', bare(h)) else h + ' ' for x in (was, r) for h in x.cols}
        diff = [f'{shown[h]}{a.get(h) or "없음"} → {b.get(h) or "없음"}'.strip() for h in shown
                if not _same(*(re.sub(r'(?<=\d)\s*(?:원|주|%|명)$', '', x.get(h, '')) for x in (a, b)))]
        if diff or re.findall(r'\d+', was.name) != re.findall(r'\d+', r.name) or was.key != r.key:
            name = r.name if _same(was.name, r.name) else f'{was.name} → {r.name}'
            plain = len(diff) == 1 and diff[0][:1].isdigit()
            out.append(name + (' ' if plain else ': ' if diff and name else '') + ', '.join(diff))
    return list(dict.fromkeys(out)) + [f'(삭제) {t if isinstance(t, str) else t.text()}' for t in [*left, *texts]]


def _cell_nodes(text: str) -> list:
    """칸 안에 '이름 | 관계 | …' 줄로 든 표 → [Grid·Text]"""
    out, rows = [], []
    for ln in text.split('\n') + ['']:
        if ln.count(' | ') > 1:
            rows.append([c.strip() for c in ln.split(' | ')])
            continue
        if len(rows) > 1 and all(len(r) == 3 and r[0] == rows[0][0] for r in rows) and len({r[1] for r in rows}) == len(rows):
            out += [Item((r[1],), r[2]) for r in rows]
            rows = []
        if rows:
            head, body = rows[0], rows[1:]
            while body and len(body[0]) >= len(head) and not re.search(r'\d', ''.join(body[0])):      # 두 줄짜리 머리행
                head, body = body[0], body[1:]
            out.append(Grid(head, [r for r in body if len(r) == len(head)], ''))
            rows = []
        if ln.strip():
            out.append(Text(ln.strip(), 0))
    return out


_MAIN_ACCOUNT = re.compile(r'^(?:매출액|영업수익|영업(?:이익|손실)|(?:당기|분기|반기)순(?:이익|손실)|자산총계|부채총계|자본총계): 당기 -?\d')


def _brief(changes: list, most: int = 5, room: int = 700) -> list:
    """바뀐 것이 너무 많으면 숫자·날짜가 바뀐 줄부터 room자 안에서 고르고, 나머지는 몇 곳인지만 적는다."""
    if len(changes) <= most and sum(map(len, changes)) <= room:
        return changes
    main = [c for c in changes if _MAIN_ACCOUNT.match(c)]
    if main:                                     # 재무제표를 고친 정기보고서 — 핵심 계정만
        return main + [f'그 밖에 {len(changes) - len(main)}곳을 고쳐 적음']
    keep, size = [], 0
    order = lambda c: 0 if re.search(r'\d[^→]{0,30}→\s*\S?\d', c) else 1 if c.startswith('(새로') else 3 if c.startswith('(삭제') else 2
    for c in sorted(changes, key=lambda c: (order(c), len(c))):
        if len(keep) < most and size + len(c) <= room and len(c) <= 260:
            keep.append(c)
            size += len(c)
    return [c for c in changes if c in keep] + [f'그 밖에 {len(changes) - len(keep)}곳을 고쳐 적음']


def _attached(doc: Doc, start: int) -> dict:
    """정정표 아래에 붙은 정정 전·후 전문 → {표시: [글, 글…]}. 본문 앞까지의 노드를 모두 쓴 것으로 표시한다."""
    key = lambda s: re.sub(r'\W+', '', s)
    title = key(re.sub(r'^(?:\[[^\]]+\]\s*)+|\(.*', '', doc.report_nm))
    nodes, end = doc.nodes, None
    for i in range(start, len(nodes)):
        n = nodes[i]
        if isinstance(n, Text) and (re.match(r'^주요사항보고서\s*/', n.text) or '귀중' in n.text or n.level and len(title) > 5 and key(n.text).startswith(title)):
            end = i
            break
    if end is None:
        if not _OFFER.search(doc.report_nm):
            return {}
        end = len(nodes)                         # 본문 없이 정정 내용만 있는 '증권발행조건확정'
    got, mark, unit = {}, '', ''
    book = re.search('사업보고서|반기보고서|분기보고서', doc.report_nm)
    for n in nodes[start:end]:
        n.used = True
        text = n.text if isinstance(n, Text) else ''
        told = re.search(r'\(\s*단위\s*[:：]\s*([^)]{1,12})\)\s*$', text)      # '[채무상환자금 세부 사용내역] (단위: 백만원)'
        unit = _units(text) or (re.sub(r'\s+', '', told[1]) if told else unit)
        row = _account_row(text, unit) if book and mark else None
        if row and not any(isinstance(x, _Row) and x.name[:2] == row.name[:2] for x in got[mark][-1]):      # 계정마다 맨 앞 재무제표의 줄만
            got[mark][-1].append(row)
            continue
        if text and _pkey(text):
            mark = _pkey(text)
            got.setdefault(mark, []).append([])
        elif mark and not _units(text):
            tail = re.search(r'(?:주\s*\d+\s*\)\s*)?정정\s*(?:전|후)\s*\d*\s*\)?\s*(?:【[^】]*】)?$', text)      # 글 끝에 붙어 온 다음 표시
            if tail and _pkey(tail.group(0)):
                n.text = text[:tail.start()].strip()
                got[mark][-1] += _parts_of(n, unit)
                mark = _pkey(tail.group(0))
                got.setdefault(mark, []).append([])
                continue
            got[mark][-1] += _parts_of(n, unit)
    return got


def _pointed(blocks: dict, old: str, new: str):
    """'주1)' → '주2)'로만 적은 정정 — 붙은 전문을 찾아 (전, 후)로. 가리키는 글이 아니면 None."""
    a, b = _pkey(old), _pkey(new)
    if not b or not (a or _NONE.match(old)):
        return None
    after, before = blocks.get(b, []), blocks.get(a, []) if a else []
    if a == b:
        return (after[0], after[1]) if len(after) > 1 else ([], [])
    return (before.pop(0) if before else [], after.pop(0) if after else [])


_OFFER = re.compile('증권신고서|투자설명서|일괄신고|소액공모공시서류')          # 책 한 권짜리 신고서류
_ASIDE = re.compile(r'위험|의견|평가|실사|의사결정|의안|위원회|소통|거래내용|재무|영업|소송|배경|목적\s*및|공정성|특수관계|첨부')


_PETTY = re.compile(r'수수료|분담금|등록세|교육세|인지세|기타\s*비용|기산일|산술평균|기준주가|가중|법차손|할인율')
_COUNTED = re.compile(r'수량|주식\s*(?:총\s*)?수|주수|증권수')


def _figures(c: str, said: set) -> tuple:
    """바뀐 줄에서 처음 나온 전 → 후 값만 → (글, 값이 바뀐 줄인가). 같은 값이 요약·본문·표에 되풀이된다."""
    head, tail = re.match(r'^(?:([^→]*?): )?(.+)$', c, re.S).groups()
    head = re.sub(r'^.*[①-⑳]\s*', '', head or '')
    role = _BROKER.match(head)                   # '대표 키움증권'
    head = f"{head[role.end():]}({re.sub(r'주관|회사|' + chr(32), '', role[1])})" if role else head
    segs = []
    for s in re.split(r',\s+', tail):
        if '→' in s or not segs:
            s = re.sub(r'^[^→]*[①-⑳]\s*', '', s)
            segs.append(re.sub(r'^([가-힣][가-힣\s]{0,14}?)\s*(?=\d)(.*?) → \1\s*(?=\d)', r'\1 \2 → ', s))      # '운영자금 66,722 → 운영자금 56,685'
        else:
            segs[-1] += ', ' + s
    many = any('금액' in s.split('→')[0] for s in segs)
    kept, moved = [], False
    for s in segs:
        a, _, b = s.partition(' → ')
        if not b or not re.search(r'\d', a + b):
            continue
        moved = True
        if _PETTY.search(head + a) or re.search(r'근거|비고|시행세칙|인수대가|단위', a + b) or re.search(r'주\s*\d*\s*\)$', a) or many and '인수수량' in a or len(b) > 60:
            continue
        if not _COUNTED.search(head + a):
            big = re.sub(r'(?<![\d,.])(\d{1,3}(?:,\d{3}){2,})(?!\s*(?:[\d,.]|주|증권|좌|%|명))(?:\s*원)?', lambda m: won(num(m[1])), s)
            if len(set(big[len(a) - len(a.lstrip('가힣')):].split(' → '))) > 1 and big.split(' → ')[0][-6:] != big.split(' → ')[1][-6:]:
                s = big
                a, _, b = s.partition(' → ')
        if all(re.search(r'(?:^|\s)\d[\d,]*$', x) for x in (a, b)) and not _COUNTED.search(head + a):
            continue                             # 무엇의 단위인지 알 수 없는 숫자
        last = re.search(r'(?:^|\s)(\d\S*(?:\s?~\s?\d\S*)?)$', a)
        pair = tuple(re.sub(r'[^\d조억만]', '', x) or x for x in (last[1] if last else a, b))
        if pair not in said:
            said.add(pair)
            kept.append(s)
    if not kept or len(kept) > 4 or re.match(r'^[소합총]\s*계', head or kept[0]):
        return '', moved
    line = (head + (' ' if len(kept) == 1 and kept[0][:1].isdigit() else ': ') if head else '') + ', '.join(kept)
    return re.sub(r'^((?:[가-힣]\s){2,}[가-힣])', lambda m: m[1].replace(' ', ''), re.sub(r'\s*\[?\s*\(\d\)(?:\s*-\s*\(\d\))?\s*\]?\s*', ' ', line, count=1)), True


def _leaf_name(name: str) -> str:
    """'사업위험[합병존속회사 …]2-다. 환율 변동에 따른 위험' → '환율 변동에 따른 위험'"""
    parts = [x.strip() for x in re.split(r'\n|\s+-\s*(?=\S{4})|(?<=[가-힣)\]\d])\s*(?=(?:\d{1,2}-[\d가-하]|(?<!\d)\d{1,2}|(?<=\s)[가-하]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+)\s*\.\s*[가-힣])', name) if x.strip()]
    s = next((p for p in reversed(parts) if len(re.sub(r'\W', '', p)) > 5), parts[-1] if parts else '')
    s = _fix_name(re.sub(r'^\W*(?:\d{1,2}-[\d가-하]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX]+)\s*\.\s*', '', s))
    return s if len(s) <= 50 else s[:s.rfind(' ', 0, 50)] + ' 등'


def _offer_changes(out: Out, rows: list, blocks: dict, most: int = 10):
    """신고서류의 정정 — 금액·날짜·조건이 바뀐 것만 전후를 적고, 글을 고친 곳은 이름만 적는다"""
    said, others, lines, prose = set(), [], [], []
    for name, old, new, _ in rows:
        if re.fullmatch(r'구\s*분', name.strip()):      # 표의 머리줄만 옮긴 행
            continue
        got = _pointed(blocks, old, new)
        if got is None and _same(old, new):
            continue                             # '아래 본문의 정정사항을 참고하시기 바랍니다'
        if _ASIDE.search(name) or len(re.sub(r'\W', '', name)) < 3:      # '2. 회사위험' 아래 '가' · '나'로만 적은 행
            changes = []
        elif got is not None:
            changes = _block_changes(*got)
        else:
            changes = [ln.strip('\t') for ln, _ in _row_changes(name, old, new, None, '원')]
        hit = False
        for c in changes:
            if '→' not in c or c.startswith('('):
                continue
            if re.search(r'니다|[다음임함]\s*(?:\.|→|$)', c) or len(c) > 260:
                prose += [c] if len(c) <= 300 else []
                continue
            line, moved = _figures(c, said)
            hit = hit or moved
            if line and re.match(r'^(?!구\s*분\s)[가-힣A-Za-z㈜]', line):
                lines.append(line)
        if not hit and len(re.sub(r'\W', '', name)) > 2:
            others.append(_leaf_name(name))
    for c in lines[:most] or prose[:2]:
        out.bullet(c)
    if len(lines) > most:
        others.insert(0, f'값이 바뀐 다른 {len(lines) - most}곳')
    others = list(dict.fromkeys(others))
    if others:
        out.bullet(('그 밖에 ' if lines or prose else '') + '고쳐 쓴 곳(원문에서 확인): ' + ', '.join(others[:12]) + (f' 등 {len(others)}곳' if len(others) > 12 else ''))


_BORN = re.compile(r'(?:19\d\d|200\d)-\d{1,2}(?:-\d{1,2})? → (?:19\d\d|200\d)-\d{1,2}(?:-\d{1,2})?$')      # '1988-10-02 → 1979-08-02'


_PAST = re.compile(r'(\d{4}\s*\.\s*\d{1,2}\s*\.\s*\d{1,2})\s*[\[(]\s*정정\s*[\])]\s*')


_CONTACT = re.compile(r'^(?:연락처|공시(?:책임|담당)자|담당(?:자|부서))')


def _this_time(text: str, day: str) -> tuple:
    """지난 정정을 날짜별로 모두 적은 사유('2026.05.29[정정]주요사항보고서(…) / 납입일 변경 …') → (이번 사유, 앞서 정정한 횟수)"""
    parts = _PAST.split(text)
    if len(parts) < 7:
        return text, 0
    now = [re.sub(r'^\s*\S*보고서\s*(?:\([^)]*\))?[\s/]*', '', body).strip(' /\n-') for d, body in zip(parts[1::2], parts[2::2]) if dates(d) == day]
    return (now[-1] if now else ''), len(parts) // 2 - len(now)


_MORE = re.compile(r'^(.*?[가-힣A-Za-z)]) ([^\d\s].{3,}) → \2[,\s]+(?=[^\d\s])(.{4,})$')      # 새 값이 옛 값 뒤에 덧붙은 것뿐인 줄


def amendment(doc: Doc, out: Out, names=None):
    """정정 공시의 머리 — 사유와 바뀐 항목. 쓴 항목은 모두 used로 표시한다."""
    offer = bool(_OFFER.search(doc.report_nm))
    first = doc.val(r'^정정관련공시서류제출일|최초제출일')
    for n in doc.nodes if not first else []:
        m = re.match(r'^\W*\d?\W*정정\s*대상\s*(?:공시서류|신고서)의\s*최초\s*제출일\s*[:：]\s*(.{8,20})$', n.text.strip()) if isinstance(n, Text) else None
        if m:
            first, n.used = dates(m.group(1)), True
            break
    day = dates(doc.val(r'^정정일자') or next((n.text.strip() for n in doc.nodes[:4] if isinstance(n, Text) and re.fullmatch(r'\d{4}\s*년\s*\d{1,2}\s*월\s*\d{1,2}\s*일', n.text.strip())), ''))
    doc.drop(r'^정정일자|^정정관련공시서류|^정정대상공시서류')
    reason = doc.take(r'^정정사유')
    if reason and len(_PAST.findall(reason.value)) > 2:      # 정정 전·후 전문과 본문에 되풀이해 적은 지난 정정 목록 — 가장 긴 것 하나로
        same = [n for n in doc.nodes if isinstance(n, Item) and re.sub(r'\s+', '', n.path[-1]) == '정정사유' and len(_PAST.findall(n.value)) > 2]
        for n in same:
            n.used = True
        reason = max([reason, *same], key=lambda n: len(_PAST.findall(n.value)))
    said, past = _this_time(reason.value, day) if reason else ('', 0)
    of = f' ({first} 공시를 정정' + (f', 앞서 {past}번 정정함' if past else '') + ')' if first else ''
    if doc.kind == 'plain' and not reason:      # 증권신고서 — '4. 정정사유 : …'가 글로 적혀 있다
        for n in doc.nodes:
            m = re.match(r'^\W*\d?\W*정정\s*사유\s*[:：]\s*(.{4,200})$', n.text.strip()) if isinstance(n, Text) else None
            if m:
                out.kv('정정 사유', m.group(1).strip() + of)
                first, n.used = '', True
                break
    if said:
        ps = [t for _, t in paragraphs(said)] or [_flat(said)]
        out.kv('정정 사유', ' / '.join(ps) + of)
    elif first:
        out.kv('정정 대상', f'{first} 공시' + (f' (앞서 {past}번 정정함)' if past else ''))
    rows, notes, blocks = [], [], {}
    known = '\n'.join(n.value if isinstance(n, Item) else n.text for n in doc.nodes if isinstance(n, (Item, Text)))
    for i, g in enumerate(doc.nodes):
        if not isinstance(g, Grid) or g.used:
            continue
        cols = [re.sub(r'\s+', '', h) for h in g.head]
        if '정정전' not in cols or '정정후' not in cols:
            continue
        g.used = True
        c0, c1, c2 = 0, cols.index('정정전'), cols.index('정정후')
        why = next((i for i, h in enumerate(cols) if '정정사유' in h), None)
        for r in g.rows:
            if doc.kind != 'plain' or offer or not re.match(r'^\W*주\s*\d+\W*정정\s*전\W*$', r[c1]):      # 뒤쪽 전문을 가리키기만 한 행
                name = _rejoin(r[c0], known)
                if offer and g.title and len(name) < 4:      # '2. 회사위험' 아래 '가' · '나'만 적은 행
                    name = f'{g.title}\n{name}'
                rows.append((name, _rejoin(r[c1], known), _rejoin(r[c2], known), r[why] if why is not None else ''))
        if doc.kind == 'fss' or offer:
            blocks.update(_attached(doc, i + 1))
        for n in doc.nodes[i + 1:]:             # 정정표 바로 밑에 덧붙인 설명
            if not isinstance(n, Text) or n.level or n.used or doc.kind == 'plain':
                break
            n.used = True
            if not n.blank:
                notes.append(n.text)
    if not rows:
        return
    # 사람의 생년월일을 고친 정정인가 — 그 값은 적지 않는다
    aged = bool(re.search('생년|출생', ' '.join(name + why for name, _, _, why in rows) + (reason.value if reason else '')))
    if doc.kind == 'krx' and any(_pkey(r[2]) for r in rows):
        for t in list(notes):                   # 표 밑에 글로 붙인 '주1) … 주2) …' 전·후 전문
            parts = re.split(r'\n\s*(주\s*\d+\s*\))\s*(?=\n)', '\n' + t)
            if len(parts) > 3:
                notes.remove(t)
                for mark, body in zip(parts[1::2], parts[2::2]):
                    blocks.setdefault(_pkey(mark), []).append(_parts_of(Text(re.sub(r'\n\s*(?=[/(])', ' ', body)), ''))
    if not said:                                # 행마다 적은 사유가 모두 같으면 맨 위에 한 번만
        whys = list(dict.fromkeys(re.sub(r'\s+', ' ', w).strip() for *_, w in rows if not is_blank(w) and not re.match(r'^\s*(?:상동|위와 같음|좌동)', w)))
        if offer:
            whys = list(dict.fromkeys(re.sub(r'\s+', ' ', x).strip(' -·•') for *_, w in rows if not is_blank(w) and not re.match(r'^\s*(?:상동|위와 같음|좌동)', w) for x in re.split(r'\n|\s/\s', w) if x.strip(' -·•')))
            whys = [w for w in whys if len(w) < 80 and not re.search('본문|정정표', w)] or whys[:1]
            whys = [' / '.join([w for w in whys if not re.fullmatch(r'(?:단순|자진|일부|보완|추가|기재|정정|오기|사항|수정|문구|변경|\s)+', w)][:4] or whys[:1])] if whys else []
        if len(whys) == 1 and whys[0]:
            why = _strip_mark(whys.pop())
            out.lines = [ln for ln in out.lines if not ln.startswith(bold('정정 대상'))]
            out.prose('정정 사유', why + of)
            rows = [(a, b, c, '') for a, b, c, _ in rows]
    said_off = bool(re.search('철회|취소', (reason.value if reason else '') + doc.report_nm))
    empty = lambda s: is_blank(s) or bool(_NONE.match(s.strip()))
    if any(re.match(r'^\W*전체\s*(?:항목\s*)?(?:내용\s*)?(?:삭제|철회)\W*$', b) for _, _, b, _ in rows) or \
            said_off and sum(empty(b) and not empty(a) for _, a, b, _ in rows) >= max(3, 0.6 * len(rows)):
        out.kv('바뀐 내용', '앞서 낸 결정을 철회(전체 삭제)')
        doc.gone = True
        _withdrawn_rows([(a, b, '' if empty(c) else c) for a, b, c, _ in rows if not empty(b) or not empty(c)], doc, out)
        return
    out.head('바뀐 내용')
    said, start = set(), len(out.lines)
    if offer and not (len(rows) <= 2 and all(len(b) + len(c) < 400 and not _pkey(b) and not _pkey(c) for _, b, c, _ in rows)):
        _offer_changes(out, rows, blocks)
        if len(out.lines) == start:
            out.lines.pop()
        out.gap()
        return
    pointed = []                                # '주1)' → '주2)'로만 적은 행 — 붙은 전문에서 바뀐 것만
    for row in list(rows):
        got = _pointed(blocks, row[1], row[2])
        if got is None:
            continue
        rows.remove(row)
        changes = _block_changes(*got)
        if got[0] and not changes:
            continue
        name = re.sub(r'\s+\d{1,2}(?:-\d{1,2})?\s*\.\s*(?=[가-힣])', ', ', row[0]) if re.match(r'^\s*[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX]+\s*\.', row[0]) else row[0]      # 'Ⅲ. 재무에 관한 사항 4. 재무제표 5. …'
        pointed.append((_fix_name(name), '\n'.join(_brief(changes)).split('\n') if changes else []))
    lines, scale, told = [], '', set()          # scale = '3. 손익구조 변동내용(단위: 원)'처럼 이름만 적은 행의 단위
    if '실적등에대한전망' in re.sub(r'\s+', '', doc.report_nm):      # 전망의 단위는 본문 표의 '구분(단위 : 억원)'에
        scale = next((u for rows in doc.tables for cells in rows for t, _ in cells for u in [split_label(t)[1]] if re.match(r'구분\s*\(', t) and u in _SCALE), '')
    keyed = [(re.sub(r'\W+|^\d+', '', r[0]), r) for r in rows]
    if any(not _CONTACT.match(k) for k, _ in keyed):      # 담당자 연락처를 고친 것은, 그것뿐일 때만 적는다
        rows = [r for k, r in keyed if not _CONTACT.match(k)]
    for name, old, new, why in rows:
        m = re.search(r'\(\s*단위\s*[:：]\s*([^),/]+)', name)
        if m and empty(old) and empty(new):
            scale = re.sub(r'\s+', '', m.group(1))
        if not re.search(r'관련공시|참석여부|참석인원', re.sub(r'\W+', '', name)):
            got = _row_changes(name, old, new, names, doc.unit or (scale if scale in _SCALE else '')) or [('', '')]
            if aged:
                got = [(_BORN.sub(lambda m: '고쳐 적음' if re.search('생년|출생', ln) else '생년월일을 고쳐 적음', ln), raw) for ln, raw in got]
            if doc.kind == 'fss':                # 한 숫자를 고치면 여러 표에 되풀이된다 — 처음 나온 행에만
                pair = lambda ln: tuple(re.findall(r'(\d[\d,]{4,})(?:주|원)? → (\d[\d,]{4,})(?:주|원)?$', ln)) or \
                    '의결권대리행사' in doc.report_nm and tuple(re.findall(r'(\d{4}-\d\d-\d\d)\D.*→\D*(\d{4}-\d\d-\d\d)', ln + ' ')) or ()
                got = [x for x in got if not pair(x[0]) or pair(x[0]) not in told] or [('', '')]
                told |= {pair(x[0]) for x in got}
            lines += [(ln, raw, why) for ln, raw in got]
    totals, above = {ln[len('계약금액 '):] for ln, _, _ in lines if ln.startswith('계약금액 ')}, ''
    roof = ''
    for line, raw, why in lines:
        if raw:
            out.shown.add(re.sub(r'\W+', '', raw))
        body = line.partition(': ')[2]
        if line.endswith('\t'):                  # 어느 소제목 아래의 일인지 — 그 아래 줄을 적을 때 함께 적는다
            above = roof = line.strip('\t')
            continue
        roof = roof if line.startswith('\t\t') or not line else ''
        if roof + line in said or re.search(B + r'|\(삭제: ', body) and body in said or line.startswith('확정 계약금액 ') and line[len('확정 계약금액 '):] in totals:
            continue                             # 확정 금액 = 총액이면, 같은 글을 고친 항목이 둘이면 한 번만
        if line:
            depth = len(line) - len(line.lstrip('\t'))
            line = _MORE.sub(r'\1에 추가: \3', line)
            if above and depth > 1:
                out.bullet(above, 1)
            above = ''
            said |= {roof + line, body}
            out.bullet(line.lstrip('\t'), depth)
        why = re.sub(r'\s+', ' ', why).strip()
        if re.match(r'^(?:상동|위와 같음|좌동)', why):
            continue
        if why and why not in said and not is_blank(why) and not (reason and _same(why, reason.value)):
            said.add(why)
            out.bullet(f'사유: {why}', 1)
    for name, changes in pointed:
        if name in said and not changes:
            continue
        said.add(name)
        out.bullet(name + (': ' + changes[0] if len(changes) == 1 else '' if changes else ': 고쳐 적음(아래 본문에 반영)'))
        for t in changes if len(changes) > 1 else []:
            out.bullet(t, 1)
    if not said:
        out.lines.pop()
    elif doc.kind != 'krx':
        _shorten(out, start)
    if re.search('사업보고서|반기보고서|분기보고서', doc.report_nm):      # 본문을 싣지 않는 서류
        out.lines[start:] = [ln.replace('(아래 본문에 반영)', '(원문에서 확인)') for ln in out.lines[start:]]
    out.gap()
    grams = lambda t: {t[i:i + 2] for i in range(len(t) - 1)}
    known = grams(re.sub(r'\W+', '', (reason.value if reason else '') + ' '.join(said) + '에 따른 정정공시입니다. 하는 건 변경 및'))
    for t in notes:                             # 사유를 되풀이한 말은 뺀다
        if _POINTER.match(re.sub(r'\W+', '', t)):
            continue
        g = grams(re.sub(r'\W+', '', t))
        if len(t) > 60 or len(g - known) > 0.25 * len(g):
            out.prose('', t)
    out.gap()


def _withdrawn_rows(rows: list, doc: Doc, out: Out):
    """통째로 거둬들인 정정 — 거둬들이며 새로 적은 글(까닭)이 먼저, 그다음에 무엇을 거둬들였는지"""
    dull = re.compile(r'[참첨]석|관련공시|선임세부|이사회결의일|^기타투자판단|^참고')
    key = lambda s: re.sub(r'\W+|(?<!\d)\d{1,2}(?=\W)', '', s)
    for name, old, new in rows:                  # '9. 기타 투자판단에 참고할 사항'에 적은 철회 까닭
        if new and re.search('투자판단|참고|사유|내용', name) and not re.match(r'^\W*전체\s*(?:항목\s*)?(?:내용\s*)?(?:삭제|철회)\W*$', new) and '관련공시' not in key(name):
            out.prose(_fix_name(name), new)
    gone = [(name, old) for name, old, new in rows if old and not dull.search(key(name)) and (not new or re.match(r'^\W*전체', new))]
    if not gone or len(gone) == 1 and len(gone[0][1]) > 400:
        return
    out.gap()
    out.head('철회한 내용')
    for name, old in gone[:12]:
        label, unit = split_label(name)
        label = _fix_name(label).strip('[]【】 ')
        lines = [re.sub(r'^\W*(?:날짜|시간)\s*[:：]\s*', '', x).strip() for x in old.split('\n') if x.strip(' -·')]
        if len(lines) <= 3 and sum(map(len, lines)) <= 90:
            pairs = [re.match(r'^[-·•]?\s*([^:：\d]{2,20}?)\s*(?:\((주|원|%)\))?\s*[:：]\s*(\S.*)$', x) for x in lines]
            told = ', '.join(f"{re.sub('주식$', '주', m[1])} {fmt(m[3], m[2] or unit, label)}" if m else fmt(x, unit, label) for x, m in zip(lines, pairs))
            out.bullet(f"{label} {told.replace(', 오', ' 오') if re.match('일시', label) else told}")
            continue
        out.bullet(label)
        for d, t in paragraphs(re.sub(r'(?m)^\s*\d{1,2}-\d{1,2}\s*[.)]\s*', '- ', old))[:12]:
            out.bullet(t, min(d + 1, 2))
    out.gap()


def _rejoin(v: str, known: str) -> str:
    """좁은 칸에서 낱말 중간에 끊긴 줄('대전지방고/용노동청')을 잇는다 — 본문에 그 낱말이 붙어 적혀 있을 때만"""
    out = []
    for ln in v.split('\n'):
        a, b = re.search(r'[가-힣A-Za-z]{1,6}$', out[-1].rstrip()) if out else None, re.match(r'\s*([가-힣A-Za-z]{1,6})', ln)
        if a and b and a.group() + b.group(1) in known and not re.search(rf'{a.group()}\s+{b.group(1)}', known):
            out[-1] = out[-1].rstrip() + ln.lstrip()
        else:
            out.append(ln)
    return '\n'.join(out)


def _whole_names(text: str) -> str:
    """줄 끝에서 끊긴 이름('동구바이오제 약')을 같은 글에 적힌 온전한 꼴('(주)동구바이오제약')대로 붙인다"""
    names = {re.sub(r'(?<=[가-힣]{5})(?:은|는|이|가|을|를|의|에|와|과|에게|에서|으로|로)$', '', a or b)
             for a, b in re.findall(r'(?:\(주\)|㈜)([가-힣]{5,20})(?![가-힣])|(?<![가-힣])([가-힣]{8,40}(?:회사|조합))', text)}
    for n in sorted(names, key=len):
        text = re.sub(r'\s?'.join(n), n, text)
    return text


def _shorten(out: Out, start: int, room: int = 1100):
    """바뀐 항목이 너무 많으면 짧은 것부터 room자 안에서 적고, 나머지는 이름만"""
    units = []
    for ln in out.lines[start:]:
        if ln.startswith('• ') or not units:
            units.append([])
        units[-1].append(ln)
    size = lambda u: sum(len(x) + 1 for x in u)
    if sum(map(size, units)) <= room:
        return
    keep, used = set(), 0
    for i in sorted(range(len(units)), key=lambda i: (size(units[i]) > 160, i)):
        if used + size(units[i]) <= room:
            keep.add(i)
            used += size(units[i])
    out.lines[start:] = [ln for i, u in enumerate(units) if i in keep for ln in u]
    names = list(dict.fromkeys(re.split(r'\s*[:：]\s|\s\d|→', u[0][2:])[0].strip()[:40] for i, u in enumerate(units) if i not in keep))
    out.bullet('그 밖에 고친 항목(아래 본문에 반영): ' + ', '.join(names))


def _labelled(lines: list) -> dict:
    """값 칸의 줄들이 스스로 이름을 달고 있으면('종료일 : 2026-12-31', '지분율(%)' 다음 줄 '6.7') → {이름: 값}"""
    out, wait, colon, group, unit = {}, '', False, '', ''
    named = lambda s: group + s + (f'({unit})' if unit and not split_label(s)[1] else '')
    for ln in lines:
        box = re.fullmatch(r'\s*\[([^\]]{1,40})\]\s*|\s*(순번\s*\d+\s*번?)\s*', ln)
        if box and not colon:                    # '소유주식수(주) 중 / [합계] / 증감: 9,576' — 묶음 이름
            unit = split_label(re.sub(r'\s*중$', '', wait))[1] if wait else unit
            group, wait = (box.group(1) or box.group(2)) + ' ', ''
            continue
        m = re.match(r'^[-·\s]*(?!http)([가-힣A-Za-z][^:：]{1,30}?)\s*[:：]\s*(\S.*)$', ln) or \
            re.match(r'^[-·\s]*((?:계약)?\s*(?:시작일|종료일)자?)\s*[:：]?\s*(\d.*)$', ln) or \
            len(lines) > 1 and re.match(r'^[-·\s]*([가-힣][^\d:：]{1,30}?)(?<!외)\s+([△▲-]?\d[\d,.]*\s*%?)$', ln)
        if m and named(m.group(1).strip()) in out:
            return {}                            # 같은 이름이 둘 — 어느 것이 바뀌었는지 가릴 수 없다
        if wait and (colon or not re.match(r'^[-·\s]*[가-힣]', ln)):
            out[named(wait)], wait = ln.strip(), ''
        elif m:
            out[named(m.group(1).strip())], wait = m.group(2).strip(), ''
        elif re.match(r'^[-·\s]*[가-힣][^:：]{1,30}\s*[:：]$|^[-·\s]*[가-힣][^\d:：]{1,20}$', ln) and not wait:
            wait, colon = ln.strip(' -·:：'), ln.rstrip().endswith((':', '：'))
        else:
            return {}
    return {} if wait else out


def _name_lines(name: str) -> list:
    """항목 칸의 줄 — 좁은 칸에서 끊긴 줄('…이사·감사 / 또는 피용자', '총부여 현황 / (주)')은 잇는다"""
    out = []
    for x in filter(None, map(str.strip, name.split('\n'))):
        if out and (re.fullmatch(r'\([^)]{1,6}\)', x) and not _NUMBER.match(x + ' ') or re.match(r'^(?:또는|및)\s', x)
                    or re.search(r'[가-힣](?:할|한|된|될|는|은|의|및|또는)$', out[-1]) and not re.match(r'^(?:[-·\[【(]|\d{1,2}\s*[.)])', x) or _open(out[-1])):
            out[-1] += ' ' + x
        else:
            out.append(x)
    return out


def _by_number(nl: list, ol: list, wl: list) -> list:
    """담보계약처럼 순번마다 항목이 되풀이되는 정정 → 순번마다 한 줄. 그런 모양이 아니면 []"""
    pairs, group = [], ''                        # [(순번, 항목, 전, 후)]
    title = next((re.sub(r'^\[?\s*(?:개별\s*담보제공\s*계약의?\s*)?|\s*\]$', '', x) for x in nl if x.startswith('[')), '')
    leaves = [x for x in nl if not x.startswith('[')]
    alone = re.compile(r'^순번\s*\d+\s*번?\s*$')      # '순번 1 / 담보설정금액(원)' — 번호만 적은 줄은 다음 줄에 붙인다
    leaves = [f'{leaves[i - 1]} {x}' if i and alone.match(leaves[i - 1]) and not x.startswith('순번') else x for i, x in enumerate(leaves)
              if not (alone.match(x) and i + 1 < len(leaves) and not leaves[i + 1].startswith('순번'))]
    if leaves and re.match(r'^순번\s*\d', leaves[0]) and len(ol) in (1, len(leaves)) and len(wl) in (1, len(leaves)):
        for x, a, b in zip(leaves, ol * (len(leaves) // len(ol)), wl * (len(leaves) // len(wl))):
            m = re.match(r'^순번\s*(\d+)\s*번?\s*[:.]?\s*(.*)$', x)
            group, x = (m[1], m[2]) if m else (group, x)
            pairs.append((group, x or title, a, b))
    else:
        old, new = _labelled(ol), _labelled(wl)
        if not new or not all(re.match(r'^순번\s*\d', k) for k in [*old, *new]):
            return []
        for k in dict.fromkeys([*old, *new]):
            m = re.match(r'^순번\s*(\d+)\s*번?\s*(.*)$', k)
            pairs.append((m[1], m[2] or title, old.get(k, ''), new.get(k, '')))
    out, none = [], lambda v: is_blank(v) or bool(_NONE.match(v.strip()))
    for g in dict.fromkeys(p[0] for p in pairs):
        rows = [(split_label(x), a, b) for k, x, a, b in pairs if k == g]
        only = lambda i: ', '.join(f'{_fix_name(n)} {fmt(r[i], u, n)}' for (n, u), *r in rows if not none(r[i]) and r[i].strip() != '미해당')
        if all(none(a) for _, a, _ in rows):
            out.append(f'순번 {g} 계약(새로 적음): {only(1)}')
        elif all(none(b) for _, _, b in rows):
            out.append(f'순번 {g} 계약(삭제): {only(0)}')
        else:
            diff = [f'{_fix_name(n)} {_arrow(a, b, u, n)}' for (n, u), a, b in rows if not _same(a, b)]
            out += [f'순번 {g} 계약: ' + ', '.join(diff)] if diff else []
    return [(t, '') for t in out]


_VAGUE = re.compile(r'(?:에\s*관한\s*(?:일반\s*)?사항|참고할\s*사항|요약\s*정보)$|^제\s*\d\s*부')


def _path_name(name: str) -> str:
    """'제1부 … / I. 모집 또는 매출에 관한 일반사항 / 1. 공모개요' → '공모개요' — 뜻이 넓은 윗단계 이름은 뺀다"""
    parts = [x.strip() for x in re.split(r'\n|\s+-\s*(?=(?:[가-하]|\d{1,2})\s*\.)|(?<=[가-힣)])\s*(?=(?:[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|\d{1,2})\s*\.\s*[가-힣])', name) if x.strip()]
    return _fix_name(' '.join([p for p in parts[:-1] if not _VAGUE.search(p)][-1:] + parts[-1:]))


_AMOUNTS = re.compile(r'(?<![가-힣])([가-힣][가-힣()·]{1,14}?)(?<![은는이가을를의과와로에])\s*[:：]?\s*([△▲-]?\d[\d,]*(?:\.\d+)?)(?![\d,.가-힣%])(?!\s*(?:년|월|일|차|회|사업연도))')


def _by_name(old: str, new: str, unit: str = '') -> str:
    """'매출액 : 1,118 영업이익 : 265' → '매출액 : 990 영업이익 122' — 이름마다 전 → 후"""
    a, b = (re.sub(r'\s+', ' ', x).strip() for x in (old, new))
    x, y = _AMOUNTS.findall(a), _AMOUNTS.findall(b)
    left = _AMOUNTS.sub('', a)
    if len(x) < 2 or [k for k, _ in x] != [k for k, _ in y] or len({k for k, _ in x}) != len(x) or not _same(left, _AMOUNTS.sub('', b)) or len(left.strip()) > 20 or re.search(r'[\[\]다임함]', left):
        return ''
    head = _AMOUNTS.split(a)[0].strip(' -·:')
    return (head + ' ' if head else '') + ', '.join(f'{k} {_arrow(u, v, unit, k)}' if unit else f'{k} {u} → {v}' for (k, u), (_, v) in zip(x, y) if u != v)


def _row_changes(name, old, new, names, money='') -> list:
    """정정표 한 행 → [(적을 줄, 새 문단 원래 글)]. 줄 앞의 탭은 한 단계 아래."""
    old, new = (re.sub(r'(?<=\d원)(?=[가-힣]{2}[^\n]{0,20}[:：])|(?<=[\d원주%)])\s*(?=-\s*[가-힣][^\n:：]{1,30}[:：])', '\n', c) for c in (old, new))      # '…: 9,120원모집총액: …'
    name = re.sub(r'\(\s*순번\s*(\d+)\s*\)', r'순번 \1', re.sub(r'^\[[^\]]*\]\s*(?=\(\s*순번)', '', name))
    nl, (ol, wl) = _name_lines(name), ([x for x in c.split('\n') if x.strip()] for c in (old, new))
    if re.search(r'생년월일|등록번호\s*$', name.strip()):
        return [(re.sub(r'\s*전체\s*내역\s*', ' ', _fix_name(name)) + ' 고쳐 적음', '')]
    if ' | ' in new and re.search(r'재무제표의?\s*승인', name):      # 주총 서류에 붙인 재무제표
        return [(f'{_fix_name(name)}: 표의 숫자를 고쳐 적음(원문에)', '')]
    if ' | ' in old and ' | ' in new:            # 칸 안의 표('김광민 | 미등기임원 | 15,000 | …')
        ch = '\n'.join(_brief(_block_changes(*([p for n in _cell_nodes(c) for p in _parts_of(n, '')] for c in (old, new))))).split('\n')
        ch = [re.sub(r'^([^|]{1,40}) \| (?=[^|]+$)', r'\1: ', t) for t in ch if t]      # '자산양수도일 | 2026년 12월 21일 → …'
        return [(_fix_name(name), '')] + [('\t' + t, '') for t in ch] if ch else []
    if _NONE.match(old.strip()) and _same(name, new):
        return [(_fix_name(name), '')]
    motions = _agenda_changes(old, new) if re.search(r'호\s*의\s*안', new) else None
    if motions is not None:
        return [(_fix_name(name) + ('' if motions else ': 의안 번호와 순서를 고침(아래 본문에 반영)'), '')] + [('\t' + t, '') for t in motions]
    known = lambda s: (names(s) if names else None) or (_fix_name(s), money if _MONEY.search(s) or re.search('매입액|합계액', s) else '')
    oldv, newv = _labelled(ol), _labelled(wl)
    if re.search(r'순번\s*\d', name + new) and _by_number(nl, ol, wl):
        return _by_number(nl, ol, wl)
    if oldv and newv and list(oldv) == list(newv) and max(map(len, wl)) < 60:
        out, last = [], _head_leaf(nl)[1][-1][0] if len(nl) > 1 else nl[0] if nl else ''
        for k in oldv:
            if _same(oldv[k], newv[k]):
                continue
            leaf, unit = split_label(k)
            label, u = known(f'{last} {leaf}' if re.match('^(?:시작|종료)', leaf) else leaf)
            line = _arrow(oldv[k], newv[k], unit or u, leaf)
            if line:
                out.append((f'{label} {line}', ''))
        return out
    if len(nl) > 1:
        heads, leaves = _head_leaf(nl)
        n = len(leaves)
        if n < len(nl) and len(ol) == len(wl) == len(nl):       # 묶음 이름으로 본 줄에도 값이 있는 경우
            heads, leaves, n = [], [split_label(x) for x in nl], len(nl)
        fits = lambda v: len(v) == n and not any(x.rstrip().endswith((',', ' 및')) or _GOES_ON.search(x.strip()) for x in v[:-1]) or len(v) == 1 and _NONE.match(v[0])
        if n > 1 and fits(ol) and fits(wl) and (len(ol) == n or len(wl) == n):
            ol, wl = (v if len(v) == n else v * n for v in (ol, wl))
            top = ' '.join(h for h in heads if not _CONTAINER.match(h + ' -') and not h.startswith('['))
            out = []
            for (leaf, unit), a, b in zip(leaves, ol, wl):
                if _same(a, b):
                    continue
                label, u = known(f'{heads[-1]} {leaf}' if heads and re.match(r'^(?:시작|종료)', leaf) else leaf)
                line = _arrow(a, b, unit or u, leaf)
                if line:
                    out.append(((f'{top} ' if top and names is None else '') + f'{label} {line}', ''))
            return out
        if n == 1 and heads and re.match(r'^\s*[-·]|^\W*(?:시작|종료)', nl[-1]) and not _STOCKS.match(leaves[0][0]):
            nl = [heads[-1] + ' - ' + nl[-1]] if re.match(r'^\W*(?:시작|종료)', nl[-1]) else [nl[-1]]
    if _by_name(old, new, money):
        return [(f'{_fix_name(name)}: {_by_name(old, new, money)}', '')]
    levels = []                                  # 세 단계가 넘는 이름은 뜻이 넓은 윗단계를 뺀다(번호 없는 줄은 앞 단계가 이어진 것)
    for x in nl:
        if levels and not re.match(rf'^\s*(?:[-·\[【]|\(?\d{{1,2}}(?:-\d)?\s*[.)]|\(?[{_ORDER}]\s*[.)])', x):
            levels[-1] += ' ' + x
        else:
            levels.append(x)
    if len(levels) > 2 and not re.search(r'순번', name):
        nl = [x for x in levels[:-1] if not _VAGUE.search(x)][-1:] + levels[-1:]
    joined = ' '.join(nl)
    label, u = known(joined)
    head = f'{label}: ' if label else ''         # 항목 이름을 비워 둔 정정표
    figures = lambda v: len(v) > 1 and all(num(x) is not None for x in v)
    if figures(ol) and figures(wl) and len(ol) == len(wl):      # 숫자만 여러 줄 — '-'는 글머리가 아니라 음수
        m = re.match(r'^\W*(.+?)\s*증감금액\s*증감비율', joined)
        if m and len(ol) == 3:                  # 손익구조 정정: 금액·증감액·증감률이 한 칸에
            at = 0 if not _same(ol[0], wl[0]) else 2
            line = _arrow(ol[at], wl[at], (money or '원') if at == 0 else '%', m.group(1))
            return [(f"{_fix_name(m.group(1))}{' 증감률' if at else ''} {line}", '')] if ol[at] != wl[at] else []
        m = re.match(r'^(.*주식\s*수)\s*(?:\(주\))?\s*(?:지분율|비율)\s*\(%\)$', joined)
        if m and len(ol) == 2:
            return [(f"{_fix_name(m.group(1))} {ol[0].strip()}주({ol[1].strip()}%) → {wl[0].strip()}주({wl[1].strip()}%)", '')]
        return [(f"{label} {' / '.join(x.strip() for x in ol)} → {' / '.join(x.strip() for x in wl)}", '')]
    if (len(re.findall(r'-\s*[가-힣]', joined)) > 1 or '해당 상장회사' in joined and '관계회사' in joined) and re.match(r'^\d+$', old) and re.match(r'^\d+$', new):
        return [(f'{label}: 고쳐 적음(아래 본문에 반영)', '')]      # 두 항목의 숫자가 붙어 온 칸('9','10' → '910')
    unit = split_label(joined)[1] or u
    one = lambda v: len(v) <= 1 or max(len(x) for x in v) < 30 and len(v) <= 2
    if len(old) <= 60 and len(new) <= 60 and one(ol) and one(wl):
        a, b = (re.sub(r'^\W*(?:시작일|종료일)\W*\s*(?=\d)', '', _named_rows('\n'.join(v)).replace('\n', ' ')) for v in (ol, wl))
        if _same(a, b):
            return []
        a2, b2 = _strip_mark(a), _strip_mark(b)
        if _named_pair(a2, b2):
            return [(_named_pair(a2, b2), '')]
        line = _inline(a2, b2) if min(len(a2), len(b2)) > 24 and re.search('[가-힣]{2}', b2) else ''
        if line:
            return [(head + line, b2)]
        if min(len(a2), len(b2)) > 24 and re.search('[가-힣]{2}', b2):
            return [(f'{head}{a2} → {bold(b2)}', b2)]
        if re.search('[가-힣]{2}', b2 + a2):
            a, b = a2, b2
        line = _arrow(a, b, unit, joined)
        return [(f'{label} {line}', '')] if line else []
    ch = _prose_changes(old, new, label)
    if not any(t for t, _ in ch):
        return []
    if len(ch) == 1:
        return [(head + ch[0][0], ch[0][1])]
    if not label:
        return ch
    return [(label, '')] + [('\t' + t if t else '', raw) for t, raw in ch]


# ══════════════════════════════════════════════
#  유형별 배치
# ══════════════════════════════════════════════

LAYOUTS = []          # (제목에 든 말, 배치 함수, 정정 항목 이름 함수) — 먼저 맞는 것 하나


def layout(*titles, names=None):
    def deco(fn):
        LAYOUTS.append((titles, fn, names))
        return fn
    return deco


def _contract_names(s: str) -> str:
    """공급계약 정정표의 항목 이름 — 회사마다 다르게 적는 이름을 하나로."""
    k = re.sub(r'\s+', '', s)
    for pat, name, unit in ((r'매출액대비', '매출액 대비', '%'), (r'최근매출액', '최근 매출액', '원'),
                            (r'확정계약금액', '확정 계약금액', '원'), (r'조건부계약금액', '조건부 계약금액', '원'),
                            (r'(?:전체|총)(?:계약|공사|도급)금액', '전체 계약금액', '원'), (r'계약금액', '계약금액', '원'),
                            (r'유보기한|유보기간', '공시 유보 기한', ''), (r'유보사유', '공시 유보 사유', ''),
                            (r'^공시유보', '공시 유보', ''), (r'^계약상대방?$', '계약 상대', ''), (r'공급지역$', '공급지역', ''),
                            (r'계약기간.*종료|계약종료|^종료일', '계약 종료일', ''),
                            (r'계약기간.*시작|계약시작|^시작일', '계약 시작일', ''),
                            (r'대금지급', '대금 지급 조건', ''), (r'(?:계약|수주)\S*일자?$', '계약일', '')):
        if re.search(pat, k) and len(k) < 40 and '투자판단' not in k:
            return name, unit
    return None


def _subsidiary(d: Doc, o: Out):
    """지주·모회사가 대신 낸 공시 — 실제 주인공을 첫 줄에."""
    for who in ('자회사', '종속회사'):
        name = re.sub(r'\s*의\s*주요\s*경영\s*사항\s*신고$', '', d.val(rf'^{who}인$'))      # '(주)태영건설 의 주요경영사항신고'
        if name:
            biz = ''
            i = next((i for i, n in enumerate(d.nodes) if isinstance(n, Text) and re.match(rf'^\W*{who}에\s*관한\s*사항\W*$', n.text)), None)
            for n in d.nodes[i:] if i is not None else []:      # 뒤쪽의 '종속회사에 관한 사항' 표는 이름을 되풀이한 것
                key = split_label(' '.join(n.path))[0].replace(' ', '') if isinstance(n, Item) else ''
                if key.endswith('주요사업') and not n.blank:
                    biz = re.sub(r'\s+', ' ', n.value)
                if n is d.nodes[i] or isinstance(n, Item) and re.search(r'회사명$|영문|대표자|주요사업|주요종속회사여부|자산총액', key):
                    n.used = True
            o.kv(who, name + (f' ({biz})' if biz and len(biz) < 60 else ''))


# 칸은 비우고 참고사항에만 적은 것 — '계약기간은 실착공일로부터 51개월입니다.' '당사는 계약상대의 주요주주임'
_TERM = re.compile(r'(?:^(?:상기|본)?\s*(?:본\s*)?(?:계약의\s*)?["\'‘“]?|\s)((?:계약|공사|용역|납품|임대)\s*기간)["\'’”]?\s*[은는]\s+((?:(?!기간)[^.\n]){2,60}?(?:개월|년|일)(?:\s*간)?(?:\s*\([^()]*\))?)\s*(?:입니다|임)?\W*$')
_WHOSE = re.compile(r'^(?:계약\s*상대(?:방)?\s*관련\s*,?\s*)?당사는\s*(?:상기\s*)?["\'‘“]?계약\s*상대(?:방)?["\'’”]?의\s*((?:주요|최대)\s*주주|계열\s*회사|자회사|종속\s*회사|관계\s*회사)(?:임|입니다)\W*$')


def _from_note(d: Doc, o: Out, rx):
    """참고사항에서 rx에 맞는 문장을 찾는다. 문장 전체가 그 내용이면 참고사항에서는 되풀이하지 않는다."""
    f = d.find(r'투자판단')
    for _, t in paragraphs(f.value) if f else []:
        m = rx.search(t)
        if m:
            if not m.start():
                o.shown.add(re.sub(r'\W+', '', t))
            return m
    return None


# 여럿이 함께 맡은 계약은 계약금액 칸에 그중 우리 몫만 적고, 그 사실은 참고사항에만 적는다 —
# '총계약금액 174,901,516,688원 중 당사지분 75%' · '당사분(70%)' · '당사가 할당받은 약 80%의 지분율' · '총 계약금액은 …원이며 당사 지분은 …원'
_SHARE = re.compile(r'당사\s*(?:의\s*)?(?:계약\s*|공사\s*|도급\s*|참여\s*)?(?:지분(?:율|률)?|분|몫)\s*(?:은|는|이|인)?\s*[(:]?\s*(?:JV\S*\s*협약에\s*따른\s*)?(?:약\s*)?([\d.]+)\s*%'
                    r'|당사가\s[^.%\n]{0,12}?([\d.]+)\s*%의\s*지분|전체적인\s*계약\s*지분은\s*(?:약\s*)?([\d.]+)\s*%'
                    r'|중\s*([\d.]+)\s*%의\s*수급\s*비율|이\s*중\s[^%\n]{2,20}?의\s*지분은\s*(?:약\s*)?([\d.]+)\s*%')
_SHARE_WON = re.compile(r'(?:총|전체)\s*\S{0,4}금액[은는]?\s*([\d,]{9,})\s*원\s*이?며?,?\s*당사\s*(?:지분|분|몫)[은는]?\s*([\d,]{9,})\s*원')
_NOT_SHARE = re.compile(r'보유|주주|주식|출자|종속\s*회사')
_SUMS = re.compile(r'([\d,]{4,}(?:\.\d+)?|\d[\d.]*)\s*(원|천원|백만원|억원)')


def _our_share(d: Doc, amount) -> str:
    """'75% (전체 계약금액 1,749억원)' — 우리 몫만 적은 계약금액이 전체로 읽히지 않게 한다(2026-12-24 HDC 1조 333억원은 28% 몫).
    전체 금액은 몫을 곱해 계약금액이 나오는 숫자가 참고사항에 있을 때만 적는다."""
    f, own = d.find(r'투자판단'), num(amount.value) if amount else None
    if not f or not own:
        return ''
    m = _SHARE_WON.search(f.value)
    if m and abs(num(m[2]) - own) <= own * 0.02 and num(m[1]) > own * 1.01:
        return f'{round(own / num(m[1]) * 100, 1):g}% (전체 계약금액 {won(num(m[1]))})'
    m = next((m for _, t in paragraphs(f.value) for m in _SHARE.finditer(t) if not _NOT_SHARE.search(t)), None)
    pct = float(next(g for g in m.groups() if g).strip('.') or 0) if m else 0
    if not 0 < pct < 99.5:
        return ''
    sums = [num(n) * _SCALE[u] for n, u in _SUMS.findall(f.value) if num(n)]
    for tax, note in ((1, ''), (1.1, ', 부가세 포함')):
        whole = next((s for s in sums if s > own and abs(s * pct / 100 / tax - own) <= own * 0.01), 0)
        if whole:
            return f'{pct:g}% (전체 계약금액 {won(whole)}{note})'
    return f'{pct:g}% (계약금액은 이 지분만큼의 금액)'


def _yes(d: Doc, pat: str):
    """예/아니오 항목 → True · False · None(항목 없음)"""
    f = d.take(pat)
    return None if not f else not _NEGATIVE.match(f.value.strip())


@layout('단일판매', '공급계약체결', names=_contract_names)
def contract(d: Doc, o: Out):
    _subsidiary(d, o)
    kind = d.val(r'^판매·공급계약구분$')
    what = d.raw(r'세부내용$|체결계약명$|^판매·공급계약내용$').replace('\n', ' ')
    hold, until = d.raw(r'유보사유'), d.val(r'유보기한')
    secret = '비공개' if hold else ''
    o.kv('계약 내용', (what or secret) + (f' ({kind})' if kind and what and kind not in what else ''))
    total, fixed, cond = (d.take(p) for p in (r'계약내역>계약금액(?:총액)?$', r'확정계약금액$', r'조건부계약금액$'))
    d.drop(r'조건부계약여부')
    amount = total or fixed
    sales, ratio = d.val(r'계약내역>최근매출액$'), d.val(r'계약내역>매출액대비$')
    text = amount.text() if amount else secret
    if cond and num(cond.value):
        text += f" (확정 {fixed.text() if fixed else '0원'} + 조건부 {cond.text()})"
    if sales and ratio:
        text += f' (최근 매출액 {sales}의 {ratio})'
    o.kv('계약금액', text)
    o.kv('공사 지분' if '공사' in kind + what else '계약 지분', _our_share(d, amount))
    if not (sales and ratio):
        o.kv('최근 매출액', sales)
        o.kv('매출액 대비', ratio)
    who = d.raw(r'^계약상대방?$').replace('\n', ' ')
    rel = d.val(r'회사와의관계$')
    if not rel or re.match(r'^(?:관계\s*없음|해당\s*없음|없음|기타$)', rel):
        m = _from_note(d, o, _WHOSE)
        rel = f"당사가 {re.sub(chr(32), '', m[1])}" if m else ''
    o.kv('계약 상대', (who or secret) + (f' ({rel})' if rel else ''))
    biz, their = d.raw(r'^계약상대방?>주요사업$|주요사업$').replace('\n', ' '), d.val(r'^계약상대방?>최근매출액$')
    span = period(d.raw(r'^계약기간>시작일$'), d.raw(r'^계약기간>종료일$'))
    m = None if span else _from_note(d, o, _TERM)
    o.kv(re.sub(r'\s+', '', m[1]) if m else '계약기간', re.sub(r'(?<=[^\s(])\(', ' (', m[2]) if m else span)
    o.gap()
    o.kv('계약일', d.val(r'^계약\(수주\)일자?$'))
    o.kv('공급지역', d.val(r'^판매·공급지역$'))
    o.kv('상대 회사 사업', biz)
    o.kv('상대 회사 매출', their)
    same = _yes(d, r'동종계약이행여부')
    if same is not None:
        o.kv('동종 계약', '최근 3년간 이 회사와 이행한 적 ' + ('있음' if same else '없음'))
    ways = [n for n in ('자체생산', '외주생산') if _yes(d, rf'^판매·공급방식>{n}$')]
    etc = d.val(r'^판매·공급방식>기타$')
    o.kv('공급 방식', ', '.join(ways + ([etc] if etc and not _NEGATIVE.match(etc) else [])))
    pre = _yes(d, r'계약금·선급금유무$')
    pay = d.raw(r'대금지급조건')
    if pre is not None:
        o.kv('계약금·선급금', '있음' if pre else '없음')
    o.prose('대금 지급 조건', pay)
    if hold or until:
        o.gap()
        o.kv('공시 유보', ', '.join(x for x in (until and f'{until}까지', re.sub(r'\s+', ' ', hold)) if x))


def contract_facts(html: str, report_nm: str) -> tuple:
    """공급계약 공시의 (계약금액(원), 계약 상대) — 지난 계약을 모을 때 쓴다(dart_past). 밝히지 않은 것은 None · ''"""
    d = Doc(read_form(html).nodes, report_nm, 'krx')
    f = d.find(r'계약내역>계약금액(?:총액)?$') or d.find(r'확정계약금액$')
    return (num(f.value) or None if f else None), d.raw(r'^계약상대방?$').replace('\n', ' ')


def _cell(row: dict, pat: str) -> str:
    """표 한 행에서 열 이름이 맞는 첫 값."""
    return next((v for k, v in row.items() if re.search(pat, k) and not is_blank(v)), '')


def _signed(v, unit: str) -> str:
    """증감 — 부호를 붙인다."""
    return '' if v is None else ('+' if v > 0 else '') + f'{_plain(v)}{unit}'


def _mark_of(v) -> str:
    """등락 표시(한국식 — 늘면 빨강, 줄면 파랑)"""
    return '' if not v else '🔴 ' if v > 0 else '🔵 '


def _holding(d: Doc, o: Out, what: str) -> tuple:
    """직전·이번 보고서 표 → 비율·주식 수 전후 두 줄. (직전 기준일, 이번 기준일)을 돌려준다."""
    rows = d.grid(r'기준일', r'증권등의수|주식등의수', r'비율')
    old, new = (next((r for r in rows if re.sub(r'\s+', '', next(iter(r.values()))).startswith(k)), {}) for k in ('직전', '이번'))
    pct, cnt = r'(?:주식|증권)등비율', r'(?:주식|증권)등의수'
    a, b, m, n = (num(_cell(r, k)) for r, k in ((old, pct), (new, pct), (old, cnt), (new, cnt)))
    if b is not None:
        o.kv(f'{what} 비율', f'{b:.2f}% 그대로' if a == b else f'{a:.2f}% → {b:.2f}% ({_mark_of(b - a)}{b - a:+,.2f}%p)' if a is not None else f'{b:.2f}%')
    if n is not None:
        o.kv(f'{what} 주식', f'{_plain(n)}주 그대로' if m == n else f'{_plain(m)}주 → {_plain(n)}주 ({_signed(n - m, "주")})' if m is not None else f'{_plain(n)}주')
    return dates(_cell(old, r'기준일')), dates(_cell(new, r'기준일'))


# 변동내역 표 밑에 서식이 찍어 둔 안내
_FORM_NOTE = re.compile(r'\*{0,3}\s*증권시장에서\s*주식등을\s*매매한\s*경우에는\s*그\s*계약\s*(?:체결|결제)일\.?'
                        r'|\*{0,3}\s*주식\s*외의\s*증권의\s*경우.*?(?:의미하며,?\s*\(\s*\)\s*의\s*금액은\s*해당\s*증권의\s*매매단가를\s*의미|의미)(?:함|합니다)?\.?'
                        r'|※?\s*자본시장과\s*금융투자업에\s*관한\s*법률\s*시행령\s*제154조.*?생략할\s*수\s*있다\.?', re.S)
# 각주 표시 — '주1)' · '(주1)' · '*(주1)' · '주)'
_TAGGED = re.compile(r'^\W*?주\s?(\d{0,2})\s?\)+\s*[:：]?\s*')
_TAGS_ONLY = re.compile(r'^(?:\W*주\s?\d{0,2}\s?\))+\W*$|^\W*주\s?\d{1,2}\W*$')
_TAG_NO = re.compile(r'주\s?(\d{0,2})\s?\)|^\W*주\s?(\d{1,2})\W*$')


def _footnotes(text: str) -> list:
    """표 밑의 '주1) … 주2) …' → [[번호, 글]]. 번호 없는 글은 번호가 None"""
    t = _FORM_NOTE.sub('\n', text)
    t = re.sub(r'(?<=[다임음함됨짐요]\.)\s*(?=[(\[]?주\s?\d{0,2}\s?\)|※)|(?<=[다임음함됨짐])(?=주\s?\d{1,2}\s?\))|(?<=\S)\s*(?=※)', '\n', t)
    out = []
    for ln in t.split('\n'):
        m = _TAGGED.match(ln)
        if m and ln[m.end():].strip():
            out.append([m.group(1), ln[m.end():].strip()])
        elif out and out[-1][0] is not None and ln.strip() and not re.match(r'^\s*[※*]', ln):
            out[-1][1] += '\n' + ln.strip()
        elif re.search(r'[가-힣]{2}', ln):
            out.append([None, re.sub(r'^[※*\s-]+', '', ln).strip()])
    return out


def _pin(d: Doc, g: Grid, most: int = 90):
    """칸에 '주1)'만 적고 설명은 표 밑에 둔 것 — 한 칸만 가리키는 짧은 설명은 그 칸으로 옮기고, 나머지는 표시만 지운다(설명은 표 밑에 그대로 적힌다)."""
    cells = {}
    for r in g.rows:
        for k, c in enumerate(r):
            if k and c and _TAGS_ONLY.match(c):
                for no in [m[1] or m[2] or '' for m in _TAG_NO.finditer(c)]:
                    cells.setdefault(no, []).append((r, k))
    if not cells:
        return
    texts = _below(d, g)
    after = d.nodes[d.nodes.index(g) + len(texts) + 1:][:1]
    table = bool(after) and isinstance(after[0], Grid)      # '주1) … 거래내역' 바로 밑에 표가 이어지면 그대로 둔다
    notes = {no: (n, t) for n in texts if not n.used for no, t in _footnotes(n.text) if no is not None}
    for no, spots in cells.items():
        n, t = notes.get(no, (None, ''))
        move = bool(t) and len(spots) == 1 and not table and len(t) <= most and '\n' not in t and len(_TAG_NO.findall(spots[0][0][spots[0][1]])) == 1
        for r, k in spots:
            r[k] = t if move else ''
        if move:
            rest_ = [x if q is None else f'주{q}) {x}' for q, x in _footnotes(n.text) if (q, x) != (no, t)]
            n.text, n.used = '\n'.join(rest_), not rest_


def _below(d: Doc, g: Grid) -> list:
    """표 바로 밑의 글(다음 표·소제목 앞까지)"""
    out = []
    for n in d.nodes[d.nodes.index(g) + 1:]:
        if not isinstance(n, Text) or n.level:
            break
        out.append(n)
    return out


def _trades(rows: list, person: bool, out: Out, notes=()):
    """세부 변동내역 — 같은 사람·방법·증권끼리 합쳐 한 줄(기간·합계 주수·평균 단가). notes = 표 밑에 회사가 적은 설명"""
    groups, told = {}, {}
    for no, t in notes:
        if no is not None:
            told.setdefault(no, []).append(t)
    for r in rows:
        way, name = _cell(r, r'취득/처분방법|취득방법|보고사유'), re.sub(r'\s+', ' ', _cell(r, r'^성명'))
        qty = num(_cell(r, r'증감'))
        if qty is None or re.sub(r'\s+', '', way or name) == '합계' or re.sub(r'\s+', '', _cell(r, r'변동일')) == '합계':
            continue
        kind = re.sub(r'\s+', '', _cell(r, r'(?:증권|주식)등의종류'))
        way = re.sub(r'\s*\([+\-]\)\s*$', '', way)
        way = re.sub(r'주식매수선택권\s*(?=행사|부여)', '주식매수선택권 ', way)
        nums = [num(x) for x in re.findall(r'\d[\d,]*(?:\.\d+)?', _cell(r, r'단가'))]
        if len(nums) > 1 and nums[0] == abs(qty):
            nums = nums[1:]                      # '주식 수 단가' 두 숫자를 함께 적은 칸
        own = re.search(r'\(\s*(\d[\d,.]*)\s*\)', _cell(r, r'단가'))     # ( ) 안은 신주인수권 같은 증권 자체의 단가
        g = groups.setdefault((name if person else '', way, kind, qty > 0), [0, 0, 0, [], [], own and own.group(1), []])
        memo = re.sub(r'\s+', ' ', _cell(r, r'비고')).strip()
        if _TAGS_ONLY.match(memo) or memo.endswith('/주)'):      # '주1), 주2)' — 가리키는 설명을 이 줄에 붙인다
            for no in [m[1] or m[2] or '' for m in _TAG_NO.finditer(memo)]:
                if no in told and no not in g[6]:
                    g[6].append(no)
            memo = '' if _TAGS_ONLY.match(memo) else memo[:-len('/주)')]
        if memo and memo not in g[4] and re.sub(r'\W+', '', memo) not in re.sub(r'\W+', '', way):   # '장내매수' 뒤의 '장내매수'만 뺀다
            g[4].append(memo)
        g[0] += qty
        g[3].append(dates(_cell(r, r'변동일')))
        if nums and nums[0]:
            g[1] += abs(qty) * nums[0]
            g[2] += abs(qty)
    if not groups:
        return
    out.head('변동 내역')
    used = [no for g in groups.values() for no in g[6]]
    many = {no for no in used if used.count(no) > 1}      # 여러 줄이 함께 가리키는 설명은 표시를 남기고 맨 아래에 한 번만
    for (name, way, kind, _), (qty, amount, priced, days, memos, own, nos) in groups.items():
        memos += [f'주{no}'.strip() for no in nos if no in many and len(groups) > used.count(no)]
        ds = sorted(x for x in set(days) if x)
        when = ds[0] if len(ds) == 1 else f'{ds[0]} ~ {ds[-1]}' if ds else ''
        kind = '' if kind == '기타' or re.search(r'의결권있는|보통주', kind) else re.sub(r'이표시된것|표시된것', '', kind)
        price = amount / priced if priced else 0
        price = '' if not price else f", {'1주당' if len(days) == 1 else '평균'} {_plain(round(price, 3) if price < 1000 and len(days) == 1 else round(price))}원"
        if own and len(days) == 1:
            price += f', 증권 단가 {own}원'
        short = len(', '.join(memos)) < 40
        extra = f" ({', '.join(memos)})" if memos and short else ''
        out.bullet(' '.join(dict.fromkeys(x for x in (when, name, way, kind) if x)) + f' {_mark_of(qty)}{_signed(qty, "주")}{price}{extra}')
        for memo in [] if short else memos:
            out.bullet(memo, 1)
        for t in [t for no in nos if no not in many for t in told[no]]:
            for d, x in paragraphs(t):
                out.bullet(x, 1)
    for no, t in notes:
        if no is None or no in many or no not in used:
            tag = f'주{no}) ' if no in many and len(groups) > used.count(no) else ''
            for i, (d, x) in enumerate(paragraphs(t)):
                out.bullet((tag if not i else '') + x, 0 if not i else 1)
    out.gap()


def _trade_notes(d: Doc) -> list:
    return [x for n in _below(d, d.last) if not n.used for x in _footnotes(n.text)]


def _similar(a: str, b: str) -> bool:
    a, b = (re.sub(r'\W+', '', x) for x in (a, b))
    return not a or a in b or b in a


@layout('주주명부폐쇄기간또는기준일설정')
def record_date(d: Doc, o: Out):
    o.kv('기준일', d.val(r'기준일$'))
    o.kv('설정 사유', d.val(r'^설정사유$'))
    o.kv('명의개서 정지', period(d.raw(r'정지기간>?시작일$|폐쇄기간>?시작일$'), d.raw(r'정지기간>?종료일$|폐쇄기간>?종료일$')))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))


@layout('배당을위한주주명부폐쇄')
def dividend_record_date(d: Doc, o: Out):
    _subsidiary(d, o)
    o.kv('배당 기준일', d.val(r'기준일$'))
    o.kv('목적', d.val(r'목적$'))
    o.kv('명의개서 정지', period(d.raw(r'시작일$'), d.raw(r'종료일$')))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))


@layout('권리락')
def ex_rights(d: Doc, o: Out):
    rows = d.grid(r'기준가', r'권리락')
    for r in rows:
        if len(rows) > 1 or re.search(r'우', _cell(r, r'주권종류')):
            o.kv('종목', ' '.join(x for x in (_cell(r, r'^회사명|^종목'), _cell(r, r'주권종류')) if x))
        o.kv('기준가', fmt(_cell(r, r'기준가'), '원', '기준가액면가'))
        o.kv('권리락 실시일', dates(_cell(r, r'실시일')))
        o.kv('사유', _cell(r, r'사유'))


def _board_day(d: Doc) -> str:
    """'3. 이사회 의결일 / 2026.12.21 / 독립이사 참석여부' — 날짜가 값이 아니라 이름 칸에 들어 있는 서식도 있다"""
    day = d.val(r'^이사회의결일$')
    if num(day.replace('-', '')) is None:
        day = next((dates(n.path[1]) for n in d.nodes if isinstance(n, Item) and len(n.path) > 1 and '이사회의결일' in re.sub(r'\s+', '', n.path[0]) and re.search(r'\d{4}', n.path[1])), day)
    d.drop(r'^이사회의결일')
    return day


def _one_note(d: Doc):
    """거래 상대마다 되풀이한 '기타' 안내를 첫 항목에 모은다 — 분기 수만 다른 같은 말은 긴 쪽 하나만"""
    found = [f for f in d.fields if not f.used and not f.blank and f.key == '기타']
    keep = {}
    for f in found:
        for ln in re.split(r'\n(?=\s*(?:\d{1,2}\s*[.)]|[-·※*]))', f.value):
            key = re.sub(r'\d/4\s*분기|및|\W+|^\s*\d{1,2}\s*[.)]', '', ln)
            keep[key] = max(keep.get(key, ''), ln, key=len)
        f.item.used = f is not found[0]
    if len(found) > 1:
        found[0].value = found[0].item.value = '\n'.join(keep.values())


def _yearly_trades(d: Doc, o: Out) -> bool:
    """한 해치를 분기별로 한꺼번에 알리는 공시(일괄공시) — 거래 상대마다 한 해 합계, 분기별 금액, 계약별 금액"""
    blocks = []
    for n in d.nodes:
        if isinstance(n, Item) and re.search(r'거래\s*상대방', n.path[-1] if n.path else ''):
            blocks.append([n.value.strip(), None, None])
            n.used = True
        elif isinstance(n, Grid) and blocks:
            head = [re.sub(r'\s+', '', h) for h in n.head]
            k = 1 if '년도' in head and any(h.startswith('합계액') for h in head) else 2 if '거래기간' in head and any(h.endswith('계약명') for h in head) else 0
            if k and not blocks[-1][k]:
                blocks[-1][k], n.used = [dict(zip(head, r)) for r in n.rows], True
    if not any(b[1] for b in blocks):
        return False
    d.hide(r'^\W*일괄공시\W*$')
    money, total = lambda v: won(v * _SCALE.get(d.unit, 1)), lambda rs, p: sum(num(_cell(r, p)) or 0 for r in rs)
    span = [f"{_cell(r, r'^년도').strip(' 년')}년 {re.sub(r'/4', '', _cell(r, r'^거래기간')).replace(' ', '')}" for b in blocks if b[1] for r in b[1]]
    o.kv('거래 기간', span[0] + (f' ~ {span[-1]}' if span[-1] != span[0] else ''))
    o.kv('이사회 의결일', _board_day(d))
    for who, sums, deals in blocks:
        if not sums:
            continue
        sell, buy, pct = total(sums, r'^매출액\(B\)'), total(sums, r'^매입액'), sum(num(_cell(r, r'^매출액대비').strip(' %')) or 0 for r in sums)
        o.head(who, f'{money(sell + buy)} (매출 {money(sell)}, 매입 {money(buy)})' + (f', 매출액 대비 {pct:.2f}%' if pct else ''))
        for r in sums:
            a, b = num(_cell(r, r'^매출액\(B\)')) or 0, num(_cell(r, r'^매입액')) or 0
            o.bullet(f"{re.sub(r'/4| ', '', _cell(r, r'^거래기간'))} {money(a + b)} (매출 {money(a)}, 매입 {money(b)})")
        for side in ('매출', '매입'):
            got = {}
            for r in deals or []:
                v = num(_cell(r, rf'{side}거래금액$'))
                if v:
                    g = got.setdefault(re.sub(r'\s+', ' ', _cell(r, r'계약명$') or _cell(r, rf'{side}거래대상$')), [0, []])
                    g[0] += v
                    g[1] += [x for x in (re.sub(r'\s+', ' ', _cell(r, rf'{side}{k}$')) for k in ('거래대상', '거래목적', '거래조건', '계약체결방식')) if x and x not in g[1]]
            if got:
                o.bullet(f'{side} 내역')
                for name, (v, more) in sorted(got.items(), key=lambda x: -x[1][0]):
                    o.bullet(f'{name} {money(v)}' + (f" ({', '.join(more)})" if more else ''), 1)
        o.gap()
    for i, n in enumerate(d.nodes):             # '6. 계약체결방식 유형별 일괄공시' — 같은 거래를 방식별로 다시 적은 표
        if isinstance(n, Text) and re.search(r'계약체결방식\s*유형별', n.text):
            for m in d.nodes[i:]:
                if m is not n and (isinstance(m, Text) and (m.level or _UNIT_LINE.match(m.text)) or isinstance(m, Item) and re.match(r'^\s*7\s*\.', m.path[0] if m.path else '')):
                    break
                m.used = True
    d.drop(r'이사회의결일')
    return True


@layout('상품ㆍ용역거래')
def group_trade(d: Doc, o: Out):
    """대규모기업집단 — 총수 일가가 지분을 가진 계열회사와의 거래(분기 단위)"""
    d.drop(r'^공시일자|해당회사의직전사업연도매출액|참석')
    o.kv('기업집단', d.val(r'^기업집단명$'))
    d.drop(r'^기업집단명$')                       # 거래 상대마다 서식을 되풀이한 공시
    _one_note(d)
    if _yearly_trades(d, o):
        return
    o.kv('거래 기간', d.val(r'^거래기간$'))
    money = lambda v: fmt(v, d.unit, '거래금액')

    def amount(r):
        buy, sell = (_cell(r, p) for p in (r'매입액', r'매출액\(B\)'))
        parts = ', '.join(x for x in (buy and f'매입 {money(buy)}', sell and f'매출 {money(sell)}') if x)
        pct = _cell(r, r'매출액대비').strip(' %')
        return money(_cell(r, r'합계액')) + (f' ({parts})' if parts else '') + (f', 매출액 대비 {pct}%' if pct else '')

    def deals(rows):
        for r in rows:
            name = re.sub(r'\s+', ' ', _cell(r, r'계약명'))
            for side in ('매입', '매출'):
                got = {k: re.sub(r'\s+', ' ', _cell(r, rf'{side}{k}$')) for k in ('거래대상', '거래목적', '거래조건', '거래금액', '계약체결방식')}
                if got['거래금액']:
                    more = ', '.join(dict.fromkeys(got[k] for k in ('거래대상', '거래목적', '거래조건', '계약체결방식') if got[k]))
                    o.bullet(f"{side} {name} {money(got['거래금액'])}" + (f' ({more})' if more else ''))

    sections = []                                # [(거래 상대 줄, 거래 내역 줄)] — 상대마다 서식을 되풀이한 공시는 여럿
    while True:
        rows = [r for r in d.grid(r'거래상대방', r'합계액') if _cell(r, r'거래상대방')]
        if not rows:
            break
        sections.append((rows, d.grid(r'계약명', r'거래대상', r'거래금액')))
    who = lambda r: re.sub(r'\s+', ' ', _cell(r, r'거래상대방'))
    if len(sections) > 1:
        o.kv('이사회 의결일', _board_day(d))
        d.drop(r'^거래기간$')
        for rows, got in sections:
            for r in rows:
                o.head(who(r), amount(r))
            deals(got)
            o.gap()
        return
    for r in sections[0][0] if sections else []:
        o.kv('거래 상대', who(r))
        o.kv('거래금액', amount(r))
    o.kv('이사회 의결일', _board_day(d))
    rows = sections[0][1] if sections else d.grid(r'계약명', r'거래대상', r'거래금액')
    if rows:
        o.head('거래 내역')
        deals(rows)
        o.gap()


@layout('약관에의한금융거래')
def group_finance(d: Doc, o: Out):
    d.drop(r'^공시일자')
    o.kv('기업집단', d.val(r'^기업집단명$'))
    o.kv('거래 기간', d.val(r'^거래기간$'))
    rows = d.grid(r'거래상대방', r'운용자금', r'조달자금')
    o.kv('거래 상대', ', '.join(dict.fromkeys(_cell(r, r'거래상대방') for r in rows if not re.match(r'^[총소합]\s*계$', _cell(r, r'거래상대방')))))
    o.head('거래 내역')
    deals = [r for r in rows if not re.match(r'^[총소합]\s*계', _cell(r, r'거래목적물'))]
    for r in deals + ([r for r in rows if re.match(r'^총\s*계', _cell(r, r'거래목적물')) and num(_cell(r, r'운용자금') or _cell(r, r'조달자금')) is not None] if len(deals) > 1 else []):
        name = re.sub(r'\s+', ' ', ' '.join(dict.fromkeys(x for x in (_cell(r, r'거래목적물'), _cell(r, r'상품명')) if x)))
        money = ', '.join(f'{k} {fmt(_cell(r, p), d.unit)}' for k, p in (('운용', r'운용자금'), ('조달', r'조달자금')) if _cell(r, p))
        more = ', '.join(x for x in (_cell(r, r'이자율'), _cell(r, r'거래조건기타')) if x)
        o.bullet(('합계' if re.match(r'^총\s*계', name) else name) + f' {money}' + (f' ({more})' if more else ''))
    o.gap()


def fair_trade(d: Doc, o: Out):
    """공정위 서식(특수관계인과의 거래) — 상대와 관계를 한 줄로, 나머지는 원문 순서대로"""
    d.drop(r'^공시일자')
    for pat, label in ((r'^거래상대방$', '거래 상대'), (r'^수증자$', '증여받는 곳'), (r'^보험회사명$', '보험회사')):
        who = d.val(pat)
        if who:
            rel = d.val(r'^회사와의관계$')
            o.kv(label, who + (f' ({rel})' if rel else ''))
    group, before = d.val(r'^기업집단명$'), d.val(r'^관련공시일$')
    rest(d, o)
    o.gap()
    o.kv('기업집단', group)
    o.kv('이전 공시', before)


@layout('기타시장안내', '투자유의안내')
def market_notice(d: Doc, o: Out):
    """거래소 안내문 — 제목이 공시명과 같으면 빼고 내용만"""
    named = re.search(r'\((.+)\)\s*$', d.report_nm.strip())
    named = re.sub(r'\W+', '', named.group(1)) if named else '없음'
    title = d.val(r'^제목$')
    for n in d.nodes:
        if isinstance(n, Text) and not n.used and not n.level:
            m = re.match(r'^\s*제\s*목\s*[:：]\s*(.+)', n.text)
            if m:
                title, n.text = m.group(1).strip(), n.text[m.end():].strip()
                n.used = not n.text
    body = d.take(r'^내용$')
    _verdict(title, body.value if body else '\n'.join(n.text for n in d.nodes if isinstance(n, Text) and not n.used and not n.level), d, o)
    if title and named not in re.sub(r'\W+', '', title):
        o.kv('제목', title)
        o.gap()
    for depth, t in paragraphs(body.value) if body else ():
        o.bullet(t, depth)


def _verdict(title: str, body: str, d: Doc, o: Out):
    """상장폐지·실질심사 안내의 결론을 맨 위 한 줄로 — 판정은 옛 글과 같은 함수(dart_parsers_status._mkt_verdict)를 쓴다"""
    from dart_doc import _BR
    from dart_parsers_status import _mkt_verdict
    nm = re.sub(r'^\[[^\]]+\]', '', d.report_nm)
    found = [re.sub(r'^[^\w가-힣]+', '', x) for x in _mkt_verdict(f'{title} {nm}', re.sub(r'\s*\n\s*', _BR, body or ''))]
    results = []
    for x in found:
        name, _, told = x.partition(': ') if re.match(r'^(?:결과|정리매매|이의신청 기한): ', x) else ('결과', '', x)
        if '개선기간 종료' in told and re.search(r'이내[^.]{0,60}제출하여야', body):      # 괄호 안의 날짜는 심의일이 아니라 서류를 낼 기한
            told = re.sub(r'\(~([\d-]+)\)', r'(서류 제출 기한 \1)', told)
        told = re.sub(r'\(~([\d-]+)\)', r'(\1까지)', re.sub(r'\s*—\s*', ', ', told))
        results += [(name, told)] if name != '결과' or not any(n == name for n, _ in results) else []
        if (name, told) not in results:          # '정리매매 보류' 말고도 '실질심사 사유 추가 발생'
            results[0] = (name, f'{results[0][1]} / {told}')
    for name, told in results:
        o.kv(name, period(*[y.strip() for y in told.split('~')]) if name != '결과' and '~' in told else told)
    if found:
        o.gap()


def _stake(n, pct) -> str:
    n, pct = num(n), (pct or '').strip()
    return '' if n is None else f'{_plain(n)}주' + (f' ({pct}%)' if pct and not is_blank(pct) else '')


def _stake_table(d: Doc, o: Out):
    """[세부변경내역] — 사람마다 전 → 후"""
    rows = d.grid(r'변경전주식수', r'변경후주식수')
    if not rows:
        return
    o.head('사람별 지분 변화')
    for r in rows:
        name, rel, memo = _cell(r, r'^성명'), re.sub(r'^변경(전|후)(?=최대)', r'변경 \1 ', re.sub(r'(?<=변경)\s+(?=[전후])|(?<=변경[전후])\s+', '', _cell(r, r'^관계'))), _cell(r, r'비고')
        a, b = (_stake(_cell(r, rf'{w}주식수'), _cell(r, rf'{w}지분율')) or '없음' for w in ('변경전', '변경후'))
        (n, p), (m, q) = (x.rstrip(')').split(' (') if ' (' in x else (x, '') for x in (a, b))
        move = f'{a} 그대로' if a == b else f'{n} 그대로 ({p} → {q})' if n == m and p and q else f'{a} → {b}'
        o.bullet(f'{name}' + (f' ({rel})' if rel else '') + f' {move}' + (f', {_flat(memo)}' if memo else ''))
    o.gap()


@layout('최대주주변경을수반하는주식양수도')
def owner_sale(d: Doc, o: Out):
    sides = []
    for who in ('양도인', '양수인'):
        name = d.raw(rf'^계약당사자>{who}$').replace('\n', ' ')
        rel = d.val(r'^계약당사자>회사와의관계$')
        sides.append((who, name + (f' ({rel})' if rel else '')))
    for who, text in sides:
        o.kv(who, text)
    n, per, total = (d.val(rf'^계약내역>{k}$') for k in ('양수도주식수', '1주당가액', '양수도대금'))
    o.kv('양수도 주식', n + (f" ({', '.join(x for x in (per and f'1주당 {per}', total and f'총 {total}') if x)})" if per or total else ''))
    new = d.val(r'^변경예정최대주주$')
    due, m, pct = d.val(r'변경예정일자$'), d.val(r'예정소유주식수$'), d.val(r'예정소유비율$')
    o.kv('새 최대주주', ', '.join(x for x in (new, m and m + (f' ({pct})' if pct else ''), due and f'{due} 변경 예정') if x))
    o.kv('계약일', d.val(r'^계약일자$'))
    o.prose('대금 지급과 조건', d.raw(r'지급일정및지급조건'))
    note = d.take(r'^기타투자판단')
    if note:
        o.prose('참고사항', note.value)
    _stake_table(d, o)
    _buyer_firm(d, o)


def _buyer_firm(d: Doc, o: Out):
    """'[변경예정 최대주주(법인인 경우)에 관한 사항]' — 어떤 회사인지 이름 하나 아래에 모은다"""
    name = d.raw(r'^법인명$').replace('\n', ' ')
    if not name:
        return
    biz, since, land = (d.raw(p).replace('\n', ' ') for p in (r'^주요사업내용$', r'^설립연월일?$', r'^국적$'))
    own, pct, boss = d.val(r'^법인의최대주주명$|^최대주주명$'), d.val(r'보유지분율$'), d.val(r'^법인의대표이사$')
    more = [biz, f'{dates(since)} 설립' if since else '', '' if land in ('대한민국', '한국') else land]
    o.head('새 최대주주 회사', name + (f" ({', '.join(x for x in more if x)})" if any(more) else ''))
    if own:
        o.bullet(f'최대주주 {own}' + (f' ({pct})' if pct else ''))
    if boss:
        o.bullet(f'대표이사 {boss}')
    run = [f for f in d.fields if not f.used and _FIN.match(re.sub(r'^.*>', '', f.key))]
    year, text = _finance_text(run) if run else ('', '')
    if text:
        o.bullet((f'{year} ' if year else '') + text)
    rel = d.raw(r'변경예정최대주주\S*관계등?$').strip(' -·\n')
    if rel and not _NEGATIVE.match(rel):
        o.bullet(f'회사와의 관계: {_flat(rel)}')
    d.hide(r'변경\s*예정\s*최대주주.*관한\s*사항|주요\s*재무\s*사항')
    o.gap()


@layout('최대주주변경을수반하는주식담보제공계약체결')
def owner_pledge(d: Doc, o: Out):
    o.kv('담보 제공자', d.raw(r'명칭\(').replace('\n', ' '))
    now = _stake(d.raw(r'공시일현재>소유주식수$'), d.raw(r'공시일현재>지분율$'))
    left = _stake(d.raw(r'전부실행시>소유주식수$'), d.raw(r'전부실행시>지분율$'))
    o.kv('보유 지분', now + (f' → 담보권을 모두 실행하면 {left}' if left else ''))
    n, total = d.val(r'담보제공계약건수$'), d.val(r'담보제공주식총수$')
    o.kv('담보 주식', total + (f' (계약 {n})' if n else ''))
    debt, sec = d.val(r'^채무\(차입\)금액총액$'), d.val(r'^담보설정금액총액$')
    o.kv('담보 설정 금액', sec + (f' (채무 {debt})' if debt else ''))
    o.kv('이번 계약일', d.val(r'^담보권설정계약체결일'))
    note = d.take(r'^기타투자판단')
    if note:
        o.prose('참고사항', note.value)
    _pledges(d, o, '담보 계약')


def _pledges(d: Doc, o: Out, title: str):
    """개별 담보계약 — 한 줄에 하나씩, 담보권 실행 조건은 같은 조건끼리"""
    rows = [r for r in d.grid(r'채권자', r'담보설정금액', r'담보제공주식수') if _cell(r, r'채권자')]
    if rows:
        o.head(title)
        for r in rows:
            term = period(_cell(r, r'기간시작일'), _cell(r, r'기간종료일'))
            more = ', '.join(x for x in (_cell(r, r'차입목적'), _cell(r, r'담보권종류'), term) if x)
            debtor = _cell(r, r'^채무자')
            o.bullet(f"{_cell(r, r'채권자')} {fmt(_cell(r, r'담보제공주식수'), '주')}, 설정 금액 {fmt(_cell(r, r'담보설정금액'), '원')}"
                     + (f', 채무자 {debtor}' if debtor else '') + (f' ({more})' if more else ''))
        o.gap()
    terms = {}
    for r in d.grid(r'^순번$', r'담보권실행조건'):
        terms.setdefault(re.sub(r'\s+', ' ', _cell(r, r'담보권실행조건')), []).append(_cell(r, r'^순번$'))
    if terms:
        o.head('담보권을 실행하는 조건')
        for text, no in terms.items():
            for _, t in paragraphs(text):
                o.bullet(t)
        o.gap()


@layout('최대주주변경을수반하는주식담보제공계약해제')
def owner_pledge_end(d: Doc, o: Out):
    o.kv('담보 제공자', d.val(r'계약당사자>담보제공자$'))
    o.kv('해소 사유', d.raw(r'해소사유$').replace('\n', ' '))
    n, amt, cnt = d.val(r'해소된담보제공주식수$'), d.val(r'해소된담보설정금액$'), d.val(r'해소된계약건수$')
    o.kv('해소된 담보', n + (f" ({', '.join(x for x in (amt and f'설정 금액 {amt}', cnt and f'계약 {cnt}') if x)})" if amt or cnt else ''))
    o.kv('해소일', d.val(r'담보계약해소일$'))
    o.kv('채권자', d.val(r'계약당사자>채권자'))
    o.kv('채무자', d.val(r'채무자$'))
    who = d.raw(r'명칭\(').replace('\n', ' ')
    o.kv('보유 지분', f"{who} {_stake(d.raw(r'^소유주식수$|>소유주식수$'), d.raw(r'^지분율$|>지분율$'))}".strip())
    rows = d.grid(r'해소전', r'해소후')
    if rows:
        o.head('해소 전후')
        for r in rows:
            name, u = split_label(_cell(r, r'^구분$'))
            a, b = (fmt(_cell(r, p) or '0', u, name) for p in (r'해소전', r'해소후'))
            o.bullet(f'{name} {a} → {b}')
        o.gap()
    note = d.take(r'^기타투자판단')
    if note:
        o.prose('참고사항', note.value)
    _pledges(d, o, '남은 담보 계약')


@layout('최대주주변경', '최대주주인명목회사')
def owner_change(d: Doc, o: Out):
    who = lambda w: d.raw(rf'{w}>최대주주등$').replace('\n', ' ')
    a, b = who('변경전'), who('변경후')
    o.kv('최대주주', f'{a} → {b}' if a and b else a or b)
    for w, label in (('변경전', '변경 전 지분'), ('변경후', '변경 후 지분')):
        o.kv(label, _stake(d.raw(rf'{w}>소유주식수$'), d.raw(rf'{w}>소유비율$')))
    o.prose('변경 사유', d.raw(r'^변경사유$'))
    for pat, text in ((r'실권주인수로인한변경여부$', '실권주 인수로 변경'), (r'의무보유여부$', '양수도 주식 의무보유 대상')):
        if _yes(d, pat):
            o.bullet(text)
    o.kv('지분 인수 목적', d.raw(r'^지분인수목적$').replace('\n', ' '))
    own, loan = d.val(r'조달방법>자기자금$'), d.val(r'조달방법>차입금$')
    lender, term, sec = d.val(r'조달방법>차입처$'), d.val(r'조달방법>차입기간$'), d.val(r'조달방법>담보내역$')
    term = '' if is_blank(re.sub(r'[~\s]', '', term)) else term
    o.kv('인수 자금', ', '.join(x for x in (own and f'자기자금 {own}', loan and f'차입금 {loan}', lender and f'차입처 {lender}',
                                        term and f'차입기간 {term}', sec and f'담보 {sec}') if x))
    o.kv('임원 선임·해임 계획', d.val(r'임원선·해임계획$'))
    day, seen = d.val(r'^변경일자$'), d.val(r'^변경확인일자$')
    o.kv('변경일', day + (f' (확인 {seen})' if seen and seen != day else ''))
    note = d.take(r'^기타투자판단')
    if note:
        o.prose('참고사항', note.value)
    _stake_table(d, o)


# ── 거래 상대·채무자·새 최대주주 ─────────────────────────
_PARTY = re.compile(r'^\W*1\s*\.\s*(?:인적\s*사항|(?:법인|조합|개인|명목회사)의\s*기본\s*정보)\W*$')
_PARTY_HEADS = re.compile(r'기본사항|현황|경력|이력|재무사항|관계\W*$|거래내역|^\W*단위')


def _parties(doc: Doc) -> list:
    """'[상대방에 관한 사항]' 같은 구역 — 기본사항, 최대주주와 대표이사, 재무, 관계, 최근 3년 거래로 흩어진 표를
    이름 하나 아래 짧은 줄로 모은다(본문 끝에 적을 줄을 돌려준다). 모르는 항목은 손대지 않고 rest()에 맡긴다."""
    out, nodes, field = Out(), doc.nodes, {id(f.item): f for f in doc.fields}
    wall = lambda n: isinstance(n, Text) and (re.match(r'^\s*[\[【]', n.text) or _PARTY.match(n.text))
    for i, h in enumerate(nodes):
        if h.used or not isinstance(h, Text) or not _PARTY.match(h.text):
            continue
        top = next((n for n in reversed(nodes[max(0, i - 3):i]) if isinstance(n, Text) and re.match(r'^\s*[\[【]', n.text)), None)
        name = re.sub(r'\s+|에\s*관한\s*사항.*', '', top.text.strip('[]【】 ')) if top else '상대방'
        label = '새 최대주주' if name.startswith('변경후최대주주') else name
        h.used = True
        if top:
            top.used = True
        end = next((k for k in range(i + 1, len(nodes)) if wall(nodes[k])), len(nodes))
        who = abroad = work = rel = ''
        person, people, money, ties, deals, jobs, more = False, [], [], [], [], [], []
        for n in nodes[i + 1:end]:
            if n.used or n.blank:
                continue
            if isinstance(n, Text):
                n.used = bool(n.level and _PARTY_HEADS.search(re.sub(r'\s+', '', n.text)))
            elif isinstance(n, Item):
                f = field.get(id(n))
                if not f:
                    continue
                n.used = True
                leaf, v = (re.sub(r'\s+', '', x) for x in (f.sub[-1] if f.sub else f.top, n.value))
                v = re.sub(r'\s*\n\s*', ', ', n.value.strip())
                role = next((r for r in ('대표조합원', '업무집행조합원', '최다출자자') if r in f.key.split('>')), '')
                if _FIN.match(leaf):
                    money.append(f)
                elif leaf.startswith(('직업', '주요사업내용')):
                    work = v
                elif leaf.endswith('관계'):
                    rel = v
                elif role and leaf == '성명':
                    people.append([role, v, ''])
                elif leaf == '출자지분':
                    if people and not people[-1][2]:
                        people[-1][2] = f'({f.text()})'
                elif leaf in ('명칭', '성명', '법인명'):
                    who = v
                elif leaf == '국적':
                    abroad = v
                elif not _NEGATIVE.match(v):
                    more.append(f'{f.name} {f.text()}')
            else:
                head = [re.sub(r'\s+', '', x) for x in n.head]
                rows = [dict(zip(head, r)) for r in n.rows]
                n.used = True
                if '국적' in head:
                    who, abroad = who or _cell(rows[0], r'^(?:성명|법인명|명칭)'), _cell(rows[0], r'^국적')
                    person = bool(re.match(r'^\W*(?:19|20)?\d\d[.\-/년\s]*\d{1,2}[.\-/월\s]*\d{1,2}\W*일?\W*$', _cell(rows[0], r'생년월일')))
                elif '직위' in head and '입사연월일' in head:
                    for r in rows:
                        if _cell(r, r'^회사명') or _cell(r, r'^직위'):
                            place = _cell(r, r'^상장여부')
                            gone = _cell(r, r'^상장폐지일')
                            place = ', '.join(x for x in ('' if place == '비상장' else re.sub(r'^상장\((.+)\)$', r'\1', place), gone and f'상장폐지 {dates(gone)}', _cell(r, r'^비고')) if x)
                            jobs.append(f"{_cell(r, r'^성명')} {_cell(r, r'^회사명')}" + (f' ({place})' if place else '') + f" {_cell(r, r'^직위')}".rstrip()
                                        + f", {dates(_cell(r, r'^입사'))} ~ {dates(_cell(r, r'^퇴사'))}".rstrip(' ,~'  if not _cell(r, r'^입사') else ' '))
                elif any(h.startswith('최대주주에해당하는기간') for h in head):
                    for r in rows:
                        if _cell(r, r'^회사명'):
                            jobs.append(f"{_cell(r, r'^성명')} {_cell(r, r'^회사명')} 최대주주, " + period(_cell(r, r'기간시작일'), _cell(r, r'기간종료일')))
                elif head[:2] == ['구분', '성명'] and any('지분율' in h for h in head):
                    for r in rows:
                        cnt, pct = num(_cell(r, r'주식수')), num(_cell(r, r'지분율'))
                        stake = (f'{_plain(cnt)}주' if cnt else '') + (f" ({_cell(r, r'지분율')}%)" if pct else '')
                        if _cell(r, r'^성명'):
                            people.append([_cell(r, r'^구분'), _cell(r, r'^성명'), stake.strip()])
                elif len(head) == 3 and head[1] == '성명' and re.search(r'[와과]의관계$', head[2]):
                    for r in n.rows:
                        if not is_blank(r[1]) and not is_blank(r[2]) and not _NEGATIVE.match(r[2].strip()):
                            role = '' if is_blank(r[0]) else r[0].strip()
                            ties.append(f'{r[1].strip()} (회사 {role})' if role else r[1].strip())
                            ties[-1] += f'와의 관계 {r[2].strip()}' if role else f': {r[2].strip()}'
                elif head[0] == '구분' and len(head) == 2 and any(re.search(r'당해|전년', r[0]) for r in n.rows):
                    deals += [(r[0].strip(), r[1]) for r in n.rows if not is_blank(r[1]) and not _NEGATIVE.match(r[1].strip())]
                else:
                    n.used = False
        seen = {}                                # 한 사람이 맡은 여러 자리는 한 줄로 — '최대주주 겸 대표이사 유명훈'
        for role, name, stake in people:
            if is_blank(name) or is_blank(role):
                continue
            g = seen.setdefault(re.sub(r'\W+', '', name), [[], name, ''])
            if role not in g[0] and not any(r in ('최대주주', '최다출자자', '최대출자자') for r in g[0] if role in ('주요출자자', '최대주주', '최다출자자', '최대출자자')):
                g[0].append(role)
            g[2] = g[2] or stake
        who = re.sub(r'\s+', ' ', who)
        abroad = '' if abroad.strip() in ('', '-', '대한민국', '한국') else abroad.strip()
        lines = [f"{'직업' if person else '하는 일'} {work}"] if work else []
        lines += [f"{' 겸 '.join(roles)} {name} {stake}".strip() for roles, name, stake in seen.values()]
        year, text = _finance_text(money)
        if person and text:                      # 사람 이름을 적고 회사 재무까지 적은 구역(채무자가 회사와 최대주주 둘) — 누구의 숫자인지 밝힌다
            corp = '법인 채무자의 ' if label == '채무자' else '법인의 '
            lines = lines[:1] * bool(work) + [corp + t for t in lines[bool(work):]]
        lines += more + ([f'{corp if person else ""}재무{f" ({year})" if year else ""}: {text}'] if text else []) + ([f'회사와의 관계 {rel}'] if rel else []) + ties
        if not (lines or deals or jobs) or not (who or lines):
            continue
        out.head(label, who + (f' ({abroad})' if abroad else ''))
        for t in lines:
            out.bullet(t)
        for title, got in (('최근 3년 거래', [f'{k} {_one_line(v)}' for k, v in deals]), ('경력', jobs)):
            if len(got) == 1 and len(got[0]) < 90:
                out.bullet(f'{title}: {got[0]}')
            elif got:
                out.bullet(title)
                for t in got:
                    out.bullet(t, 1)
        out.gap()
    return out.lines


def _one_line(v: str) -> str:
    return dates(', '.join(t for _, t in paragraphs(v)) or v)


@layout('금전대여결정')
def lending(d: Doc, o: Out):
    _subsidiary(d, o)
    who, rel = d.raw(r'^(?:성명|대여상대|상대방)(?:\(|$)').replace('\n', ' '), d.val(r'회사와의관계\)?$')
    o.kv('빌리는 곳', who + (f' ({rel})' if rel else ''))
    own, pct = d.val(r'대여내역>자기자본$'), d.val(r'대여내역>자기자본대비$')
    o.kv('대여금액', d.val(r'대여내역>대여금액$') + (f' (자기자본 {own}의 {pct})' if own and pct else ''))
    o.kv('이율', d.val(r'대여내역>이율$'))
    o.kv('대여 기간', period(d.raw(r'대여기간>시작일$'), d.raw(r'대여기간>종료일$')))
    o.prose('대여 목적', d.raw(r'^금전대여목적$'))
    o.kv('대여 총잔액', d.val(r'^금전대여총잔액$'))
    day, made = d.val(r'대여내역>거래일자$'), d.val(r'^이사회결의일')
    o.kv('이사회 결의일', made)
    o.kv('거래일', '' if day == made else day)
    if _yes(d, r'제3자배정에의한신주취득여부$'):
        o.bullet('최근 6개월 안에 제3자배정으로 신주를 받은 곳')
    _balances(d, o, '채무자별 대여 잔액', r'^채무자$', r'잔액', years='상대 회사 재무')


@layout('대량보유상황보고서')
def block_holding(d: Doc, o: Out):
    who, rel = d.val(r'^보고자$'), d.val(r'발행회사와의관계$')
    o.kv('보고자', re.sub(r'\s+', ' ', who) + (f' ({rel})' if rel else ''))
    prev, now = _holding(d, o, '보유')
    aim = next((t for i, n in enumerate(d.nodes) if isinstance(n, Text) and n.level and '보유목적' in re.sub(r'\s+', '', n.text)
                for t in [x.text for x in d.nodes[i + 1:i + 3] if isinstance(x, Text) and not x.level]), '')
    aim = d.val(r'^보유목적$') or (aim if len(aim) < 40 else '')
    o.kv('보유 목적', aim)
    o.kv('기준일', now + (f' (직전 보고 {prev})' if prev else ''))
    reason = d.raw(r'^보고사유$')
    o.gap()
    o.prose('보고 사유', reason)
    for label, pat in (('변동 사유', r'^변동사유$'), ('변경 사유', r'^변경사유$')):
        t = d.raw(pat)
        if t and not any(_similar(p, reason) for _, p in paragraphs(t)[:1]):
            o.prose(label, t)
    rows = d.grid(r'변동일', r'취득/처분방법', r'증감')
    _trades(rows, True, o, _trade_notes(d) if rows else ())
    holders = [(re.sub(r'\s+', ' ', _cell(r, r'^성명')), num(_cell(r, r'합계주수')), _cell(r, r'합계비율'))
               for r in d.grid(r'^관계$', r'보유주식등의내역합계주수')]
    holders = [h for h in holders if h[0] and h[1]]
    if len(holders) > 1:
        o.head('보유자별 지분')
        for name, n, pct in sorted(holders, key=lambda h: -h[1]):
            o.bullet(f'{name} {_plain(n)}주 ({pct}%)')
        o.gap()
    for g in [n for n in d.nodes if isinstance(n, Grid) and not n.used and any(re.search('계약의종류|대출금액', re.sub(r'\s+', '', h)) for h in n.head)]:
        _pin(d, g, 300)
    notes = _contract_notes(d)
    _contracts(d, o, who, any(re.search(r'연번\s*\d', t) for t in notes))
    funds = d.grid(r'자기자금', r'차입금')
    if any(_cell(r, r'자기자금|차입금|기타') for r in funds):
        o.head('취득 자금')
        for r in funds:
            parts = [f'{k} {fmt(_cell(r, p), "원")}' for k, p in (('자기자금', r'자기자금'), ('차입금', r'차입금'), ('기타', r'^기타')) if _cell(r, p)]
            if parts:
                o.bullet(f"{re.sub(chr(10), ' ', _cell(r, r'^성명'))} {', '.join(parts)}")
        o.gap()
    if notes:
        o.gap()
        o.cuts.append((len(o.lines), '계약 주요 내용'))
        o.head('계약 주요 내용')
        for t in notes:
            ps = paragraphs(t)
            low = min((k for k, _ in ps[1:]), default=0)
            for j, (k, x) in enumerate(ps):
                o.bullet(x, k - low + 1 if j else 0)
    d.close()


_ROUTINE = re.compile(r'기재를?\s*생[략락]|최초\s*계약\s*체결일|해당\s*사항\s*없음|계약\s*없음\W*$|^\W*비율\s*=')      # 보고서 쓰는 법에 따른 말


def _contract_notes(d: Doc) -> list:
    """계약 표와 대출 표 바로 밑의 '주1) 주주간계약의 주요 내용 …' — 다음 소제목 앞까지"""
    out, known = [], '\n'.join(n.text for n in d.nodes if isinstance(n, Text))
    for i, g in enumerate(d.nodes):
        if isinstance(g, Grid) and any(re.search('계약의종류|대출금액', re.sub(r'\s+', '', h)) for h in g.head):
            for n in d.nodes[i + 1:]:
                if isinstance(n, Grid) or isinstance(n, Text) and n.level:
                    break
                t = n.text if isinstance(n, Text) else n.value if n.path and re.match(r'^\W*주\s*\d+\W*$', n.path[-1]) else ''
                if not re.match(r'^\W*\(\*\s*\d', t):      # '(*1) …'은 대출 줄에 붙여 적는다
                    out += [x.strip() for x in re.split(r'(?:^|\n)\s*(?:[(\[]?\s*주\s*\d+\s*[)\]]|주\s*\)|※|\*{1,3})\s*', _whole_names(_rejoin(t, known))) if x.strip() and not is_blank(x) and not _ROUTINE.search(x)]
    return list(dict.fromkeys(out))


def _stars(d: Doc) -> dict:
    """대출 표 밑의 '(*1) KEB하나은행, 한도대(60억원 미사용중 …)' → {'1': 글}"""
    out = {}
    for n in d.nodes[d.nodes.index(d.last) + 1:]:
        if isinstance(n, Grid) or isinstance(n, Text) and n.level:
            break
        for k, t in re.findall(r'\(\*\s*(\d{1,2})\)\s*(.+?)(?=\s*\(\*\s*\d{1,2}\)|\Z)', n.text if isinstance(n, Text) else '', re.S):
            out[k] = t
    return out


def _star_of(r: dict, stars: dict) -> str:
    """대출 표 '기타' 칸이 가리키는 주석 — '산업은행(*4)' → '(*4)'의 글"""
    m = re.search(r'\(\*\s*(\d{1,2})\)\s*$', _cell(r, r'^기타$'))
    return stars.get(m.group(1), '') if m else ''


def _contracts(d: Doc, o: Out, who: str, numbered: bool = False):
    """보유 주식에 걸린 계약 — 담보 대출은 대출 표(금액·이자율)와 한 줄로, 서로 맺은 계약은 당사자를 한 줄로"""
    known = '\n'.join(n.text for n in d.nodes if isinstance(n, Text))
    clean = lambda s: re.sub(r'^\W*주\s*\d*\s*\)*$|\s*,?\s*\(?주\s*\d+\s*\)?\)?(?=\s|,|$)', '', re.sub(r'\s+', ' ', _rejoin(s, known))).strip(' ,')
    same = lambda s: re.sub(r'\W+|주식회사|유한회사|\([주유]\)|㈜', '', s)
    rows, loans, joint = d.grid(r'계약의종류', r'계약상대방'), {}, {}
    lent = d.grid(r'대출금액', r'채무자')
    scale, stars = d.scale_of(d.last) if lent else 1, _stars(d) if lent else {}
    money = lambda r: (num(_cell(r, r'대출금액')) or 0) * scale
    for r in lent:
        if _cell(r, r'대출금액') or _star_of(r, stars):
            no = re.findall(r'(?<![\d-])\d+', _cell(r, r'^연번')) or ['']      # '12-1' → 12, '14, 15' → 14(15도 같은 대출)
            m = re.match(r'^(\d+)\s*[-~]\s*(\d+)$', _cell(r, r'^연번'))
            if m and int(m.group(1)) < int(m.group(2)) < int(m.group(1)) + 6 and int(m.group(1)) > 2:      # '14-15'
                no = [str(k) for k in range(int(m.group(1)), int(m.group(2)) + 1)]
            loans.setdefault(no[0], []).append(r)
            joint.update({k: no[0] for k in no[1:]})
    def terms(r, side=''):
        etc = clean(_star_of(r, stars) or _cell(r, r'^기타$'))
        if side and same(etc).startswith(same(side)):      # 상대방 이름을 되풀이한 칸
            etc = re.sub(rf'^{re.escape(side)}[\s,:]*', '', etc) if etc.startswith(side) else '' if same(etc) == same(side) else etc
        return [f'{k} {fmt(v, u, k)}'.strip() for k, v, u in (
            ('이자율', clean(_cell(r, r'이자율')), '%'), ('담보유지비율', _cell(r, r'담보유지비율'), '%'), ('', etc, '')) if v]

    deals, debts = {}, {}
    for at, r in enumerate(rows):
        full = clean(_cell(r, r'계약의종류'))
        kind = re.sub(r'^보유\s*주식\s*등?에?\s*관한\s*(?=\S)', '', full)
        if not kind:
            continue
        name, side, term, memo = (clean(_cell(r, p)) for p in (r'^성명', r'계약상대방', r'계약기간', r'비고'))
        term, memo, n = dates(term), '' if memo and memo[:2] in full else memo, num(_cell(r, r'주식등의수')) or 0
        side = '' if side in ('본인', who) or '공동' in kind else side
        no = (re.findall(r'\d+', _cell(r, r'^연번')) or [None])[0]
        if joint.get(no) in debts and same(debts[joint[no]][2]) == same(name):
            debts[joint[no]][3] += n
        elif no in loans:
            debts[no] = [at, f'(연번 {no}) {kind}' if numbered else kind, name, n, side, term, memo, loans.pop(no)]
        else:
            g = deals.setdefault((f'(연번 {no}) {kind}' if numbered and no else kind, term, side), [{}, memo, at])
            g[0][name] = g[0].get(name, 0) + n
    lines = []                                   # (원문의 차례, [줄…])
    for at, kind, name, n, side, term, memo, debt in debts.values():
        debtor = clean(_cell(debt[0], r'채무자'))
        more = [f'{name} {_plain(n)}주', side, term] + (terms(debt[0], side) if len(debt) == 1 else []) + \
            [f'채무자 {debtor}' if debtor and same(debtor) not in (same(name), same(side)) else '', memo]
        more = [x for i, x in enumerate(more) if x and not any(j != i and y and (same(x) == same(y) and j < i or len(same(x)) > 2 and i > 2 and same(x) != same(y) and same(x) in same(y)) for j, y in enumerate(more[3:], 3))]
        long, amounts = [x for x in more[3:] if len(x) > 30 and re.search(r'[다임함됨음]\.?$', x)], [money(x) for x in debt]
        lines.append((at, [f"{kind} {won(sum(amounts))}: {', '.join(x for x in more if x and x not in long)}"] + long
                      + [', '.join([won(v)] * bool(v) + terms(x, side)) for v, x in zip(amounts, debt) if len(debt) > 1]))
    circles = {}                                 # 갑의 상대방이 을·병, 을의 상대방이 갑·병 … — 같은 계약
    for (kind, term, side), (names, memo, at) in deals.items():
        others = [x for x in re.split(r'\s*[/,]\s*', side) if x]
        key = (kind, term, frozenset(same(x) for x in [*names, *others]) if others else side)
        c = circles.setdefault(key, [{}, {}, memo, at])
        c[0].update(names)
        c[1].update({same(x): x for x in others})
    for (kind, term, _), (names, others, memo, at) in circles.items():
        side = ', '.join(x for k, x in others.items() if k not in {same(n) for n in names})
        tail = ', '.join(x for x in (side and f"{'함께 맺은 곳' if len(names) > 1 and len(others) > 1 else '상대방'} {side}", term and f'기간 {term}', memo) if x)
        lines.append((at, [f"{kind}: {', '.join(f'{k} {_plain(n)}주' for k, n in names.items())}" + (f' ({tail})' if tail else '')]))
    if lines:
        o.head('보유 주식에 걸린 계약')
        for _, ts in sorted(lines, key=lambda x: x[0]):
            for depth, t in enumerate(ts):
                o.bullet(t, min(depth, 1))
        o.gap()
    left = [r for rs in loans.values() for r in rs]
    if left:
        o.head('담보 대출')
        for r in left:
            debtor, n = clean(_cell(r, r'채무자')), _cell(r, r'주식등의수')
            o.bullet(', '.join(x for x in [won(money(r)) if money(r) else '', n and f"담보 {fmt(n, '주')}", *terms(r), debtor and f'채무자 {debtor}'] if x))
        o.gap()


@layout('특정증권등소유상황보고서')
def insider(d: Doc, o: Out):
    name = d.raw(r'^성명\(명칭\)>한글$').replace('\n', ' ')
    title, reg, major = d.val(r'직위명$'), d.val(r'임원\(등기여부\)$'), d.val(r'주요주주$')
    who = ', '.join(x for x in (title, reg if reg and reg not in title else '', major.replace('이상주주', ' 이상 주주')) if x and x != '-')
    o.kv('보고자', name + (f' ({who})' if who else ''))
    prev, now = _holding(d, o, '소유')
    o.kv('기준일', now + (f' (직전 보고 {prev})' if prev else ''))
    rows = d.grid(r'변동일', r'보고사유|취득/처분', r'증감')
    _trades(rows, False, o, _trade_notes(d) if rows else ())
    d.close()


# ── 주요사항보고서(금감원 서식) ──

def _kinds(d: Doc, pat: str) -> str:
    """'신주 발행가액 > 보통주식 / 기타주식' → '보통주 1,000주, 기타주 20주'. 보통주뿐인 가격은 값만."""
    out = []
    for kind, label in ((r'보통주식?', '보통주'), (r'(?:기타|종류|우선)주식?', '기타주식')):
        f = d.take(rf'{pat}(?:>.*)?>{kind}$')
        if f and num(f.value) != 0:
            out.append((label, f))
    if len(out) == 1 and out[0][1].unit in ('원', '원/주'):
        return out[0][1].text()
    return ', '.join(f'{label} {f.text()}' for label, f in out)


def _count(d: Doc, pat: str):
    """주식 종류별 수의 합(꺼내 쓰지 않고 보기만)."""
    rx = re.compile(pat)
    got = [num(f.value) for f in d.fields if rx.search(f.key) and not f.blank]
    return sum(x for x in got if x) if got else None


def _funds(d: Doc, o: Out, label='조달 금액'):
    """자금조달의 목적 — 합계와 쓰임을 한 줄로"""
    got = [f for f in d.fields if f.key.startswith('자금조달의목적>') and not f.used and num(f.value)]
    for f in got:
        f.item.used = True
    if not got:
        return
    names = [f.sub[-1] for f in got]
    scale = _SCALE.get(got[0].unit)
    if not scale:
        o.kv('자금 쓰임', ', '.join(f'{n} {f.text()}' for n, f in zip(names, got)))
    elif len(got) == 1:
        o.kv(label, f'{got[0].text()} ({names[0]})')
    else:
        o.kv(label, won(sum(num(f.value) for f in got) * scale) + ' (' + ', '.join(f'{n} {f.text()}' for n, f in zip(names, got)) + ')')


def _uses(d: Doc, o: Out):
    """조달자금의 구체적 사용 목적 — '운영자금(인건비) '26년 20억원, '27년 80억원'"""
    lines = []
    while True:
        unit = next((_units(t.text).split(',')[0] for i, n in enumerate(d.nodes) if isinstance(n, Grid) and not n.used
                     and re.search('자금용도', re.sub(r'\s+', '', n.head[0] if n.head else ''))
                     for t in reversed(d.nodes[:i]) if isinstance(t, Text) and (_units(t.text) or t.level)), '')
        rows = d.grid(r'^자금용도', r'세부내역')
        if not rows:
            break
        for r in rows:
            name, what = _cell(r, r'^자금용도'), re.sub(r'\s+', ' ', _cell(r, r'세부내역'))
            years = [(re.sub(r'^연도별사용예정금액', '', k), v) for k, v in r.items() if re.search(r'\d{2}년|합계', k) and num(v)]
            total = next((v for k, v in years if '합계' in k), '')
            years = [(k, v) for k, v in years if '합계' not in k]
            money = lambda v: fmt(v, unit if unit in _SCALE else '원', '금액')
            parts = [f"{re.sub(r'년이후', '년 이후', k)} {money(v)}" for k, v in years]
            if name and (parts or total):
                name = what if what.startswith(name) else f"{name}{f'({what})' if what else ''}"
                lines.append(f"{name} {money(total) if total else ''}" + (f" ({', '.join(parts)})" if parts and total else ', '.join(parts)))
    unit_of = lambda pat: next((_units(t.text).split(',')[0] for i, n in enumerate(d.nodes) if isinstance(n, Grid) and not n.used and re.search(pat, re.sub(r'\s+', '', ' '.join(n.head)))
                                for t in reversed(d.nodes[:i]) if isinstance(t, Text) and (_units(t.text) or t.level)), '')
    unit = unit_of(r'투자기간.*투자금액')
    for r in d.grid(r'^세부내역', r'^투자금액'):
        if _cell(r, r'세부내역'):
            lines.append(f"시설자금({re.sub(chr(10), ' ', _cell(r, r'세부내역'))}) {fmt(_cell(r, r'투자금액'), unit if unit in _SCALE else '원', '금액')}" + (f" ({dates(_cell(r, r'투자기간'))})" if _cell(r, r'투자기간') else ''))
    unit = unit_of(r'차입처.*차입금액')
    for r in d.grid(r'차입처', r'차입금액'):
        if _cell(r, r'차입처'):
            term, rate = period(_cell(r, r'차입일'), _cell(r, r'만기일')), _cell(r, r'이자율').strip('% ')
            term = re.sub(r' \([^)]*\)$', '', term)
            lines.append(f"빚 갚기: {_cell(r, r'차입처')} {_cell(r, r'^종목|^종류')} {fmt(_cell(r, r'차입금액'), unit if unit in _SCALE else '원', '금액')}" + (f" ({', '.join(x for x in (term, rate and f'이자율 {rate}%') if x)})" if term or rate else ''))
    if lines:
        o.head('자금 사용 계획')
        for ln in lines:
            o.bullet(_tight(ln))
        o.gap()


_LEAD = (r'^[\[<【][^\]>】]{2,60}[\]>】]', r'^\d{1,2}\s*\.(?!\d)', r'^\d{1,2}\s*\)', r'^\(\s*\d{1,2}\s*\)', rf'^[{_ORDER}]\s*\.', rf'^[{_ORDER}]\s*\)',
         rf'^\(\s*[{_ORDER}]\s*\)', r'^[①-⑳]', r'^[□■○●◎◇◆▶►ㅇ]', r'^[-–·•]')


def _lead(line: str) -> int:
    """줄 머리의 모양 번호('1.' '1)' '(1)' '가.' '(가)' …). 머리가 없으면 -1."""
    return next((i for i, p in enumerate(_LEAD) if re.match(p, line.strip())), -1)


def _tail_range(d: Doc) -> tuple:
    """'기타 투자판단에 참고할 사항' 아래(다음 구역 제목 앞까지)의 노드 범위. 여러 줄이 든 글은 줄마다 나눠 둔다."""
    a = next((i + 1 for i, n in enumerate(d.nodes) if isinstance(n, Text) and n.level and '투자판단' in n.text), None)
    if a is None:
        f = next((f for f in d.fields if f.key.startswith('기타투자판단') and not f.used and not f.blank), None)
        if not f:
            return 0, 0
        a = d.nodes.index(f.item)
        d.nodes[a:a + 1] = [Text(split_label(f.top)[0], 1), Text(f.value)]
        f.item.used = True
        a += 1
    b = next((i for i in range(a, len(d.nodes)) if isinstance(d.nodes[i], Text) and d.nodes[i].level and d.nodes[i].text.startswith('【')), len(d.nodes))
    lines = []
    for n in d.nodes[a:b]:
        if isinstance(n, Text) and not n.used and not n.level:
            lines += [Text(ln.strip()) for ln in _unglue(n.text.replace('ㆍ', '·')).split('\n') if ln.strip()]
        else:
            lines.append(n)
    d.nodes[a:b] = lines
    return a, a + len(lines)


def _skip_parts(d: Doc, *parts) -> dict:
    """참고사항에서 제목이 맞는 대목을 그 아래 글·표까지 덜어 낸다. parts = (이름, 제목에 든 말)… → {이름: [덜어 낸 줄…]}"""
    a, b = _tail_range(d)
    got, now, stack = {}, None, []               # stack = 지금 줄까지의 머리 모양(바깥 것부터)
    for n in d.nodes[a:b]:
        if n.used:
            continue
        if isinstance(n, Text):
            k = -2 if re.match(r'^※\s*[^.]{4,36}$', n.text) else _lead(n.text)
            title = k != -1 or len(n.text) < 40 and re.search(r'(?:사항|근거|방법|내역)\s*:?$', n.text)
            if title:
                if k in (0, -2):                 # '[…에 관한 사항]' 아래 번호는 새로 시작한다. '※ 공정가치 산정방법'은 '[대상자별]' 묶음보다 위
                    stack = [-2, 0] if k == 0 and stack[:1] == [-2] and now else [k]
                elif k in stack:
                    del stack[stack.index(k) + 1:]
                else:
                    stack.append(k)
                if now and stack.index(k) <= now[1]:
                    now = None
                if not now:
                    head = re.sub(r'^\W*(?:\d{1,2}|[' + _ORDER + r'])?\W*', '', n.text)[:45]
                    hit = next((name for name, pat in parts if re.search(pat, head)), None)
                    now = None if hit is None else (hit, stack.index(k))
        if now:
            n.used = True
            got.setdefault(now[0], []).append(n.text if isinstance(n, Text) else '')
    for name in filter(None, got):
        d.note(name)
    run = None                                   # 남은 줄은 다시 한 덩어리로(글머리·깊이를 한꺼번에 정한다)
    for n in d.nodes[a:b]:
        if isinstance(n, Text) and not n.level and not n.used:
            n.used = bool(re.match(r'^\(?(?:전|중|후|생)\s*략\)?$|^\W*(?:\w\W{1,2})?\s*기\s*타\s*:?$', n.text))
            if run is None:
                run = None if n.used else n
            elif not n.used:
                run.text += '\n' + n.text
                n.used = True
        elif not n.used:
            run = None
    return got


_FIN_PAIR = re.compile(r'(회계연도|결산기|자산총계|부채총계|자본총계|매출액|당기순손익|외부감사인|감사의견|자본금)\s+(.+?)(?=\s+(?:회계연도|결산기|자산총계|부채총계|자본총계|매출액|당기순손익|외부감사인|감사의견|자본금)\s|$)')


def _backer_parts(cols: list, rows: list, name: str) -> list:
    """'출자자수 · 대표이사 · 업무집행자 · 최대주주' 줄 → ['출자자 7명', '대표조합원, 업무집행조합원 …']"""
    fund = re.search(r'조합|펀드|신탁|Fund|L\.?P', name)
    roles = {}
    for j, h in enumerate(cols):
        if j < 2 or j % 2 or j + 1 >= len(cols):
            continue
        label = '대표' if h.startswith('대표') else '업무집행자' if h.startswith('업무') else '최대'
        label = {'대표': '대표조합원', '업무집행자': '업무집행조합원', '최대': '최대출자자'}[label] if fund else {'대표': '대표이사', '업무집행자': '업무집행자', '최대': '최대주주'}[label]
        for r in rows:
            if not is_blank(r[j]):
                who = re.sub(r'\s+', ' ', r[j]) + ('' if is_blank(r[j + 1]) else f' {r[j + 1].strip("% ")}%')
                roles.setdefault(who, [])
                if label not in roles[who]:
                    roles[who].append(label)
    many = rows[0][1] if len(rows[0]) > 1 else ''
    parts = [] if is_blank(many) else [f"{'출자자' if fund else '주주'} {fmt(many)}{'' if many.strip().endswith('명') else '명'}"]
    for who, ls in roles.items():
        parts.append(f"{', '.join(ls)} {who}" if len(ls) == 1 else f"{who} ({', '.join(ls)})")
    return parts


def _backer_money(fin: dict, unit: str) -> str:
    unit = _true_unit([fin[k] for k in ('매출액', '자산총계', '부채총계', '자본총계') if k in fin], unit)
    money = [f'{k} {fmt(fin[k], unit, "금액")}' for k in ('매출액', '당기순손익', '자산총계', '부채총계', '자본총계', '자본금') if k in fin and not is_blank(fin[k])]
    if fin.get('감사의견') and not re.match(r'적정|감사의견\s*없음|해당|-', fin['감사의견']):
        money.append(f"감사의견 {fin['감사의견']}")
    year = re.sub(r'^(\d{4})$', r'\1년', dates(fin.get('회계연도', '')))
    return ' '.join(x for x in (year, ', '.join(money)) if x) if money else ''


def _many_backers(d: Doc, o: Out, title: str, g, names: list, head: bool) -> bool:
    fins, unit, cur = {}, '백만원', ''
    for n in d.nodes[d.nodes.index(g) + 1:]:
        if not isinstance(n, Text):
            break
        t = re.sub(r'\s+', ' ', n.text).strip()
        bare = re.sub(r'^\W+', '', t)
        pairs = _FIN_PAIR.findall(t)
        if bare in names:
            cur = bare
        elif pairs and cur:
            fins.setdefault(cur, {}).update(pairs)
        elif '재무사항' in t or '기본정보' in t:
            unit = _units(t) or unit
        else:
            break
        n.used = True
    if not head:
        o.head(title)
    cols = [re.sub(r'\s+', '', h) for h in g.head]
    for name in names:
        mine = [r for r in g.rows if re.sub(r'\s+', ' ', r[0]) == name]
        o.bullet(f"{name}: {', '.join(_backer_parts(cols, mine, name))}")
        money = _backer_money(fins.get(name, {}), unit)
        if money:
            o.bullet(money, 1)
    o.gap()
    return True


def _backers(d: Doc, o: Out, title: str):
    """대상자가 회사·조합일 때 — 대표·최대주주와 최근 재무"""
    head = False
    for i, g in enumerate(d.nodes):
        if not isinstance(g, Grid) or g.used or not any('출자자수' in re.sub(r'\s+', '', h) for h in g.head) or not g.rows:
            continue
        g.used = True
        cols = [re.sub(r'\s+', '', h) for h in g.head]
        names = list(dict.fromkeys(re.sub(r'\s+', ' ', r[0]) for r in g.rows))
        if len(names) > 1:                       # 회사 여러 곳을 한 표에 — 재무는 표 뒤에 '- 회사 이름' 다음 줄로 온다
            head = _many_backers(d, o, title, g, names, head)
            continue
        name = names[0]
        parts = _backer_parts(cols, g.rows, name)
        fin, notes, unit, how = {}, [], '백만원', []
        for n in d.nodes[i + 1:]:
            if isinstance(n, Item) and n.path and _FIN.match(re.sub(r'\s+', '', split_label(n.path[-1])[0])) or isinstance(n, Item) and re.sub(r'\s+', '', n.path[-1] if n.path else '') == '회계연도':
                n.used = True
                if not n.blank:
                    fin.setdefault(re.sub(r'\s+', '', split_label(n.path[-1])[0]), n.value)
            elif isinstance(n, Item) and re.match(r'^(?:조달방법|조성경위|자기자금|차입금|기타)$', re.sub(r'\s+', '', n.path[-1] if n.path else '')):
                n.used = True                    # 인수 자금을 마련한 방법
                if not n.blank and not any(_similar(n.value, x) for x in how):
                    how.append(re.sub(r'\s+', ' ', n.value))
            elif isinstance(n, Text) and (_units(n.text) or not n.level or '재무사항' in n.text or '기본정보' in n.text):
                n.used = True
                unit = _units(n.text) or unit
                if not n.level and not _units(n.text):
                    notes += [re.sub(r'^주\s*\d*\s*\)\s*', '', t) for _, t in paragraphs(n.text) if not re.search(r'기준(?:입니다|임|이며)?\s*(?:\([^)]*\))?\.?$|법인 또는 단체', t)]
            else:
                break
        money = _backer_money(fin, unit)
        if not parts and not money:
            continue
        if not head:
            o.head(title)
            head = True
        o.bullet(name + (': ' + ', '.join(parts) if parts else ''))
        if money:
            o.bullet(money, 1)
        if how:
            o.bullet('인수 자금: ' + ', '.join(how), 1)
        for t in notes:
            o.bullet(t, 1)
    if head:
        o.gap()


_FUND_NO = re.compile(r'(?:본건\s*)?펀드\s*(\d+)')


def _fund_names(d: Doc) -> dict:
    """'본건 펀드 1'이 어떤 펀드인지 적은 표 → {번호: 펀드 이름}"""
    out = {}
    for g in d.nodes:
        if not isinstance(g, Grid) or g.used:
            continue
        cols = [re.sub(r'\s+', '', h) for h in g.head]
        at = next((i for i, h in enumerate(cols) if '집합투자기구' in h), None)
        got = {m.group(1): r[at] for r in g.rows for m in [_FUND_NO.search(r[0])] if m} if at else {}
        if got:
            g.used = True
            out.update(got)
            for n in d.nodes[max(d.nodes.index(g) - 2, 0):d.nodes.index(g)]:
                if isinstance(n, Text) and re.match(r'^\W*본건\s*펀드의 내역은 다음과 같', n.text):
                    n.used = True
    return out


def _receivers(d: Doc, o: Out, title: str, who: str, amount: str, unit: str, most: int = 12):
    """배정 대상자·발행 대상자·매수자 표 — 이름과 금액, 관계. 선정 경위가 모두 같으면 한 번만 적는다."""
    rows = [r for r in d.grid(who, amount) if _cell(r, who) and re.sub(r'\s+', '', _cell(r, who)) not in ('합계', '계')]
    if not rows:
        return
    o.head(title)
    funds = _fund_names(d)
    called = lambda r: next((funds[m.group(1)] for m in [_FUND_NO.search(_cell(r, who))] if m and m.group(1) in funds), re.sub(r'\s+', ' ', _cell(r, who)))
    rest_ = []
    if len(rows) > most + 1:                     # 펀드 수십 곳이면 큰 곳부터
        rows = sorted(rows, key=lambda r: -(num(_cell(r, amount)) or 0))
        rows, rest_ = rows[:most], rows[most:]
    why = [re.sub(r'\s+', ' ', _cell(r, r'선정경위')) for r in rows]
    share = [num(_cell(r, r'비고')) for r in rows + rest_]
    share = all(re.fullmatch(r'\d{1,3}(?:\.\d+)?', _cell(r, r'비고').strip()) for r in rows + rest_) and abs(sum(x or 0 for x in share) - 100) < 1
    for i, w in enumerate(why):
        if i and re.match(r'^(?:상동|위와 같음|좌동|동일|〃|")', w):
            why[i] = why[i - 1]
    was = ''
    for r, w in zip(rows, why):
        rel, memo = (re.sub(r'\s+', ' ', _cell(r, p)) for p in (r'관계', r'비고'))
        memo = was = was if memo in ('상동', '위와 같음') else memo
        deal = re.sub(r'\s+', ' ', _cell(r, r'거래내역'))
        rel = '' if re.match(r'^(?:해당\s*(?:사항\s*)?없음|관계\s*없음|없음|-)', rel) else rel
        memo = f'{memo}%' if share else '' if re.match(r'^\(?\s*\*?\s*주?\s*\d*\s*\)*$', memo) else memo
        more = ', '.join(x for x in (rel, memo if len(memo) < 60 else '') if x)
        o.bullet(f"{called(r)} {fmt(_cell(r, amount), unit, '금액')}" + (f' ({more})' if more else ''))
        for label, t in (('선정 경위', w if len(set(why)) > 1 else ''), ('6개월 안 거래', '' if _NEGATIVE.match(deal) else deal), ('비고', memo if len(memo) >= 60 else '')):
            if t:
                o.bullet(f'{label}: {t}', 1)
    if rest_:
        o.bullet(f"그 밖에 {len(rest_)}곳 {fmt(f'{sum(num(_cell(r, amount)) or 0 for r in rest_):,}', unit, '금액')}")
        d.note(f'{title} 전체 명단')
    if len(set(why)) == 1 and why[0]:
        o.bullet(f'선정 경위: {why[0]}')
    o.gap()


def _tail(d: Doc, o: Out, *pairs):
    """뒤쪽에 적는 항목들 — (이름, 찾는 말). 긴 글이면 이름 아래 줄로."""
    for label, pat in pairs:
        v = d.raw(pat)
        if v and not _NEGATIVE.match(v.strip()):
            f = Field(label, (), '', Item((label,), v))
            o.prose(label, v) if _is_prose(v) else o.kv(label, f.text())


def _omit(d: Doc, label: str, *pats):
    """메시지에 싣지 않는 긴 조항 — 끝에 '원문에 더 있는 내용'으로 이름을 알린다."""
    hit = False
    for pat in pats:
        while True:
            f = d.take(pat)
            if not f:
                break
            hit = True
    if hit and label not in d.more:
        d.more.append(label)


@layout('유상증자결정')
def paid_in(d: Doc, o: Out):
    _subsidiary(d, o)
    new, before = _count(d, r'^신주의종류와수>'), _count(d, r'^증자전발행주식총수>')
    shares = _kinds(d, r'^신주의종류와수')
    o.kv('새로 발행할 주식', shares + (f' (지금 발행주식의 {new / before * 100:.1f}%)' if new and before and new / before < 100 else ''))
    fixed = d.val(r'확정예정일$')
    price = _kinds(d, r'^신주발행가액')
    base = _kinds(d, r'^기준주가')
    rate = num(d.raw(r'^기준주가에대한할인율') or d.raw(r'^할인율또는할증율$'))
    cut = '' if not rate else f'{abs(rate):g}% ' + ('할인' if rate < 0 else '할증')
    note = ', '.join(x for x in (f'예정, {fixed} 확정' if fixed else '', f'기준주가 {base}' if base else '', cut) if x)
    o.kv('발행가액', price + (f' ({note})' if note else ''))
    _funds(d, o)
    o.kv('증자 방식', d.val(r'^증자방식$'))
    day, per = d.val(r'^신주배정기준일$'), d.val(r'^1주당신주배정주식수$')
    per = per if num(per) else ''
    o.kv('신주 배정 기준일', day + (f' (1주당 {per})' if per else '') if day else '')
    if per and not day:
        o.kv('신주 배정', f'1주당 {per}')
    own = d.raw(r'^우리사주조합원우선배정비율')
    if num(own):
        o.kv('우리사주조합 우선배정', f"{own.strip('% ')}%")
    subs = [(who, period(d.raw(rf'^청약(?:예정)?일>{who}>?시작일$'), d.raw(rf'^청약(?:예정)?일>{who}>?종료일$'))) for who in ('우리사주조합', '구주주')]
    o.kv('청약일', ', '.join(f'{who} {re.sub(r" [(][0-9]+일[)]$", "", t)}' for who, t in subs if t) or d.val(r'^청약(?:예정)?일$'))
    o.kv('납입일', d.val(r'^납입일$'))
    o.kv('신주 상장 예정일', d.val(r'^신주의상장예정일$'))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    _preferred(d, o)
    o.gap()
    _receivers(d, o, '배정 대상', r'^제3자배정대상자$', r'배정주식수', '주')
    _uses(d, o)
    aim = [r for r in d.grid(r'정관규정', r'증자의목적')]
    d.drop(r'정관의근거$')
    for r in aim:
        o.prose('제3자배정 목적', _cell(r, r'증자의목적'))
    names = lambda s: re.sub(r'(?<=[가-힣])\((주|유)\)(?=[가-힣])', r'(\1), ', s)
    more = _skip_parts(d, ('발행가액 산정표', r'발행가액|기준주가'), ('청약 배정 방법', r'배정\s*방법|청약\s*(?:결과|한도)'), ('청약 취급처', r'청약\s*취급처'),
                       ('신주인수권증서 상세', r'신주인수권증서에\s*관한'), ('우선주의 배당·의결권 조건', r'의결권에\s*관한|배당에\s*관한|신주인수권에\s*관한|잔여재산|청산|주식의\s*양도|우선주.{0,12}(?:조건|권리)'))
    _backers(d, o, '배정받는 회사')
    _tail(d, o, ('할인·할증 근거', r'산정근거$'), ('실권주 처리', r'^실권주처리계획$'))
    o.kv('대표주관회사', names(d.val(r'^대표주관회사')))
    if _yes(d, r'^신주인수권양도여부$'):
        broker = names(d.val(r'매매의중개를담당할'))
        term = next((m.group(1) for ls in more.values() for t in ls for m in [re.search(r'상장\s*예?정?\s*기간\s*:?\s*(.{10,60})', t)] if m), '')
        o.kv('신주인수권증서', ('상장' + (f' {dates(term)}' if term else '') + ', ' if _yes(d, r'신주인수권증서의상장여부$') else '') + (f'매매 중개 {broker}' if broker else '양도 가능'))
    extra = next((m.group(1) for ls in more.values() for t in ls for m in [re.search(r'초과청약\s*비율\s*:?\s*([^)]{3,40})', t)] if m), '')
    o.kv('초과청약', extra)
    own = d.val(r'현물출자가액$')
    if _yes(d, r'현물출자가있는지여부$') and own:
        o.kv('현물출자', own)
    _short_sale(d, o)
    d.drop(r'^1주당액면가액$|신고서제출대상여부|^발행가산정방법$|^신주권교부예정일$|^신주의배당기산일$|현물출자|우회상장|공정거래위원회|^기준주가산정방법$|^할인율또는할증률$|^발행가액$|^기준주가:|산술평균주가|^증자전발행주식총수')
    _price_table(d)
    why = d.find(r'제출을면제받은')
    if why:
        why.item.used = True
        o.kv('증권신고서를 안 내는 이유', why.text() if len(why.value) < 60 else '')


def _preferred(d: Doc, o: Out):
    """전환우선주처럼 보통주가 아닌 주식 — 어떤 주식이고 언제 얼마에 보통주로 바꿀 수 있나"""
    kind = d.raw(r'주식의내용$').replace('\n', ' ')
    price = d.val(r'^전환가액$|전환에관한사항>전환가액$')
    if not kind and not price:
        return
    o.gap()
    o.kv('주식의 내용', re.sub(r'\s*\(이하[^)]*\)', '', kind))
    low = d.val(r'최저조정가액$')
    o.kv('전환가액', price + (f' (주가가 내리면 {low}까지 조정)' if price and low else ''))
    who, n, pct = (d.val(rf'발행할주식>{k}$') for k in ('종류', '주식수', '주식총수대비비율'))
    o.kv('전환하면 나올 주식', ' '.join(x for x in (who, n and (n if n.endswith('주') else n + '주')) if x) + (f' (주식총수의 {pct})' if pct else ''))
    o.kv('전환 청구 기간', period(d.raw(r'전환청구기간>시작일$'), d.raw(r'전환청구기간>종료일$')))
    o.kv('우선주 존속기간', d.val(r'^존속기간'))
    o.kv('의결권', d.val(r'^의결권에관한사항$'))
    pay = d.raw(r'^이익배당에관한사항$')
    if len(pay) < 260:
        o.prose('배당', pay)
    elif pay:
        d.note('우선주의 배당·의결권 조건')
    d.drop(r'전환비율$|최저조정가액근거$|70%미만')
    _omit(d, '전환가액 결정·조정 방식', r'전환가액결정방법$', r'전환가액조정에관한사항$')


def _price_table(d: Doc):
    """기준주가 산정표(1개월·1주일·최근일 가중평균) — 결과는 앞에 적었으므로 이름만 남긴다."""
    for n in d.nodes:
        if isinstance(n, Item) and n.path and re.match(r'^합\s*계$', n.path[-1]) and re.match(r'^[\d,]+\s+[\d,]{6,}\s*-?$', n.value.strip()):
            n.used = True                        # 산정표의 합계 줄만 항목으로 떨어져 나온 것
        elif isinstance(n, (Item, Text)) and not n.used and re.match(r'^(?:\d{4}\s*[년.\-]\s*\d{1,2}\s*[월.\-]\s*\d{1,2}\s*일?|합\s*계)\s+[\d,]+\s+[\d,]{6,}\s*-?$', (n.value if isinstance(n, Item) else n.text).strip()):
            n.used = True
            d.note('발행가액 산정표')
    for i, g in enumerate(d.nodes):
        if isinstance(g, Grid) and not g.used and any('가중산술평균주가' in re.sub(r'\s+', '', h) for h in g.head):
            g.used = True
            d.note('발행가액 산정표')
            for n in d.nodes[i + 1:]:
                if not isinstance(n, Item) or not re.search(r'산술평균|기준주가|할인율|발행가액|전환가액|할증', re.sub(r'\s+', '', ''.join(n.path))):
                    break
                n.used = True


def _short_sale(d: Doc, o: Out):
    if _yes(d, r'공매도거래기간>해당여부$'):
        o.kv('공매도하면 참여 금지', period(d.raw(r'공매도거래기간>시작일$'), d.raw(r'공매도거래기간>종료일$')))


@layout('무상증자결정')
def bonus_issue(d: Doc, o: Out):
    _subsidiary(d, o)
    new, before = _count(d, r'^신주의종류와수>'), _count(d, r'^증자전발행주식총수>')
    per = _kinds(d, r'^1주당신주배정주식수')
    o.kv('무상 배정', f'1주당 {per}' if per else '')
    shares = _kinds(d, r'^신주의종류와수')
    o.kv('새로 발행할 주식', shares + (f' (지금 발행주식의 {new / before * 100:.1f}%)' if new and before else ''))
    o.kv('신주 배정 기준일', d.val(r'^신주배정기준일$'))
    o.kv('신주 상장 예정일', d.val(r'^신주의상장예정일$'))
    o.kv('증자 전 발행주식', _kinds(d, r'^증자전발행주식총수'))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    d.drop(r'^1주당액면가액$|^신주의배당기산일$|^신주권교부예정일$')


def _clause(text: str, pat: str, most: int = 2) -> list:
    """긴 조항에서 pat이 든 문장만(앞에서부터 most개) — 전문은 원문에 있다."""
    return [s for s in _sentences(text) if re.search(pat, s) and not re.search(r'영업일이 아닌|절사|서면으로 통지(?!한 (?:후|뒤))', s)][:most]


def _sentences(text: str) -> list:
    return [s.strip() for _, p in paragraphs(text) for s in re.split(r'(?<=[다음함임됨]\.)\s*(?=\S)', p) if s.strip()]


_OPTION = re.compile(r'(?=(?:매도청구권|조기상환청구권|매수청구권)\s*[(\[]?\s*(?:Call|Put)\s*Option)', re.I)


def _options(d: Doc, o: Out, parts: dict):
    """조기상환청구권(풋옵션)·매도청구권(콜옵션) — 언제부터 얼마나 행사할 수 있는지 핵심 문장만. parts = 참고사항에서 덜어 낸 조항."""
    f = d.take(r'^옵션에관한사항$')
    text = f.value if f else ''
    split = [p for p in _OPTION.split(re.sub(r'\s+', ' ', text)) if len(p.strip(' -[]')) > 3] if _OPTION.search(text) else []
    if text and not split and not is_blank(text):
        o.prose('옵션', text) if len(text) < 500 else o.prose('옵션', '\n'.join(f'- {s}' for s in _clause(text, r'매도|상환|청구', 3)))
    when = r'\d+\s*(?:개월|년)|\d{4}\s*년'
    for label, word, act in (('조기상환청구권(풋옵션)', r'조기상환청구권', r'조기\s*상환을?.{0,30}청구할 수|상환을\s*청구할 수|청구할 수 있|행사할 수 있|상환을 청구'),
                             ('매도청구권(콜옵션)', r'매도청구권|매수청구권', r'매도(?:하여|할|를).{0,60}청구|청구할 수 있|행사할 수 있|매수할 수 있|매도를?\s*청구|매도를? 요구')):
        own = ' '.join(re.sub(r'^\S+\s*[(\[]?[^)\]]*[)\]]\s*(?:에\s*관한)?\s*(?:사항)?\s*\]?\s*:?', '', p) for p in split if re.match(word, p))
        rest_ = '\n'.join(t for k, v in parts.items() if re.match(word, k) for t in v)
        rest_ = re.sub(r'^\W*(?:\d{1,2}|[' + _ORDER + r'])?\W*(?:매도청구권|조기상환청구권)[^\n]{0,40}?사항\s*:?', '', rest_)
        if not own.strip(' -[]') and not rest_.strip():
            continue
        if 0 < len(own.strip()) < 260 and '참고' not in own:
            o.prose(label, ' '.join(s for s in _sentences(own.strip(' -[]')) if '영업일이 아닌' not in s))
            continue
        pool = [s for s in [*_sentences(own), *_sentences(rest_)] if not re.search(r'영업일이 아닌|절사한|서면으로 통지|참고하시기', s) or re.search(act, s)]
        first = next((s for s in pool if re.search(act, s) and re.search(when, s)), next((s for s in pool if re.search(act, s)), ''))
        rate = next((s for s in pool if re.search(r'(?:수익률|이율|상환율|복리)[^.]{0,60}\d\s*%', s)), '') if '%' not in first else ''
        much = next((s for s in pool if re.search(r'취득규모|취득\s*규모', s)), next((s for s in pool if '%' in s and re.search(r'초과하여|이내|한도|최대', s)), '')) if '매도' in label else ''
        got = list(dict.fromkeys(s for s in (first, rate, much) if s))
        o.prose(label, '\n'.join(f'- {s}' for s in got) if len(got) > 1 else ''.join(got))


@layout('전환사채권발행결정', '신주인수권부사채권발행결정', '교환사채권발행결정')
def convertible(d: Doc, o: Out):
    _subsidiary(d, o)
    word = next((w for w in ('전환', '행사', '교환') if d.find(rf'{w}가액$')), '전환')
    seq, kind = d.val(r'^사채의종류>회차$'), d.raw(r'^종류$|^사채의종류>종류$').replace('\n', ' ')
    way = d.val(r'^사채발행방법$')
    amount = d.val(r'^사채의권면\(전자등록\)총액$|^사채의권면총액$')
    o.kv('발행 금액', amount + (f' ({way})' if way else ''))
    o.kv('사채 종류', ' '.join(x for x in (f'제{seq}회' if seq and not seq.startswith('제') else seq, kind) if x))
    price = d.val(rf'>{word}가액$')
    o.kv(f'{word}가액', price)
    who, n, pct = (d.val(rf'주식>?{k}$') for k in ('종류', '주식수', '주식총수대비비율'))
    n = n if n.endswith('주') or not n else n + '주'
    o.kv(f'{word}하면 나올 주식', ' '.join(x for x in (who, n) if x) + (f' (주식총수의 {pct})' if pct else ''))
    o.kv(f'{word} 청구 기간', period(d.raw(r'(?:청구|행사)기간>시작일$'), d.raw(r'(?:청구|행사)기간>종료일$')))
    a, b = d.val(r'표면이자율$'), d.val(r'만기이자율$')
    o.kv('이자율', ', '.join(x for x in (a and f'표면 {a}', b and f'만기 {b}') if x))
    o.kv('만기일', d.val(r'^사채만기일$'))
    o.kv('납입일', d.val(r'^납입일$'))
    _funds(d, o, '자금 쓰임')
    low = d.val(r'최저조정가액$')
    adjust = next((f for f in d.fields if re.search(r'가액조정에관한사항$', f.key) and not f.blank), None)
    if low:
        every = re.search(r'매\s*(\d+)\s*개월', next(iter(_clause(adjust.value, r'매\s*\d+\s*개월', 1)), '')) if adjust else None
        o.kv(f'주가가 내리면 {word}가액 조정', f'{low}까지' + (f' ({every.group(1)}개월마다)' if every else ''))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    o.gap()
    _receivers(d, o, '발행 대상', r'^발행대상자명$', r'발행권면', '원')
    _uses(d, o)
    _backers(d, o, '사채를 사는 회사')
    how = d.raw(r'가액결정방법$')
    if len(how) < 300:
        o.prose(f'{word}가액 결정 방법', how)
    elif how:
        d.note(f'{word}가액 결정 방법')
    parts = _skip_parts(d, ('조기상환청구권 행사 절차', r'조기상환|Put'), ('매도청구권 행사 절차', r'매도청구|매수청구|Call'),
                        (f'{word}가액 조정 방식', r'(?:전환|행사|교환)가(?:액|격).{0,12}조정|Refixing'), (f'{word}가액 산정표', r'(?:전환|행사|교환)가액.{0,8}산(?:정|출)|기준주가'),
                        ('이자 지급·원금 상환 방법', r'이자\s*지급|사채의\s*이율|상환\s*방법|원금\s*상환|표면\s*이자|만기보장'),
                        ('정관 조항', r'정관'), ('사채 관리 조항', r'기한의?\s*이익|전매\s*제한|준거법|관할|비용\s*부담|통지'))
    _options(d, o, parts)
    _price_table(d)
    o.gap()
    _tail(d, o, ('담보', r'^담보제공에관한사항$'), ('보증기관', r'^보증기관$'), ('대표주관회사', r'^대표주관회사$'), ('합병 관련', r'^합병관련사항$'))
    _short_sale(d, o)
    rows = d.grid(r'^종류$', r'잔액', r'가능주식수')
    rows = [r for r in rows if _cell(r, r'잔액') and num(_cell(r, r'가능주식수'))]
    if rows:
        o.head('이미 발행해 남은 사채')
        for r in rows:
            name = re.sub(r'^(\d{1,3}(?:-\d+)?)\s*회?차?$', r'제\1회', re.sub(r'\s+', ' ', _cell(r, r'^종류$')).strip())
            whole = _cell(r, r'^전환.*가능주식$|^.*기발행')
            if name == whole or re.match(r'^(?:소계|합계|신규)', name) or not _cell(r, r'가능기간'):
                continue
            o.bullet(f"{name} {fmt(_cell(r, r'잔액'), '원')}: {fmt(_cell(r, r'가액'), '원', '전환가')}에 {fmt(_cell(r, r'가능주식수'), '주')}, {dates(_cell(r, r'가능기간'))}")
        o.gap()
    total, whole = num(d.raw(r'기발행주식총수대비비율')), num(d.raw(r'기발행주식총수'))
    old = sum(num(_cell(r, r'가능주식수')) or 0 for r in rows if _cell(r, r'가능기간') and not re.match(r'^(?:소계|합계|신규)', _cell(r, r'^종류$')))
    if total and whole and old and n and abs((old + num(n.strip('주')) if num(n.strip('주')) else 0) / whole * 100 - total) < 0.3:
        o.kv('남은 사채까지 모두 주식으로 바뀌면', f'발행주식의 {total:g}%')      # 원문이 계산식과 다르게 적은 곳이 있어 맞을 때만
    d.drop(r'기발행주식총수')
    d.drop(r'^정관상잔여발행한도$|신고서제출대상여부|제출을면제받은|^청약일$|^납입방법$|공정거래위원회|대차거래|전환비율$|교환비율$|행사비율$|70%미만|최저조정가액|^\(해외발행\)|신주인수권의분리|^전환\(행사\)가능주식')
    _omit(d, f'{word}가액 조정 방식', r'가액조정에관한사항$')
    _omit(d, '이자 지급·원금 상환 방법', r'^이자지급방법$', r'^원금상환방법$')


@layout('자기주식처분결정', '자기주식취득결정')
def own_shares(d: Doc, o: Out):
    act = '처분' if '처분' in d.report_nm else '취득'
    o.kv(f'{act}할 주식', _kinds(d, rf'^{act}예정주식'))
    price = _kinds(d, r'주식의?가격$|주식가격')
    o.kv(f'{act} 금액', _kinds(d, rf'^{act}예정금액') + (f' (1주당 {price})' if price else ''))
    o.kv(f'{act} 기간', period(d.raw(rf'(?:{act}|예상|예정)기간>시작일$'), d.raw(rf'(?:{act}|예상|예정)기간>종료일$')))
    _tail(d, o, (f'{act} 목적', rf'{act}목적$'))
    ways = [(f, f.sub[-1]) for f in d.fields if re.match(rf'^{act}방법>', f.key) and num(f.value) and not f.used]
    for f, _ in ways:
        f.item.used = True
    way = d.val(rf'^{act}방법$')
    name = lambda s: re.sub(r'\s+', '', re.sub(r'\(.*?\)', '', s)).replace('을통한매도', '').replace('기타', '기타(직접 교부 등)')
    o.kv(f'{act} 방법', ', '.join(name(n) for _, n in ways) or way)
    _tail(d, o, ('처분 상대방', r'^처분상대방$'), ('중개업자', r'위탁투자중개업자$'))
    _own_now(d, o)
    o.kv(f'{act} 결정일', d.val(rf'^{act}결정일$|^이사회결의일'))
    if act == '취득':
        o.kv('하루에 살 수 있는 한도', re.sub(r'(\d)(?=$|, )', r'\1주', _kinds(d, r'^1일매수주문수량한도')))
        _limit(d, o)


def _own_now(d: Doc, o: Out):
    """지금 가진 자기주식 — 표 대신 합계 한 줄"""
    got = {}
    for kind in ('보통', '기타'):
        n = sum(num(f.value) or 0 for f in d.fields if re.search(rf'보유현황>.*{kind}주식?$', f.key) and not f.blank)
        if n:
            got[kind] = n
    pct = [f for f in d.fields if re.search(r'보유현황>.*비율$', f.key) and num(f.value)]
    ratio = sum(num(f.value) for f in pct)
    if got:
        o.kv('지금 가진 자사주', ', '.join(f'{k}주 {_plain(n)}주' for k, n in got.items()) + (f' (발행주식의 {ratio:g}%)' if ratio else ''))
    d.drop(r'보유현황>')
    for g in d.nodes:
        if isinstance(g, Grid) and not g.used and re.search(r'기초\s*수량', ' '.join(g.head)):
            g.used = True


@layout('자기주식취득신탁계약체결결정')
def trust_open(d: Doc, o: Out):
    o.kv('계약 금액', d.val(r'^계약금액$'))
    o.kv('계약 기간', period(d.raw(r'^계약기간>시작일$'), d.raw(r'^계약기간>종료일$')))
    _tail(d, o, ('목적', r'^계약목적$'))
    price = _kinds(d, r'^취득하고자하는주식의가격')
    o.kv('살 주식', _kinds(d, r'^취득예정주식') + (f' (1주당 {price} 기준)' if price else ''))
    o.kv('맡긴 곳', d.val(r'^계약체결기관$'))
    broker = d.val(r'^위탁투자중개업자$')
    if broker and broker not in ''.join(o.lines):
        o.kv('중개업자', broker)
    o.kv('계약일', d.val(r'^계약체결예정일자$'))
    _own_now(d, o)
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    _limit(d, o)


def _limit(d: Doc, o: Out):
    """자기주식 취득금액 한도 — 계산표 대신 결과만"""
    f = next((f for f in d.fields if re.search(r'^자기주식취득금액한도', f.key) and not f.used and num(f.value)), None)
    if f:
        f.item.used = True
        o.kv('자사주를 살 수 있는 한도', won(num(f.value)))
        d.drop(r'^순자산액|^자본금의액|자본준비금과이익준비금|미실현이익|^소계|(?:정기주주총회|이사회)에서결의된|신탁계약(?:의계약)?금액|처분한금액|처분주식의취득원가|기타법률|취득금액$|배당가능이익한도')


@layout('자기주식취득신탁계약해지결정')
def trust_close(d: Doc, o: Out):
    a, b = d.val(r'^계약금액>해지전$'), d.val(r'^계약금액>해지후$')
    o.kv('계약 금액', a + (f' → {b}' if b else ''))
    _tail(d, o, ('해지 사유', r'^해지목적$'))
    o.kv('해지일', d.val(r'^해지예정일자$'))
    o.kv('계약 기간', period(d.raw(r'^해지전계약기간>시작일$'), d.raw(r'^해지전계약기간>종료일$')))
    o.kv('돌려받을 주식', _kinds(d, r'^해지예정주식'))
    _tail(d, o, ('돌려받는 방법', r'반환방법$'))
    o.kv('맡긴 곳', d.val(r'^해지기관$'))
    _own_now(d, o)
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))


@layout('신탁계약에의한취득상황보고서', '신탁계약해지결과보고서')
def trust_report(d: Doc, o: Out):
    """자기주식 신탁 결과 — 날짜별 매수표 대신 합계"""
    end = '해지' in d.report_nm
    for r in d.grid(r'계약해지금액') if end else []:
        o.kv('해지한 계약', ' '.join(x for x in (_cell(r, r'종류'), fmt(_cell(r, r'계약해지금액'), '원'), dates(_cell(r, r'일자|일$|해지일'))) if x))
    unit = next((d.unit_of(n) for n in d.nodes if isinstance(n, Grid) and not n.used and re.search('수량', re.sub(r'\s+', '', ' '.join(n.head)))), '')
    rows = d.grid(r'수량', r'금액|총가액')
    days = sorted(x for x in (dates(next(iter(r.values()))) for r in rows) if re.match(r'^\d{4}-', x))
    total = next((r for r in rows if re.sub(r'\s+', '', next(iter(r.values()))) in ('계', '합계', '총계')), rows[-1] if rows else {})
    qty, money = _cell(total, r'취득수량|^수량'), _cell(total, r'총가액|금액\(A\)|^금액')
    q, m = num(qty), num(money)
    m = m * _SCALE.get(unit, 1) if m else m
    if q:
        o.kv('산 자사주', f'{_plain(q)}주' + (f', {won(m)}' if m else '') + (f' (평균 {_plain(round(m / q))}원)' if m else ''))
    if days:
        o.kv('산 기간', period(days[0], days[-1]))
    pct = _cell(total, r'비율')
    o.kv('계약 금액 대비', f'{pct}%' if pct else '')
    for r in d.grid(r'취득예정금액', r'취득가액총액'):
        o.kv('다 사지 못한 이유', _cell(r, r'사유$'))
    for n in d.nodes:                               # 보유현황 표 — 합계의 수량·비율
        if isinstance(n, Grid) and not n.used and re.search('보유', re.sub(r'\s+', '', ' '.join(n.head))) and '변동내역' not in re.sub(r'\s+', '', ' '.join(n.head)):
            r = dict(zip([re.sub(r'\s+', '', h) for h in n.head], n.rows[-1])) if n.rows else {}
            have, ratio = _cell(r, r'계\(A\+B\)수량|^합계수량'), _cell(r, r'계\(A\+B\)비율|^합계비율')
            o.kv('지금 가진 자사주', f'{have}주' + (f' (발행주식의 {ratio}%)' if ratio else '') if have else '')
            n.used = True
        elif isinstance(n, Grid) and not n.used and '변동내역' in re.sub(r'\s+', '', ' '.join(n.head)):
            n.used = True
            moved = [r for r in n.rows if not any('변동없음' in re.sub(r'\s+', '', c) for c in r) and re.sub(r'\s+', '', r[0]) not in ('계', '합계')]
            for r in moved:
                a, b = (num(x) for x in (r[2:4] if len(r) > 3 else ('', '')))
                if a is None or b is None:
                    o.bullet('최대주주 쪽 지분 변동: ' + ', '.join(c for c in r if not is_blank(c)))
                elif a != b:                     # 그대로인 사람은 적지 않는다
                    o.bullet(f'최대주주 쪽 지분 변동: {r[0]} {_plain(a)}주 → {_plain(b)}주' + (f' ({_flat(r[4])})' if len(r) > 4 and not is_blank(r[4]) else ''))
    o.kv('맡긴 곳', next((f.text() for f in d.fields if f.key == '회사명' and not f.blank), ''))
    d.note('날짜별 매수 내역')
    d.drop(r'^명칭$|^주소$|고유번호|^신탁업자')
    d.cut(r'발행인의\s*명칭|체결\s*보고에\s*관한|해지보고에\s*관한')
    d.hide(r'신탁계약(?:등)?에\s*의한\s*취득상황')


@layout('자기전환사채만기전취득결정', '자기전환사채매도결정', '자기신주인수권부사채', '자기교환사채만기전취득')
def own_bond(d: Doc, o: Out):
    act = '매도' if '매도' in d.report_nm else '취득'
    seq, kind = d.val(r'^사채의종류>회차$'), d.raw(r'^종류$|^사채의종류>종류$').replace('\n', ' ')
    o.kv('사채', ' '.join(x for x in (f'제{seq}회' if seq and not seq.startswith('제') else seq, kind) if x))
    o.kv(f'{act} 금액', d.val(rf'^{act}금액>금액'))
    face = d.val(rf'^{act}대상사채의권면\(전자등록\)금액$|권면\(전자등록\)금액$')
    whole = d.val(r'^사채의권면\(전자등록\)총액$')
    o.kv('사채 원금', face + (f' (발행 {whole})' if whole and whole != face else ''))
    o.kv(f'{act} 방법', d.val(rf'^{act}방법$'))
    _tail(d, o, (f'{act} 사유', r'취득사유$|매도목적$'), ('앞으로의 처리', r'^향후처리(?:계획|방법)$'))
    o.kv('대금 지급일' if act == '취득' else '대금 받는 날', d.val(r'지급\(예정\)일$|수령\(예정\)일$'))
    o.kv(f'{act} 결정일', d.val(rf'^{act}결정일$'))
    _tail(d, o, ('금액 산정 근거', r'산정\s*근거$'), ('취득 자금', r'취득자금의원천$'))
    o.kv('전환가액', d.val(r'보고일현재(?:전환|행사|교환)가액$'))
    who, n, pct = (d.val(rf'주식>?{k}$') for k in ('종류', '주식수', '주식총수대비비율'))
    n = n if n.endswith('주') or not n else n + '주'
    o.kv('전환하면 나올 주식', n + (f' (주식총수의 {pct})' if pct else ''))
    o.kv('전환 청구 기간', period(d.raw(r'청구기간>시작일$|행사기간>시작일$'), d.raw(r'청구기간>종료일$|행사기간>종료일$')))
    a, b = d.val(r'^사채발행일자$'), d.val(r'^사채만기일$')
    o.kv('발행일과 만기일', ', '.join(x for x in (a and f'{a} 발행', b and f'{b} 만기') if x))
    o.gap()
    _receivers(d, o, '판 곳' if act == '취득' else '사는 곳', r'^매도자|^매수자|성명', r'권면(?:\(전자등록\))?금액', '원')
    _backers(d, o, '판 곳 정보' if act == '취득' else '사는 곳 정보')
    d.hide(r'^\W*매[도수]자 중 (?:법인 또는 단체|회사의 최대주주)|^\W*\(?1?\)?\s*법인 또는 단체에 관한 기본정보')
    d.drop(r'^사채발행방법$|전환비율$')


def _option_names(s: str):
    k = re.sub(r'\s+', '', s)
    for pat, name, unit in ((r'해당상장회사', '받는 사람(이 회사)', '명'), (r'관계회사', '받는 사람(관계회사)', '명'), (r'총부여현황', '지금까지 부여한 주식', '주'),
                            (r'^\W*\d*\W*당해부여주식', '부여 주식', '주'), (r'행사기간.*시작일$', '행사 시작일', ''), (r'행사기간.*종료일$', '행사 종료일', '')):
        if re.search(pat, k) and '투자판단' not in k and not ('해당상장회사' in k and '관계회사' in k):
            return name, unit
    return None


@layout('주식매수선택권부여에관한신고', names=_option_names)
def stock_option(d: Doc, o: Out):
    who = ', '.join(f'{label} {_plain(n)}명' for label, pat in (('이 회사', r'^부여대상자.*해당상장회사'), ('관계회사', r'^부여대상자.*관계회사')) for n in [num(d.raw(pat))] if n)
    o.kv('받는 사람', who)
    o.kv('부여 주식', _kinds(d, r'^당해부여주식'))
    o.kv('행사가격', _kinds(d, r'행사가격'))
    o.kv('행사 기간', period(d.raw(r'행사기간>시작일$'), d.raw(r'행사기간>종료일$')))
    o.kv('부여 방법', d.val(r'^부여방법$').replace(' ,', ','))
    by = d.val(r'^부여결의기관$')
    o.kv('부여일', d.val(r'^부여일자$') + (f' ({by} 결의)' if by else ''))
    o.kv('지금까지 부여한 주식', _kinds(d, r'^당해부여후총부여현황'))
    d.drop(r'^부여근거$|^이사회결의일|^정관의근거$|^\[?대상자별부여내역')
    groups, kinds = {}, set()
    for r in d.grid(r'부여대상자명', r'부여주식'):
        n = sum(num(v) or 0 for k, v in r.items() if '부여주식' in k)
        name, rel, memo = (re.sub(r'\s+', ' ', _cell(r, p)) for p in (r'부여대상자명', r'관계', r'비고'))
        if not n or re.sub(r'\s+', '', name) in ('합계', '계'):
            continue
        hidden = re.match(r'^[Oo0○ㅇ*]{2,}', name)
        many = 1 + int(m.group(1)) if (m := re.search(r'외\s*(\d+)', name)) else int(m.group(1)) if (m := re.search(r'등\s*(\d+)\s*명', name)) else 1
        split = re.findall(r'주\s*(\d)\s*\)\s*([\d,]+)\s*주(?=\s|,|$)', memo)      # 행사 기간이 다른 몫 — '주1) 3,000주 주2) 7,000주'
        memo = '' if re.match(r'^\(?\s*주\s*\d', memo) else memo
        g = groups.setdefault(('' if hidden else name, rel, memo), [0, 0, Counter()])
        g[0] += many
        g[1] += n
        g[2].update({no: num(v) for no, v in split})
        kinds.add(rel)
    if groups:
        o.head('대상자별')
        tags = {no for _, _, c in groups.values() for no in c}
        told = {no: (n, t) for n in _below(d, d.last) for no, t in _footnotes(n.text) if no in tags} if tags else {}
        for (name, rel, memo), (many, n, c) in groups.items():
            share = ', '.join(f'주{no}) {_plain(v)}주' for no, v in sorted(c.items())) if set(c) <= set(told) else ''
            o.bullet((f'{name} ({rel})' if name and rel else name or f'{rel} {many}명') + f' {_plain(n)}주' + (f': {share}' if share else f' ({dates(memo)})' if memo else ''))
        for no, (n, t) in sorted(told.items()):
            o.bullet(f'주{no}) {_flat(t)}')
            n.text = '\n'.join(ln for ln in n.text.split('\n') if t.split('\n')[0] not in ln)
        o.gap()
    _skip_parts(d, ('행사가격 산정·조정 방식', r'행사가격|조정'), ('공정가치 산정 방법', r'공정가치|주요\s*가정'), ('', r'부여\s*(?:근거|결의|방법)|^기타'))
    d.hide(r'(?m)^\W*(?:\d\W+)?(?:신주\s*교부|자기주식\s*(?:교부|지급)|차액\s*보상)\W*$')      # '부여 방법'에 적었다
    if any(c for _, _, c in groups.values()):
        d.hide(r'(?m)^\W*대상자별\s*행사\s*기간\W*$')
    for g in d.nodes:
        if isinstance(g, Grid) and not g.used and re.search(r'이자율|변동성', ' '.join(g.head)):
            g.used = True
            d.note('공정가치 산정 방법')
    d.hide(r'공정가치|성명은\s*기재하지')


def _checked(text: str) -> list:
    """'□ 경영권안정 ■ M&A □ 기타' → ['M&A']"""
    return [x for x in (re.sub(r'\s*[-–]?\s*내용\s*[:：].*$', '', m, flags=re.S).strip(' -·\n') for m in re.findall(r'[■☑▣]\s*([^□■☐☑▣]+)', text)) if x]


@layout('공개매수신고서', '공개매수설명서')
def tender(d: Doc, o: Out):
    """공개매수 — 신고서 맨 앞 요약정보만. 뒤의 수백 쪽은 원문에"""
    name = rel = ''
    for f in [f for f in d.fields if f.key == '공개매수자' and not f.used][:3]:
        f.item.used = True
        t = re.sub(r'\s+', ' ', f.value)
        m = re.search(r'성명\s*[:：]\s*(.+?)(?=\s*[■□]|$)', t)
        name = name or (m.group(1) if m else '')
        rel = rel or (', '.join(x for x in _checked(t) if not x.startswith('기타')) if '관계' in t else '')
    o.kv('공개매수하는 곳', name + (f' ({rel})' if rel else ''))
    o.kv('대상 회사', d.val(r'^공개매수대상회사명$'))
    o.kv('매수 가격', d.val(r'^공개매수대상주식등>매수가격$'))
    o.kv('매수 예정 수량', d.val(r'^공개매수대상주식등>매수예정수량'))
    o.kv('기간', re.sub(r'(\d)\s*-\s*(?=\d{4})', r'\1 ~ ', dates(d.raw(r'^공개매수기간$').replace('\n', ' '))))
    goal = d.raw(r'^공개매수목적$')
    o.kv('목적', ', '.join(_checked(goal)))
    was, now = (_tender_stake(d, w) for w in ('신고서제출일현재', '공개매수후'))
    o.kv('보유 지분', was + (f' → 공개매수 뒤 {now}' if now else ''))
    o.kv('사무취급자', d.val(r'^사무취급자$'))
    m = re.search(r'내용\s*[:：]\s*(.+)', goal, re.S)
    o.prose('목적 설명', re.sub(r'(?m)^\s*(공개매수\s*(?:의\s*대상이\s*되는|제외)\s*주식)\s*$', r'[\1]', m.group(1)) if m else '')
    o.prose('조건', d.raw(r'^공개매수조건$'))
    notes = []
    for f in d.fields:                           # 요약정보 바로 아래 '주1)' '주2)'
        if re.match(r'^주\d\)?$', f.key) and not f.used and not f.blank:
            notes.append(f.value)
        elif notes:
            break
    if notes:
        o.prose('참고', '\n'.join(f'- {re.sub(chr(10), " ", t)}' for t in notes))
    d.close()
    d.note('공개매수자 정보·자금 조달·응모 방법 등 신고서 전문')


def _tender_stake(d: Doc, when: str) -> str:
    n, pct = d.val(rf'^보유주식등>{when}.*보유수량'), d.val(rf'^보유주식등>{when}.*보유비율$')
    return re.sub(r'^보통주식?\s*[:：]\s*', '', n) + (f' ({pct})' if n and pct else '')


@layout('공개매수에관한의견표명서')
def tender_opinion(d: Doc, o: Out):
    o.kv('이사회 의견', d.val(r'의견$'))
    o.kv('공개매수하는 곳', d.val(r'^공개매수자$'))
    o.kv('대상 회사', d.val(r'^대상회사$'))
    o.kv('공개매수 대상', d.val(r'^공개매수대상$'))
    o.kv('공개매수 가격', d.val(r'^공개매수가격$'))
    o.kv('기간', d.val(r'^공개매수기간$'))
    rows = d.grid(r'(?:반대|찬성|권고|의견)\S{0,4}[사이]유$')
    if rows:
        o.head('이유')
        for r in rows:
            o.bullet(_flat(_cell(r, r'[사이]유$')))
            if _cell(r, r'^(?:요지|내용|설명)$'):
                o.bullet(_flat(_cell(r, r'^(?:요지|내용|설명)$')), 1)
        o.gap()
    d.close()
    d.note('의견표명서 전문')


_MOTION = r'(?:호\s*(?:의\s*안|안\s*건)?|의\s*안)\s*[:：.)]'      # '제1호 의안 :' · '제4-1 의안 :' · '제1호.'


def _agenda(text: str) -> list:
    """'제1호 의안 : …' 목록 — 하위 의안(제2-1호)은 한 단계 아래"""
    got, bare = [], lambda s: re.sub(r'\W+', '', s)
    who = lambda s: (re.findall(r'\(\s*(?:후보자?\s*[:：]?\s*)?([가-힣]{2,5})\s*\)', s) or re.findall(r'(?:이사|감사|위원)\s+([가-힣]{2,4})\s*(?:\([^)]*\)\s*)?(?:재|신규)?\s*(?:선임|해임|연임)', s) or [''])[-1]
    for m in re.finditer(rf'제?\s*(\d+(?:\s*-\s*\d+)*)\s*{_MOTION}\s*(.+?)(?=\s*제?\s*\d+(?:\s*-\s*\d+)*\s*{_MOTION}|\n|$)', text):
        no, title, after = re.sub(r'\s+', '', m.group(1)), m.group(2), text[m.end():m.end() + 400]
        wrapped = re.match(rf'(?:\n\s*(?!\W*제?\s*\d+(?:\s*-\s*\d+)*\s*{_MOTION}|□|(?:\d+|[가-하])\s*[.)]|[-※*<(\[])[^\n]{{2,160}}?){{1,3}}?의\s*건', after)
        if '건' not in title and wrapped:        # '제 17기 (2025년 …)' 다음 줄의 '재무상태표 … 승인의 건'
            tail = re.match(r'[^\n]*', after[wrapped.end():]).group(0)
            title, after = f"{title} {' '.join(wrapped.group(0).split())}{tail}", after[wrapped.end() + len(tail):]
        title = re.sub(r'(?<=건)(\s*\([^)]*\))?\s*(?:\d\s*\.\s*[가-힣].*|[가-하]\s*\.?|[①-⑳])$', r'\1', re.sub(r'\s+', ' ', title).strip(' -·ㆍ'))
        notes = []                               # 의안 바로 아래의 '※ 주주제안' · '- 현금배당(예정): 600원/주'
        for ln in after.lstrip('\n').split('\n')[:3]:
            note = re.match(r'^\s*[-·•※*☞(<]*\s*((?:주주\s*제안|현금\s*배당|배당금|(?:1|일)?\s*주당|이사회\s*안)[^\n]{0,60}?)[\s)>]*$', ln)
            if not note:
                break
            notes.append(re.sub(r'\s+', ' ', note.group(1)))
        title += f" ({', '.join(notes)})" if notes else ''
        near = [t for n, t in got if n == no]
        typo = near and got[-1][0] == no and (who(title) != who(got[-1][1]) and who(title) and who(got[-1][1]) or difflib.SequenceMatcher(None, bare(title), bare(got[-1][1]), autojunk=False).ratio() < 0.4)
        if title and (not near or typo and bare(title) not in bare(got[-1][1])):      # 번호를 잘못 적어 같은 번호가 잇따른 두 의안
            got.append((no, title))
    return sorted(got, key=lambda x: [int(n) for n in x[0].split('-')])


def _agenda_changes(old: str, new: str) -> list:
    """의안 목록을 고친 정정 — 번호는 밀리기 마련이라 이름으로 견주어 넣은 의안·뺀 의안만. [] = 번호나 순서만 바뀜, None = 의안 목록이 아니다"""
    a, b = ([t for _, t in _agenda(x)] for x in (old, new))
    if len(b) < 2 or not a:
        return None
    bare = lambda s: re.sub(r'\W+', '', s)
    gone, come = [t for t in a if bare(t) not in {bare(x) for x in b}], [t for t in b if bare(t) not in {bare(x) for x in a}]
    out, short = [], lambda s: re.sub(r'\([^()]*\)', '', s)
    like = lambda g, t: max(difflib.SequenceMatcher(None, bare(f(g)), bare(f(t)), autojunk=False).ratio() for f in (str, short))
    for t in come:
        best = max(gone, key=lambda g: like(g, t), default='')
        if best and like(best, t) > 0.75:
            gone.remove(best)
            out.append(_inline(best, t) or f'{best} → {bold(t)}')
        else:
            out.append(f'(추가) {t}')
    out += [f'(삭제) {t}' for t in gone]
    dull = rf'(?m)^.*제?\s*\d+(?:\s*-\s*\d+)*\s*{_MOTION}.*$|^[\W\d]*(?:[가-하]\s*\.)?\s*(?:회의\s*(?:의\s*)?목\s*적\s*사\s*항|(?:보\s*고|결\s*의?|부\s*의)\s*(?:사\s*항|안\s*건))\W*$'
    return out + [t for t, _ in _prose_changes(*(re.sub(dull, '', x) for x in (old, new))) if t]


@layout('주주총회소집공고')
def meeting_call(d: Doc, o: Out):
    """주총 소집공고 — 일시·장소·의안만(뒤의 사업 개요·이사회 활동내역 수십 쪽은 원문에)"""
    stop = next((i for i, n in enumerate(d.nodes) if isinstance(n, Text) and re.match(r'^[ⅠI1]\s*\.\s*(?:사외|독립)이사', n.text)), len(d.nodes))
    text = '\n'.join(n.text for n in d.nodes[:stop] if isinstance(n, Text) and not n.used)
    name = re.search(r'\(?\s*(제\s*\d+\s*기\s*(?:정기|임시)\s*주주총회)', text)
    o.kv('주주총회', re.sub(r'제 ?(\d+) ?기', r'제\1기', re.sub(r'\s+', ' ', name.group(1))) if name else '')
    for label, pat in (('일시', r'일\s*시'), ('장소', r'장\s*소')):
        m = re.search(pat + r'\s*[:：]\s*(.+?)(?=\s*\d\s*\.\s*(?:장\s*소|회의|의안|목적|보고)|\n|$)', text)
        o.kv(label, dates(m.group(1).strip()) if m else '')
    vote = re.search(r'전자투표\s*(?:행사)?[^\n:：]{0,14}기간\s*[:：]?\s*(\d{4}\s*[년.-][^\n(]+)', '\n'.join(n.text for n in d.nodes if isinstance(n, Text)))
    o.kv('전자투표 기간', _days(vote.group(1)) if vote else '')
    items = _agenda(text)
    if items:
        o.head('의안')
        for no, title in items:
            o.bullet(f'제{no}호 {title}', 1 if '-' in no else 0)
        o.gap()
    keep = _motions(d, o)
    d.close()
    for n in keep:
        n.used = False
    d.note('사업 개요, 이사 활동과 보수')


def _spaced(s: str) -> str:
    """띄어쓰기 없이 적힌 주총 목적사항 — '이사의선임' → '이사의 선임'"""
    return s if ' ' in s else re.sub(r'(?<=[가-힣])(이거나)(?=[가-힣])|(?<=[가-힣]{2})(의)(?=[가-힣]{2})|(중요한|다른)(?=[가-힣])', lambda m: m.group(0) + ' ', re.sub(r'(?<=[가-힣])또는(?=[가-힣])', ' 또는 ', s))


@layout('의결권대리행사권유참고서류')
def proxy(d: Doc, o: Out):
    who, rel = d.val(r'^권유자$'), d.val(r'^회사와의관계$')
    o.kv('권유자', who + (f' (회사와의 관계: {rel})' if rel else ''))
    o.kv('주주총회', re.sub(r'(?<=\d)\s+(?=[시분])', '', d.val(r'^일시$')) or d.val(r'^주주총회일$'))
    o.kv('장소', _flat(d.raw(r'^장소$')))
    o.kv('전자투표 기간', _days(d.raw(r'^전자투표기간$')))
    o.kv('위임장을 받는 기간', period(d.raw(r'^권유시작일$'), next((_cell(r, r'권유종료일') for r in d.grid(r'권유종료일')), '')))
    o.kv('권유 취지', d.raw(r'^권유취지$').replace('\n', ' '))
    goals, on = [], False
    for n in d.nodes:
        if isinstance(n, Item) and '목적사항' in re.sub(r'\s+', '', ' '.join(n.path)):
            goals.append(n.value)
            on = True
        elif on and isinstance(n, Text) and n.text.startswith('□'):
            goals.append(n.text)
        elif on:
            break
    items = _agenda('\n'.join(n.text for n in d.nodes if isinstance(n, Text)))
    if items and items[0][0].split('-')[0] == '1':
        o.head('의안')
        for no, title in items:
            o.bullet(f'제{no}호 {title}', 1 if '-' in no else 0)
        o.gap()
    else:
        o.kv('주총 목적사항', ', '.join(re.sub(r'^영업의 전부.*', '영업양수도', re.sub(r'^기타\s*주주총회의\s*목적사항$', '기타', _spaced(re.sub(r'\s+', ' ', g).strip('□ ')))) for g in goals))
    keep = _motions(d, o)
    d.close()
    for n in keep:
        n.used = False
    d.note('위임 방법')


_ARTICLE = re.compile(r'^\s*[<\[【]?\s*(부\s*칙(?=\s*[<>\[\]【】(제\d\n]|\s*$)|(?<![<\[【])제\s*\d+\s*조(?:\s*의?\s*\d+(?=\s*[(\[【\n]))?\s*(?:[(\[【][^)\]】\n①]{1,40}(?:[)\]】]|(?=①)))?)\s*[>\]】]?\s*')
_BOXED_ARTICLE = re.compile(r'^\s*[\[【<]\s*(제\s*\d+\s*조(?:\s*의\s*\d+)?)\s*[\]】>]\s*([^\n]{1,40})(?=\n|$)')      # '[제 29 조] 이사의 수'
_NOT_SO = re.compile(r'^(?:[-–—\s]*|(?:내용\s*)?없\s*음|(?:관계|해당\s*(?:사항)?)\s*없음|미\s*해당|부|무|X|x|아니오|N)\W*$')
_LAW = re.compile(r'상법|표준\s*정관|법령|법률|명칭|개정\s*(?:사항|내용)?\s*반영|조문\s*정비|시행일|경과')      # 어느 회사나 같은 까닭으로 고치는 조문


def _motions(d: Doc, o: Out) -> list:
    """'주주총회 목적사항별 기재사항'(소집공고 · 위임장 권유 서류) — 정관의 어디를 어떻게 고치는지, 후보자가 누구인지, 보수한도가 얼마인지.
    나머지 의안(주식 병합 · 영업양도 등)의 내용은 돌려준다 → 공통 규칙으로 적는다"""
    at = next((i for i, n in enumerate(d.nodes) if isinstance(n, Text) and n.level and re.search(r'목적사항별\s*기재사항', n.text)), None)
    parts, keep, seen = [], [], set()
    for n in d.nodes[at + 1:] if at is not None else []:
        line = n.text.strip() if isinstance(n, Text) else ''
        if n.level and re.search(r'사업보고서\s*및\s*감사보고서\s*첨부|^※', line) if line else False:
            break
        own = re.match(rf'^\W*제\s*\d+\s*{_MOTION}\s*([^\n]+)', line) if parts and parts[-1][1] else None
        first, _, more = line.partition('\n')
        if line.startswith('□') and (n.level or re.fullmatch(r'□[^:：]{2,50}(?:건|승인|선임|해임|변경|부여|감액|전입)\W*', first)):
            parts.append((_spaced(re.sub(r'\s+', ' ', line if n.level else first).strip('□ ')), []))
            if more and not n.level:
                n.text = more
                parts[-1][1].append(n)
        elif own and _matter(own.group(1)) != _matter(parts[-1][0]) and any(isinstance(x, (Grid, Item)) for x in parts[-1][1]):
            parts.append((own.group(1), [n]))
        elif parts:
            parts[-1][1].append(n)
    for title, nodes in parts:
        if '정관' in title:
            _charter(nodes, o)
        elif '선임' in title:
            _nominees(title, nodes, o, seen)
        elif '매수선택권' in title and _option_grant(d, nodes, o):
            pass
        elif _matter(title) == '보수':
            _pay_cap(title, nodes, o)
        elif _matter(title) == '재무제표':
            d.note('재무제표')
        elif '영업' in title and '양' in title:
            _transfer(d, nodes, o)
        else:
            keep += _motion(d, _rules(d, nodes), '' if re.search(r'^기타|목적사항', title) else title)
    o.gap()
    return keep


def _matter(title: str) -> str:
    """의안의 갈래 — '이사의 보수한도 승인' → '보수' · '임원 보수 규정 개정' → '' """
    if re.search(r'매수선택권', title):
        return '매수선택권'
    return next((k for k, pat in (('정관', r'정관'), ('선임', r'선임'), ('보수', r'보수(?!.*(?:규정|규칙|기준))'), ('재무제표', r'재무제표|이익잉여금\s*처분|결손금\s*처리'), ('영업', r'영업.*양')) if re.search(pat, title)), '')


def _rules(d: Doc, nodes: list) -> list:
    """임원 퇴직금 규정처럼 전·후 표를 붙인 의안 — 표를 그 자리에서 '• 제1조(목적): 까닭 / - 바뀐 글'로 바꾼다"""
    out, flat = [], False
    for n in nodes:
        if isinstance(n, Text) and re.match(r'^\W*변경\s*전\s*(?:내용)?\s*변경\s*후\s*(?:내용)?\W*$', n.text):
            flat = True                          # 표가 글로 풀려 옛 조문과 새 조문이 섞인 것 — 옛 글을 지금 내용으로 읽게 된다
            d.note('규정의 전·후 조문')
            continue
        flat = flat and not (n.level or re.search(r'호\s*의\s*안', n.text)) if isinstance(n, Text) else False
        if flat:
            continue
        if _tables([n], r'^변경전', r'^변경후'):
            part = Out()
            _charter([n], part, '')
            d.nodes.insert(d.nodes.index(n), Ready([x for x in part.lines if x]))
            n = d.nodes[d.nodes.index(n) - 1]
        out.append(n)
    return out


def _option_grant(d: Doc, nodes: list, o: Out) -> bool:
    """주식매수선택권 — 몇 명에게 몇 주를, 얼마에, 언제부터. 남은 수량과 지난 부여 내역은 원문에"""
    who = [(_cell(r, r'^성명'), _digits(_cell(r, r'주식수$')), [x for x in (_cell(r, r'^직위|^관계'), _cell(r, r'^직책')) if x and not is_blank(x)])
           for t in _tables(nodes, r'^성명', r'주식수$')[:1] for r in t if not re.match(r'^\W*(?:[총합소]\s*)?(?:계|\d+\s*명|총)', _cell(r, r'^성명').strip())]
    terms = [(re.sub(r'\s+', '', _cell(r, r'^구분$')), _cell(r, r'^내용$')) for t in _tables(nodes, r'^구분$', r'^내용$')[:1] for r in t]
    if not who and not terms:
        return False
    o.head('주식매수선택권 부여')
    total = sum(n or 0 for _, n, _ in who)
    if who:
        o.bullet(f'받는 사람 {len(who)}명' + (f', 모두 {_plain(total)}주' if total else ''))
        for name, n, job in who if len(who) <= 5 else ():
            o.bullet(re.sub(r'\s+', ' ', name) + (f" ({', '.join(' '.join(x.split()) for x in job)})" if job else '') + (f' {_plain(n)}주' if n else ''), 1)
    for label, pat in (('부여 방법', r'^부여방법'), ('주식 종류와 수', r'^교부할'), ('행사가격과 기간', r'^행사가격|^행사기간')):
        got = [t for k, v in terms if re.match(pat, k) and not (label == '주식 종류와 수' and total) for _, t in paragraphs(v)]
        if len(got) == 1:
            o.bullet(f'{label}: {got[0]}')
        elif got:
            o.bullet(label)
            for t in got:
                o.bullet(t, 1)
    d.note('주식매수선택권의 다른 조건과 지난 부여 내역')
    return True


def _charter(nodes: list, o: Out, title: str = '정관 변경'):
    """정관(이나 규정) 변경 전·후 표 — 조문마다 왜, 무엇이 바뀌는지만"""
    out = []
    for r in (r for t in _tables(nodes, r'^변경전', r'^변경후') for r in t):
        a, b, why = _cell(r, r'^변경전'), _cell(r, r'^변경후'), r.get('변경의목적') or _cell(r, r'목적$|사유$|비고$')
        a, b = ('' if is_blank(x) or _NOT_SO.match(x) or re.match(r'^\W*신\s*설\W*$', x) else _BOXED_ARTICLE.sub(lambda m: f'{m[1]}({m[2].strip()})', x) for x in (a, b))
        b = re.sub(r'(?<=\S)[^\S\n]*[<(\[]\s*삭\s*제\s*[>)\]][^\S\n]*(?=\S)', ' ', b)      # 문장 가운데 뺀 자리에 적은 '<삭제>'
        if not (a or b) or re.sub(r'\W+', '', a) == re.sub(r'\W+', '', b):
            continue
        why = _listed(why)
        ma, mb = _ARTICLE.match(a), _ARTICLE.match(b)
        name = re.sub(r'\s+', ' ', (mb or ma).group(1)) if mb or ma else ''
        name = '부칙' if re.match(r'^부\s*칙$', name) else re.sub(r'^제\s*(\d+)\s*조', r'제\1조', name)
        a, b = (re.sub(r'^\s*(?:[①-⑳]|\W*\d{4}\s*[.년]\s*\d{1,2}\s*[.월]\s*\d{1,2}\s*[.일]?\s*(?:개정|시행)?\W*)\s*\n', '', x[m.end():] if m else x) for x, m in ((a, ma), (b, mb)))
        why = '' if _NOT_SO.match(why) else why
        if (name, b) in [(x[0], x[3]) for x in out]:      # 의안마다 되풀이한 같은 부칙
            continue
        if not name and out and why in (out[-1][1], '') and re.match(r'^\s*(?:[②-⑳]|\d+\s*[.)])', b or a):
            out[-1] = out[-1][:2] + tuple(f'{x}\n{y}'.strip() for x, y in zip(out[-1][2:], (a, b)))
            continue
        out.append((name + ('' if a or not b or name == '부칙' else ' 신설') + (' 삭제' if a and not b else ''), why, a, b))
    if out and title:
        o.head(title)
    for name, why, a, b in out:
        o.bullet(': '.join(x for x in (name, why) if x) or '문구 변경')
        at = len(o.lines)
        rows = '목적' in name and _aims(a, b) or ([t for t, _ in _prose_changes(a, b) if t] if a and b else [p for _, p in paragraphs(b)])
        for t in rows:
            t = re.sub(r'^(\t*(?:\((?:추가|삭제)\) )?)[①-⑳]\s*', r'\1', t)
            o.bullet(t.strip('\t'), 1 + (len(t) - len(t.lstrip('\t'))))
        if name or why:
            o.trims.append((at, len(o.lines), bool(_LAW.search(why) or name == '부칙')))


def _aims(a: str, b: str) -> list:
    """사업목적 조항 — 넣고 뺀 사업만. 번호는 견주지 않고, '(생략)'으로 줄여 적은 앞 번호는 뺀 것으로 보지 않는다"""
    def items(s):
        got = re.findall(r'(?:^|\n)\s*(\d{1,3})\s*[.)]\s*([^\n]+(?:\n(?!\s*(?:\d{1,3}\s*[.)~∼]|\W*(?:생\s*략|현행|좌\s*동))).+)*)', s)
        return [(int(n), re.sub(r'\s+', ' ', t).strip()) for n, t in got if not re.match(r'^\W*(?:$|[~∼]|\d+\s*[.)]|신\s*설|생\s*략|현행|좌\s*동|삭\s*제)', t)]
    key = lambda s: re.sub(r'\W+', '', s)
    old, new = items(a), items(b)
    had, has, first = {key(t) for _, t in old}, {key(t) for _, t in new}, min((n for n, _ in new), default=0)
    short = re.search(r'생\s*략|현행|좌\s*동', b)
    return [f'(삭제) {t}' for n, t in old if key(t) not in has and not (short and n < first)] + [f'(추가) {t}' for _, t in new if key(t) not in had]


def _listed(text: str) -> str:
    """'- 사이닝보너스 계약\n- 콜옵션 취득' → '사이닝보너스 계약, 콜옵션 취득'. 표시 없이 이어진 줄은 한 문장으로."""
    xs = [x.strip() for x in re.split(r'\n(?=\s*[-·•])', text or '')]
    return ', '.join(x for x in (re.sub(r'\s*\n\s*', ' ', x.strip(' -·•')) for x in xs) if x)


def _seat(rows: list) -> str:
    """'사외이사 후보자 여부' 칸 — '해당'·'미해당'으로 적은 곳도, '사내이사'처럼 자리를 적은 곳도 있다"""
    for k, v in ((k, v) for r in rows for k, v in r.items() if re.match(r'^(?:독립|사외)이사', k)):
        m = re.search(r'사내이사|기타\s*비상무이사|상근감사|사외이사|독립이사', v)
        if m:
            return re.sub(r'\s+', '', m.group(0))
        if re.match(r'^\W*(?:해당|여|예|유|[OoYＯ○◯])\W*$', v):
            return '독립이사' if k.startswith('독립') else '사외이사'
    return ''


def _nominees(title: str, nodes: list, o: Out, seen: set):
    """이사·감사 후보 — 이름, 지금 하는 일, 경력. 생년월일은 싣지 않는다. seen = 앞 의안에서 이미 적은 사람."""
    who = {}
    for t in _tables(nodes, r'^후보자성명'):
        for r in t:
            who.setdefault(re.sub(r'\s+', ' ', _cell(r, r'^후보자성명')).strip(), []).append(r)
    who = {k: v for k, v in who.items() if k and not _NOT_SO.match(k)}
    if who:
        o.head('감사위원 후보' if '감사위원' in title else '감사 후보' if '감사' in title else '이사 후보')
    for name, rows in who.items():
        get = lambda pat: next((v for r in rows for v in [_listed(_cell(r, pat))] if v and not _NOT_SO.match(v)), '')
        by = get(r'^추천인')
        note = [_seat(rows), '감사위원 분리선출' if get(r'분리선출') else '', re.sub(r'^본인$', '최대주주 본인', get(r'최대주주와의관계')), f'추천 {by}' if by else '']
        if name in seen:                         # 이사로 뽑고 감사위원으로 다시 뽑는 사람
            o.bullet(f"{name} ({', '.join(x for x in note if x)}): 경력은 위와 같음" if any(note) else f'{name}: 경력은 위와 같음')
            continue
        seen.add(name)
        job = get(r'^주된직업')
        if not any(note) and not job and not get(r'^세부경력'):
            continue
        o.bullet(name + (f" ({', '.join(x for x in note if x)})" if any(note) else '') + (f': {job}' if job else ''))
        for r in rows:
            when, what = ([x.strip() for x in _cell(r, p).split('\n') if x.strip(' -')] for p in (r'^세부경력기간', r'^세부경력내용'))
            when = [re.sub(r'\s*[~∼～]\s*', ' ~ ', x).strip() for x in when]
            what = [re.sub(r'^[-·•]\s*', '', x) for x in what]
            for ln in [f"{a} {re.sub('^[(]?(?:現|前)[)]? ?|^[(]?(?:현|전)[)] ?', '', b)}" for a, b in zip(when, what)] if len(when) == len(what) else what:
                o.bullet(ln, 1)
        for label, pat in (('회사와의 최근 3년 거래', r'거래내역'), ('체납 사실', r'^체납'), ('부실기업 경영진', r'^부실기업'), ('법령상 결격 사유', r'결격')):
            if get(pat):
                o.bullet(f'{label}: {get(pat)}', 1)


def _pay(v: str) -> str:
    """'6,000,000,000' → '60억원' · '한도 4,000 백만원' → '40억원' · '12.8억' → '12억 8,000만원'"""
    m = re.match(r'^\W*(?:최고)?\s*(?:한도)?\s*(?:금)?\s*([\d,]+(?:\.\d+)?)\s*(억|백만|천|만)?\s*원*\s*$', v)
    n = num(m.group(1)) * {'억': 10 ** 8, '백만': 10 ** 6, '천': 1000, '만': 10 ** 4, None: 1}[m.group(2)] if m else 0
    return won(int(round(n))) if n >= 10 ** 6 else fmt(v, '')      # 단위를 적지 않은 작은 수는 적힌 대로


def _pay_cap(title: str, nodes: list, o: Out):
    """보수한도 — 이번 한도와 지난번 한도·실제 지급액"""
    now, got = '', {}
    for n in nodes:
        m = re.match(r'^\W*(당|전)\s*기', n.text) if isinstance(n, Text) else None
        now = m.group(1) if m else now
        if isinstance(n, Item) and now and not is_blank(n.value):
            got.setdefault(now, {})[re.sub(r'\s+', '', n.path[-1])] = n.value
    pick = lambda k, pat: next((v for name, v in got.get(k, {}).items() if re.search(pat, name)), '')
    cap = pick('당', r'최고한도액')
    if not cap:
        return
    size = re.sub(r'\s*\(\s*(?:해당\s*사항\s*없음|-|0\s*명?)\s*\)', '', pick('당', r'의수'))
    seat = '독립이사' if any('독립이사' in k for k in got.get('당', {})) else '사외이사'
    note = [re.sub(r'^(\d+)\s*명?\s*\(\s*(\d+)\s*명?\s*\)$', rf'\1명 중 {seat} \2명', re.sub(r'^\s*(\d+)\s*$', r'\1명', size))]
    note += [f'{label} {_pay(v)}' for label, v in (('전기 한도', pick('전', r'^최고한도액')), ('전기 지급액', pick('전', r'^실제'))) if v]
    if o.lines and o.lines[-1].startswith(('• ', '  - ', '    · ')):
        o.gap()
    o.kv(('감사' if '감사' in title else '이사') + ' 보수한도', _pay(cap) + (f" ({', '.join(x for x in note if x)})" if any(note) else ''))


def _transfer(d: Doc, nodes: list, o: Out):
    """영업양수도 안건 — 표가 글로 풀려 있어 뼈대가 되는 줄만 뽑는다"""
    text = '\n'.join(n.text for n in nodes if isinstance(n, Text))
    verb = '양수' if re.search(r'^\W*\d*\W*양수\s*영업', text, re.M) else '양도'
    pick = lambda pat: next((re.sub(r'\s+', ' ', m.group(1)).strip() for m in [re.search(rf'^\W*(?:\d+\s*\.\s*)?{pat}\s*[:：]?\s*(.+(?:,\n.+)*)$', text, re.M)] if m), '')
    o.head(f'영업{verb}')
    peer = next((_cell(r, r'^성명') for t in _tables(nodes, r'^성명\(상호\)') for r in t), '')
    money = _digits(pick(rf'{verb}\s*가액\s*(?:\(원\))?'))
    ask = _digits(pick(r'매수\s*예정\s*가격(?:\s*\(원\))?'))
    for label, v in (('상대방', peer), (f'{verb}하는 영업', pick(rf'{verb}\s*영업(?!\s*주요)')), ('주요 내용', pick(rf'{verb}\s*영업\s*주요\s*내용')), (f'{verb}가액', won(money) if money else ''),
                     (f'{verb} 목적', pick(rf'{verb}\s*목적')), ('계약체결일', dates(pick(rf'(?:{verb}\s*예정일자?\s*)?계약\s*체결일'))), (f'{verb}기준일', dates(pick(rf'{verb}\s*기준일'))),
                     ('주식매수청구 예정가격', f'{_plain(ask)}원' if ask else '')):
        if v:
            o.bullet(f'{label}: {v}')
    d.note('영업양수도 상세')


def _motion(d: Doc, nodes: list, title: str = '') -> list:
    """'가. 의안 제목 / 제2호 의안 : 주식 병합 승인의 건 / 나. 의안의 요지' → 의안 이름을 소제목으로, 서식의 안내 줄은 빼고"""
    out, titled = [], ''
    bare = lambda s: re.sub(r'\W+|의안제목', '', re.sub(r'^\W*[가-하]\s*\.', '', s))
    if title and not any(isinstance(n, Text) and re.match(r'^\W*제\s*\d+(?:\s*-\s*\d+)*\s*호', n.text) for n in nodes[:2]) and nodes:
        out.append(Text(title, 1))               # 의안 번호 없이 '□ 주식 병합 승인의 건'으로만 적은 것
        d.nodes.insert(d.nodes.index(nodes[0]), out[-1])
        titled = bare(title)
    for n in nodes:
        if isinstance(n, Text):
            n.text = '\n'.join(ln for ln in n.text.split('\n') if bare(ln) != titled or not titled)
            n.text = '\n'.join(ln for ln in n.text.split('\n') if not re.match(r'^\W*(?:[가-하]\s*\.\s*)?(?:의안\s*제목|의안의\s*요지|기타\s*참고\s*사항|해당\s*사항\s*없음)\W*$', ln))
            m = re.match(r'^\W*(제\s*\d+(?:\s*-\s*\d+)*\s*호)\s*(?:의\s*안|안\s*건)?\s*[:：.)]?\s*([^\n]+)(?:\n|$)', n.text)
            if m:
                no = re.sub(r'\s+', '', m.group(1))
                out.append(Text(f"{no} {m.group(2).strip().rstrip(']】>')}", 1))
                titled = bare(m.group(2))
                d.nodes.insert(d.nodes.index(n), out[-1])
                n.text = n.text[m.end():]
            if not n.text.strip():
                n.level, n.used = 0, True
                continue
            body, _, last = n.text.rpartition('\n')
            nxt = d.nodes[d.nodes.index(n) + 1:][:1]
            if nxt and isinstance(nxt[0], Grid) and len(last) < 60 and not re.search(r'[다요음임함됨]\W*$|[:：]\s*\S', last) and re.match(r'^\s*(?:\d+|[가-하])\s*[.)]', last):
                out.append(Text(re.sub(r'^\s*(?:\d+|[가-하])\s*[.)]\s*', '', last), 1))      # 표 바로 위의 '3. 주식 병합 주요 일정 (예정)'
                d.nodes.insert(d.nodes.index(n) + 1, out[-1])
                n.text = body
                if body.strip():
                    out.insert(-1, n)
                continue
        out.append(n)
    return out


@layout('사업보고서', '반기보고서', '분기보고서')
def periodic(d: Doc, o: Out):
    """정기보고서 — 정정이면 바뀐 내용만(실적 요약은 따로 붙는다)"""
    d.close()


# ── 증권신고서 · 투자설명서 · 일괄신고 · 소액공모 — 앞쪽의 '모집 또는 매출에 관한 사항'만 읽는다 ──

_RISKS = r'\s*(?:(?:[IVX]{1,4}|[Ⅰ-Ⅻ])\s*\.\s*투자위험요소|제\s*2\s*부)'
_TOP_RISKS = re.compile(r'(<TITLE\b[^>]*>[^<]{0,12}핵심투자위험\s*</TITLE>).*?(?=<TITLE\b)', re.S)
_SUMMARY = re.compile(r'^\W*(?:요약\s*정보|청약권유인쇄물|모집\s*또는\s*매출의\s*개요)\W*$|사항의\s*요약\W*$')
_BROKER = re.compile(r'^(공동\s*대표|대표\s*주관(?:회사)?|공동\s*주관(?:회사)?|모집\s*주선|대표|공동|인수|주선|기타)\s+(?=\S{2})')


def _front(html: str, amended: bool) -> str:
    """신고서류의 앞부분 — 뒤의 위험 요소·회사 설명은 수백만 자라 싣지 않는다(읽는 데만 서버에서 몇십 초가 든다)."""
    first = _AFTER_CORRECTION.search(html) or _PAST_CORRECTION.search(html)
    if amended and not first:                    # 본문 없이 정정 내용만 있는 서류('증권발행조건확정')
        return html
    m = re.compile((r'<TITLE\b[^>]*>' if '<TITLE' in html else '>') + _RISKS).search(html, first.end() if first else 0)
    return _TOP_RISKS.sub(r'\1', html[:m.start()] if m else html)


def _tables(nodes: list, *cols) -> list:
    """머리행에 cols가 모두 있는 표들 → [[{열 이름(공백 없음): 값}, …], …] (쓴 표도 다시 본다)"""
    out = []
    for n in nodes:
        if isinstance(n, Grid):
            head = [re.sub(r'\s+', '', h.replace('ㆍ', '·')) for h in n.head]
            if all(any(re.search(c, h) for h in head) for c in cols):
                out.append([dict(zip(head, r)) for r in n.rows])
    return out


def _digits(s: str):
    """'15,850,000주' · '금 885억원'이 아닌 '56,267,500,000 원' → 숫자"""
    m = re.match(r'^\D{0,3}([\d,]+(?:\.\d+)?)\s*(?:원|주|좌|증권|매)?\W*$', (s or '').strip())
    return num(m.group(1)) if m else None


def _days(s: str) -> str:
    """'2026년 11월 30일 ~ 12월 1일' → '2026-11-30 ~ 2026-12-01'"""
    s = re.sub(r'\[(\d{4}-\d\d-\d\d)\]', r'\1', dates(re.sub(r'\s+', ' ', s or '').strip()))
    s = re.sub(r'((\d{4})-\d\d-\d\d)\s*[~∼～–-]\s*(\d{1,2})\s*[월.]\s*(\d{1,2})\s*일?', lambda m: f'{m[1]} ~ {m[2]}-{int(m[3]):02d}-{int(m[4]):02d}', s)
    s = re.sub(r'((\d{4}-\d\d)-\d\d)\s*[~∼～–-]\s*(\d{1,2})\s*일', lambda m: f'{m[1]} ~ {m[2]}-{int(m[3]):02d}', s)
    a = re.fullmatch(r'(\d{4}-\d\d-\d\d) ~ (\d{4}-\d\d-\d\d)', s)
    return a.group(1) if a and a.group(1) == a.group(2) else s


def _brokers(rows: list) -> list:
    """인수인 표 → [(이름, 역할, 수량, 금액, 방법, 대가)]"""
    out = []
    for r in rows:
        name = re.sub(r'\s+', ' ', _cell(r, r'^인수\(주선\)인|^인수인|^인수\(주선\)기관')).strip()
        m = _BROKER.match(name)
        role, name = (re.sub(r'\s+|주관|회사', '', m.group(1)), name[m.end():]) if m else ('', name)
        amount = _digits(_cell(r, r'^인수금액'))
        if amount and re.search(r'[가-힣A-Za-z]{2}', name) and not re.match(r'^합?\s*계$', name):
            out.append((name, role, _digits(_cell(r, r'^인수수량')), amount, _cell(r, r'^인수방법'), _cell(r, r'^인수대가')))
    return out


def _spend(rows: list) -> list:
    """자금의 사용목적 표 → ['채무상환자금 450억원', …]"""
    return [f'{_tight(name)} {won(v)}' for r in rows for name, v in [(_cell(r, r'^구분'), _digits(_cell(r, r'^금액')))]
            if v and not re.match(r'^[합총소]?\s*계$', name.strip())]


def _timeline(nodes: list) -> list:
    """공모 일정 표 → ['2026-11-27 이사회 결의', …] (여럿이면 가장 자세한 표)"""
    best = []
    for n in nodes:
        if not isinstance(n, Grid) or len(n.rows) < 3:
            continue
        head = [re.sub(r'\s+', '', h) for h in n.head]
        i = next((i for i, h in enumerate(head) if re.fullmatch(r'날짜|일자|일정|일시|예정일자?', h)), None)
        j = next((j for j, h in enumerate(head) if j != i and re.fullmatch(r'업무내용|내용|절차|구분|항목|주요내용|주요절차', h)), None)
        if i is None or j is None or sum(bool(re.match(r'^\d{4}-\d\d-\d\d', _days(r[i]))) for r in n.rows) < 0.6 * len(n.rows):
            continue
        got = [f"{_days(r[i])} {' '.join(r[j].split())}" for r in n.rows if not is_blank(r[i]) and re.search(r'[가-힣]{2}', r[j]) and r[i] != r[j]]
        steps = sum(bool(re.search(r'청약|납입|배정|상장|기일|총회|매수청구|매수\s*청구|등기|공고|결의|신고서|교부', g)) for g in got)
        got = got if len(got) > 0.6 * len(n.rows) and steps >= 0.5 * len(got) else []      # 발행가 산정표('일자 / 번호')나 회사 연혁은 일정이 아니다
        best = got if len(got) > len(best) else best
    return best


def _days_of(o: Out, r: dict):
    o.kv('신주 배정기준일', _days(_cell(r, r'^배정기준일')) if not is_blank(_cell(r, r'^배정기준일')) else '')
    o.kv('청약일', _days(_cell(r, r'^청약기일|^청약기간')) if not is_blank(_cell(r, r'^청약기일|^청약기간')) else '')
    o.kv('납입일', _days(_cell(r, r'^납입기일|^납입일')) if not is_blank(_cell(r, r'^납입기일|^납입일')) else '')


def _share_offer(d: Doc, o: Out, nodes: list) -> bool:
    """주식 공모 — 얼마를 어떤 값에 누구에게, 언제, 어디에 쓰는지"""
    text = '\n'.join(n.text if isinstance(n, Text) else n.value if isinstance(n, Item) else '' for n in nodes)
    hope = re.search(r'(?:공모\s*희망|희망\s*공모)\s*가액?\D{0,30}?([\d,]{3,})\s*원?\s*[~∼～]\s*([\d,]{3,})\s*원', text)
    cut_ = next((m for m in re.finditer(r'할인율\s*\(?\s*(\d{1,2}(?:\.\d+)?)\s*%', text) if float(m.group(1))), None)
    soft = bool(re.search(r'확정되지\s*않은|예정\s*금액|예정\s*발행가액\s*(?:을\s*)?기준', text))
    rows = (_tables(nodes, r'^증권의종류$', r'^증권수량$', r'^모집\(매출\)총액') or [[]])[0]
    seen = set()
    for r in rows:
        n, price, total, par = (_digits(_cell(r, p)) for p in (r'^증권수량', r'^모집\(매출\)가액', r'^모집\(매출\)총액', r'^액면가액'))
        kind, how = _cell(r, r'^증권의종류'), ' '.join(_cell(r, r'^모집\(매출\)방법').split())
        if not n or (kind, n, how) in seen:
            continue
        seen.add((kind, n, how))
        o.kv('발행 주식', f'{kind} {_plain(n)}주' + (f' (액면가 {_plain(par)}원)' if par else ''))
        o.kv('모집 금액', (won(total) if total else '') + (' (희망 공모가의 낮은 쪽 기준)' if hope and total else ' (예정)' if soft and total else ''))
        if hope:
            o.kv('희망 공모가', f'{hope.group(1)}원 ~ {hope.group(2)}원')
        else:
            more = ', '.join(x for x in ('예정' if soft else '', f'할인율 {cut_.group(1)}%' if cut_ else '') if x)
            o.kv('1주당 가격', (f'{_plain(price)}원' if price else '') + (f' ({more})' if more and price else ''))
        o.kv('모집 방법', how)
    if not seen:
        return False
    listing = next((m.group(0) for r in (_tables(nodes, r'상장을위한공모여부') or [[]])[0] for v in r.values()
                    for m in [re.search(r'(?:유가증권|코스닥|코넥스)\s*시장\s*신규\s*상장', v)] if m), '')
    o.kv('상장', listing)
    _days_of(o, next(iter((_tables(nodes, r'^청약기일|^청약기간', r'^납입기일|^납입일') or [[]])[0]), {}))
    for r in (_tables(nodes, r'^시작일$', r'^종료일$') or [[]])[0][:1]:
        o.kv('공매도하면 청약할 수 없는 기간', period(_cell(r, r'^시작일'), _cell(r, r'^종료일')))
    sell = [r for t in _tables(nodes, r'^보유자$', r'^매출증권수')[:1] for r in t if _digits(_cell(r, r'^매출증권수'))]
    if sell:
        o.head('기존 주주가 파는 주식')
        for r in sell:
            rel, was, left = _cell(r, r'^회사와의관계'), _digits(_cell(r, r'^매출전')), _digits(_cell(r, r'^매출후'))
            o.bullet(f"{_cell(r, r'^보유자')}{f' ({rel})' if not is_blank(rel) else ''} {_plain(_digits(_cell(r, r'^매출증권수')))}주" + (f' (보유 {_plain(was)}주 → {_plain(left)}주)' if was and left is not None else ''))
        o.gap()
    rows = (_tables(nodes, r'^구분$', r'^금액$') or [[]])[0]
    costs = [_digits(_cell(r, r'^금액$')) or 0 for r in rows]
    if len(rows) > 2 and costs[-1] == sum(costs[:-1]):      # 합계를 '발행제비용'이라고 잘못 적은 신고서
        rows = rows[:-1]
    uses = _spend(rows)
    if uses:
        o.head('쓰는 곳')
        for x in uses:
            o.bullet(x)
        o.gap()
    allot = [r for r in next(iter(_tables(nodes, r'^(?:모집|공모)대상$', r'^주식?수')), []) if not re.match(r'^[합총소]?\s*계$', _cell(r, r'대상$').strip())]
    lines = []
    for r in allot:
        name, count = ' '.join(_cell(r, r'대상$').split()), _cell(r, r'^주식?수')
        rate, memo = _cell(r, r'비율'), _cell(r, r'^비고')
        name = _despace(name)
        count = '' if is_blank(count) else re.sub(r'^([\d,]+)(?=\s*(?:\(|$))', r'\1주', count).replace('주(', '주 (')
        if count or not is_blank(memo):          # '기타(우리사주 등)'처럼 빈 줄은 뺀다
            lines.append((f'{name} {count}'.strip() + (f' ({rate})' if '%' in rate and '%' not in count else ''), [] if is_blank(memo) else paragraphs(re.sub(r'\s*▶\s*', '\n▶ ', memo))))
    if len(lines) > 1 or any(m for _, m in lines):
        o.head('누구에게 배정하나')
        for name, memo in lines:
            o.bullet(name + (f': {memo[0][1]}' if len(memo) == 1 else ''))
            for _, t in memo if len(memo) > 1 else ():
                o.bullet(t, 1)
        o.gap()
    who = _brokers((_tables(nodes, r'^인수\(주선\)인|^인수인$', r'^인수금액') or [[]])[0])
    if who:
        o.head('맡은 증권사')
        for name, role, n, amount, how, fee in who:
            o.bullet(name + (f' ({role})' if role else '') + ' ' + ', '.join(x for x in (f'{_plain(n)}주' if n else '', won(amount), how) if x and not is_blank(x)))
            fee = f'{won(_digits(fee))}' if _digits(fee) else fee
            fee = re.sub(r'(?<=[%)원])\s*(?=[가-힣]{2,8}수수료\s*[:：])', ', ', fee)
            ps = [] if is_blank(fee) else paragraphs(re.sub(r'(?<=\S)\s*(?=\([1-9]\)\s*[가-힣])', '\n', fee))
            if len(ps) == 1:
                o.bullet(f'수수료 {ps[0][1]}', 1)
            for depth, t in ps if len(ps) > 1 else ():
                o.bullet(t, min(1 + depth, 2))
        o.gap()
    plan = _timeline(nodes)
    if plan:
        o.head('전체 일정')
        for x in plan:
            o.bullet(x)
        o.gap()
    d.note('투자위험요소')
    d.note('가격 산정과 청약 방법')
    d.note('회사 설명과 재무')
    return True


def _bond_offer(d: Doc, o: Out, nodes: list) -> bool:
    """회사채 공모 — 회차마다 금액·만기·금리·신용등급·증권사"""
    bonds, cur = [], None
    for n in nodes:
        if isinstance(n, Item) and n.path:
            k, v = re.sub(r'[\W_]+', '', n.path[-1]), n.value.strip()
            if k == '회차':
                m = re.match(r'\D{0,3}(\d+(?:-\d+)?)', v)
                cur = {'회차': m.group(1) if m else v}
                bonds.append(cur)
            elif cur is not None and not n.blank and not re.search(r'보증|담보', n.path[0]):
                cur.setdefault(k, v)
        elif isinstance(n, Grid) and cur is not None:
            for key, cols in (('등급', (r'신용평가기관', r'^등급|신용평가등급')), ('증권사', (r'^인수\(주선\)인|^인수인$', r'^인수금액')),
                              ('날짜', (r'^청약기일', r'^납입기일')), ('쓰임', (r'^구분$', r'^금액$'))):
                got = _tables([n], *cols)
                if got:
                    cur.setdefault(key, got[0])
        elif isinstance(n, Text) and cur is not None:
            cur['글'] = cur.get('글', '') + '\n' + n.text
    bonds = [b for b in bonds if _digits(b.get('모집매출총액') or b.get('권면전자등록총액') or '')]
    if not bonds:
        return False
    money = [_digits(b.get('모집매출총액') or b.get('권면전자등록총액')) for b in bonds]
    o.kv('모집 금액', won(sum(money)))
    o.head('발행할 채권')
    for b, m in zip(bonds, money):
        name = ' '.join(b.get('채무증권명칭', '').split())
        o.bullet(f"제{b['회차']}회 {name} {won(m)}".replace('  ', ' '))
        rate, back = (b.get(k, '') for k in ('이자율', '발행수익률'))
        same = lambda x: f'{x}%' if re.fullmatch(r'[\d.]+', x) else x
        grades = {}
        for r in b.get('등급', []):
            grades.setdefault(re.sub(r'^\S*채\s*\((.+)\)$', r'\1', _cell(r, r'^등급|신용평가등급')), []).append(_cell(r, r'신용평가기관'))
        grade = ', '.join(f"{g} ({', '.join(dict.fromkeys(a))})" for g, a in grades.items()) or _grade_line(b.get('신용등급신용평가기관', ''))
        o.bullet(', '.join(x for x in (f"만기 {dates(b['상환기일'])}" if b.get('상환기일') else '', f'이자율 {same(rate)}' if rate else '이자율은 수요예측으로 결정' if '수요예측' in b.get('글', '') + b.get('기타', '') else '',
                                       f'발행수익률 {same(back)}' if back and back != rate else '') if x), 1)
        if grade:
            o.bullet(f'신용등급 {grade}', 1)
        hope = re.search(r'공모희망금리[는은]?\s*(.{0,400}?)([+\-]?\d+\.\d+\s*%\s*p?\.?\s*[~∼～]\s*[+\-]?\d+\.\d+\s*%\s*p?)', b.get('글', '') + b.get('기타', ''), re.S)
        if hope:
            base = re.search(r'(\S*\s*\d+년\s*만기[^.]{0,30}?수익률)', hope.group(1))
            span = re.sub(r'\s*%\s*p\.?', '%p', ' '.join(hope.group(2).split()))
            o.bullet(f"희망 금리 {' '.join(base.group(1).split()) + '에 ' if base else ''}{span}{'를 더한 값' if base else ''}", 1)
        who = _brokers(b.get('증권사', []))
        if who:
            how = ', '.join(dict.fromkeys(x for *_, x, _ in who if x and not is_blank(x)))
            o.bullet('맡은 증권사: ' + ', '.join(f'{name} {won(amount)}' for name, _, _, amount, _, _ in who) + (f' ({how})' if how else ''), 1)
        uses = _spend(b.get('쓰임', []))
        if uses:
            o.bullet('쓰는 곳: ' + ', '.join(uses), 1)
    o.gap()
    days = {}
    for b in bonds:
        for r in b.get('날짜', [])[:1]:
            days.setdefault((_days(_cell(r, r'^청약기일')), _days(_cell(r, r'^납입기일'))), r)
    for r in list(days.values())[:1]:
        _days_of(o, r)
    d.note('투자위험요소')
    d.note('사채관리계약과 기한이익 상실 조건')
    d.note('회사 설명과 재무')
    return True


def _grade_line(s: str) -> str:
    """'AA+ (한국신용평가(주)) AA+ (NICE신용평가(주))', 'AA+, AA+한국신용평가(주)NICE신용평가(주)' → 'AA+ (한국신용평가, NICE신용평가)'"""
    s, got = re.sub(r'\(주\)|㈜|주식회사', '', ' '.join(s.split())), {}
    for g, a in re.findall(r'([A-D]{1,3}[+\-0]?)\s*\(([^()]+)\)', s):
        got.setdefault(g, []).append(a.strip())
    m = None if got else re.match(r'^((?:[A-D]{1,3}[+\-0]?[\s,/]*)+)(.+)$', s)
    if m:
        firms = re.findall(r'(?:NICE|KIS|[가-힣])[가-힣A-Za-z]*?(?:신용평가|기업평가|신용정보)(?:정보)?', m[2])
        got = {g: firms for g in dict.fromkeys(re.findall(r'[A-D]{1,3}[+\-0]?', m[1]))} if firms else {}
    return ', '.join(f"{g} ({', '.join(dict.fromkeys(a))})" for g, a in got.items()) or re.sub(r'\s*/\s*', ', ', s)


def _merger_days(nodes: list) -> list:
    """'구분 / 존속회사 / 소멸회사' 일정 표 → ['2026-10-30 이사회 결의', …]. 회사마다 날짜가 다르면 나란히"""
    best = []
    for n in nodes:
        if not isinstance(n, Grid) or len(n.head) < 2 or len(n.rows) < 5:
            continue
        got = []                                 # [[이름, 회사마다의 시작일, 회사마다의 종료일]]
        for r in n.rows:
            name = re.sub(r'\s*\(?주\s*\d+\)', '', ' '.join(r[0].split()))
            days = [_days(v) for v in r[1:] if re.match(r'^\d{4}-\d\d-\d\d', _days(v))]
            m = re.match(r'^(.+?)\s*(시작|종료)일$', name)
            if not days or not re.search(r'[가-힣]', name):
                continue
            if m and m[2] == '종료' and got and got[-1][0] == m[1]:
                got[-1][2] = days
            else:
                got.append([m[1] if m else name, days, []])
        if len(got) > max(4, len(best)) and any(re.search(r'(?:합병|분할|교환|이전)\s*기일', g[0]) for g in got):
            best = got
    out = []
    for name, a, b in best:
        spans = dict.fromkeys(zip(a, b) if len(a) == len(b) else [(x, '') for x in a])
        out.append(' / '.join(period(x, y) if y and len(spans) == 1 else f'{x} ~ {y}' if y else x for x, y in spans) + f' {name}')
    return sorted(out, key=lambda x: x[:10])


def _merger_offer(d: Doc, o: Out, nodes: list) -> bool:
    """합병·주식교환·분할 신고서 — 형태, 비율, 새 주식, 일정, 두 회사"""
    facts, days = {}, []
    for n in nodes:
        if not isinstance(n, Item) or not n.path or n.blank:
            continue
        k, v = re.sub(r'\s+', '', '>'.join(n.path)), ' '.join(n.value.split())
        facts.setdefault(k, n.value.strip())
        if re.fullmatch(r'(?:이사회결의일|계약일|주주총회를위한주주확정일|승인을위한주주총회일|합병기일등?|교환기일등?|분할기일등?|채권자이의\S*)', k) and re.search(r'\d{4}', v):
            days.append((dates(v), re.sub(r'\s*등$', '', n.path[-1])))
    get = lambda pat: next((v for k, v in facts.items() if re.search(pat, k)), '')
    form = get(r'형태$')
    if not form and not get(r'^비율또는가액'):
        return False
    o.kv('형태', form + (', 우회상장' if re.match(r'^(?:예|해당)$', get(r'^우회상장여부')) else ''))
    ratio = ' '.join(get(r'^비율또는가액').split())
    o.kv('비율', ratio)
    for r in next(iter(_tables(nodes, r'^종류$', r'^수량$', r'^모집\(매출\)총액')), []):
        n, price, total = (_digits(_cell(r, p)) for p in (r'^수량', r'^모집\(매출\)가액', r'^모집\(매출\)총액'))
        if n:
            o.kv('새로 발행할 주식', f"{_cell(r, r'^종류')} {_plain(n)}주" + (f' ({won(total)}' + (f', 1주당 {_plain(price)}원' if price else '') + ')' if total else ''))
    outside = get(r'^외부평가기관')
    o.kv('외부평가기관', '' if re.match(r'^해당', outside) else outside)
    pay = get(r'^지급교부금')
    o.kv('주식 말고 주는 돈', ' '.join(pay.split()) if pay and not re.match(r'^(?:해당|없음)', pay) else '')
    a, b, price = (get(rf'^주식매수청구권행사기간및가격>{x}') for x in ('시작일', '종료일', r'\(주식매수청구가격'))
    if a or price:
        each = [re.sub(r'\s*:\s*', ' ', x.strip()) for x in re.split(r'\n|(?<=원)\s*(?=[가-힣A-Z(])', price) if x.strip()]
        one = len(each) == 1 and re.fullmatch(r'[\d,]+원?', each[0])
        o.kv('주식매수청구권', ', '.join(x for x in (period(a, b), f"1주당 {each[0].rstrip('원')}원" if one else '') if x))
        for x in () if one else each:
            o.bullet(x)
        o.gap()
    plan = _merger_days(nodes)
    if plan or days:
        o.head('일정')
        for x in plan or [f'{day} {name}' for day, name in sorted(days, key=lambda x: x[0])]:
            o.bullet(x)
        o.gap()
    table = next((t for t in d.form.tables if any(re.sub(r'\s+', '', r[0][0]) == '회사명' and len(r) > 2 for r in t if r)), [])
    firms = []
    for r in table:
        k, vals = re.sub(r'\s+', '', r[0][0]), [c for c, _ in r[1:]]
        if k == '회사명':
            firms = [[v, '', []] for v in vals]
        elif firms and len(vals) >= len(firms):
            kind = vals[0] if len(vals) > len(firms) else ''
            for f, v in zip(firms, vals[-len(firms):]):
                if k == '구분':
                    f[1] = v
                elif _digits(v):
                    f[2].append(f"{_tight(kind) + ' ' if kind else ''}{_plain(_digits(v))}주" if '주식수' in k else f'{k} {won(_digits(v))}')
    if firms:
        o.head('당사 회사')
        for name, kind, parts in [f for f in firms if not is_blank(f[0])]:
            o.bullet(name + (f' ({kind})' if kind else '') + (': ' + ', '.join(parts) if parts else ''))
        o.gap()
    d.note('투자위험요소')
    d.note('비율 산출 근거와 진행 절차')
    d.note('두 회사의 설명과 재무')
    return True


def _rounds(steps: list) -> list:
    """'제1차 …80%…' '제2차 …80%…' — 차례만 다르고 글이 같으면 '제1~2차 …80%…' 한 줄로"""
    out = []
    for s in steps:
        m = re.match(r'^(제?\s?)(\d{1,2})차', s)
        if m and out and out[-1][3] == s[m.end():] and out[-1][2] == int(m[2]) - 1:
            out[-1][2] += 1
        else:
            out.append([m[1], int(m[2]), int(m[2]), s[m.end():]] if m else ['', 0, 0, s])
    return [f'{p}{a}~{b}차{t}' if b > a else f'{p}{a}차{t}' if a else t for p, a, b, t in out]


def _linked_offer(d: Doc, o: Out, nodes: list) -> bool:
    """주가연계증권(ELS)·파생결합사채·상장지수증권 — 무엇에 연동하고 언제 끝나며 얼마를 주는지"""
    facts, sets = {}, {}                         # sets: 회차 → [이름, 그 종목의 항목]
    own = None
    for n in nodes:
        pairs = [(' '.join(n.path), n.value)] if isinstance(n, Item) and n.path else [r[:2] for r in n.rows if len(r) > 1] if isinstance(n, Grid) and [re.sub(r'\s+', '', h) for h in n.head] == ['항목', '내용'] else []
        for k, v in pairs:
            if is_blank(v):
                continue
            key = re.sub(r'[\s:：\[\]]+', '', re.sub(r'^\[?\s*\d+\.\s*', '', k))
            v = re.sub(r"\s*표\s*아래\s*['‘]유의사항['’].*$", '', re.sub(r'\[(\d[^\[\]]{0,30})\]', r'\1', v), flags=re.S)
            facts.setdefault(key, v.strip())
            if key == '종목명':
                name = re.sub(r'\(\s+', '(', re.sub(r'\[(\d+)\]', r'\1', re.sub(r'\s*\n\s*', ' ', v))).strip(' [').rstrip(' ]')
                own = sets.setdefault((re.findall(r'(\d+)\s*[회호]', name) or [name])[-1], [name, {}])
                own[0] = max(own[0], name, key=len)      # 같은 회차를 짧은 이름과 긴 이름으로 두 번 적는다
            elif own:
                own[1].setdefault(key, v.strip())
    top = next(iter(_tables(nodes, r'^모집총액$', r'^기초자산$')), [])
    end = next(iter(_tables(nodes, r'^만기일$')), [])
    get = lambda pat: next((v for k, v in facts.items() if re.search(pat, k)), '')
    name = next(iter(sets.values()))[0] if sets else next((m.group(1) for n in nodes if isinstance(n, Text) for m in [re.search(r'종목명\s*[:：]\s*([^\]\n]{4,90})', n.text)] if m), '')
    if not name and not top:
        return False
    if len(sets) > 1:                            # 한 설명서에 여러 종목 — 종목마다 한 줄, 수익 조건은 원문에서
        o.head('상품', f'{len(sets)}종')
        for x, own in sets.values():
            of = lambda pat: next((v for k, v in own.items() if re.search(pat, k)), '')
            total, base, due = _digits(of(r'^모집(?:\(매출\))?총액')), of(r'^기초자산(?:의종류)?(?:\(기초지수\))?$|^기초지수$'), _days(of(r'^만기일'))
            base = ', '.join(y.strip(' ,') for y in re.split(r'\n|\s/\s', base) if y.strip(' ,'))
            o.bullet(x)
            more = ', '.join(y for y in (won(total) if total else '', base if len(base) < 120 else '', f'만기 {due}' if due else '') if y)
            if more:
                o.bullet(more, 1)
        cover = lambda pat: next((f.value for f in d.fields if re.search(pat, f.key) and not f.blank), '')      # 표지에 적힌 합계와 날짜
        total = _digits(cover(r'^모집가액'))
        o.gap()
        o.kv('모집 금액', (won(total) + ' (모두 합쳐)') if total else '')
        o.kv('청약일', _days(cover(r'^청약기간')))
        o.kv('납입일', _days(cover(r'^납입기일|^납입일')))
        d.note('종목별 수익 조건')
        d.note('투자위험요소')
        return True
    o.kv('상품', re.sub(r'\s*\n\s*', ' ', name).strip(' ]'))
    total = _digits(get(r'^모집(?:\(매출\))?총액|^모집가액')) or (_digits(_cell(top[0], r'^모집총액')) if top else None)
    o.kv('모집 금액', won(total) if total else '')
    base = get(r'^기초자산(?:의종류)?(?:\(기초지수\))?$|^기초지수$') or (_cell(top[0], r'^기초자산') if top else '')
    o.kv('기초자산', ', '.join(x.strip(' ,') for x in re.split(r'\n|\s/\s', base) if x.strip(' ,')))
    price, least, count = _digits(get(r'^1증권당발행가액|^발행가액')), _digits(get(r'^최소청약금액')), get(r'^발행수량')
    o.kv('발행 가격', (f'1증권당 {_plain(price)}원' if price else '') + (f' (최소 청약 {_plain(least)}원)' if price and least else ''))
    o.kv('발행 수량', re.sub(r'(?<=\d)(?=증권)', '', count))
    o.kv('청약일', _days(get(r'^청약기간청약시작일|^청약기간청약기간$')) if get(r'^청약기간청약종료일') == '' else period(get(r'^청약기간청약시작일'), re.sub(r'\n.*', '', get(r'^청약기간청약종료일'), flags=re.S)) or _days(get(r'^청약기간$')))
    o.kv('납입일', _days(get(r'^납입일$|^납입기일')))
    o.kv('만기일', _days(get(r'^만기일')) or (_days(_cell(end[0], r'^만기일')) if end and not is_blank(_cell(end[0], r'^만기일')) else ''))
    on, rows = False, []
    for n in nodes:
        if isinstance(n, Text) and re.search(r'상황별\s*손익\s*구조', n.text):
            on = True
        elif on and isinstance(n, Text) and re.match(r'^\(?\d\)', n.text):
            break
        elif on and isinstance(n, Item) and re.search(r'\d%', n.value) and n.path:
            rows.append((n.path[0] if len(n.path) > 1 else '', re.sub(r'^\(?\d+\)\s*|^[①-⑳]\s*', '', ' '.join(n.path[-1].split())), ' '.join(n.value.split())))
        elif on and isinstance(n, Grid):
            rows += [(r[0] if len(r) > 2 else '', re.sub(r'^\(?\d+\)\s*|^[①-⑳]\s*', '', ' '.join(r[-2].split())), ' '.join(r[-1].split())) for r in n.rows if re.search(r'\d%', r[-1])]
    if rows:
        o.head('조건별 수익률', '(세전)')
        for kind, when, much in rows:
            kind, when = re.sub(r'\s+', ' ', kind), re.sub(r'위\s*\(\d+\)에\s*해당하지\s*않', '위 조건에 해당하지 않', when)
            steps = [re.sub(r' \* (?=[\d(])', ' × ', re.sub(r'\s*[-=]+>\s*', ' → ', re.sub(r'\[([^\]]+)\]', r'\1', x))).strip() for x in re.split(r'\s*(?:\(\d{1,2}\)\s*(?=\d{1,2}차)|[②-⑳㉑-㉟㊱-㊿]\s*(?=제\s?\d{1,2}차))', when)]
            if len(steps) > 1:
                steps[-1], *more = re.split(r'\s+[*※]\s*(?=[가-힣])', steps[-1])      # '… 지급 * 상환 확정 시점까지 총 지급금액은 …'
                o.bullet(f'{kind or "조기상환"} → {much}')
                for x in _rounds(steps) + more:
                    o.bullet(x, 1)
                continue
            o.bullet((f'{kind}: ' if kind and kind not in when else '') + re.sub(r'\[([^\]]+)\]', r'\1', when) + f' → {much}')
        o.gap()
    d.note('투자위험요소')
    d.note('상환 조건과 용어 설명')
    return True


def _shelf(d: Doc, o: Out):
    """일괄신고서 — 앞으로 발행할 증권·기간·한도(표지에 적혀 있다)"""
    what = next((m.group(1).strip() for n in d.nodes if isinstance(n, Text) for m in [re.match(r'^\W*일괄신고의\s*대상\s*증권\s*[:：]\s*(.+)$', n.text)] if m), '')
    if not what:
        return False
    o.kv('발행할 증권', what)
    span = [x for f in d.fields if re.match(r'^발행예정기간', f.key) for x in re.findall(r'\d{4}\D{1,3}\d{1,2}\D{1,3}\d{1,2}', f.value)]
    o.kv('발행 예정 기간', ' ~ '.join(dates(x + ('일' if '년' in x else '')) for x in (span[:1] + span[-1:] if len(span) > 1 else span)))
    f = d.find(r'^발행예정금액$')
    o.kv('발행 예정 금액', won(num(f.value)) if f and num(f.value) else f.value if f else '')
    return True


def _fixed_offer(d: Doc, o: Out):
    """본문 없이 고친 내용만 낸 '증권발행조건확정' — 표지와 정정 뒤 글에서 확정된 값을 적는다"""
    lines = [n.text for n in d.nodes if isinstance(n, Text)] + [f'{f.top} : {f.value}' for f in d.fields if not f.blank]
    told = lambda pat: next((m.group(1).strip() for t in lines for m in [re.match(rf'^\W*\d?\W*{pat}\s*[:：]\s*(.+)$', t.replace('\n', ' '))] if m), '')
    kind, total = told(r'모집\s*또는\s*매출\s*증권의\s*종류(?:\s*및\s*수)?'), told(r'모집\s*또는\s*매출\s*(?:총액|금액)')
    each = {m[1]: num(m[2]) for m in re.finditer(r'(제\s*[\d-]+\s*회)\D{0,6}?금?[^()\d]{0,20}\(\s*\W?\s*([\d,]+)\s*원?\s*\)', total)}
    rates = {}
    for g in d.nodes:                            # '[회차 : 24-1]이자율: 4.247%발행수익률: 4.247%'
        for r in g.rows if isinstance(g, Grid) and len(g.head) > 2 else []:
            for m in re.finditer(r'(?:회차\s*[:：]?|제)\s*(\d+-\d+|\d+)\s*회?\s*\]\W*(?:연리)?이자율\W*([\d.]+)\s*%', r[2]):
                rates.setdefault(m[1], m[2])
    o.kv('증권 종류', re.sub(r'(?<=[가-힣])(?=\(주\)\S+\s*제\s*\d)', ', ', kind))
    if each:
        o.kv('모집 금액', won(sum(each.values())))
        for k, v in each.items():
            no = re.sub(r'\D*([\d-]+)\D*', r'\1', k)
            o.bullet(f"{re.sub(r'제 ', '제', k)} {won(v)}" + (f', 이자율 {rates[no]}%' if no in rates else ''))
        o.gap()
    else:
        o.kv('모집 금액', won(_digits(total)) if _digits(total) else total)
    _days_of(o, next((t[0] for t in reversed(_tables(d.nodes, r'^청약기일', r'^납입기일')) if t), {}))      # 정정 뒤 표가 나중에 온다


@layout('효력발생안내')
def effective(d: Doc, o: Out):
    """신고서의 효력이 생긴 날 — 나머지는 어느 공시에나 붙는 안내"""
    m = next((m for n in d.nodes if isinstance(n, Text) for m in [re.search(r'(\d{4}[.\-\s]+\d{1,2}[.\-\s]+\d{1,2})\.?\s*제출된\s*(.+?)(?:은|는)\s*(\d{4}[.\-\s]+\d{1,2}[.\-\s]+\d{1,2})', n.text)] if m), None)
    if m:
        o.kv('신고서', f'{_flat(m[2])} ({dates(m[1])} 제출)')
        o.kv('효력 발생일', dates(m[3]))
        d.close()


@layout('증권신고서', '투자설명서', '일괄신고', '소액공모공시서류')
def securities(d: Doc, o: Out):
    """증권신고서류 — 수백만 자짜리 책이라 모집 개요·일정·자금 쓰임만 골라 적는다"""
    at = next((i for i, n in enumerate(d.nodes) if isinstance(n, Text) and not n.used and _SUMMARY.search(n.text)), None)
    nodes = d.nodes[at or 0:]
    for f in d.fields:                           # 소액공모 — 관리종목·자본잠식 여부
        if re.match(r'^(?:현재관리종목|최근\d년|직전사업연도말)', f.key) and re.match(r'^해당', f.value.strip()):
            o.kv('주의', f"{f.name}: {' '.join(f.value.split())}")
    first = next((i for i, n in enumerate(nodes) if i and isinstance(n, Text) and re.match(r'^\W*(?:제\s*1\s*부|[IⅠ]\s*\.\s*모집)', n.text)), len(nodes))
    if re.match(r'^(?:\[[^\]]*\])*일괄신고서', re.sub(r'\s+', '', d.report_nm)) and _shelf(d, o):
        pass
    elif at is None and '정정' in d.report_nm or '조건확정' in d.report_nm:
        before = len(o.lines)
        _fixed_offer(d, o)
        if len(o.lines) == before:
            _linked_offer(d, o, nodes)
    elif re.search('합병|분할|교환|이전', d.report_nm) and _merger_offer(d, o, nodes):
        pass
    elif not (_bond_offer(d, o, nodes[:first]) or _linked_offer(d, o, nodes) or _share_offer(d, o, nodes)):
        _fixed_offer(d, o)
    d.close()
    d.more = d.more or ['신고서 전문']


@layout('철회신고서')
def withdrawn(d: Doc, o: Out):
    """증권신고서를 거둬들임 — 언제 낸 것을 왜"""
    def told(pat):
        i = next((i for i, n in enumerate(d.nodes) if isinstance(n, Item) and n.path and re.search(pat, re.sub(r'\s+', '', n.path[-1]))), None)
        if i is None:
            return ''
        n = d.nodes[i]
        n.used = True
        if n.blank and i + 1 < len(d.nodes) and isinstance(d.nodes[i + 1], Text):
            n = d.nodes[i + 1]
            n.used = True
            return n.text
        return n.value
    when = re.sub(r'(?<=[)\]])\s*(?=\d{4}년)', '\n', told(r'신고서제출일'))
    if when.count('\n') or len(when) > 40:
        o.head('거둬들인 신고서')
        for x in when.split('\n'):
            o.bullet(dates(x))
        o.gap()
    else:
        o.kv('거둬들인 신고서', f'{dates(when)} 제출' if when else '')
    o.prose('철회 사유', told(r'제출사유'))
    for n in d.nodes:
        m = isinstance(n, Text) and not n.used and re.match(r'^투자자\s*보호상\s*문제\s*여부\s*[:：]\s*(.+)$', n.text, re.S)
        if m:
            n.used = True
            o.prose('투자자 보호', m.group(1))
    d.close()


def _way(r: dict) -> str:
    """거래 방법 — '장내매수(+)' → '장내매수', 기타(-)는 '기타 처분'."""
    how = _cell(r, r'거래방법')
    return re.sub(r'\s*\(\s*([+\-])\s*\)', lambda m: '' if re.search('매[수도]|취득|처분', how) else ' 취득' if m.group(1) == '+' else ' 처분', how)


def _planned(d: Doc, o: Out, title: str, said: str = ''):
    rows = [r for r in d.grid(r'거래개시일', r'거래방법', r'거래금액') if _cell(r, r'거래금액')]
    if rows:
        o.head(title, said)
        for r in rows:
            qty, price, money = (_cell(r, p) for p in (r'특정증권등의수', r'단가', r'^거래금액'))
            o.bullet(f"{period(_cell(r, r'거래개시일'), _cell(r, r'거래종료일'))} {_way(r)} {_cell(r, r'종류')} {fmt(qty, '주')}"
                     + (f", 1주당 {fmt(price, '원', '단가')}" if price else '') + (f", 모두 {fmt(money, '원')}" if money else ''))
        o.gap()


@layout('특정증권등거래계획철회보고서')
def trade_plan_off(d: Doc, o: Out):
    """임원·주요주주가 알렸던 거래 계획을 거둠 — 까닭, 원래 계획, 그동안 거래한 것, 하지 않기로 한 거래"""
    def after(pat):                              # '가. 거래계획보고서 제출일' 다음 줄
        for a, b in zip(d.nodes, d.nodes[1:]):
            if isinstance(a, Text) and isinstance(b, Text) and re.search(pat, re.sub(r'\s+', '', a.text)) and re.match(r'^\d{4}', b.text):
                b.used = True
                return dates(b.text)
        return ''
    o.kv('보고자', d.raw(r'성명\)?$').replace('\n', ' '))
    why, day = _flat(re.sub(r'^\s*\d\s*\.\s*', '', d.raw(r'^철회사유$'))), d.val(r'^철회사유발생일$')
    o.kv('철회 사유', why + (f' ({day} 발생)' if why and day else ''))
    after(r'철회사유보고일$')
    notes = [n for n in d.nodes if isinstance(n, Text) and not n.used and re.match(r'^주\s*\d*\s*\)', n.text)]
    done = []
    first = after(r'거래계획보고서제출일$')
    plan = next((i for i, n in enumerate(d.nodes) if isinstance(n, Grid) and '거래개시일' in re.sub(r'\s+', '', ''.join(n.head))), len(d.nodes))
    for n in [n for n in notes if d.nodes.index(n) < plan]:
        n.used = True
        for _, t in paragraphs(n.text):
            o.bullet(t)
    o.gap()
    _planned(d, o, '원래 계획', f'{first} 보고' if first else '')
    for r in d.grid(r'변동일|체결일', r'거래방법', r'거래금액'):
        qty, money = num(_cell(r, r'특정증권등의수')), num(_cell(r, r'^거래금액'))
        if qty:
            done.append((_way(r), _cell(r, r'종류'), qty, money or 0, dates(_cell(r, r'변동일(?:\(?체결일\)?)?$|체결일'))))
    if done:
        o.head('그동안 거래한 것')
        for way, kind in dict.fromkeys(x[:2] for x in done):
            mine = [x for x in done if x[:2] == (way, kind)]
            qty, money, days = sum(x[2] for x in mine), sum(x[3] for x in mine), sorted({x[4] for x in mine if x[4]})
            when = '' if not days else f'{days[0]} ~ {days[-1]}, {len(days)}일' if len(days) > 1 else days[0]
            o.bullet(f'{way} {kind} {_plain(qty)}주' + (f', 평균 {_plain(round(money / qty))}원, 모두 {won(money)}' if money else '') + (f' ({when})' if when else ''))
            for n in notes:                      # '총 매수수량 704,802주, 총 거래금액 …원 입니다.' — 같은 합계를 되풀이한 말
                n.used = n.used or f'{int(qty):,}' in n.text
        o.gap()
    rows = [r for r in d.grid(r'거래방법', r'특정증권등의수', r'거래금액') if num(_cell(r, r'특정증권등의수'))]
    if rows:
        o.head('하지 않기로 한 거래')
        for r in rows:
            money = _cell(r, r'^거래금액')
            o.bullet(f"{_way(r)} {_cell(r, r'종류')} {fmt(_cell(r, r'특정증권등의수'), '주')}" + (f", {fmt(money, '원')}" if money else ''))
        o.gap()
    d.drop(r'^회사명$|^법인구분$|^회사코드$|^발행주식총수$|주소\)?$|전화번호\)?$')
    d.hide(r'^[①-⑤]\s*(?:특정증권|취득|거래금액)|^예시\)')


@layout('특정증권등거래계획보고서')
def trade_plan(d: Doc, o: Out):
    """임원·주요주주가 앞으로 사고팔 계획"""
    name = d.raw(r'성명\(명칭\)>한글$').replace('\n', ' ')
    who = ', '.join(x for x in (d.val(r'직위명$'), d.val(r'주요주주$').replace('이상주주', ' 이상 주주')) if x)
    o.kv('보고자', name + (f' ({who})' if who else ''))
    for r in d.grid(r'합계주수', r'합계비율'):
        o.kv('지금 가진 주식', _stake(_cell(r, r'합계주수'), _cell(r, r'합계비율')))
        break
    o.kv('거래 목적', d.raw(r'^거래목적$').replace('\n', ' '))
    _planned(d, o, '거래 계획')
    notes = [re.sub(r'\s*\n\s*', ' ', f.value) for f in d.fields if re.match(r'^\(?주\d\)?$', f.key) and not f.used and not f.blank]
    if notes:
        o.prose('참고', '\n'.join(f'- {t}' for t in notes))
    d.close()


@layout('타인에대한채무보증결정')
def guarantee(d: Doc, o: Out):
    _subsidiary(d, o)
    who, rel = re.sub(r'\s*\n\s*', ', ', d.raw(r'^채무자$').strip()), d.val(r'회사와의관계$')
    o.kv('채무자', who + (f' ({rel})' if rel else ''))
    o.kv('채권자', d.raw(r'^채권자$').replace('\n', ' '))
    debt, amount = d.val(r'^채무\(차입\)금액$'), d.val(r'^채무보증내역>채무보증금액$')
    own, pct = d.val(r'^채무보증내역>자기자본$'), d.val(r'^채무보증내역>자기자본대비$')
    o.kv('보증 금액', amount + (f' (자기자본 {own}의 {pct})' if own and pct else ''))
    o.kv('빌리는 금액', '' if debt == amount else debt)
    o.kv('보증 기간', period(d.raw(r'채무보증기간>시작일$'), d.raw(r'채무보증기간>종료일$')))
    o.kv('보증 총 잔액', d.val(r'^채무보증총잔액$'))
    o.kv('결정일', d.val(r'^이사회결의일'))
    _balances(d, o, '채무자별 보증 잔액', r'^채무자$', r'잔액')


def _balances(d: Doc, o: Out, title: str, who: str, amount: str, most: int = 10, years: str = '채무자 재무'):
    """채무자별 잔액표 — 같은 곳끼리 합쳐 큰 순서로"""
    note = d.take(r'^기타투자판단')
    if note:
        o.prose('참고사항', note.value)
    for g in d.nodes:                            # 채무자의 최근 3년 재무
        if isinstance(g, Grid) and not g.used and re.search(r'자산총계', re.sub(r'\s+', '', ' '.join(g.head))):
            g.used = True
            unit = _units(g.title) or split_label(g.title)[1] or d.unit_of(g) or '백만원'
            o.head(years)
            for r in g.rows:
                cs = _columns(g, r, unit)
                if len(cs) > 1:
                    o.bullet(f'{cs[0][1]}: ' + ', '.join(f'{h} {t}' for h, t in cs[1:]))
            o.gap()
    d.hide(r'요약\s*재무\s*상황')
    got = {}
    for r in d.grid(who, amount):
        n, name = num(_cell(r, amount)), re.sub(r'\s+', ' ', _cell(r, who))
        if n and name and re.sub(r'\W+', '', name) not in ('합계', '계', '총계', '소계'):
            g = got.setdefault(name, [0, 0, _cell(r, r'관계')])
            g[0] += 1
            g[1] += n
    if got:
        o.head(title)
        ranked = sorted(got.items(), key=lambda x: -x[1][1])
        for name, (many, n, rel) in ranked[:most]:
            o.bullet(name + (f' ({rel})' if rel else '') + f' {won(n)}' + (f' ({many}건)' if many > 1 else ''))
        if len(ranked) > most:
            o.bullet(f'그 밖에 {len(ranked) - most}곳 {won(sum(v[1] for _, v in ranked[most:]))}')
        o.gap()


def _due(v: str) -> str:
    """'2056-12-2730년(최초 만기, 연장 가능)' → '2056-12-27 (30년, 최초 만기, 연장 가능)'"""
    m = re.match(r'^(\d{4}-\d\d-\d\d)\s*\(?(\d+년)\)?\s*(?:\((.+)\))?$', v)
    return f"{m.group(1)} ({', '.join(x for x in m.groups()[1:] if x)})" if m else v


@layout('자본으로인정되는채무증권발행결정')
def perpetual(d: Doc, o: Out):
    """영구채 — 긴 이자·상환 조항은 핵심만"""
    seq, kind = d.val(r'^사채의종류>회차$'), d.raw(r'^종류$|^사채의종류>종류$').replace('\n', ' ')
    way, amount = d.val(r'^사채발행방법$'), d.val(r'^사채의권면\(전자등록\)총액$')
    o.kv('발행 금액', amount + (f' ({way})' if way else ''))
    o.kv('사채 종류', ' '.join(x for x in (f'제{seq}회' if seq and not seq.startswith('제') else seq, kind) if x))
    a, b = d.val(r'표면이자율$'), d.val(r'만기이자율$')
    o.kv('이자율', ', '.join(x for x in (a and f'표면 {a}', b and f'만기 {b}') if x))
    o.kv('만기일', _due(d.val(r'^사채만기일')))
    o.kv('납입일', d.val(r'^납입일$'))
    _funds(d, o, '자금 쓰임')
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    for label, pat, key in (('이자를 미룰 수 있는 조건', r'정지\(유예\)가능', r'정지|유예|연기'), ('금리가 오르는 조건', r'금리상향조정', r'상향|가산|Step|경과|인상'),
                            ('조기상환', r'조기상환가능시점', r'상환할 수|청구할 수|행사할 수'), ('만기 연장', r'만기연장조건', r'연장')):
        t = d.raw(pat)
        sure = r'연장\s*(?:할\s*수\s*있(?!으나)|된다|한다)' if key == '연장' else rf'(?:{key})[가-힣]{{0,4}}\s*(?:할\s*)?수\s*있'
        got = list(dict.fromkeys(_clause(t, sure, 2) + _clause(t, key, 2)))[:2] if t else []
        if got and not _NEGATIVE.match(t.strip()):
            o.prose(label, '\n'.join(f'- {s}' for s in got) if len(got) > 1 else got[0])
    _omit(d, '이자 지급·상환 조항 전문', r'^이자지급방법및조건>', r'^원금상환방법>', r'^옵션에관한사항$', r'^채무재조정에관한사항>')
    o.gap()
    _receivers(d, o, '발행 대상', r'^발행대상자명$', r'발행권면', '원')
    _uses(d, o)
    _tail(d, o, ('보증기관', r'^보증기관$'), ('대표주관회사', r'^대표주관회사$'))
    d.drop(r'신고서제출대상여부|제출을면제받은|^청약일$|공정거래위원회|대차거래|^해외발행|^\(해외발행\)|잔여발행한도')


@layout('조건부자본증권발행결정')
def contingent(d: Doc, o: Out):
    """은행·금융지주의 신종자본증권(상각형·전환형) — 얼마를 어떤 조건으로 내는지 먼저, 긴 조항은 원문 순서대로 뒤에"""
    _subsidiary(d, o)
    seq, kind = d.val(r'^사채의종류>회차$'), d.raw(r'^종류$|^사채의종류>종류$').replace('\n', ' ')
    way, amount = d.val(r'^사채발행방법$'), d.val(r'^사채의권면\(전자등록\)총액$')
    o.kv('발행 금액', amount + (f' ({way})' if way else ''))
    o.kv('사채 종류', ' '.join(x for x in (f'제{seq}회' if seq and not seq.startswith('제') else seq, kind) if x))
    a, b = d.val(r'표면이자율$'), d.val(r'만기이자율$')
    o.kv('이자율', ', '.join(x for x in (a and f'표면 {a}', b and f'만기 {b}') if x))
    o.kv('만기일', _due(d.val(r'^사채만기일')))
    o.kv('청약일', d.val(r'^청약일$'))
    o.kv('납입일', d.val(r'^납입일$'))
    _funds(d, o, '자금 쓰임')
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    o.gap()
    _receivers(d, o, '발행 대상', r'^발행대상자명$', r'발행권면', '원')
    d.drop(r'신고서제출대상여부|제출을면제받은|공정거래위원회|대차거래')
    if (d.raw(r'\(해외발행\)>권면') or 'KRW').startswith('KRW'):      # 국내 발행인데 통화 칸만 채운 것
        d.drop(r'\(해외발행\)>')


_BOOKS = ('자산총계', '부채총계', '자본총계', '자본금', '매출액', '영업이익', '당기순이익', '당기순손익')


def _company(d: Doc, o: Out, label: str, top: str):
    """합병 상대·분할 뒤 회사 — 이름·관계·사업, 그 아래 재무 한 줄"""
    name = d.raw(rf'^{top}>회사명').replace('\n', ' ')
    rel, biz = d.val(rf'^{top}>회사와의?관계$'), d.raw(rf'^{top}>주요사업$').replace('\n', ' ')
    o.kv(label, name + (f" ({', '.join(x for x in (rel, biz) if x)})" if rel or biz else ''))
    books = []
    for k in _BOOKS:
        f = d.take(rf'^{top}>.*재무내용>{k}$')
        if f:
            books.append(f'{k} {f.text()}')
    sales = d.val(rf'^{top}>.*사업부문최근사업연도매출액$')
    if sales:
        books.append(f'사업부문 매출액 {sales}')
    if books:
        o.bullet(', '.join(books))
    op = d.val(rf'^{top}>감사의견$')
    if op and not op.startswith('적정'):
        o.bullet(f'감사의견 {op}')
    for pat, text in ((r'분할후상장유지여부$', '분할 뒤 상장 유지'), (r'재상장신청여부$', '재상장 신청')):
        yes = _yes(d, rf'^{top}>{pat}')
        if yes is not None and name:
            o.bullet(text + (': 예' if yes else ': 아니오'))
    d.drop(rf'^{top}>')


def _calendar(d: Doc, o: Out, top: str):
    """합병·분할 일정 — 날짜가 적힌 것만 한 줄씩"""
    rows, skip = [], None
    fields = [f for f in d.fields if re.match(rf'^{top}>', f.key) and not f.used]
    for i, f in enumerate(fields):
        f.item.used = True
        if f is skip or f.blank or re.search(r'참석', f.key):
            continue
        m = re.match(r'^(.*?)\s*시작일$', f.name)
        if m:
            skip = next((g for g in fields[i + 1:i + 2] if g.name.endswith('종료일')), None)
            rows.append((f.value, m.group(1), period(f.value, skip.value if skip else '')))
        elif _as_date(dates(f.value)) or re.search(r'\d{4}', f.value):
            rows.append((f.value, f.name, dates(f.value)))
    if rows:
        o.head('일정')
        for _, name, when in sorted(rows, key=lambda r: dates(r[0])):
            o.bullet(f"{re.sub(r'예정일자$|예정일$', ' 예정일', name).replace('  ', ' ')} {when}")
        o.gap()


@layout('회사합병결정', '회사분할결정', '회사분할합병결정', '주식교환', '주식이전')
def merger(d: Doc, o: Out):
    """합병·분할·주식교환 — 방법과 비율, 상대 회사, 일정, 주식매수청구권. 상세기재 부분은 원문에"""
    _subsidiary(d, o)
    w = next((k for k in ('분할합병', '합병', '분할', '교환', '이전') if k in d.report_nm), '합병')
    how, form = d.raw(rf'^{w}방법$|^(?:합병|분할|교환·이전)방법$'), d.val(r'합병형태$|교환·이전형태$')
    ps, size = [], 0
    for depth, t in paragraphs(how):
        if ps and size + len(t) > 700:
            d.note(f'{w} 방법 나머지')
            break
        ps.append((depth, t))
        size += len(t)
    if len(ps) == 1:
        o.kv(f'{w} 방법', ps[0][1])
    elif ps:
        o.head(f'{w} 방법')
        for depth, t in ps:
            o.bullet(t, depth)
        o.gap()
    o.kv('형태', form)
    _tail(d, o, (f'{w} 목적', r'^(?:합병|분할|교환·이전|분할합병)(?:의)?목적$'), (f'{w} 비율', r'^(?:합병|분할|교환·이전|분할합병)비율$'))
    new = _kinds(d, r'^(?:합병|분할합병)?신주의종류와수')
    o.kv('새로 발행할 주식', new)
    _company(d, o, '상대 회사', r'(?:합병|분할합병)상대회사')
    _company(d, o, '분할 뒤 남는 회사', r'분할후존속회사(?:의내용)?')
    _company(d, o, '새로 생기는 회사', r'(?:분할설립회사|신설합병회사)')
    _calendar(d, o, r'(?:합병|분할|분할합병|교환·이전)일정')
    price = _kinds(d, r'주식매수청구권에관한사항>매수예정가격') or d.val(r'주식매수청구권에관한사항>매수예정가격$')
    need = d.raw(r'주식매수청구권에관한사항>행사요건$')
    price = price if not re.match(r'^[\d,]+$', price) else fmt(price, '원', '1주당')
    o.kv('주식매수청구권', f'1주당 {price}' if price else '')
    if need and (len(need) < 400 or not price):
        o.prose('' if price else '주식매수청구권', need)
    limit = d.raw(r'주식매수청구권에관한사항>계약에미치는효력$')
    o.prose('청구가 많을 때', limit) if len(limit) > 5 else None
    _omit(d, '주식매수청구 절차', r'^주식매수청구권에관한사항>')
    _omit(d, '비율 산출 근거와 외부평가', r'비율산출근거$', r'^외부평가에관한사항>')
    _omit(d, '이전할 재산과 채무의 원칙', r'^분할로이전할사업및재산의내용$')
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    a = next((i for i, n in enumerate(d.nodes) if isinstance(n, Text) and n.level and re.search(r'상세\s*기재', n.text)), None)
    if a is not None:
        for n in d.nodes[a:]:
            n.used = True
        d.note(f'{w} 상세 기재(상대 회사·위험 요소 등)')
    for g in d.nodes:                            # 매수예정가격 산정용 주가표
        if isinstance(g, Grid) and not g.used and re.search(r'종가.*거래량', re.sub(r'\s+', '', ' '.join(g.head))):
            g.used = True
            d.note('매수예정가격 산정표')
    _omit(d, '이사회 의견서', r'이사회의견서주요내용')
    d.drop(r'공정거래위원회|우회상장|풋옵션등계약체결여부$|신고서제출대상여부|^감자에관한사항>|제출을면제받은|^법인가치>|기업인수목적회사|^계약내용$')


@layout('타법인주식및출자증권')
def stake_deal(d: Doc, o: Out):
    """다른 회사 주식 사고팔기 — 거래소 서식(취득·처분)과 금감원 서식(양수·양도)이 같은 모양"""
    _subsidiary(d, o)
    act = next((k for k in ('취득', '처분', '양수', '양도') if k + '결정' in re.sub(r'\s+', '', d.report_nm)), '취득')
    name, rel, biz = d.raw(r'^발행회사>회사명').replace('\n', ' '), d.val(r'^발행회사>회사와의?관계$'), d.raw(r'^발행회사>주요사업$').replace('\n', ' ')
    land = d.val(r'^발행회사>국적$')
    land = '' if land in ('대한민국', '한국') else land
    o.kv('대상 회사', name + (f" ({', '.join(x for x in (land, rel) if x)})" if land or rel else ''))
    o.kv('대상 회사 사업', biz)
    amount, own, pct = d.val(rf'^{act}내역>{act}금액'), d.val(rf'^{act}내역>자기자본(?:\(C\))?$'), d.val(rf'^{act}내역>자기자본대비')
    base = '자기자본'
    if not own and d.find(rf'^{act}내역>자산총액대비'):
        base, own, pct = '자산총액', d.val(rf'^{act}내역>자산총액(?:\([A-Z]\))?$'), d.val(rf'^{act}내역>자산총액대비')
    o.kv(f'{act} 금액', amount + (f' ({base} {own}의 {pct})' if own and pct else ''))
    n = d.val(rf'^{act}내역>{act}주식수')
    after, left = d.val(rf'^{act}후소유주식수및지분비율>소유주식수$'), d.val(rf'^{act}후소유주식수및지분비율>지분비율$')
    o.kv(f'{act} 주식', n)
    o.kv('거래 뒤 보유', after + (f' (지분 {left})' if left else '') if after else left and f'지분 {left}')
    _tail(d, o, (f'{act} 방법', rf'^{act}방법$'), (f'{act} 목적', rf'^{act}목적$'))
    o.kv(f'{act} 예정일', d.val(rf'^{act}예정일자?$'))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    who = d.raw(r'^거래상대방>회사명\(성명\)$').replace('\n', ' ')
    side, sbiz = d.val(r'^거래상대방>회사와의?관계$'), d.raw(r'^거래상대방>주요사업$').replace('\n', ' ')
    o.kv('거래 상대', who + (f" ({', '.join(x for x in (side, sbiz) if x)})" if side or sbiz else ''))
    _tail(d, o, ('대금 지급', r'^거래대금지급$'))
    opinion = d.raw(r'외부평가의견$')
    o.prose('외부평가 의견', opinion)
    d.drop(r'^발행회사>|^거래상대방>|총자산|최근사업연도말자산총액|/자산총액|양수의주요사항보고서제출|최근6월이내|외부평가에관한사항>|우회상장|공정거래위원회|풋옵션등계약체결여부$|신고서제출대상여부')
    _omit(d, '이사회 의견서', r'이사회의견서주요내용')


@layout('기업가치제고계획', '기업가치제고')
def value_up(d: Doc, o: Out):
    """기업가치 제고 계획 — 고배당기업이 아니면 0원·0%뿐인 칸을 묶음째 뺀다"""
    tax = [f for f in d.fields if '고배당기업' in f.key and not f.used]
    if tax and all(num(re.sub(r'\s*(?:원|%)$', '', f.value.strip())) in (0, None) and not re.match(r'^(?:해당|예|O)\W*$', f.value.strip()) for f in tax):
        for f in tax:
            f.item.used = True
    for f in d.fields:
        if re.fullmatch(r'\s*미\s*(?:포함|해당)\s*', f.value) and re.search(r'계획$', f.key):
            f.item.used = True


@layout('투자판단관련주요경영사항')
def major_matter(d: Doc, o: Out):
    """임상·기술이전·사업 재편 등 — 제목과 내용이 먼저, 어느 공시에나 붙는 투자 유의 문구는 맨 끝"""
    _subsidiary(d, o)
    squash = lambda s: re.sub(r'[\W_ㆍ]+', '', s)
    title = re.sub(r'\s+', ' ', d.raw(r'^제목$').strip(' -\n'))
    if title and squash(title) not in squash(d.report_nm):
        o.kv('제목', title)
    warn, main = d.raw(r'^투자유의사항$'), d.take(r'^주요내용$')
    if main:
        text = main.value
        m = re.match(r'^\W*투자\s*유의\s*사항\W*\n((?:(?!\n\s*(?:\d{1,2}\s*[.)]|[①-⑳□■○●▶])).|\n(?!\s*(?:\d{1,2}\s*[.)]|[①-⑳□■○●▶])))*)', text)
        if m and len(text) - m.end() > 40:
            warn, text = m.group(1), text[m.end():]
        o.prose('주요 내용', text)
    else:
        subs = [f for f in d.fields if f.top == '주요내용' and not f.used and not f.blank]
        for f in subs:
            f.item.used = True
        if subs:
            _group(subs, o)
    days = []
    for pat, label in ((r'이사회결의일\(결정일\)또는사실확인일$', ''), (r'^사실발생\(확인\)일$', '확인일'), (r'^결정일$', '결정일')):
        v = d.val(pat)
        if v and v not in [x for x, _ in days]:
            days.append((v, label))
    o.kv('결정·확인일', ', '.join(v + (f' ({label})' if len(days) > 1 else '') for v, label in days))
    note = d.take(r'^기타투자판단')
    if note:
        o.prose('참고사항', note.value)
    _hold(d, o)
    d.tail = lambda: o.prose('투자 유의', warn)


def _hold(d: Doc, o: Out):
    """공시 유보 — 무엇을 언제까지 왜"""
    what, why, until = d.raw(r'유보사항$'), d.raw(r'유보사유$'), d.val(r'유보기한$')
    if what or why:
        o.prose('공시 유보', re.sub(r'\s*\n\s*', ' ', what) + (f' ({until}까지)' if until else '') if what else why)
        if what and why:
            o.prose('유보 사유', why)
    d.hide(r'공시\s*유보\s*관련\s*(?:사항|내용)')


def _own_holdings(d: Doc, o: Out):
    """보유상황 표(직접 보유 A + 신탁 B) — 합계 행의 수량·비율"""
    for n in d.nodes:
        heads = [re.sub(r'\s+', '', h) for h in n.head] if isinstance(n, Grid) and not n.used else []
        if any('보유상황' in h or '보유현황' in h for h in heads) and n.rows:
            n.used = True
            r = dict(zip(heads, n.rows[-1]))
            have, ratio = _cell(r, r'계\(A\+B\)수량|^합계수량') or _cell(r, r'\(A\)수량'), _cell(r, r'계\(A\+B\)비율|^합계비율') or _cell(r, r'\(A\)비율')
            o.kv('지금 가진 자사주', f'{have}주' + (f' (발행주식의 {ratio}%)' if ratio else '') if have else '')


@layout('자기주식처분결과보고서', '자기주식취득결과보고서')
def own_result(d: Doc, o: Out):
    """자사주를 실제로 얼마나 사거나 팔았는지"""
    sold = '처분' in d.report_nm
    act, verb = ('처분', '처분한') if sold else ('취득', '산')
    unit = next((d.unit_of(n) for n in d.nodes if isinstance(n, Grid) and not n.used), '')
    rows = d.grid(r'^일자$', r'수량')
    kinds = {}
    for r in rows:
        k = kinds.setdefault(_stock(_cell(r, r'^종류$')) or '보통주', [0, 0])
        k[0] += num(_cell(r, rf'{act}수량') or _cell(r, r'수량$')) or 0
        k[1] += (num(_cell(r, r'총액$')) or 0) * _SCALE.get(unit, 1)
    for name, (q, m) in kinds.items():
        if q:
            o.kv(f'{verb} 자사주', f'{name} {_plain(q)}주' + (f', {won(m)} (평균 {_plain(round(m / q))}원)' if m else ''))
    days = sorted(x for x in (dates(_cell(r, r'^일자$')) for r in rows) if re.match(r'^\d{4}-', x))
    o.kv('처분 기간' if sold else '산 기간', (period(days[0], days[-1]) if days[0] != days[-1] else days[0]) if days else '')
    for label, pat in (('받은 사람', r'^처분대상$'), ('맡긴 증권사', r'증권회사(?:금융투자업자)?$|증권회사명?$')):
        o.kv(label, ', '.join(dict.fromkeys(_flat(_cell(r, pat)) for r in rows if _cell(r, pat))))
    for r in d.grid(r'(?:취득|처분)예정', r'일치여부|미달여부'):
        plan, why = _cell(r, r'예정(?:금액|주식)\S*보통'), _flat(_cell(r, r'사유$'))
        same = _cell(r, r'일치여부|미달여부')
        plan = (won(num(plan)) if '금액' in ''.join(r) and not sold else f'{plan}주') if num(plan) else ''
        o.kv('계획했던 양', plan + (f' ({same})' if same and plan else ''))
        o.kv('계획과 다른 이유', why)
    _own_holdings(d, o)
    for r in d.grid(r'보유주식변동내역'):
        cells = list(r.values())
        a, b, why = _cell(r, r'보고일$'), _cell(r, r'종료일$'), _cell(r, r'변동사유$')
        if num(a) is not None and num(b) is not None and num(a) != num(b) and '계' != re.sub(r'\s+', '', cells[0]):
            o.kv('최대주주 지분', f'{cells[0]} {_plain(num(a))}주 → {_plain(num(b))}주' + (f' ({why})' if why else ''))
    d.drop(r'^계$|^계>|^부터$|^$')
    d.cut(r'발행인의\s*명칭|주요사항보고서\s*제출일|(?:취득|처분)기간|(?:취득|처분)보고\s*주식의\s*종류')
    d.hide(r'현재\]')
    notes = [n for n in d.nodes if isinstance(n, Text) and not n.used and not n.level and not _UNIT_LINE.match(n.text)]
    o.prose('참고사항', '\n'.join(n.text for n in notes))
    if len(rows) > 1:
        d.note('날짜별 매매 내역')
    d.close()


@layout('최대주주등소유주식변동신고서')
def owners(d: Doc, o: Out):
    """최대주주 쪽 지분 변동 신고 — 전체 전후, 사람별로 왜 얼마나, 지금 보유. '(최대주주변경시)'는 바뀌기 전·후 두 벌이 온다."""
    pair = lambda s: (re.findall(r'-?[\d,]+(?:\.\d+)?', s or '') + ['', ''])[:2]
    two = lambda pat: pair(d.raw(pat))
    new = next((i for i, n in enumerate(d.nodes) if isinstance(n, Text) and re.search(r'변경\s*후\s*최대주주', n.text)), None)
    late = {re.sub(r'\s+', '', '>'.join(n.path)): n.value for n in d.nodes[new:] if isinstance(n, Item)} if new is not None else {}
    lists = _tables(d.nodes, r'^성명$', r'합계주식수$')
    lists = [[r for r in t if not re.match(r'^합\s*계$', _cell(r, r'^성명'))] for t in lists]
    boss = [next((_flat(_cell(r, r'^성명')) for r in t if _cell(r, r'관계$') == '본인'), '') for t in lists]
    if late and len(boss) > 1 and all(boss) and boss[0] != boss[-1]:
        o.kv('최대주주', f'{boss[0]} → {boss[-1]}')
    many = same = False
    now = pair(late.get('이번보고서제출일>합계'))
    for key, label in (('합계', '바뀌기 전 최대주주 쪽 지분' if late else '최대주주 쪽 지분'), ('보통주식', '보통주'), ('종류주식', '종류주')):
        a, b = two(rf'^직전보고서제출일>{key}$'), two(rf'^이번보고서제출일>{key}$')
        x, y = num(a[0]), num(b[0])
        if key == '종류주식' and not x and not y or x is None or y is None or key != '합계' and x == y:
            continue
        line = f'{_stake(*a)} → {_stake(*b)}, {_signed(y - x, "주")}' if x != y else f'{_stake(*b)} 그대로' if a[1] == b[1] or not b[1] else f'{_stake(*b)}, 직전 {a[1]}%'
        if key == '합계':
            same = bool(late) and num(now[0]) is not None and line == f'{_stake(*now)} 그대로'      # 사람만 바뀌고 합계는 같으면 한 줄
            o.kv('최대주주 쪽 지분' if same else label, line)
            many = bool(num(two(r'^직전보고서제출일>증권예탁증권$')[0])) or bool(d.find(r'^이번보고서제출일>종류주식$')) and bool(num(d.find(r'^이번보고서제출일>종류주식$').value.split()[0]))
        elif many:
            o.bullet(f'{label} {line}')
    if late and not same:
        o.kv('바뀐 뒤 최대주주 쪽 지분', _stake(*now) if num(now[0]) is not None else '')
    if many:
        o.gap()
    o.kv('보고 기준', period(d.raw(r'^직전보고서제출일$'), d.raw(r'^이번보고서제출일$')))
    for r in d.grid(r'보통주식총수'):
        o.kv('발행주식 총수', f"{_cell(r, r'^발행주식총수')}주")
    d.drop(r'제출일|^증감|^회사명|^성별|^국내외|^국적|^겸직')
    who = rel = ''
    moves = []                                   # [(이름, [줄])] — 두 벌에 똑같이 적은 변동은 뒤의 것만
    for n in d.nodes:
        if isinstance(n, Item) and n.path:
            key = re.sub(r'\s+', '', n.path[-1])
            if key == '성명':
                who, rel, n.used = re.split(r'\s*(?:사업자등록번호|생년월일)', n.value)[0].strip(), '', True
            elif '관계' in key and who:
                rel, n.used = n.value.strip(), True
        elif isinstance(n, Grid) and not n.used and any('변경원인' in re.sub(r'\s+', '', h) for h in n.head):
            n.used = True
            rows = [dict(zip([re.sub(r'\s+', '', h) for h in n.head], r)) for r in n.rows]
            sums, ends = {}, {}
            for r in rows:
                kind, way = _stock(_cell(r, r'^주식의종류')), re.sub(r'\s*\([+\-]\)', '', _cell(r, r'^변경원인'))
                g = sums.setdefault((kind, way), [0, [], []])
                g[0] += num(_cell(r, r'^증감')) or 0
                g[1].append(dates(_cell(r, r'^변경일')))
                g[2].append(_flat(_cell(r, r'^비고')))
                e_ = ends.setdefault(kind, [num(_cell(r, r'^변경전')), 0])
                e_[1] = num(_cell(r, r'^변경후'))
            name, lines = who + (f' ({rel})' if rel and rel != who else ''), []
            for kind, (a, b) in ends.items():
                lines.append((f': {kind + " " if len(ends) > 1 or kind != "보통주" else ""}{_plain(a or 0)}주 → {_plain(b or 0)}주', 0))
                for (k, way), (q, ds, memo) in sums.items():
                    if k == kind:
                        ds, memo = sorted(set(ds)), ', '.join(dict.fromkeys(x for x in memo if x))
                        when = ds[0] if len(ds) == 1 else f'{ds[0]} ~ {ds[-1]}, {len(ds)}일' if ds else ''
                        lines.append((f'{way} {_signed(q, "주")} ({when}{", " + memo if memo else ""})', 1))
            moves = [m for m in moves if m[0] != who or m[2] != lines] + [(who, name, lines)]
    if moves:
        o.head('바뀐 내용')
    for _, name, lines in moves:
        for text, depth in lines:
            o.bullet(text if depth else name + text, depth)
    o.gap()
    d.grid(r'^성명$', r'합계주식수$')
    held = [[r for r in t if num(_cell(r, r'^합계주식수'))] for t in lists]
    names = [{_flat(_cell(r, r'^성명')) for r in t} for t in held]
    if late and len(held) > 1 and names[0] & names[-1]:      # 같은 사람들 사이에서 바뀌었으면 바뀐 뒤만
        held = held[-1:]
    for rows, title in zip(held[::-1], ('바뀐 뒤 보유', '바뀌기 전 최대주주 쪽 보유') if late else ('지금 보유',)):
        if not rows:
            continue
        o.head(title)
        rows.sort(key=lambda r: -(num(_cell(r, r'^합계주식수')) or 0))
        top = rows if len(rows) <= 15 else rows[:12]
        for r in top:
            rel = _cell(r, r'관계$')
            o.bullet(_flat(_cell(r, r'^성명')) + (f' ({rel})' if rel else '') + ' ' + _stake(_cell(r, r'^합계주식수'), _cell(r, r'^합계비율')))
        if len(rows) > len(top):
            left = rows[len(top):]
            o.bullet(f'그 밖에 {len(left)}명 모두 {_plain(sum(num(_cell(r, r"^합계주식수")) or 0 for r in left))}주')
        o.gap()
    d.close()


def _cells(d: Doc, start: str) -> list:
    """두 칸씩 쪼개져 읽힌 표 — 머리의 첫 이름이 start인 항목부터 칸을 차례로 편다"""
    items = [n for n in d.nodes if isinstance(n, Item)]
    i = next((i for i, n in enumerate(items) if n.path and re.search(start, re.sub(r'\s+', '', n.path[-1] + '|' + n.value))), None)
    return [c for n in items[i:i + 8] for c in (n.path[-1], n.value)] if i is not None else []


@layout('공개매수결과보고서')
def tender_result(d: Doc, o: Out):
    """공개매수 결과 — 얼마에 몇 주를 사려 했고 실제로 몇 주가 모였는지"""
    text = '\n'.join(n.text for n in d.nodes if isinstance(n, Text))
    who = re.search(r'성\s*명\s*[:：]\s*(.+)', d.raw(r'^보고자$'))
    o.kv('공개매수한 곳', who.group(1).strip() if who else '')
    m = re.search(r'대상\s*회사명\s*(.+?)\s*(?:\d\s*\.|\n|$)', text)
    o.kv('대상 회사', m.group(1) if m else '')
    a, b = _cells(d, r'\|매수가격$'), _cells(d, r'\|예정주식수$')
    if len(a) >= 8:
        o.kv('매수 가격', a[5] + (f' ({a[7]})' if a[7] else ''))
    if len(b) >= 8:
        o.kv('응모 결과', f"예정 {', '.join(b[5].split(chr(10)))} 중 {b[6]} 응모, {b[7]} 매수")
    m = re.search(r'공개매수\s*기간\s*(\d{4}년[^-~\n]+)[-~]\s*(\d{4}년\s*\d+월\s*\d+일)\s*(\([^)]*\))?', text)
    if m:
        o.kv('기간', f'{dates(m.group(1))} ~ {dates(m.group(2))}' + (f' {dates(m.group(3))}' if m.group(3) else ''))
    rows = d.grid(r'공개매수전보유', r'공개매수후보유')
    pick = lambda r, w: _stake(_cell(r, rf'{w}보유주식(?:등)?\(\S*\)주식수$'), _cell(r, rf'{w}보유주식(?:등)?\(\S*\)지분율$')) or '없음'
    for r in rows:
        name = _flat(_cell(r, r'^성명'))
        line = f"{pick(r, '공개매수전')} → {pick(r, '공개매수후')}"
        if re.match(r'^[합총]?\s*계$', name):
            o.kv('공개매수 쪽 지분', line)
    who = re.search(r'성\s*명\s*[:：]\s*(.+)', d.raw(r'^대리인$'))
    o.kv('맡은 증권사', who.group(1).strip() if who else '')
    d.close()


@layout('증권발행실적보고서', '소액공모실적보고서')
def issue_result(d: Doc, o: Out):
    """증권발행실적보고서 — 얼마를 모았고 청약이 어땠고 어디에 쓰는지"""
    if '합병' in d.report_nm or '분할' in d.report_nm or '교환' in d.report_nm:
        _merger_result(d, o)
        return
    seq, bonds = '', []
    for n in d.nodes:
        if isinstance(n, Item) and n.path and re.match(r'^회\s*차', n.path[-1]):
            m = re.match(r'^\D{0,3}(\d+(?:-\d+)?)', n.value)
            seq, n.used = m.group(1) if m else seq, True
        elif isinstance(n, Grid):
            heads = [re.sub(r'\s+', '', h) for h in n.head]
            if '회차별발행총액' in heads:
                n.used = True
                for r in n.rows:
                    r = dict(zip(heads, r))
                    bonds.append([seq, f"{_cell(r, r'^구분')} {_cell(r, r'사채의종류')}".strip(), won(num(_cell(r, r'발행총액')) or 0), dates(_cell(r, r'상환기일')), ''])
            elif '신용평가등급' in heads and bonds:
                n.used = True
                bonds[-1][4] = ', '.join(dict.fromkeys(r[heads.index('신용평가등급')] for r in n.rows))
    named = next((m.group(1) for n in d.nodes if isinstance(n, Text) for m in [re.search(r'종목명\s*[:：]\s*([^\n(]{4,80})', n.text)] if m), '') or d.val(r'^종목명')
    o.kv('증권', named.strip(' []'))
    total = d.val(r'^총발행금액')
    for r in d.grid(r'^구분$', r'^발행총액$')[:1]:
        kind, memo = _cell(r, r'^구분'), _cell(r, r'^비고')
        total = won(num(_cell(r, r'^발행총액')) or 0) + (f' ({kind}' + (f', {memo}' if len(memo) > 3 else '') + ')' if kind else '')
    o.kv('발행 금액', total)
    for s, kind, amount, due, grade in bonds:
        more = ', '.join(x for x in (f'만기 {due}' if due else '', f'신용등급 {grade}' if grade else '') if x)
        o.bullet(f'제{s}회 {kind} {amount}' + (f' ({more})' if more else ''))
    if bonds:
        o.gap()
    plan = next(iter(d.grid(r'^청약개시일$', r'^납입기일$|^납입일$')), {})
    if plan:
        a, b = dates(_cell(plan, r'^청약개시일')), dates(_cell(plan, r'^청약종료일'))
        o.kv('청약일', a if a == b or not b else f'{a} ~ {b}')
        o.kv('납입일', dates(_cell(plan, r'^납입')))
    text = '\n'.join(n.text for n in d.nodes if isinstance(n, Text))
    m = re.search(r'상장(?:예정)?일\s*(?:\([^)]*\))?\s*[:：]?\s*(20\d\d\s*[년.]\s*\d+\s*[월.]\s*\d+)', text) or re.search(r'(20\d\d년\s*\d+월\s*\d+)일에?\s*한국거래소에\s*(?:추가)?상장', text)
    o.kv('상장일', dates(m.group(1) + ('일' if '월' in m.group(1) else '')) if m else '')
    lines, more = [], d.grid(r'최초배정|모집총액', r'청약현황')
    while more:
        for r in more:
            name = _flat(_cell(r, r'^구분'))
            give, want, n = (num(_cell(r, p)) for p in (r'최초배정수량', r'^청약현황수량', r'^청약현황건수'))
            if give and want and not bonds:
                lines.append(f'{name}: {_plain(give)}주 배정에 {_plain(want)}주 청약 ({want / give:,.2f}대 1' + (f', {_plain(n)}건' if n else '') + ')')
            elif num(_cell(r, r'모집총액')) and not bonds:
                no = re.sub(r'^제|회차?$', '', _cell(r, r'^회차$').strip())
                lines.append((f'제{no}회: ' if re.fullmatch(r'\d{1,6}(?:-\d+)?', no) else '') + f"모집 {won(num(_cell(r, r'모집총액')))}, 청약 {won(num(_cell(r, r'^청약현황금액')) or 0)}, 배정 {won(num(_cell(r, r'^최종배정현황금액')) or 0)}")
        more = d.grid(r'최초배정|모집총액', r'청약현황')
    if lines:
        o.head('청약 결과')
        for ln in lines:
            o.bullet(ln)
        o.gap()
    took, more = {}, d.grid(r'^인수기관$', r'^인수금액$')
    while more:
        for r in more:
            name, money = _flat(_cell(r, r'^인수기관')), num(_cell(r, r'^인수금액'))
            if money and not re.match(r'^[합총소]?\s*계$', name):
                took[name] = took.get(name, 0) + money
        more = d.grid(r'^인수기관$', r'^인수금액$')
    o.kv('인수한 증권사', ', '.join(f'{k} {won(v)}' for k, v in took.items()))
    uses, more = {}, d.grid(r'^시설자금', r'^운영자금')
    while more:                                  # 회차마다 표가 따로 있다
        for k, v in more[0].items():
            if num(v) and k not in ('계', '합계', '구분', '회차'):
                uses[k] = uses.get(k, 0) + num(v)
        more = d.grid(r'^시설자금', r'^운영자금')
    o.kv('쓰는 곳', ', '.join(f'{k} {won(v)}' for k, v in uses.items()))
    rows = d.grid(r'증자전\S*지분율', r'증자후\S*지분율')
    for r in rows[:1]:
        pick = lambda w: _stake(_cell(r, rf'{w}\S*주식수$'), _cell(r, rf'{w}\S*지분율$').rstrip('%'))
        if _cell(r, r'^성명') and pick('증자전') and pick('증자후'):
            o.kv('최대주주 지분', f"{_cell(r, r'^성명')} {pick('증자전')} → {pick('증자후')}")
    d.note('발행 비용, 공고·공시 날짜, 세부 배정 표')
    d.close()


def _merger_result(d: Doc, o: Out):
    """합병·분할 등을 마친 뒤의 보고서 — 끝난 일정과 새 주식"""
    for label, pat in (('기준일', r'^(?:합병|분할|교환|이전)기일$|^주식교환일$|^주식이전일$'), ('등기 신청일', r'등기'), ('새 주식 배정 기준일', r'신주배정기준일$'),
                       ('새 주식 상장일', r'상장(?:예정)?\(?(?:예정)?\)?일'), ('거래정지', r'매매거래정지기간')):
        got = [dates(f.value) for f in d.fields if re.search(pat, f.key) and not f.blank]
        o.kv(label, ' ~ '.join(dict.fromkeys(x for v in got for x in re.findall(r'\d{4}-\d\d-\d\d', v))))
    text = '\n'.join(n.text for n in d.nodes if isinstance(n, Text))
    got = [s for s in _sentences(text) if re.search(r'매수청구권', s) and re.search(r'\d[\d,]*\s*주(?!\s*일)', s) and len(s) < 250]
    o.kv('주식매수청구권', ''.join(got[:1]))
    d.note('회사별 일정, 주주별 지분, 매수가격 산정 내역, 재무 요약')
    d.close()


@layout('사채원리금미지급')
def unpaid_bond(d: Doc, o: Out):
    _subsidiary(d, o)
    whole, part, own, pct = (d.val(p) for p in (r'^미지급금액>합계$', r'^미지급금액>이자$', r'^미지급금액>자기자본$', r'^미지급금액>자기자본대비$'))
    cap = d.val(r'^미지급금액>원금$')
    o.kv('미지급 금액', (whole or cap) + (f' (자기자본 {own}의 {pct})' if own and pct else ''))
    if cap and part:
        o.bullet(f'원금 {cap}, 이자 {part}')
    o.kv('미지급 발생일', d.val(r'^미지급발생일자?$'))
    o.prose('사유와 대책', d.raw(r'^미지급사유'))
    rows = d.grid(r'사채종류', r'발행회차')
    if rows:
        o.head('미지급 사채')
        for r in rows:
            seq, kind = re.sub(r'^제\s*|\s*회차?$', '', _cell(r, r'발행회차')), _cell(r, r'사채종류')
            seq = '' if re.match(r'^제\s*[\d-]+\s*회', kind) else seq
            cash = [f'{k} {fmt(_cell(r, k), "원")}' for k in ('원금', '이자') if _cell(r, k)]
            o.bullet(f"{f'제{seq}회 ' if seq else ''}{kind}" + (f" (발행 {dates(_cell(r, r'^발행일'))}, 권면총액 {fmt(_cell(r, r'권면'), '원')})" if _cell(r, r'권면') else '') + (f": {', '.join(cash)}" if cash else ''))
        o.gap()
        d.hide(r'미지급된\s*사채원리금\s*내역')


def _flat(text: str) -> str:
    return re.sub(r'\s*\n\s*(?:-\s*)?', ' ', text or '').strip()


def _split_related(text: str) -> tuple:
    """본문 끝에 적은 '※ 관련공시 …' 목록을 떼어 낸다 → (본문, 목록)"""
    m = re.search(r'\n\W*관련\s*공시\W*\n(.+)$', re.sub(r'\n\s*\(?\s*공시\s*책임자\s*\)?[^\n]*\s*$', '', text), re.S)
    return (text[:m.start()], re.sub(r'\s+[-–]\s*(?=\n|$)|(?:^|(?<=\n))\s*[*·•]\s*', '', dates(m.group(1)))) if m else (text, '')


@layout('풍문또는보도에대한해명')
def rumor(d: Doc, o: Out):
    """풍문·보도 해명 — 무슨 보도였고 회사가 뭐라고 답했는지"""
    _subsidiary(d, o)
    for f in d.fields:
        if not f.top and re.match(r'^\d{4}-\d\d-\d\d$', f.value):
            f.item.used = True                   # 이름 없이 적힌 처음 공시일(이전 공시에 다시 나온다)
    media, when = _flat(d.raw(r'보도의매체$')), d.val(r'보도의발생일자$')
    o.kv('보도 내용', _flat(d.raw(r'보도의내용$')) + (f" ({', '.join(x for x in (media, when) if x)})" if media or when else ''))
    o.prose('회사 해명', d.raw(r'해명내용$'))
    o.kv('다시 알릴 날', d.val(r'^재공시예정일$'))


@layout('조회공시요구')
def inquiry(d: Doc, o: Out):
    """조회공시 요구와 답변"""
    title, ask = _flat(d.raw(r'^제목$')), _flat(d.raw(r'^조회공시요구내용$'))
    bare = lambda s: re.sub(r'\W+', '', re.sub(r'\(\s*조회공시\s*요구일[^)]*\)', '', s))
    o.kv('제목', '' if title and (title[:12] in ask or bare(title) in bare(d.report_nm)) else title)
    for n in d.nodes if not ask else ():         # '○○(주), 현저한 시황변동에 대한 조회공시 요구(2026.12.23)'
        m = re.match(r'^[^,]{2,40},\s*(.+?)(?:에\s*대한)?\s*조회공시\s*요구\s*\(\s*(\d{4}\.\s*\d{1,2}\.\s*\d{1,2})\.?\s*\)$', n.text.strip()) if isinstance(n, Text) else None
        if m:
            ask, n.used = f'{m[1]} ({dates(m[2])} 요구)', True
            break
    o.prose('거래소가 물은 것', ask)
    text, rel = _split_related(d.raw(r'^(?:답변)?내용$'))
    o.prose('회사 답변', text)
    o.kv('물은 날', d.val(r'^조회공시요구일$'))
    d.drop(r'^조회공시답변일$')
    if d.find(r'^답변시한$'):
        o.kv('물은 때', d.val(r'^요구일시$'))
        o.kv('답변 시한', d.val(r'^답변시한$'))
    o.kv('다시 알릴 날', d.val(r'^재공시(?:예정일|기한(?:>기한)?)$'))
    if rel:
        o.gap()
        _related(rel, d, o)


@layout('주권매매거래정지', '매매거래정지및정지해제', '매매거래정지')
def halt(d: Doc, o: Out):
    """거래정지·해제·기간 변경 — 종목, 사유, 언제부터 언제까지"""
    o.kv('대상 종목', _flat(d.raw(r'^대상종목$|^종목명$')))
    for pat, label in ((r'정지사유$', '정지 사유'), (r'해제사유$', '해제 사유'), (r'변경사유$', '기간이 바뀐 이유')):
        o.kv(label, _flat(d.raw(pat)))
    d.drop(r'^매매거래정지유형$')
    o.kv('정지 시작', d.val(r'정지일시$'))
    end = _flat(d.raw(r'만료일시$'))
    o.kv('정지 끝', re.sub(r'\s*[:：]\s*(?=\S)', ': ', end))
    a, b = _flat(d.raw(r'변경전$')), _flat(d.raw(r'변경후$'))
    tidy = lambda s: re.sub(r'\s*~\s*', ' ~ ', dates(s))
    o.kv('전에는', tidy(a))
    o.kv('이제는', tidy(b))
    o.kv('해제', d.val(r'해제일시$'))
    etc = d.raw(r'^기타$|^참고사항$|^기타투자판단')
    o.prose('참고', etc)
    rule = _flat(d.raw(r'^근거(?:규정)?$'))
    d.tail = lambda: o.kv('근거', rule)


@layout('현금ㆍ현물배당결정', '주식배당결정')
def dividend(d: Doc, o: Out):
    _subsidiary(d, o)
    per, rate = _kinds(d, r'^1주당배당금'), _kinds(d, r'^시가배당[률율]')
    one = per.startswith('보통주') and ',  ' not in per and rate.startswith('보통주') and rate.count('%') == 1
    o.kv('1주당 배당금', per + (f' (시가배당률 {rate[4:]})' if one else ''))
    o.kv('시가배당률', '' if one else rate)
    o.kv('배당 종류', ', '.join(x for x in (d.val(r'^배당구분$'), d.val(r'^배당종류$')) if x))
    o.prose('현물 자산', d.raw(r'현물자산의상세내역$'))
    o.kv('배당금 총액', d.val(r'^배당금총액$'))
    o.kv('배당기준일', d.val(r'^배당기준일$'))
    o.kv('지급 예정일', d.val(r'^배당금지급예정일자?$'))
    o.kv('주주총회 예정일', d.val(r'^주주총회예정일자?$'))
    o.kv('승인 기관', d.val(r'^승인기관$'))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    if _yes(d, r'차등배당여부$'):
        o.kv('차등배당', '예')


@layout('기업설명회(IR)개최')
def ir(d: Doc, o: Out):
    when = d.raw(r'^일시$|일시및장소>일시$') or ' '.join(' '.join(r.values()) for r in d.grid(r'시작일$', r'시작시간$')[:1])
    days, hours = re.findall(r'\d{4}-\d\d-\d\d', when), [re.sub(r'\s', '', t) for t in re.findall(r'\d{1,2}\s*:\s*\d\d', when)]
    if len(days) == 2 and days[0] == days[1]:
        days.pop()
    if len(days) == 1 and len(hours) == 2:
        when = f'{days[0]} {hours[0]} ~ {hours[1]}'
    elif len(days) == 2 and len(hours) == 2:
        when = f'{days[0]} {hours[0]} ~ {days[1]} {hours[1]}'
    o.kv('일시', re.sub(r'\s*-+\s*:\s*-+', '', _flat(when)))
    for label, pat in (('장소', r'^장소$|일시및장소>장소$'), ('대상', r'^대상자$|^참가대상자$'), ('목적', r'^(?:실시|개최)목적$'), ('방법', r'^(?:실시|개최)방법$')):
        o.kv(label, _flat(d.raw(pat)))
    o.prose('주요 내용', d.raw(r'^주요내용$|^주요설명회내용'))
    o.kv('후원', _flat(d.raw(r'^후원기관$')))
    day, at = d.val(r'게재일시$'), d.raw(r'게재장소$|^IR자료>관련웹페이지$')
    o.prose('자료 올리는 곳' + (f' ({day})' if day else ''), at)
    d.drop(r'^개최확정일$|^결정일자$')


def _candidates(d: Doc, o: Out, done: bool = False):
    """이사·감사 선임 표 — '이름 (신규 선임, 임기 3년)' 아래 경력. done: 주주총회 결과(이미 뽑힘)"""
    shown = ''
    for g in [n for n in d.nodes if isinstance(n, Grid) and not n.used]:
        head = [re.sub(r'\s+', '', h) for h in g.head]
        if not head or head[0] != '성명' or not any('경력' in h for h in head):
            continue
        g.used = True
        i = d.nodes.index(g)
        title = next((n.text for n in reversed(d.nodes[max(0, i - 6):i]) if isinstance(n, Text) and '선임' in n.text), '이사 선임')
        title = re.sub(r'\s*선임\s*(?:세부\s*내역)?', '', title.strip('[]【】 ')).strip() + (' 선임' if done else ' 후보')
        if title != shown:
            o.head(title)
        shown = title
        for r in g.rows:
            row = dict(zip(head, r))
            term, kind = _cell(row, r'^임기'), _cell(row, r'신규선임여부|선임구분')
            note = [kind.replace('신규선임', '신규 선임'), _cell(row, r'상근여부'), f"임기 {term}{'년' if re.match(r'^[0-9]+$', term) else ''}" if term else '']
            o.bullet(_cell(row, r'^성명') + (f" ({', '.join(x for x in note if x)})" if any(note) else ''))
            for job in _jobs(_cell(row, r'경력')):
                o.bullet(job, 1)
    d.hide(r'선임\s*세부\s*내역')
    o.gap()


def _jobs(text: str) -> list:
    """'(현)\\n2024 ~ 현재\\n현대트랜시스 대표이사' → ['현 2024 ~ 현재 현대트랜시스 대표이사']"""
    out, wait = [], ''
    for ln in (x.strip(' -·') for x in text.split('\n')):
        if not ln:
            continue
        if re.match(r'^[\[(]?\s*(?:현|전|前|現)\s*[\])]?$', ln) or re.match(r'^[\d\s.~\-–년월현재]+$', ln):
            wait = f'{wait} {ln}'.strip()
            continue
        out.append(f'{wait} {ln}'.strip())
        wait = ''
    return out


@layout('주주총회소집결의')
def meeting(d: Doc, o: Out):
    kind = d.val(r'^구분$|주주총회구분$')
    o.kv('주주총회', kind)
    o.kv('일시', re.sub(r'(\d)\s*:\s*(?=\d\d)', r'\1:', ' '.join(x for x in (d.val(r'^일시$'), d.val(r'^일시>날짜$'), d.val(r'^일시>시간$')) if x)))
    o.kv('장소', _flat(d.raw(r'^장소$')))
    o.kv('의결권 행사 기준일', d.val(r'^의결권행사기준일$'))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    _agenda_table(d, o)
    _business(d, o)
    _candidates(d, o)
    note = d.take(r'^기타투자판단')
    if note:
        o.prose('참고사항', note.value)


def _agenda_table(d: Doc, o: Out):
    rows = [r for r in d.grid(r'회의목적사항') if _cell(r, r'회의목적사항')]
    if rows:
        o.head('의안')
        nos = [re.sub(r'\s|제|호|의안', '', _cell(r, r'^번호$')) for r in rows]
        for no, r in zip(nos, rows):
            title, etc = _flat(_cell(r, r'회의목적사항')).lstrip('-·• '), ', '.join(x.strip(' -·') for x in _cell(r, r'^비고$').split('\n') if x.strip(' -·'))
            text = title if re.match(r'^제?\s*\d+(?:\s*-\s*\d+)*(?!\d|\s*(?:기|차|년|월|주|명|%))', title) or not no else f'제{no}호 {title}'
            res, seen, whole = _cell(r, r'가결여부'), _cell(r, r'행사주식수기준찬성률'), _cell(r, r'발행주식총수기준')
            if res:
                text += f': {res}' + (f' (찬성 {seen}%' + (f', 전체 주식의 {whole}%' if whole else '') + ')' if seen else '')
            o.bullet(text + (f' ({etc})' if etc else ''), 1 if '-' in no and no.split('-')[0] in nos else 0)
        o.gap()
    d.hide(r'주주총회\s*안건\s*세부\s*내역')


@layout('임시주주총회결과', '정기주주총회결과')
def meeting_result(d: Doc, o: Out):
    o.kv('주주총회', d.val(r'^주주총회일자?$'))
    o.kv('의결권 행사 기준일', d.val(r'^의결권행사기준일$'))
    _agenda_table(d, o)
    _results(d, o)
    _statement(d, o)
    _business(d, o)
    note = d.take(r'^기타투자판단')
    if note:
        o.prose('참고사항', note.value)
    _candidates(d, o, True)


def _results(d: Doc, o: Out):
    """'기타 결의내용'에 글로 적은 의안별 결과"""
    lines, seen = [], set()
    for ln in (x.strip() for x in d.raw(r'^기타결의내용$').split('\n')):
        m = re.match(r'^(?:→|⇒|▷|[-=]+>|:)\s*(.*)$', ln)
        if m and lines:
            lines[-1][1] += f' → {m.group(1)}'
        elif ln:
            no = re.match(r'^[-·•▶○\s]*제?\s*(\d+(?:\s*-\s*\d+)*)\s*호', ln)
            no = re.sub(r'\s+', '', no.group(1)) if no else ''
            seen.add(no)
            lines.append([int('-' in no and no.split('-')[0] in seen or not no and bool(lines) and ln[0] in '-·'), re.sub(r'^[-·•▶○\s]+', '', ln)])
    if lines:
        o.head('의안 결과')
        for depth, t in lines:
            o.bullet(t, depth)
        o.gap()


def _statement(d: Doc, o: Out):
    """정기주주총회에서 승인한 재무제표·배당·임원 현황"""
    ok = d.raw(r'^재무제표$')
    term = next((n for n in d.nodes if not n.used and re.match(r'^제\s*\d+\s*기$', n.text if isinstance(n, Text) else n.value if isinstance(n, Item) else '')), None)
    if term:
        term.used = True
        term = re.sub(r'\s+', '', term.text if isinstance(term, Text) else term.value)
    k = next((_SCALE[u] for rows in d.tables for ln in rows for t, _ in ln for u in [split_label(t)[1]] if u in _SCALE and re.search('재무제표|제.{0,6}기', ''.join(x for x, _ in ln))), 1)

    def money(pat):
        f = d.take(pat)
        n = num(f.value) if f else None
        return '' if n is None else f'{f.value.strip()}원' if '주당' in pat else won(n * _SCALE.get(f.unit, k))
    for scope, key in (('연결', '연결'), ('별도', r'개별\(별도\)')):
        got = [(label, money(rf'^{key}>{name}$')) for label, name in (('매출액', '매출액'), ('영업이익', '영업이익'), ('순이익', '당기순이익'), ('주당순이익', '주당순이익'), ('자산', '자산총계'), ('부채', '부채총계'), ('자본', '자본총계'), ('자본금', '자본금'))]
        if any(v for _, v in got):
            o.head(f'{term or ""} {scope} 재무제표'.strip() + (f' {ok}' if ok else ''))
            o.bullet(', '.join(f'{a} {b}' for a, b in got[:4] if b))
            o.bullet(', '.join(f'{a} {b}' for a, b in got[4:] if b))
    o.gap()
    said = {k: [d.raw(rf'감사의견>{p}$')] for k, p in (('연결', '연결'), ('별도', r'개별\(별도\)'))}
    said = {k: v for k, v in said.items() if v[0]}
    o.kv('감사의견', _opinions(said) if said else '')
    d.take(r'^배당$')
    paid, rate = [], []
    for kind, label in (('보통주식', '보통주'), ('종류주식', '종류주')):
        got = [(w, d.val(rf'배당금>{kind}>{p}')) for w, p in (('기말', '기말'), ('중간·분기', '중간'))]
        got = [(w, v) for w, v in got if v and v != '0원']
        if got:
            paid.append(f'{label} ' + ', '.join((f'{w} ' if len(got) > 1 or w != '기말' else '') + v for w, v in got))
        r = d.val(rf'시가배당[률율]>{kind}$') or d.val(rf'시가배당[률율]\S*>{kind}$')
        if r:
            rate.append(f'{label} {r}')
    one = len(paid) == 1 and len(rate) == 1
    o.kv('1주당 배당금', ', '.join(paid) + (f' (시가배당률 {rate[0].split()[-1]})' if one else ''))
    o.kv('시가배당률', '' if one else ', '.join(rate))
    kind, total = d.val(r'배당종류$'), d.val(r'배당금총액$')
    o.kv('배당금 총액', total + (f' ({kind})' if kind and total else ''))
    o.kv('주식배당률', d.val(r'주식배당률>보통주식$'))
    o.kv('주식배당 주식 수', d.val(r'배당주식총수>보통주식$'))
    new = _flat(d.raw(r'임원선임현황$'))
    o.kv('뽑은 임원', new + '명' if new.isdigit() else new.lstrip('-· '))
    v = lambda pat: d.raw(pat).strip()
    board, out_, share = v(r'>이사총수$'), v(r'>사외이사총수$'), v(r'>사외이사선임비율$')
    audit = sum(num(f.value) or 0 for f in d.fields if re.search(r'(?:상근|비상근)감사수?$', f.key) and not f.used)
    seats = sum(num(f.value) or 0 for f in d.fields if re.search(r'^선임후감사위원수>', f.key) and not f.used)
    d.drop(r'^선임후감사')
    text = [f'이사 {board}명' + (f' (사외이사 {out_}명, {share}%)' if out_ and share else '') if board else '', f'감사 {audit}명' if audit else '', f'감사위원 {seats}명' if seats else '']
    o.kv('선임 뒤 임원', ', '.join(x for x in text if x))
    d.hide(r'^\W*\d?\W*(?:재무제표\s*승인|배당\s*결의|임원\s*현황)')
    d.cut(r'부동산개발사업\s*투자비율')


def _business(d: Doc, o: Out):
    """사업목적 변경 표 — 전체 목록을 전·후로 되풀이해 적으므로 넣고 뺀 것만"""
    lines = lambda s: [re.sub(r'^(?:\d{1,3}\s*[.)]|[-·])\s*', '', x.strip()) for x in s.split('\n') if x.strip()]
    got, why = {}, []
    for g in [n for n in d.nodes if isinstance(n, Grid) and not n.used and n.head and re.search(r'^사업목적|^구\s*분$', n.head[0]) and
              all(re.match(r'^사업\s*목적', r[0]) for r in n.rows)]:
        g.used = True
        for r in g.rows:
            row = dict(zip([re.sub(r'\s+', '', h) for h in g.head], r))
            only = next((k for k in ('추가', '삭제') if k in r[0]), '')
            if only:                             # 넣거나 뺀 목록만 적는 칸
                got.setdefault(only, []).extend(next((x for x in (lines(_cell(row, p)) for p in (r'^내용', r'^변경전', r'^변경후')) if x), []))
                why.append(_flat(_cell(row, r'이유')))
                continue
            a, b, new = lines(_cell(row, r'^변경전')), lines(_cell(row, r'^변경후')), lines(_cell(row, r'^내용'))
            if not (a or b or new):
                continue
            got.setdefault('추가', []).extend(new + [x for x in b if a and x not in a])
            got.setdefault('삭제', []).extend(x for x in a if x not in b)
            why.append(_flat(_cell(row, r'이유')))
    for k, xs in got.items():
        if xs:
            o.head(f'사업목적 {k}')
            for x in xs:
                o.bullet(x)
    o.gap()
    o.kv('사업목적을 바꾸는 이유', ' / '.join(dict.fromkeys(x for x in why if x)))
    d.hide(r'^\W*사업목적\s*변경\s*세부\s*내역')


# ── 두 해를 견주는 표(감사보고서 제출 · 손익구조 변동 · 관리종목 사유) ──
_YEAR_LINES = (('매출액', r'^(?:매출액|영업수익|순영업수익)'), ('영업이익', r'^영업(?:이익|손익|손실$)'), ('세전이익', r'^법인세비용차감전\S*(?:이익|손익|손실)$'),
               ('순이익', r'^(?:당기|반기|분기)순(?:이익|손익|손실)'), ('지배주주 순이익', r'^지배기업소유주지분'), ('자산', r'^자산총계'), ('부채', r'^부채총계'),
               ('자본', r'^자본총계(?!\[)'), ('자본금', r'^자본금$'))


def _vs(a, b) -> str:
    """이번 a, 지난 b → '🔴 +32.4%' · '흑자 전환' · '적자 전환' · '적자 66.2% 줄어듦'"""
    if a is None or not b:
        return ''
    if b < 0 <= a:
        return '흑자 전환'
    if a < 0 < b:
        return '적자 전환'
    r = (a / b - 1) * 100
    if abs(r) >= 1000:                           # '적자 7,026.5% 늘어남'보다 '적자 71배'
        return ('적자' if a < 0 else '🔴') + f' {a / b:,.0f}배'
    if a < 0:
        return f'적자 {abs(r):,.1f}% ' + ('늘어남' if r > 0 else '줄어듦') if abs(r) >= .05 else '적자 계속'
    return ('🔴 ' if r > 0 else '🔵 ') + f'{r:+,.1f}%' if abs(r) >= .05 else '변동 없음'


def _beside(label: str, a, b, vs: str = '', last: str = '전년') -> str:
    """'매출액 1,098억원 (전년 1,041억원, 🔴 +5.5%)'"""
    return f'{label} {won(a)}' + ('' if b is None else f' ({last}과 같음)' if a == b else f' ({last} {won(b)}' + (f', {vs}' if vs else '') + ')')


def _years(d: Doc) -> list:
    """[(구역 '연결'·'별도'·'', 위 이름, 이름, 단위 배수, [당해, 직전, …])]"""
    out, seen, base = [], False, _flat(d.raw(r'^재무제표의종류$'))
    for rows in d.tables:
        flat = [([re.sub(r'\s+', '', t).lstrip('-·*') for t, v in cells if not v and t], [t for t, v in cells if v]) for cells in rows]
        if not any(sum(bool(re.search('당해|직전', x)) for x in labels) >= 2 for labels, _ in flat):
            continue
        text = '|'.join(x for labels, _ in flat for x in labels)
        scope = '연결' if re.search(r'연결(?:감사의견|재무내용|손익내용|재무현황)', text) else ''
        seen = seen or bool(scope)
        scope = scope or next((re.sub(r'\W.*', '', vs[0]) for ls, vs in flat if vs and re.search('재무내용', ''.join(ls)) and re.match('연결|개별|별도', vs[0])), '') or \
            next((vs[-1] for ls, vs in flat if len(vs) > 2 and vs[0] in ('연결', '별도')), '') or ('별도' if seen else base)
        scope, k, on = '별도' if scope == '개별' else scope, 1, False
        for (labels, values), cells in zip(flat, rows):
            for t, v in cells:
                u = split_label(t)[1] if not v else ''
                if u in _SCALE:
                    k = _SCALE[u]
            on = on or sum(bool(re.search('당해|직전', x)) for x in labels) >= 2
            if on and labels and len(values) > 1:
                out.append((scope, labels[0] if len(labels) > 1 else '', labels[-1], k, values))
    return out


def _opinions(said: dict) -> str:
    """{'연결': ['적정', '적정'], '별도': […]} → '적정 (연결·별도 모두, 지난해도 적정)'"""
    def one(i):
        got = {k: _flat(v[i]) for k, v in said.items() if len(v) > i and not is_blank(v[i])}
        same = list(dict.fromkeys(got.values()))
        return same[0] if len(same) == 1 else ', '.join(f'{k} {v}' for k, v in got.items())
    now, last = one(0), one(1)
    more = (['연결·별도 모두'] if len(said) > 1 and ',' not in now else []) + ([('지난해도 ' if last == now else '지난해 ') + last] if last else [])
    return now + (f" ({', '.join(more)})" if now and more else '')


def _numbers(d: Doc, o: Out, rows: list, scope: str, part: slice, title: str):
    """한 구역의 실적(또는 재무 상태)을 '매출액 1,098억원 (전년 1,041억원, 🔴 +5.5%)' 줄로"""
    got = {}
    for s, _, name, k, vals in rows:
        for label, pat in _YEAR_LINES[part]:
            a, b = num(vals[0]), num(vals[1])
            if s == scope and label not in got and re.search(pat, name) and a is not None:
                got[label] = (a * k, b * k if b is not None else None)
    if got:
        o.head(f'{scope} {title}'.strip())
        for label, _ in _YEAR_LINES[part]:
            if label in got:
                a, b = got[label]
                o.bullet(_beside(label, a, b, _vs(a, b) if title == '실적' else ''))
        o.gap()


@layout('감사보고서제출', '매출액또는손익구조', '내부결산시점', '자본잠식', '반기검토')
def yearly(d: Doc, o: Out):
    """한 해 실적과 감사의견 — 이번 해와 지난해를 나란히"""
    _subsidiary(d, o)
    rows = _years(d)
    if not rows:
        return
    ends = {k: [dates(vs[0]) for _, _, n, _, vs in rows if n == k and re.match(r'\d{4}', vs[0])] for k in ('시작일', '종료일')}
    year = int(ends['종료일'][0][:4]) if ends['종료일'] else 0
    said = {}
    for scope, up, name, _, vals in rows:
        if re.search(r'(?:감사|검토|\))의견$', name):
            said[scope or '별도'] = vals[:2]
        elif re.search(r'(?:감사|검토|\))의견$', up) and re.match(r'연결|개별|별도', name):
            said['연결' if name.startswith('연결') else '별도'] = vals[:2]
    o.kv('감사의견' if '감사보고서' in d.report_nm else '검토의견', _opinions(said))
    why = next((vs[0] for _, _, n, _, vs in rows if re.match(r'^(?:주요)?사유$', n) and not is_blank(vs[0])), '')
    o.prose('의견 사유', why)
    quiet = []
    for label, pat in (('계속기업 불확실성', r'^계속기업존속불확실성'), ('감사의견과 관련 없는 계속기업 불확실성 기재', r'관련없는계속기업'), ('내부회계관리제도 의견 비적정', r'^내부회계관리제도')):
        got = [vs for _, _, n, _, vs in rows if re.search(pat, n)]
        now, last = (any(len(vs) > i and re.match(r'^(?:해당|기재)', vs[i].strip()) for vs in got) for i in (0, 1))
        if now or last:
            o.kv(label, ('있음' if now else '없음') + f" (지난해 {'있음' if last else '없음'})")
        elif got:
            quiet.append(label)
    if quiet:
        o.kv('해당 없는 항목', ', '.join(quiet))
    who = d.val(r'^회계감사인명?$')
    got = d.val(r'^감사보고서수령일자?$') or next((dates(vs[0]) for _, _, n, _, vs in rows if re.search(r'보고서(?:수령|접수)', n) and not is_blank(vs[0])), '')
    o.kv('감사인', who + (f' (보고서 받은 날 {got})' if got else ''))
    o.kv('결산기간', period(ends['시작일'][0], ends['종료일'][0]) if ends['시작일'] and ends['종료일'] else '')
    scopes = list(dict.fromkeys(s for s, *_ in rows))
    for s in scopes:
        _numbers(d, o, rows, s, slice(0, 5), '실적')
    o.prose('바뀐 이유', d.raw(r'변동주요원인$'))
    for s in scopes:
        _numbers(d, o, rows, s, slice(5, 9), '재무 상태')
    for _, _, name, _, vals in rows:
        a, b = num(vals[0]), num(vals[1])
        if name.startswith('자본잠식률') and ((a or 0) > 0 or (b or 0) > 0):
            o.kv('자본잠식률', (f"{vals[0]}%" if (a or 0) > 0 else "없음") + (f' (지난해 {vals[1]}%)' if (b or 0) > 0 else ''))
            break
    at = lambda i: f'{year - i}년' if year else ('당해', '직전', '전전', '3년 전', '4년 전')[i]
    loss = [vs for _, _, n, _, vs in rows if re.match(r'^\(?법인세비용차감전계속사업손실/자기자본', n)]
    if loss and any((num(v) or 0) > 0 for v in loss[0]):
        over = [at(i) for i, v in enumerate(loss[1]) if '초과' in v] if len(loss) > 1 else []
        o.kv('자기자본 대비 세전손실', ', '.join(f'{at(i)} {v.strip()}%' for i, v in enumerate(loss[0]) if num(v)) + (f" (50% 초과: {', '.join(over)})" if over else ''))
    for _, _, n, k, vs in rows:
        if n.startswith('영업손실(') and any(num(v) for v in vs):
            o.kv('최근 영업손실', ', '.join(f'{at(i)} {won(num(v) * k)}' for i, v in enumerate(vs) if num(v)))
    sub = next((vs for _, _, n, _, vs in rows if n.startswith('연결대상종속회사수')), None)
    if sub and num(sub[0]) is not None:
        o.kv('연결 종속회사', f'{sub[0].strip()}곳' + (f' (지난해 {sub[1].strip()}곳)' if num(sub[1]) is not None and sub[1].strip() != sub[0].strip() else ''))
    if _yes(d, r'^손상차손비율'):
        o.kv('손상차손비율 50% 이상', '예')
    d.cut(r'^\W*(?:자본잠식률|최근\s*[35]\s*사업연도|손상차손비율)')
    d.drop(r'의견$|의견비적정|계속기업존속|^내부회계관리|(?:^|>)(?:자산총계|부채총계|자본총계|자본금|매출액|영업이익|법인세비용차감전\S*|(?:당기|반기)순이익|비지배지분제외자본총계|자기자본\S*)$|지배기업소유주|종속회사수|^자본잠식률|(?:검토|감사|\))의견(?:등)?>|(?:^|>)주요재무내용\S*$|'
           r'^대규모법인|(?:^|>)(?:시작일|종료일)$|재무내용>?$|^연결재무제표제출대상|(?:^|>)(?:주요)?사유$|보고서(?:수령|접수)|^자본총계\(')
    for n in d.nodes:
        if isinstance(n, Grid) and any(re.search('당해|직전', h) for h in n.head) or isinstance(n, Text) and (
                re.search(r'재무내용|재무요건|손익내용|감사의견 등|의견 등|검토\(감사\)의견|주요 재무|결산기간|재무현황|사유 발생\s*$', n.text) and len(n.text) < 90 or re.match(r'^당해 정보는 외부감사인', n.text)):
            n.used = True


# ── 잠정실적 · 실적 전망 ──
_SHORT = (('법인세비용차감전계속사업이익', '세전이익'), ('법인세비용차감전순이익', '세전이익'), ('지배기업소유주지분순이익', '지배주주 순이익'), ('당기순이익', '순이익'),
          ('연결재무제표기준당기순이익(누계실적)', '연결 순이익'))


def _line_of(cells: list) -> tuple:
    """표 한 행 → (이름들, 값들). 이름까지 입력 칸에 적은 표는 첫 칸이 이름이다"""
    i = next((i for i, (t, v) in enumerate(cells) if v or is_blank(t)), len(cells)) or 1
    return [re.sub(r'\s+', ' ', t).strip() for t, _ in cells[:i]], [t.strip() for t, _ in cells[i:]]


_OWN_UNIT = re.compile(r'\s*[(（](?:단위[:：]?)?\s*(백만불|백만달러|(?:천|만|백만)?\s*(?:대|톤|명|건|개|㎥|㎡|Gcal|TEU|CGT|GT|MWh|GWh|kWh|MW|GW|kl|㎘|배럴|kg)|척|%)\s*(?:,[^)）]*)?[)）]')


def _own_unit(name: str) -> str:
    """'수주(백만불, 누계기준)' → '백만불' — 표 전체 단위와 다른 단위를 쓰는 줄"""
    m = _OWN_UNIT.search(name or '')
    return re.sub(r'\s+', '', m.group(1)) if m else ''


def _short(name: str) -> str:
    flat = re.sub(r'\s+', '', name)
    return next((b for a, b in _SHORT if flat == a), name)


def _told(d: Doc):
    """공정공시의 '누구에게 언제 알렸는지' — 행사만 남기고 뺀다"""
    d.drop(r'정보제공|^연락처|관련부서$|전화번호$|제공자$|제공대상자$')
    d.hide(r'^\W*동\s*정보는\s*(?:잠정치|예측정보)')


def _result_rows(tables) -> tuple:
    """잠정실적 표 → ({'당기실적': (시작, 끝), …}, [('누계'|'', 묶음, 이름, 값들, 위 이름, 금액 배수, 금액이 아닌 단위)])
    ⚠️ 단위는 줄마다 — 앞 표는 백만원, 다음 표는 천톤인 공시가 있다(한국가스공사 20261210800127)"""
    spans, blocks, k, unit, on, group, parent, sofar = {}, [], 1, '', False, '', '', False
    for rows in tables:
        for cells in rows:
            names, values = _line_of(cells)
            flat, whole = re.sub(r'\s+', '', ''.join(names)), re.sub(r'\s+', '', ''.join(t for t, _ in cells))
            if re.match(r'^(?:당기|전기|전년동기|당기누계)실적$', flat) and values and re.match(r'\d{4}', values[0]):
                spans[flat] = (dates(values[0]), dates(values[-1]))
            told = re.search(r'단위[:：]?\(?([^,\s()]+)', whole)
            u = told or re.search(r'^구분[:：]?\(([^,)]+)', whole)
            if u and u[1] in _SCALE:
                k, unit = _SCALE[u[1]], ''
            elif u and (told or _own_unit(f'({u[1]})')):
                unit = u[1]
            if '정보제공' in flat:
                on = False
            elif flat.startswith('구분'):
                on, group = on or '당기실적' in whole, ''
                sofar = '당기누' in whole and '당기실적' not in whole      # 한 달 판매 다음에 '당기누적(1~6월)' 표를 따로 둔 공시(현대자동차 · 기아)
            elif on and names and values:
                if all(is_blank(v) for v in values):      # 값이 없는 줄은 아래 줄들의 묶음 이름 — '기 타 - - -'는 그냥 빈 줄이다
                    group = '' if re.match(r'^(?:기타|합계|총계|소계|계)', flat) else names[0] if len(names) == 1 else group
                    continue
                own = len(names) == 1
                parent = names[0] if own and _own_unit(names[0]) else parent if own else ''
                blocks.append(('누계' if sofar or '누계실적' in flat else '', group if own else '', names[0], values, parent if own and parent != names[0] else '', k, unit))
    return spans, blocks


def announced(html: str) -> dict:
    """잠정실적 공시의 이번 기간 {'revenue', 'operating_profit', 'net_income'}(원) — 있는 것만. 표의 행 그대로 읽는다:
    옛 추출(extract_preliminary_current)은 값을 이름표로 쓰는 사전이라 세전이익과 순이익이 같은 숫자면 하나를 잃는다(라온피플 20261021900206)."""
    keys, out = {'매출액': 'revenue', '영업이익': 'operating_profit', '당기순이익': 'net_income'}, {}
    for total, group, name, vs, _, k, unit in _result_rows(read_form(html).tables)[1]:
        key = keys.get(re.sub(r'\s+', '', name))
        if key and not total and not group and not unit and vs and num(vs[0]) is not None:
            out.setdefault(key, round(num(vs[0]) * k))
    return out


@layout('잠정)실적', '잠정실적', '잠정영업실적')
def prelim(d: Doc, o: Out):
    """잠정실적 — 이번 실적과 누적, 앞 기간·지난해와 견준 값"""
    _subsidiary(d, o)
    spans, blocks = _result_rows(d.tables)
    if not blocks:
        return
    now = spans.get('당기실적')
    a, b = (_as_date(x) for x in now) if now else (None, None)
    days = (b - a).days if a and b else 90
    before = '전달' if days < 32 else '전분기' if days < 100 else '앞 기간'
    scope = '연결' if '연결' in d.report_nm.split('(')[0] or any(re.match(r'^[\d.\s]*연결\s*실적\s*내용', t) for rows in d.tables for ln in rows for t, _ in ln[:1]) else '별도'
    o.kv('실적 기간', period(*now) if now else '')
    o.kv('기준', f'{scope} 재무제표, 확정 전 잠정치')

    def line(block, total=False):
        _, _, name, vs, parent, k, unit = block
        vs = list(vs) + [''] * 7
        a, p, y = num(vs[0]), num(vs[1]), num(vs[4])
        own = _own_unit(name) or _own_unit(parent) or unit
        show = (lambda v: _plain(v) + own) if own else lambda v: won(v * k)
        if own in ('백만불', '백만달러'):
            show = lambda v: f'{v / 100:,.2f}'.rstrip('0').rstrip('.') + '억 달러'
        text, more = show(a) if a is not None else _flat(vs[0]), []
        if not total and '누계' in re.sub(r'^[^(]*', '', name or '') + re.sub(r'^[^(]*', '', parent):
            more.append('올해 누적')
        for word, base, pct, turn in ((before, p, vs[2], vs[3]), ('전년', y, vs[5], vs[6])):
            if is_blank(pct) and is_blank(turn):
                continue
            r = num(pct)
            if a is not None and base and not (a > 0 and base > 0 and r):
                said = _vs(a, base)
            elif r and (a is None or not base or (r > 0) == (a > base)):
                said = f"{'🔴' if r > 0 else '🔵'} {r:+,.1f}%"
            else:
                said = _vs(a, base) or re.sub('전환$', ' 전환', _flat(turn))
            more.append(f'{word} 대비 {said}')
        return f"{_short(re.sub(r'[(（][^)）]*(?:불|원|달러|누계|기준)[^)）]*[)）]', '', _OWN_UNIT.sub('', name, count=1)).strip() if _own_unit(name) else name)} {text}" + (f" ({', '.join(more)})" if more else '')

    main = [b for b in blocks if b[0] == '' and not b[1]]
    total = [b for b in blocks if b[0] == '누계']
    if main:
        o.head(_term(now) + ' 실적')
        for b in main:
            o.bullet(line(b), int(bool(b[4])))
        o.gap()
    same = {b[2]: b[3][0] for b in main}
    if total and any(same.get(b[2]) != b[3][0] for b in total):
        span = spans.get('당기누계실적')
        o.head(f"{span[0][:4]}년 누적 실적 ({int(span[0][5:7])}~{int(span[1][5:7])}월)" if span and re.match(r'(\d{4})-\d\d-\d\d$', span[0]) and span[0][:4] == span[1][:4] else '누적 실적')
        for b in total:
            o.bullet(line(b, True))
        o.gap()
    shown = None
    for b in blocks:
        if b[1]:
            if b[1] != shown:
                o.head(b[1])
                shown = b[1]
            o.bullet(line(b), int(bool(b[4])))
    o.gap()
    for n in d.nodes:                            # 위에서 행 그대로 읽은 표
        if n.used:
            continue
        if isinstance(n, Grid) and re.search('당기|전기|실적', ''.join(n.head)) or isinstance(n, Item) and re.search(
                r'실적|매출액|영업이익|순이익|증감[율률]|흑자|^\s*구분|당해|누계', ' '.join(n.path)) and not re.search('참고|중요사항|정보제공', ' '.join(n.path)):
            n.used = True
        elif isinstance(n, Text) and (n.level or len(n.text) < 90) and re.search(r'실적|단위|증감|당기|순이익|매출', n.text) and not re.search(r'[다요음함임됨]\.?$', n.text):
            n.used = True
        elif isinstance(n, Item) and any(re.sub(r'\s+', '', n.path[-1]) == re.sub(r'\s+', '', b[2]) for b in blocks if n.path):
            n.used = True
        elif isinstance(n, Text) and re.match('|'.join(['구분[:：(]', '기타[-–]'] + [re.escape(re.sub(r'\s+', '', x)) + r'[-\d]' for b in blocks for x in b[1:3] if x]), re.sub(r'\s+', '', n.text)):
            n.used = True
    _told(d)


def _term(span) -> str:
    """('2025-10-01', '2025-12-31') → '2025년 4분기' · 한 달이면 '2026년 11월'"""
    if not span or not re.match(r'\d{4}-', span[0]):
        return '이번'
    (y, m), (y2, m2) = (map(int, x.split('-')[:2]) for x in span)
    n = (y2 - y) * 12 + m2 - m + 1
    return f'{y}년 {m}월' if n == 1 else f'{y}년 {(m + 2) // 3}분기' if n == 3 and m % 3 == 1 else f'{y}년' if n == 12 and m == 1 else f"{y}년 {'상' if m == 1 else '하'}반기" if n == 6 and m in (1, 7) else f'{y}년 {m}월 ~ {y2}년 {m2}월'


@layout('영업실적등에대한전망')
def outlook(d: Doc, o: Out):
    """회사가 내놓은 실적 전망(가이던스) — 해마다 무엇을 얼마로 보는지"""
    years, lines, k, plan = [], {}, 1, {}
    for rows in d.tables:
        for cells in rows:
            labels, values = [t for t, v in cells if not v and t], [t for t, v in cells if v]
            text = re.sub(r'\s+', '', ''.join(labels))
            if text.startswith('구분') and '사업연도' in text and values:
                years, k = [v.strip() for v in values], _SCALE.get(split_label(labels[0])[1], 1)
            elif years and re.match(r'^\d{1,2}\.', text):
                break
            elif years and labels and not re.match(r'^(?:대상기간|시작일|종료일)', text):
                for y, v in zip(years, values):
                    if not is_blank(v):
                        plan.setdefault(_short(split_label(labels[-1])[0]), abs(num(v) or 0) * k)
                        amount = re.sub(r'(?<![\d.])\d[\d,]*(?:\.\d+)?(?![\d.]*\s*(?:%|배|[가-힣]))', lambda m: won(num(m.group(0)) * k), v) if re.fullmatch(r'[\d,.\s~∼\-–()]+', v.strip()) else _flat(v)
                        lines.setdefault(y, []).append(f'{_short(split_label(labels[-1])[0])} {amount}')
        if lines:
            break
    if years and not lines:
        o.kv('전망', '숫자로 적은 전망은 없음')
        d.drop(r'영업실적전망내용|(?:^|>)(?:구분|사업연도|대상기간\S*)$')
        for n in d.nodes:
            if isinstance(n, Text) and re.search(r'^\W*1?\W*(?:연결)?\s*영업실적\s*전망\s*내용', n.text) or isinstance(n, (Text, Grid)) and re.fullmatch(
                    r'(?:매출액|영업이익|법인세비용차감전\S*|당기순이익|지배기업\S*)[\s-]*', n.text if isinstance(n, Text) else ' '.join(x for r in [n.head] + n.rows for x in r)):
                n.used = True
    for y, got in lines.items():
        o.head(f'{y}년 전망')
        for ln in got:
            o.bullet(ln)
    o.gap()
    if lines:
        for n in d.nodes:
            if isinstance(n, Text) and re.match(r'^\W*2\W*전망', n.text) or isinstance(n, Item) and re.search(r'전망또는예측', re.sub(r'\s+', '', ''.join(n.path))):
                break
            n.used = True
    o.prose('전망의 근거', d.raw(r'^전망또는예측의근거$'))
    span = d.val(r'^대상기간$')
    g = next((n for n in d.nodes if isinstance(n, Grid) and not n.used and [re.sub(r'\s+', '', h) for h in n.head[1:3]] == ['전망', '실적']), None)
    if g:
        g.used = True
        k = _SCALE.get(split_label(g.head[0])[1], 1)
        got = [r for r in g.rows if num(r[1]) is not None or num(r[2]) is not None]
        if got:
            o.head('지난 전망과 실제' + (f' ({span})' if span else ''))
            odd = any(plan.get(_short(split_label(r[0])[0])) and abs(num(r[1]) or num(r[2]) or 0) * k > 20 * plan[_short(split_label(r[0])[0])] for r in got)
            if odd:                              # 회사가 단위를 잘못 적은 표 — 금액을 단정하지 않고 숫자만 옮긴다
                o.lines.append(f'원문에는 단위가 {split_label(g.head[0])[1]}이라고 적혀 있지만 올해 전망과 크기가 맞지 않아 숫자만 옮깁니다.')
            for r in got:
                show = lambda v: _flat(v) if num(v) is None or odd else won(num(v) * k)
                a, b = num(r[1]), num(r[2])
                gap = '전망과 같음' if a and a == b else f'전망보다 {(b - a) / a * 100:+.1f}%' if a and b is not None and a > 0 else f"오차 {r[3].strip(' %')}%" if len(r) > 3 and not is_blank(r[3]) else ''
                o.bullet(f'{_short(split_label(r[0])[0])} 전망 {show(r[1])}, 실적 {show(r[2])}' + (f' ({gap})' if gap else ''))
            o.gap()
    d.hide(r'^\W*최근\s*영업실적\s*등에\s*대한\s*전망')
    _told(d)


@layout('주식매수선택권행사')
def option_use(d: Doc, o: Out):
    """주식매수선택권(스톡옵션)을 실제로 쓴 사람과 주식 수"""
    for r in d.grid(r'총발행주식수', r'행사비율')[:1]:
        kinds = [(w, num(_cell(r, rf'행사주식수\S*{w}$')) or 0) for w in ('신주', '자기주식', '차액보상')]
        n = num(_cell(r, r'합계$')) or sum(v for _, v in kinds)
        o.kv('행사한 주식', f"{_plain(n)}주 (발행주식의 {_cell(r, r'^행사비율')})")
        o.kv('주는 방법', ', '.join(f'{w} {_plain(v)}주' for w, v in kinds if v) if sum(bool(v) for _, v in kinds) > 1 else next((w for w, v in kinds if v), ''))
        o.kv('발행주식 총수', f"{_cell(r, r'총발행주식수')}주")
    o.kv('새 주식 상장 예정일', d.val(r'^신주상장예정일'))
    people, days = {}, []
    for r in d.grid(r'^행사일$', r'행사자'):
        n = num(_cell(r, r'합계$')) or sum(num(_cell(r, rf'행사주식수\S*{w}$')) or 0 for w in ('신주', '자기주식', '차액보상'))
        g = people.setdefault((_flat(_cell(r, r'성명')), _flat(_cell(r, r'관계$')), _cell(r, r'^행사가격')), [0])
        g[0] += n
        days.append(dates(_cell(r, r'^행사일$')))
    days = sorted(set(days))
    if people:
        o.head('행사한 사람' + (f' ({days[0]}' + (f' ~ {days[-1]}' if len(days) > 1 else '') + ')' if days else ''))
        rows = sorted(people.items(), key=lambda kv: -kv[1][0])
        for (name, rel, price), (n,) in rows[:12]:
            o.bullet(f'{name} ({rel}) {_plain(n)}주 (1주 {price})')
        if len(rows) > 12:
            o.bullet(f'그 밖에 {len(rows) - 12}명 모두 {_plain(sum(v[0] for _, v in rows[12:]))}주')
        o.gap()
    for r in d.grid(r'잔여주식수')[:1]:
        o.kv('아직 남은 주식매수선택권', f"{_cell(r, r'잔여주식수')}주")
    d.hide(r'^\W*일별\s*행사\s*내역|잔여\s*현황$|행사주식수\s*현황$')


@layout('본점소재지변경')
def address(d: Doc, o: Out):
    for label, pat in (('옮기기 전', '변경전'), ('옮긴 곳', '변경후')):
        o.kv(label, ' '.join(x for x in (_flat(d.raw(rf'{pat}>주소$')), _flat(d.raw(rf'{pat}>상세주소$'))) if x))
    d.hide(r'^\W*\d?\W*변경\s*내용$')
    o.kv('옮기는 날', d.val(r'^이전\(?(?:예정)?\)?일자?$'))
    o.kv('이유', _flat(d.raw(r'^변경사유$')))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))


@layout('전환가액의조정', '전환주식의전환가액조정', '행사가액의조정', '교환가액의조정')
def reprice(d: Doc, o: Out):
    """전환가액 조정 — 얼마에서 얼마로, 바꿀 수 있는 주식이 얼마나 늘었는지"""
    _subsidiary(d, o)
    what = next((k for k in ('전환가액', '행사가액', '교환가액') if k in d.report_nm), '전환가액')
    many = 0
    for r in d.grid(r'조정전\S*가액', r'조정후\S*가액'):
        a, b, seq = _cell(r, r'조정전'), _cell(r, r'조정후'), _cell(r, r'회차')
        x, y = num(a), num(b)
        if x and y:
            o.kv((f'제{seq}회 ' if seq else '') + what, f'{_plain(x)}원 → {_plain(y)}원 ({(y / x - 1) * 100:+.1f}%)')
            many += 1
    for r in d.grid(r'조정전\S*주식수', r'조정후\S*주식수'):
        a, b, seq = _cell(r, r'조정전'), _cell(r, r'조정후'), _cell(r, r'회차')
        key = next((k for k in r if re.search(r'미전환|미상환|미행사|미교환', k)), '')
        left = fmt(r.get(key, ''), '원' if re.search('권면|총액|금액', key) else '주')
        o.kv((f'제{seq}회 ' if seq and many > 1 else '') + '바꿀 수 있는 주식', f'{_plain(num(a) or 0)}주 → {_plain(num(b) or 0)}주')
        o.kv('남은 금액' if '원' in left else '남은 주식', left if '원' in left else fmt(left, '주') if left else '')
    kind = _flat(d.raw(r'^종류$|전환주식의종류>종류$'))
    o.kv('전환주식', kind + (f" ({d.val(r'발행일$')} 발행)" if kind and d.find(r'발행일$') else ''))
    o.kv('적용일', d.val(r'^조정가액적용일$'))
    o.kv('조정 사유', _flat(d.raw(r'^조정사유$')))
    o.prose('조정 근거와 방법', d.raw(r'^조정근거및방법$'))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))


# ── 주식으로 바꾸거나 사 가는 권리의 행사 ──
@layout('전환청구권행사', '전환청구권ㆍ신주인수권ㆍ교환청구권행사', '신주인수권행사', '교환청구권행사')
def claims(d: Doc, o: Out):
    """전환·교환·신주인수권 행사 — 몇 주가 나왔고 얼마나 남았는지"""
    _subsidiary(d, o)
    o.kv('구분', d.val(r'^구분$'))
    n, ratio = d.raw(r'행사주식수누계'), d.raw(r'발행주식총수대비').strip('% ')
    o.kv('행사한 주식', f'{n}주' + (f' (발행주식의 {ratio}%)' if ratio else '') if n else '')
    o.kv('발행주식 총수', d.val(r'발행주식총수$|총발행주식수'))
    rows, sums = d.grid(r'^(?:청구|행사)일자?$', r'주식수'), {}
    for r in rows:
        price = _cell(r, r'가액$|가액\(')
        g = sums.setdefault((_cell(r, r'회차$'), _flat(_cell(r, r'종류종류$|종류$')), price), [0, 0, 0, [], [], ''])
        money = _cell(r, r'^(?:청구|행사)금액')
        g[0] += num(re.sub(r'[원\s]|KRW.*', '', money)) or 0
        g[1] += num(_cell(r, r'^청구주식수')) or 0
        g[2] += num(_cell(r, r'^(?:발행한?|교환|전환)주식수')) or 0
        g[3].append(dates(_cell(r, r'^(?:청구|행사)일')))
        g[4].append(dates(_cell(r, r'^상장')))
        g[5] = dates(_cell(r, r'종류발행일$'))
    if sums:
        o.head('행사 내역')
        for (seq, kind, price), (money, asked, got, ds, listed, born) in sums.items():
            name = (f'제{seq}회 ' if re.match(r'^[\d-]+$', seq) and not re.search(r'제\s*\d+\s*회', kind) else '') + kind + (f' ({born} 발행)' if born else '')
            left = won(money) if money else f'{_plain(asked)}주' if asked else ''
            o.bullet(f'{name} {left} → {_plain(got)}주' + (f" (1주 {fmt(price, '원', '전환가액')})" if price else ''))
            ds, listed = sorted(set(x for x in ds if x)), sorted(set(x for x in listed if re.match(r'\d', x)))
            when = (ds[0] if len(ds) == 1 else f'{ds[0]} ~ {ds[-1]}') + ' 행사' if ds else ''
            o.bullet(', '.join(x for x in (when, f"{', '.join(listed)} 상장(예정)" if listed else '') if x), 1)
        o.gap()
    rows = d.grid(r'^신고일현재|잔액', r'가능주식수')
    if rows:
        o.head('남은 사채' if any('사채' in h or '권면' in h for h in rows[0]) else '남은 전환주식')
        for r in rows:
            seq, kind, price = _cell(r, r'회차$'), _flat(_cell(r, r'종류종류$|종류$')), _cell(r, r'가액(?:\(|$)')
            stock = '사채' not in ''.join(r) and '권면' not in ''.join(r)
            left, first = (fmt(_cell(r, p), '주' if stock else '원', '금액') for p in (r'^신고일현재', r'^발행당시'))
            more = num(re.sub(r'주$', '', _cell(r, r'가능주식수')))
            o.bullet(' '.join(x for x in (f'제{seq}회' if re.match(r'^[\d-]+$', seq) else seq, kind) if x) + (' 남은 것 없음' if left in ('0원', '0주', '') else f' {left}') +
                     (f' (발행 {first})' if first else '') + (f", 바꾸면 {_plain(more)}주 (1주 {fmt(price, '원', '전환가액')})" if more and price else ''))
        o.gap()
    d.hide(r'^\W*일별\s*\S*\s*(?:청구|행사)\s*내역|^\W*(?:전환|교환|신주)\S*\s*\S*\s*잔액$')


@layout('발행후만기전사채취득')
def buyback_bond(d: Doc, o: Out):
    """사채를 만기 전에 되사들임(거래소 서식)"""
    _subsidiary(d, o)
    seq, kind = d.val(r'^(?:전환|신주인수권부|교환)사채\(?.*\)?$'), _flat(d.raw(r'>사채의종류$'))
    a, b = d.val(r'>발행일자?$'), d.val(r'>만기일$')
    o.kv('사채', (f'제{seq}회 ' if seq and num(seq) else '') + kind + (f' ({a} 발행, {b} 만기)' if a and b else ''))
    paid, face = d.val(r'^사채취득금액'), d.val(r'취득한사채의권면')
    o.kv('취득 금액', paid + (f' (권면 {face})' if face else ''))
    o.kv('취득일', d.val(r'취득일자?$'))
    o.kv('취득 뒤 남은 금액', d.val(r'^취득후사채의권면'))
    o.kv('전환·행사 가액', d.val(r'>주당\S*가액$'))
    o.prose('사유와 처리 방법', d.raw(r'^만기전취득사유'))
    o.kv('취득 자금', _flat(d.raw(r'^취득자금의원천$')))
    o.kv('취득 방법', _flat(d.raw(r'^사채의취득방법$')))
    d.drop(r'>발행방법$|기준환율$')


@layout('단기차입금증가결정')
def short_loan(d: Doc, o: Out):
    _subsidiary(d, o)
    for f in _ratio([f for f in d.fields if f.top == '단기차입내역' and not f.used and not f.blank]):
        if f.name == '차입금액':
            o.kv('늘리는 단기차입금', f.text())
    d.drop(r'^단기차입내역>')
    _tail(d, o, ('쓰는 곳', r'^차입목적$'), ('차입 방식', r'^차입형태$'))
    for r in d.grid(r'차입전$', r'차입후$'):
        name = re.sub(r'\(원\)|^\W+', '', next(iter(r.values()), '')).strip()
        a, b = _cell(r, r'차입전$'), _cell(r, r'차입후$')
        if '합계' in name and b:
            o.kv('단기차입금 합계', (won(num(a)) if num(a) else '0원') + ' → ' + won(num(b)))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))


@layout('수시공시의무관련사항')
def fair_disclosure(d: Doc, o: Out):
    """공정공시 — 알린 내용만(누구에게 언제 알렸는지·연락처는 뺀다)"""
    text = '\n'.join(n.text for n in d.nodes if isinstance(n, Text) and not n.used and len(n.text) > 60)
    parts = re.split(r'(?:^|\n)\s*\d{1,2}\s*\.\s*(공정공시\s*대상\s*정보|공정공시\s*정보의?\s*내용|정보\s*제공\s*(?:상황|내역)|문의\s*사항?\s*(?:연락처)?|기타[^\n]{0,24})\s*[:：]?\s*\n?', text)
    if len(parts) < 5:
        return
    got = {re.sub(r'\s+', '', k): v.strip() for k, v in zip(parts[1::2], parts[2::2])}
    topic = _flat(got.get('공정공시대상정보', ''))
    squash = lambda s: re.sub(r'[\W_ㆍ]+', '', s)
    o.kv('제목', '' if squash(topic) in squash(d.report_nm) else topic)
    o.prose('주요 내용', next((v for k, v in got.items() if k.startswith('공정공시정보')), ''))
    o.prose('참고사항', next((v for k, v in got.items() if k.startswith('기타')), ''))
    for n in d.nodes:
        if isinstance(n, Text) and len(n.text) > 60:
            n.used = True


@layout('기타경영사항')
def other_matter(d: Doc, o: Out):
    major_matter(d, o)


@layout('신규시설투자')
def facility(d: Doc, o: Out):
    _subsidiary(d, o)
    kind, what = d.val(r'^투자구분$'), d.raw(r'투자대상$').replace('\n', ' ')
    o.kv('투자 내용', (what or kind) + (f' ({kind})' if what and kind and kind not in what else ''))
    amount, own, pct = (d.val(rf'^투자내역>{k}$') for k in ('투자금액', '자기자본', '자기자본대비'))
    o.kv('투자 금액', amount + (f' (자기자본 {own}의 {pct})' if own and pct else ''))
    o.kv('투자 기간', period(d.raw(r'^투자기간>시작일$'), d.raw(r'^투자기간>종료일$')))
    _tail(d, o, ('투자 목적', r'^투자목적$'))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))


@layout('주식소각결정')
def retire(d: Doc, o: Out):
    _subsidiary(d, o)
    parts = []
    for kind, label in ((r'보통주식?', '보통주'), (r'(?:기타|종류|우선)주식?', '종류주')):
        f, whole = d.take(rf'^소각할주식의종류와수>{kind}$'), d.take(rf'^발행주식총수>{kind}$')
        n, w = num(f.value) if f else None, num(whole.value) if whole else None
        if n:
            parts.append(f'{label} {f.text()}' + (f' (발행주식 {_plain(w)}주의 {n / w * 100:.2f}%)' if w else ''))
    o.kv('소각할 주식', ', '.join(parts))
    o.kv('소각 예정 금액', d.val(r'^소각예정금액$'))
    o.kv('소각 예정일', d.val(r'^소각예정일$'))
    o.kv('취득 방법', d.val(r'취득방법$'))
    o.kv('취득 기간', period(d.raw(r'취득예정기간>시작일$'), d.raw(r'취득예정기간>종료일$')))
    o.kv('중개업자', d.val(r'중개업자$'))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    d.drop(r'^1주당가액$|공정거래위원회')


@layout('선임ㆍ해임또는중도퇴임에관한신고')
def outside_directors(d: Doc, o: Out):
    """독립이사(옛 이름 사외이사) 선임·해임 신고 — 누가 들어오고 나갔는지 먼저, 이사 수는 전 → 후로"""
    role = '사외이사' if '사외이사' in d.report_nm else '독립이사'
    rows = d.grid(r'^성명$', r'선임구분', r'경력')
    if rows:
        o.head(f'{role} 선임', f'{len(rows)}명')
        for r in rows:
            term, since = _cell(r, r'^임기$'), dates(_cell(r, r'^임기시작일'))
            more = [_cell(r, r'선임구분').replace('신규선임', '신규'), f'임기 {term}' if term else '', f'{since}부터' if num(since[:4]) else '']
            o.bullet(_flat(_cell(r, r'^성명$')) + f" ({', '.join(x for x in more if x)})")
            for job in _jobs(_cell(r, r'경력')):
                o.bullet(job, 1)
        o.gap()
    rows = d.grid(r'^성명$', r'퇴임사유')
    if rows:
        o.head(f'{role} 퇴임', f'{len(rows)}명')
        for r in rows:
            day, since, term = dates(_cell(r, r'퇴임일$')), dates(_cell(r, r'^임기시작일')), _cell(r, r'선임시임기')
            o.bullet(_flat(_cell(r, r'^성명$')) + f" ({', '.join(x for x in (_cell(r, r'퇴임구분'), day) if x)})")
            if _cell(r, r'퇴임사유'):
                o.bullet('사유: ' + _flat(_cell(r, r'퇴임사유')), 1)
            if since:
                o.bullet(f'임기: {since}부터' + (f' {term}' if term else ''), 1)
        o.gap()
    o.kv('변경 발생일', d.val(r'변경발생일$'))
    was, now = ([d.val(rf'변경{w}현황>{k}$') for k in ('등기이사총수', r'\S{2}이사총수', r'\S{2}이사비율')] for w in ('전', '후'))
    move = lambda a, b: a if a == b else f'{a or "없음"} → {b or "없음"}'
    if any(was + now):
        o.kv('이사 수', f'등기이사 {move(was[0], now[0])}, {role} {move(was[1], now[1])}' + (f' (비율 {move(was[2], now[2])})' if was[2] or now[2] else ''))
    d.drop(r'변경인원수|^대규모법인여부')
    note, told = d.take(r'^기타투자판단'), re.sub(r'\W+', '', ''.join(o.lines))
    if note and re.sub(r'\W+', '', note.value) not in told:      # 퇴임 사유를 참고사항에 한 번 더 적은 신고
        o.prose('참고사항', note.value)
    d.hide(r'신규선임|중도퇴임\W*$')


@layout('대표이사변경', '대표이사(대표집행임원)변경')
def new_ceo(d: Doc, o: Out):
    _subsidiary(d, o)
    a, b = (d.raw(rf'변경{w}(?:대표이사)?(?:\(대표집행임원\))?$').replace('\n', ' ') for w in ('전', '후'))
    o.kv('대표이사', f'{a} → {b}' if a and b else a or b)
    _tail(d, o, ('변경 사유', r'^변경사유$'))
    o.kv('변경일', d.val(r'^변경일자?$'))
    o.kv('이사회 결의일', d.val(r'^이사회결의일'))
    note = d.take(r'^기타투자판단')
    if note:
        o.prose('참고사항', note.value)
    for r in d.grid(r'^성명$', r'^주요경력$'):
        o.head(f"{_cell(r, r'^성명$')} 경력")
        for t in _cell(r, r'^주요경력$').split('\n'):
            if t.strip():
                o.bullet(t.strip('-·• '))
        rel = _cell(r, r'최대주주')
        if not is_blank(rel):
            o.bullet(f'최대주주와의 관계 {_flat(rel)}')
        o.gap()
    for r in d.grid(r'^성명$', r'비고'):
        pass
    _careers(d, o)
    d.hide(r'변경\s*후\s*대표이사\s*전체|^주요\s*경력|대표이사\S*의\s*약력')


def _careers(d: Doc, o: Out, title: str = '경력'):
    """주요경력 표 — 사람마다 '회사 직위 (입사 ~ 퇴사)'"""
    people = {}
    for r in d.grid(r'성명', r'회사명', r'직위'):
        name, at, role = (re.sub(r'\s+', ' ', _cell(r, p)) for p in (r'성명', r'회사명', r'직위'))
        a, b = _cell(r, r'입사'), _cell(r, r'퇴사')
        if at or role:
            people.setdefault(name, []).append(f'{at} {role}'.strip() + (f" ({dates(a)[:7]} ~ {dates(b)[:7]})" if a and b else f' ({dates(a)[:7]}부터)' if a else ''))
    for name, jobs in people.items():
        o.head(f'{name} {title}')
        for j in jobs:
            o.bullet(j)
        o.gap()


@layout('영업양수결정', '영업양도결정', '유형자산양수결정', '유형자산양도결정')
def restructure(d: Doc, o: Out):
    """영업·유형자산 양수도 — 항목 순서는 원문대로 두고 되풀이되는 긴 설명만 덜어 낸다"""
    _omit(d, '이사회 의견서', r'이사회의견서주요내용')
    d.drop(r'공정거래위원회|^우회상장|풋옵션등계약체결여부$|신고서제출대상여부')


# ══════════════════════════════════════════════
#  공개 함수
# ══════════════════════════════════════════════

# 금감원 서식의 표지와 작성 요령
_COVER = re.compile(r'귀중|금융감독원장\s*귀하|^회\s*사\s*명\s*[:：]|^대\s*표\s*이\s*사\s*[:：]|^본\s*점\s*소\s*재\s*지|^\(\s*전\s*화\s*\)|^\(\s*홈\s*페\s*이\s*지|^작\s*성\s*책\s*임\s*자|'
                    r'^(?:19|20)\d{2}\s*년\s*\d+\s*월\s*\d+\s*일$|^주요사항보고서\s*/')
_ATTACHED = re.compile(r'\.(?:jpe?g|png|gif|bmp|pdf|hwp|docx?)\b|◆click◆', re.I)
_GUIDE = re.compile(r'\*?\s*상장회사는 (?:독립|사외)이사,?\s*비상장회사는 (?:독립|사외)이사에 해당(?:합니다|함)?\.?|[^.\n]*(?:기재한다|(?:경우에만|다음과 같이) 기재합니다|기재하십시오|기재할 것)\.?(?:\s*\([^)]*기재\))?|'
                    r'^▶?\s*기준주가로 .{10,200}다음\s*표를 추가\.?|[^.\n]*(?:굵은|파란|붉은|빨간|적색|청색)[^.\n]*(?:기재|표시|표기)[^.\n]*\.?')


def _titles(doc: Doc, clean: str):
    """본문이 아닌 글(서식 이름·정정신고 표지)을 뺀다."""
    if doc.kind == 'fss':
        for n in doc.nodes:
            if isinstance(n, Text) and not n.used:
                n.used = bool(_COVER.search(n.text)) and len(n.text) < 120 or bool(_ATTACHED.search(n.text)) and not n.level
                if not n.level and not n.used:
                    n.text = _GUIDE.sub('', n.text).strip(' *\n')
                    n.used = not n.text
    for n in doc.nodes:
        if isinstance(n, Text) and not n.used and re.match(r'^\W*매[도수]자가 발행회사의 최대주주.*추가로 기재한다', n.text.replace('\n', ' ')):
            n.used = True
    key = lambda s: re.sub(r'[\W_ㆍ]+', '', re.sub(r'\([^)]*\)', '', s))
    inner = re.match(r'^주요사항보고서\((.+)\)$', clean)
    want = key(inner.group(1) if inner else clean)
    for n in doc.nodes:
        if isinstance(n, Text) and not n.used:
            k = key(split_label(n.text)[0])
            if k and (k == want or k in ('정정신고', '정정신고보고', '정정사항', '분기공시', '주요사항보고서') or len(k) > 5 and len(n.text) < 60 and (k in want or want in k)):
                n.used = True


# ══════════════════════════════════════════════
#  본문에 덧붙이는 글 — 우리 DB의 실적(main이 부른다)
# ══════════════════════════════════════════════

def quarters(rows: list, basis: str = '') -> str:
    """[('2026년 3분기', 매출액, 영업이익, 순이익, '이번 발표'), …] → '최근 분기 실적' 묶음(원 단위)"""
    o = Out()
    o.head(f"최근 분기 실적{f' ({basis})' if basis else ''}", '매출액 / 영업이익 / 순이익 순')
    for label, *nums, tag in rows:
        o.bullet(f"{label} {' / '.join('-' if v is None else won(v) for v in nums)}" + (f' ({tag})' if tag else ''))
    return o.text() if rows else ''


def results(title: str, now: dict, last: dict, ratios: list) -> str:
    """정기보고서에 붙이는 실적 요약 — now·last {'매출액': 원, …}, ratios [('부채비율', '50%'), …]"""
    o = Out()
    got = [(k, v, last.get(k)) for k, v in now.items() if v is not None]
    if got:
        o.head(title)
        for k, a, b in got:
            o.bullet(_beside(k, a, b, _vs(a, b)))
    if ratios:
        o.head('재무 상태')
        for k, v in ratios:
            o.bullet(f'{k} {v}')
    return o.text()


_OLD_KV = re.compile(r'^([🔴🔵]\s*)?([가-힣A-Za-z0-9][^:：]{0,22}?)\s*[:：]\s+(\S.*)$')


def dress(text: str) -> str:
    """옛 글('📋 사유: …' 줄 묶음)을 같은 모양으로 — 새 배치를 만들지 못했을 때만 쓴다."""
    out = Out()
    for ln in (text or '').split('\n'):
        ln = _LINE_PIC.sub(r'\1', ln.rstrip())
        if '\ufffd' in ln:                       # 원문이 깨져 온 줄은 싣지 않는다
            continue
        if not ln.strip() or re.match(r'^\s*[═─━=\-]{4,}\s*$', ln):
            out.gap()
            continue
        m = _OLD_KV.match(ln)
        out.lines.append(f"{bold(m.group(2))} {m.group(1) or ''}{m.group(3)}" if m else re.sub(r'^[-–·]\s+', '• ', ln))
    return out.text()


# 줄 머리 그림 문자(등락 표시 🔴/🔵는 남긴다) — dart_parse_helpers._ITEM_EMOJI와 같은 규칙
_LINE_PIC = re.compile(r'^([ \t]*)(?![🔴🔵])(?:[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF][\uFE0F\u200D\U0001F3FB-\U0001F3FF]*)+[ \t]*')
_PICTURE = re.compile(r'\S*\.(?:jpe?g|png|gif|bmp)\b(?:\s+\S*_\S*)?', re.I)


_AFTER_CORRECTION = re.compile(r'<TITLE\b[^>]*AASSOCNOTE="TTL_CEO_CERT"')      # 정정신고 · 표지 다음의 첫 쪽
_PAST_CORRECTION = re.compile(r'<TITLE\b[^>]*AASSOCNOTE="CORRECTION"(?:(?!<TITLE\b).)*(?=<TITLE\b)', re.S)


def render(html: str, report_nm: str) -> str:
    """공시 원문 → 배치한 본문(굵은 글자는 B…E). 적을 것이 없으면 ''."""
    return arrange(html, report_nm)[0]


def arrange(html: str, report_nm: str) -> tuple:
    """(본문, Doc) — Doc은 빠진 항목 점검용."""
    clean = re.sub(r'\s+', '', re.sub(r'^(?:\[[^\]]+\]\s*)+', '', report_nm)).replace('·', 'ㆍ')
    if re.match('사업보고서|반기보고서|분기보고서', clean):      # 200만 자짜리 문서 — 앞의 정정신고 부분까지만 읽는다(뒤는 싣지 않는다)
        html = _AFTER_CORRECTION.split(html, maxsplit=1)[0]
    offer = bool(re.search('증권신고서|투자설명서|일괄신고|소액공모공시서류', clean))
    if offer:
        html = _front(html, bool(re.search('정정|조건확정', report_nm.split(']')[0])))
    form = read_form(html, heads=offer)
    doc = Doc(form.nodes, report_nm, form.kind)
    doc.tables, doc.form = form.tables if form.kind == 'krx' else [], form
    out = Out()
    for pat in DROP:
        doc.drop(pat)
    if form.kind == 'plain':                    # 공정위 서식은 단위를 표 위에 한 번만 적는다
        unit = next((u for u in (_units(n.text).split(',')[0] for n in doc.nodes if isinstance(n, Text)) if u), '')
        doc.unit = unit
        for f in doc.fields:
            if not f.unit and unit in _SCALE and _MONEY.search(f.name) and num(f.value) is not None:
                f.unit = unit
    for n in doc.nodes:                         # 붙임 그림의 파일 이름, 서식 안내
        if isinstance(n, Text) and (re.search(r'◆\s*click\s*◆|LCommon', n.text) or
                                    _PICTURE.search(n.text) and len(_PICTURE.sub('', n.text).strip()) < 20):
            n.used = True
    bare = lambda s: re.sub(r'\W+', '', s)
    for n in doc.nodes:                         # 공시 이름을 되풀이한 '제목' — '(자 산 양 수 도)' 같은 작은 제목도
        if isinstance(n, Item) and n.path and bare(n.path[-1]) == '제목' and bare(n.value) in bare(clean) or \
                isinstance(n, Text) and re.fullmatch(r'\s*\([가-힣\s]{2,30}\)\s*', n.text) and bare(n.text) in bare(clean):
            n.used = True
    fn, names = next(((f, nm) for whole in (clean.split('(')[0], clean) for titles, f, nm in LAYOUTS if any(t in whole for t in titles)), (None, None))
    _titles(doc, clean)
    if re.search('정정|발행조건확정', report_nm.split(']')[0]):
        amendment(doc, out, names)
        if doc.gone:
            doc.close()
            return out.text(), doc
    if not fn and doc.find(r'^기업집단명$'):
        fn = fair_trade
    if fn:
        at = len(out.lines)
        fn(doc, out)
        if doc.find(r'^(?:자회사|종속회사)인$'):      # 실제 주인공을 적지 않은 배치 — 맨 위에
            late = out.lines[at:]
            del out.lines[at:]
            _subsidiary(doc, out)
            out.lines += late
        out.gap()
    else:
        _subsidiary(doc, out)
    parties = _parties(doc)
    rest(doc, out)
    if parties:
        out.gap()
        out.lines += parties
    if doc.tail:
        doc.tail()
    if form.kind in ('fss', 'plain'):
        fit(doc, out)
    if doc.more:
        out.gap()
        names_ = [m for m in doc.more if not (m.endswith(' 나머지') and m[:-4] in doc.more)]
        out.kv('원문에 더 있는 내용', ', '.join(names_[:7]) + (f' 등 {len(names_)}가지' if len(names_) > 7 else ''))
    return out.text(), doc
