# -*- coding: utf-8 -*-
"""공시 글의 앞모습 (2026-12-25) — 결론 한 줄, 먼저 보일 것과 접을 것, 주가·시가총액과 견준 값.

dart_layout이 배치한 본문(B이름E 값, 묶음 사이 빈 줄)을 받아 자리만 고른다. 원문은 다시 읽지 않는다.
  · 결론  본문에 적힌 값으로만 짓는다. 지을 수 없으면 공시 이름이 그 자리에 선다
  · 접기  참고사항 · 명단 · 긴 조건은 텔레그램 접이식 인용으로 보낸다. 누르면 전문이 보인다
  · 견줌  전환가액 · 발행가액은 주가와, 사채 · 증자 · 자사주 금액은 시가총액과 견준다.
          자회사 공시에는 붙이지 않는다(시세 줄은 모회사 것이다)
⚠️ 내용을 버리지 않는다 — 본문에서 빼는 것은 결론에 그대로 옮긴 줄뿐이다(test_dart_brief가 지킨다).
"""
import logging
import math
import re
from collections import namedtuple

from dart_layout import B, E, bold

log = logging.getLogger(__name__)

View = namedtuple('View', 'head name top fold')      # 결론 · 공시 이름 · 바로 보일 본문 · 접을 본문

ROOM = 22        # 바로 보일 본문의 줄 수(휴대폰 한 줄 21자) — 머리와 링크까지 합쳐 한 화면 남짓
_LONG = 110      # 이보다 긴 결론은 결론이 아니다


# ══════════════════════════════════════════════
#  본문 읽기
# ══════════════════════════════════════════════

_HEAD = re.compile(f'^{B}([^{E}]+){E} ?(.*)$')


class Part:
    """묶음 안의 항목 하나 — 이름, 값(첫 줄), 이어지는 줄"""
    def __init__(self, line: str):
        m = _HEAD.match(line)
        self.name, self.value = (m[1], m[2]) if m else ('', line)
        self.more = []

    def text(self) -> str:
        return '\n'.join([f'{bold(self.name)} {self.value}'.rstrip() if self.name else self.value, *self.more])


def _read(body: str) -> list:
    """본문 → 묶음마다 항목 목록"""
    blocks = []
    for chunk in body.split('\n\n'):
        parts = []
        for ln in chunk.strip('\n').split('\n'):
            if not parts or _HEAD.match(ln):
                parts.append(Part(ln))
            else:
                parts[-1].more.append(ln)
        blocks.append(parts)
    return blocks


def _lines(text: str) -> int:
    """휴대폰에서 차지하는 줄 수(한 줄에 한글 21자)"""
    return sum(max(1, math.ceil(_wide(ln) / 21)) for ln in re.sub(f'[{B}{E}]', '', text).split('\n'))


# ══════════════════════════════════════════════
#  값 다루기
# ══════════════════════════════════════════════

_FIRM = re.compile(r'\((?:주|유|재|사)\)|㈜|㈔|(?<![가-힣])주식회사(?![가-힣])|(?<=[가-힣A-Za-z)])\s?주식회사(?![가-힣])|유한(?:책임)?회사')
_NOBODY = re.compile(r'^(?:-|비공개|미공개|미정|해당|없음|영업\s*비밀|비밀|공시\s*유보|경영상|고객사)|비밀\s*유지|공시\s*유보|요청')
_RATIO = re.compile(r'(최근\s?매출액|최근 사업연도 매출액|매출액|자기자본|지금 발행주식|발행주식|주식총수|자산총액)(?: [\d,.조억만 ]+(?:원|주|달러))?의 ([\d,.]+%)')
_WON = re.compile(r'(-?)(?:([\d,]+)조)?\s?(?:([\d,.]+)억)?\s?(?:([\d,]+)만)?\s?([\d,]+)?원')


def _lead(v: str) -> str:
    """값의 앞토막 — '257.1억원 (최근 매출액 …)' → '257.1억원'"""
    return re.split(r' \(|, ', v)[0].strip()


def _amount(v: str) -> str:
    """앞토막이 숫자일 때만"""
    s = re.sub(r'^(?:1?주당|보통주(?:식)?)\s*', '', _lead(v))
    return s if re.match(r'^-?\d', s) else ''


def _money(v: str):
    """'1조 2,848억원' · '7,179만원' → 원. 읽지 못하면 None"""
    m = _WON.match(v or '')
    if not m or not any(m.groups()[1:]):
        return None
    a, b, c, d = (float(x.replace(',', '')) if x else 0 for x in m.groups()[1:])
    return a * 1e12 + b * 1e8 + c * 1e4 + d


def _ratio(v: str) -> str:
    """'… (최근 매출액 940.6억원의 27.3%)' → '최근 매출액의 27.3%'"""
    m = _RATIO.search(v)
    return f"{re.sub('최근 ?(?:사업연도 )?', '최근 ', m[1])}의 {m[2]}" if m and re.search('[1-9]', m[2]) else ''


def _wide(s: str) -> float:
    """글의 폭 — 한글 한 자가 1, 로마자·숫자는 반 칸 남짓"""
    return sum(1 if ord(c) > 0x2000 else 0.55 for c in s)


def _who(v: str, room: int = 26) -> str:
    """회사·사람 이름만 — '주식회사 모트롤 (거래처)' → '모트롤'. 이름이 아니거나 길면 ''"""
    v = re.sub(r'\s\((?!가칭\)).*$', '', _FIRM.sub(' ', v))
    v = re.sub(r'(?:\((?!가칭\))[^()]*\)?\s*)+$', '', v)      # 가운데 괄호는 이름이다 — '애경(영파)화공유한공사'
    v = re.sub(r'\s+', ' ', v).strip(' ,.')
    if re.fullmatch(r'(?:\S ){1,5}\S', v):       # '최 종 원'
        v = v.replace(' ', '')
    return v if v and _wide(v) <= room and not _NOBODY.search(v) else ''


short_name = _who       # dart_past가 지난 계약의 상대를 적을 때


def _with(name: str) -> str:
    """이름 + 와/과. 로마자나 숫자로 끝나면 읽는 소리를 알 수 없어 ''"""
    return name + ('과' if (ord(name[-1]) - 0xAC00) % 28 else '와') if name and '가' <= name[-1] <= '힣' else ''


def _plain_firms(s: str) -> str:
    """문장 속 회사 이름에서 (주)를 떼고 조사를 맞춘다 — '한화솔루션(주)가 한화도시개발(주)를' → '한화솔루션이 한화도시개발을'"""
    pair = {'이': '이가', '가': '이가', '을': '을를', '를': '을를', '과': '과와', '와': '과와', '은': '은는', '는': '은는'}
    s = re.sub(r'([가-힣])\s?(?:\(주\)|㈜|주식회사)([이가을를과와은는])(?=\s)',
               lambda m: m[1] + pair[m[2]][(ord(m[1]) - 0xAC00) % 28 == 0], s)
    return re.sub(r'\s+', ' ', _FIRM.sub(' ', s)).strip()


def _note(*bits) -> str:
    """괄호에 넣을 말들 — 빈 것은 뺀다"""
    bits = [b for b in bits if b]
    return f" ({', '.join(bits)})" if bits else ''


def _pct(x: float) -> str:
    return f'{x:,.0f}%' if x >= 100 else f'{x:.1f}%' if x >= 1 else f'{x:.2f}%'


class Quote:
    """시세 줄에서 읽은 값 — '12/22 종가 71,200원 (🔴1.42%) | 시총 1조 2,345억'(stock_api.get_stock_price)"""
    def __init__(self, line: str = ''):
        m = re.match(r'^\s*(\D*?|\d\d/\d\d 종가)\s*([\d,]+)원', line or '')
        self.price = int(m[2].replace(',', '')) if m else 0
        self.word = (m[1] or '현재가') if m else ''
        m = re.search(r'시총 (?:([\d,]+)조)?\s?(?:([\d,]+)억)?', line or '')
        jo, eok = (int(x.replace(',', '')) if x else 0 for x in m.groups()) if m else (0, 0)
        self.cap = jo * 1e12 + eok * 1e8

    def beside(self, price, full: bool = True) -> str:
        """1주 값을 주가와 — '종가 790원보다 6.6% 높음'. 병합·분할로 단위가 달라 보이면(세 배 넘는 차이) 견주지 않는다"""
        if not price or not self.price or not 1 / 3 < price / self.price < 3:
            return ''
        gap = (price / self.price - 1) * 100
        base = f'{self.word} {self.price:,}원' if full else self.word
        if abs(gap) < 0.05:
            return f'{base}과 같음' if full else f'{base}와 같음'
        return f"{base}보다 {abs(gap):.1f}% {'높음' if gap > 0 else '낮음'}"

    def weigh(self, won) -> str:
        """금액을 시가총액과 — '시총의 1.2%'"""
        return f'시총의 {_pct(won / self.cap * 100)}' if won and self.cap and won / self.cap >= 0.0001 else ''


# 무엇을 무엇과 견주나 — (공시 이름, 시가총액과 견줄 금액, 주가와 견줄 1주 값)
_AGAINST = [(re.compile(a), re.compile(f'^(?:{b})$'), re.compile(f'^(?:{c})$')) for a, b, c in (
    (r'^(?:전환|신주인수권부)사채권발행|^자본으로인정|조건부자본증권', '발행 금액', '전환가액|행사가액'),
    (r'^교환사채권발행', '발행 금액', '-'),
    (r'^유(?:무)?상증자결정', '조달 금액', '발행가액'),
    (r'^자기주식(?:취득|처분)결정', '취득 금액|처분 금액', '-'),
    (r'^자기주식취득신탁계약', '계약 금액|해지 금액', '-'),
    (r'가액의?조정', '-', r'(?:제\d+회 )?(?:전환|행사|교환)가액'),
    (r'^유상증자(?:최종발행가액|신주발행가액|1차발행가액)', '-', r'확정발행가액.*|주당 발행가액|1차발행가액.*'),
    (r'^소액공모공시서류', '모집 금액', '1주당 가격'),
    (r'^공개매수(?:신고서|설명서)', '-', '매수 가격'),
    (r'주식양수도계약', '-', '양수도 주식'),
)]


def _compare(facts: 'Facts'):
    """본문의 금액·1주 값 뒤에 견준 말을 붙인다 — '전환가액 842원, 종가 790원보다 6.6% 높음'"""
    if not facts.own:
        return
    for rx, sums, prices in _AGAINST:
        if not rx.search(facts.kind):
            continue
        for p in facts.parts.values():
            if sums.match(p.name):
                said, at = facts.quote.weigh(_money(p.value)), len(_lead(p.value))
            elif prices.match(p.name):
                m = next(filter(None, (re.search(rx, p.value) for rx in (r'→ ([\d,]+)원', r'주당 ([\d,]+)원', r'^(?:보통주 )?([\d,]+)원'))), None)
                if p.name == '발행가액' and '기타주식' in facts.peek('새로 발행할 주식') or not m:
                    continue                     # 우선주 값은 보통주 주가와 견주지 않는다
                said, at = facts.quote.beside(int(m[1].replace(',', ''))), m.end()
            else:
                continue
            if said:
                p.value = f'{p.value[:at]}, {said}{p.value[at:]}'
                facts.beside[p.name] = said


# ══════════════════════════════════════════════
#  결론 — 공시 유형마다 한 줄
# ══════════════════════════════════════════════

_RULES = []


def rule(rx: str):
    def add(fn):
        _RULES.append((re.compile(rx), fn))
        return fn
    return add


class Facts:
    """결론을 지을 때 보는 것 — 이름으로 값을 꺼내고, 꺼내 쓴 항목을 기억한다."""
    def __init__(self, blocks: list, report_nm: str, corp: str, quote: Quote):
        nm = re.sub(r'\s+', ' ', re.sub(r'^(?:\s*\[[^\]]*\])+\s*', '', report_nm)).strip()
        m = re.match(r'^(\S.*?\S)\s\((.+)\)$', nm)
        self.title, self.tail = (m[1], m[2]) if m else (nm, '')      # '투자판단관련주요경영사항', 'ABN501 계약 해지'
        s = re.sub(r'\s+', '', nm)
        m = re.match(r'주요사항보고서\((.+?)\)(.*)$', s)
        self.kind = m[1] + m[2] if m else s
        self.base = re.sub(r'\(.*$', '', self.kind)        # 괄호를 뗀 유형
        self.corp, self.quote, self.parts, self.used, self.beside = corp, quote, {}, set(), {}
        self.changes = next((p for b in blocks for p in b if p.name == '바뀐 내용'), None)
        self.reason = next((p for b in blocks for p in b if p.name in ('정정 사유', '정정 대상')), None)
        for b in blocks:
            for p in b:
                if p.name and p not in (self.changes, self.reason):
                    self.parts.setdefault(p.name, p)
        self.own = not re.search('(?:자회사|종속회사)의', s) and not {'자회사', '종속회사'} & set(self.parts)
        self.amended = bool(self.reason) or bool(re.match(r'^\s*\[[^\]]*정정', report_nm))

    def peek(self, name: str) -> str:
        return self.parts[name].value if name in self.parts else ''

    def __call__(self, *names) -> str:
        for n in names:
            if self.peek(n):
                self.used.add(n)
                return self.peek(n)
        return ''

    def rows(self, *names) -> list:
        """이름 아래 글머리 줄(글머리는 뗀다) — 첫 단계만"""
        for n in names:
            if n in self.parts:
                return [re.sub(r'^• ', '', ln) for ln in self.parts[n].more if ln.startswith('• ')]
        return []

    def amount(self, *names) -> str:
        return _amount(self(*names))

    def who(self, *names) -> str:
        return _who(self(*names))

    def said(self, name: str) -> str:
        """견준 말을 결론에 — '시총의 1.2%' · '종가보다 6.6% 높음'"""
        return re.sub(r' [\d,]+원(?=보다)', '', self.beside.get(name, ''))

    @property
    def sub(self) -> str:
        """자회사 공시면 '자회사 ○○, '"""
        if self.own:
            return ''
        name = _who(self('자회사', '종속회사'), 34)
        return f'자회사 {name}, ' if name else '자회사 공시: '


@rule('^단일판매.*해지')
def _contract_off(f):
    a, to = f.amount('해지금액'), _with(f.who('계약 상대'))
    what = '공사 계약' if '공사' in f.peek('판매·공급계약 해지 구분') else '공급계약'
    return a and f"{f'{to} 맺은 ' if to and f.own else ''}{a} {what} 해지{_note(_ratio(f('해지금액')))}"


@rule('^단일판매.*체결')
def _contract(f):
    a, to, built = f.amount('계약금액', '확정 계약금액'), f.who('계약 상대') if f.own else '', '공사수주' in f.peek('계약 내용')
    what = '공사 수주' if built else '공급계약' + ('' if a else ' 체결')
    lead = f'{to}에서 ' if to and built else f'{_with(to)} ' if _with(to) else ''
    named = '' if lead or not to else f'상대 {to}'
    return (a or to) and f"{lead}{f'{a} ' if a else ''}{what}{_note(named, _ratio(f.peek('계약금액') or f.peek('확정 계약금액')))}"


@rule('^투자판단|^기타(?:주요)?경영사항|^공정거래자율|^수시공시|^장래사업|^기업가치제고')
def _titled(f):
    v = f('제목', '계획서 명칭', '장래계획 사항') or next((r[5:] for r in f.rows('정보내용') if r.startswith('공시제목 ')), '')
    m = re.match(r'^투자판단\s?관련\s?주요\s?경영사항\s*\((.+)\)$', v)
    v = m[1] if m else v
    return (v if re.sub(r'\W', '', v) not in re.sub(r'\W', '', f.title) else '') or f.tail


@rule('^기타시장안내|^투자유의안내|^시장안내')
def _notice(f):
    v = f('결과') or f.tail
    if not v:
        m = re.search(r'\(([^()]{4,60})\)\s*$', f.peek('제목')) or re.search(r'\(([^()]{4,60})\)$', f.title)
        v = m[1] if m else ''
    return v


@rule('^주권매매거래정지')
def _halt(f):
    why = f('기간이 바뀐 이유', '해제 사유', '정지 사유')
    m = re.search(r'사유\s*[:：]\s*([^\n]{2,40})$', '\n'.join([f.peek('참고'), *f.rows('참고')]), re.M)
    why = m[1].strip() if m else why if len(why) <= 40 else ''
    day = (re.match(r'\d{4}-\d\d-\d\d', f('해제', '정지 시작')) or [''])[0]
    if '해제' in f.base:
        return f"매매거래 정지 해제{f', {day}부터 거래' if day else ''}{_note(why)}"
    if '변경' in f.base:
        return f'매매거래 정지 기간 변경{_note(why)}'
    return f"{f'{day}부터 ' if day else ''}매매거래 정지{_note(why)}"


@rule('^매매거래정지및정지해제')
def _halted(f):
    a, b, why = f('정지 시작'), f('해제'), re.sub(r'^중요내용공시\((.+)\)$', r'\1 공시', f('정지 사유'))
    b = b[11:] if b[:10] == a[:10] and len(b) > 11 else b
    return a and b and f"매매거래 정지 {a} ~ {b}{_note(why if len(why) <= 30 else '')}"


@rule('^권리락|^배당락|^권배락')
def _ex(f):
    day, base = f('권리락 실시일', '배당락 실시일', '권배락 실시일'), f.amount('기준가')
    return day and f"{re.match('권리락|배당락|권배락', f.kind)[0]} {day}{_note(base and f'기준가 {base}')}"


@rule('^현금.*배당결정')
def _dividend(f):
    per, kind = f('1주당 배당금'), _lead(f('배당 종류')) or '배당'
    each = re.sub(r'^보통주 (\S+원), 기타주식 \1$', r'\1', re.sub(r'\s*\(시가배당률[^)]*\)', '', per))
    m = re.search(r'시가배당률 ([\d.]+%)', per)
    rate = m[1] if m else re.sub(r'^보통주 (?=[\d.]+%$)', '', f('시가배당률'))
    if rate and not m:
        f.parts['시가배당률'].value = rate
    if rate:
        rate = f'시가배당률 {rate}'
    elif f.own and _amount(each) and f.quote.price:
        rate = f"{f.quote.word}의 {_pct(_money(_amount(each)) / f.quote.price * 100)}"
    return each and f'1주당 {each} {kind}{_note(rate)}'


@rule('^주식배당')
def _stock_dividend(f):
    v = f('1주당 배당주식수')
    return v and f'1주당 {v} 주식배당'


@rule('^자기주식(?:취득|처분)결정')
def _own_shares(f):
    what = '취득' if '취득' in f.kind[:8] else '처분'
    v, a = _lead(f(f'{what}할 주식')).replace('보통주 ', ''), f.amount(f'{what} 금액')
    return v and f"자사주 {v} {what}{f', {a}' if a else ''}{_note(f.said(f'{what} 금액'))}"


@rule('^자기주식취득신탁계약(체결|해지)')
def _trust(f):
    a, off = f.amount('계약 금액', '해지 금액'), '해지' in f.kind
    return f"자사주 {f'{a} ' if a else ''}취득 신탁계약 {'해지' if off else '체결'}{_note(f.said('계약 금액') or f.said('해지 금액'))}"


@rule('^신탁계약에의한취득|^신탁계약해지|^자기주식(?:취득|처분)결과')
def _own_shares_done(f):
    v = f('산 자사주', '처분한 자사주', '취득한 자사주')
    m = re.match(r'(?:보통주 )?([\d,]+주)(?:, ((?:[\d,]+조 )?[\d,.]+[억만]?원))?', v)
    return m and f"자사주 {m[1]} {'처분' if '처분' in f.kind else '취득'}{f', {m[2]}' if m[2] else ''}"


_BOOK = re.compile(r'소각 ?예정 ?금액.*장부가|장부가.*소각 ?예정 ?금액')


@rule('^주식소각결정')
def _burn(f):
    v, a = f('소각할 주식'), f.amount('소각 예정 금액')
    # 열에 일곱은 예전에 산 값(장부가액)을 적는다 — 지금 값과 크게 다를 수 있어 밝힌다(HJ중공업 장부가 14.2억원, 시가 0.7억원)
    if a and any(_BOOK.search(ln) and '종가' not in ln for p in f.parts.values() for ln in (p.value, *p.more)):
        a = f'장부가 {a}'
    kinds = re.findall(r'(보통주|종류주|기타주식|우선주) ([\d,]+주)', re.sub(r'\([^)]*\)', '', v))
    if len(kinds) > 1:
        return f"자사주 {'·'.join(f'{k} {n}' for k, n in kinds)} 소각{f', {a}' if a else ''}"
    common = v.startswith('보통주')
    return v and f"{'자사주 ' + _lead(v)[4:] if common else _lead(v)} 소각{f', {a}' if a else ''}{_note(common and _ratio(v))}"


@rule('^(?:전환|신주인수권부|교환)사채권발행결정|^자본으로인정|조건부자본증권')
def _bond(f):
    a, sort = f.amount('발행 금액'), f.peek('사채 종류')
    m = re.match('전환사채|신주인수권부사채|교환사채', f.kind) or re.search('전환사채|신주인수권부사채|교환사채', sort)
    what = ('영구 ' if m and re.search('영구|신종자본', sort) else '') + (m[0] if m else '조건부자본증권' if '조건부' in f.kind else '신종자본증권')
    label = next((n for n in ('전환가액', '행사가액', '교환가액') if f.peek(n)), '')
    price = f.amount(label) if label else ''
    rate = re.match(r'표면 ([\d.]+%)', f('이자율')) if not m else None
    return a and f"{a} {what} 발행{_note(f.said('발행 금액'), rate and f'이자율 {rate[1]}')}" \
        + (f', {label} {price}{_note(f.said(label))}' if price else '')


@rule('^유무상증자결정')
def _both(f):
    how, free = re.sub('증자$', '', _lead(f('증자 방식', '증자방식'))), f.peek('무상 배정')
    purpose = [p.value for n, p in f.parts.items() if n.startswith('자금조달의 목적')]
    a = f.amount('조달 금액') or (_amount(purpose[0]) if len(purpose) == 1 else '')
    return free and f"{f'{a} ' if a else ''}{f'{how} ' if how else ''}유상증자, {free} 무상증자"


@rule('^유상증자결정')
def _issue(f):
    a, how = f.amount('조달 금액'), re.sub('증자$', '', _lead(f('증자 방식')))
    price = f.amount('발행가액')
    return (a or how) and f"{f'{a} ' if a else ''}{f'{how} ' if how else ''}유상증자{_note(f.said('조달 금액') or _ratio(f.peek('새로 발행할 주식')).replace('지금 ', ''))}" \
        + (f", 1주당 {price}{_note(f.said('발행가액'))}" if price else '')


@rule('^무상증자결정')
def _bonus(f):
    v, day = f('무상 배정'), f('신주 배정 기준일')
    return v and f"{v} 무상증자{_note(day and f'기준일 {day}')}"


@rule('^감자결정')
def _reduce(f):
    v, how = f('감자비율'), f('감자방법')
    return v and f"{v} 감자{_note(how if len(how) <= 24 else '')}"


@rule('^주식(병합|분할)결정')
def _split(f):
    what = f.kind[2:4]
    m = next((r for r in f.rows(f'주식{what} 내용', f'주식{what}의 내용') if r.startswith('1주당 가액') and '→ 없음' not in r), '')
    return m and f'주식{what}, {m}'


@rule('^유상증자(?:최종발행가액|신주발행가액)')
def _fixed(f):
    name = next((n for n in f.parts if re.match('확정발행가액|주당 발행가액', n) and _amount(f.peek(n))), '')
    if not name:
        a = next((_amount(r[5:]) for n in f.parts if n.startswith('확정발행가액') for r in f.rows(n) if r.startswith('확정가액 ')), '')
        return a and f"유상증자 발행가액 {a} 확정{_note(f.own and f.quote.beside(_money(a), full=False))}"
    return name and f"유상증자 발행가액 {f.amount(name)} 확정{_note(f.said(name))}"


@rule('^유상증자1차발행가액')
def _first(f):
    name = next((n for n in f.parts if n.startswith('1차발행가액') and _amount(f.peek(n)) and '산출일' not in n), '')
    return name and f"유상증자 1차 발행가액 {f.amount(name)}{_note(f.said(name))}"


@rule('^유상증자또는.*청약결과')
def _asked(f):
    rate = next((r[4:] for r in f.rows('청약결과', '청약 결과') if r.startswith('청약률 ')), '')
    return rate and f"{f('발행방법') or '유상증자'} 청약률 {rate}"


@rule('^증권발행결과|발행결과$|발행결과\\(')
def _issued(f):
    rows = dict(re.match(r'(\S+) (.+)', r).groups() for r in f.rows('발행내역') if ' ' in r)
    a, what = _amount(rows.get('실제발행금액', '')), re.sub(r'\s*(?:기명식.*|발행)$', '', f.tail or f('발행방법'))
    return a and f"{what + ' ' if what else ''}발행 완료, {a}"


@rule('^증권발행실적보고서')
def _sold(f):
    what, rows = re.sub(r'\s+', ' ', _FIRM.sub(' ', f('증권'))).strip(), f.rows('청약 결과')
    bonds, a = [m for m in (re.match(r'(제\S+회) (.+?) [\d,.]+(?:조|억)', r) for r in f.rows('발행 금액')) if m], f.amount('발행 금액')
    if bonds and a:
        return f"{bonds[0][1]}{f' 등 {len(bonds)}건' if len(bonds) > 1 else ''} {bonds[0][2]} {a} 발행"
    if not what or not rows or len(what) > 60:
        return ''
    if len(rows) > 1:
        return f'{what} 등 {len(rows)}건 발행 결과'
    got, m = (re.search(rf'{k} ([\d,.조억만 ]*원)', rows[0]) for k in ('배정', '모집'))
    return got and f"{what} {f'{got[1]} 발행' if got[1] != '0원' else '배정 0원'}{_note(m and m[1] != got[1] and f'모집 {m[1]}')}"


@rule('^최대주주변경을수반하는주식양수도계약체결')
def _sale(f):
    a, b, v = f.who('양도인'), f.who('양수인'), f('양수도 주식')
    m, each = re.search(r'총 ([^)]+원)', v), re.search(r'1주당 ([\d,]+원)', v)
    return a and b and m and f"{a} → {b}, 최대주주 지분 {m[1]}에 매각 계약{_note(each and each[0], f.said('양수도 주식'))}"


@rule('^최대주주변경을수반하는주식담보제공계약(체결|해제)')
def _pledge(f):
    who = f.who('담보 제공자')
    if '해제' in f.kind:
        n = _lead(f('해소된 담보'))
        return who and n and f'최대주주 {who}, 담보 {n} 해소'
    n, m = _lead(f('담보 주식')), re.search(r'\(([\d.]+%)\) → 담보권을 모두 실행하면 [\d,]+주 \(([\d.]+%)\)', f('보유 지분'))
    return who and n and f"최대주주 {who}, {n} 담보 제공{_note(m and f'담보권을 모두 실행하면 지분 {m[1]} → {m[2]}')}"


@rule(r'^최대주주변경(?:\(|$)')
def _owner(f):
    a, _, b = f('최대주주').partition(' → ')
    if a and not b:
        why = f('변경 사유')
        return why and len(why) <= 50 and f'최대주주 변경: {why}'
    m = re.search(r'\(([\d.]+%)\)', f('변경 후 지분'))
    short = lambda v: re.sub(r'\s+', ' ', _FIRM.sub(' ', v)).strip()
    return a and b and f"최대주주 {short(a)} → {short(b)}{_note(m and f'지분 {m[1]}')}"


@rule(r'^최대주주등소유주식변동신고서\(최대주주변경')
def _owner_moved(f):
    a, _, b = f('최대주주').partition(' → ')
    m = re.search(r'\(([\d.]+%)\)', f('바뀐 뒤 최대주주 쪽 지분'))
    return _who(a) and _who(b) and f"최대주주 {_who(a)} → {_who(b)}{_note(m and f'지분 {m[1]}')}"


@rule('^최대주주등소유주식변동')
def _owners(f):
    m = re.match(r'^[\d,]+주 \(([\d.]+%)\) → [\d,]+주 \(([\d.]+%)\), ([+-][\d,]+주)', f('최대주주 쪽 지분'))
    if m:
        return f'최대주주 쪽 지분 {m[1]} → {m[2]} ({m[3]})'
    m, rows = re.match(r'^[\d,]+주 \(([\d.]+%)\) 그대로', f('최대주주 쪽 지분')), f.changes.more if f.changes else []
    who = [_who(re.sub(r'^• ([^(:]+?) ?[(:].*$', r'\1', ln)) for ln in rows if ln.startswith('• ')]
    did = next((x[1] for x in (re.match(r'^  - (\S+ [+-][\d,]+주)', ln) for ln in rows) if x), '')
    return m and f"최대주주 쪽 지분 {m[1]} 그대로{_note(did and who and who[0] and f'{who[0]} {did}' + (f' 등 {len(who)}건' if len(who) > 1 else ''))}"


@rule('^주식등의대량보유')
def _holder(f):
    raw = f('보고자')
    who, v = _who(re.sub(r'\s*(?:위|의)\s*대리인.*$', '', raw), 34), re.sub(r'\s*\([🔴🔵].*$', '', f('보유 비율'))
    who = ('최대주주 ' if re.search(r'\((?:사실상 ?)?최대주주', raw) else '') + who
    why = f.peek('보고 사유')
    if '→' in v:
        return who and f'{who}, 보유 비율 {v}'
    if '그대로' in v:
        return who and f"{who}, 보유 비율 {v}{_note(f('보고 사유') if 0 < len(why) <= 40 else '')}"
    return who and v and f'{who}, 지분 {v} 새로 보고'


_TITLES = re.compile('주주|임원|이사$')


def _person(v: str) -> str:
    """'김기수 (이사, 비등기임원)' → '김기수 이사', '신영증권(주) (10% 이상 주주)' → '신영증권(10% 이상 주주)'"""
    m = re.search(r'\(([^()]*)\)\s*$', v)
    name, first = _who(v, 36), (m[1].split(', ')[0] if m else '')
    if not name or not first or first == '주':
        return name
    return f'{name}({first})' if '주주' in first else f'{name} {first}'


@rule('^임원.*소유상황보고')
def _insider(f):
    who, rate = _person(f('보고자')), re.sub(r'\s*\([🔴🔵].*$', '', f('소유 비율'))
    sums = {}
    for r in f.rows('변동 내역'):
        m = re.match(r'^\d{4}-\d\d-\d\d(?: ~ \S+)? (.+?) [🔴🔵] ([+-][\d,]+)주', r)
        if m:
            sums[m[1]] = sums.get(m[1], 0) + int(m[2].replace(',', ''))
    if not who or not sums:
        return ''
    if len(sums) <= 2:
        did = ', '.join(f'{k} {n:+,}주' for k, n in sums.items())
    else:
        did = f'주식 {sum(sums.values()):+,}주'
    if not sum(sums.values()) and rate.endswith('그대로'):
        did, rate = '사고팔아 주식 수 그대로', rate.replace(' 그대로', '')
    return f"{who}, {did}{_note(rate and f'지분 {rate}')}"


@rule('^임원.*거래계획')
def _plan(f):
    who, rows = _person(f('보고자')), f.rows('거래 계획')
    if '철회' in f.kind:
        off = f.rows('하지 않기로 한 거래')
        return who and f"{who}, 거래계획 철회{_note(off and len(off[0]) <= 40 and off[0])}"
    m = re.match(r'^(?:\S+ ~ \S+ \([^)]*\)|\S+) (.+?) (처분|취득|매도|매수) (?:보통주 )?(\S.*?주),.*?모두 (\S+원)', rows[0]) if rows else None
    if m:
        return who and f'{who}, {m[3]} {m[1]} {m[2]} 계획 ({m[4]})'
    m = re.match(r'^(?:\S+ ~ \S+ \([^)]*\)|\S+) (장내매수|장내매도) (?:보통주 )?(\S.*?주),.*?모두 (\S+원)', rows[0]) if rows else None
    return who and m and f'{who}, {m[2]} {m[1]} 계획 ({m[3]})'


@rule('주주명부폐쇄')
def _record(f):
    day, why = f('배당 기준일', '기준일'), f.peek('설정 사유') + f.peek('목적')
    m = re.search(r'(정기|임시)\s*주주총회', why)
    names = [f'{m[1]}주주총회' if m else '', next((w for w in ('분기배당', '중간배당', '결산배당') if w in re.sub(r'\s', '', why)), '배당') if '배당' in why or f.peek('배당 기준일') else '']
    return day and f"{'와 '.join(n for n in names if n) or '주주명부'} 기준일 {day}"


_VS = r'(?:[^,)]|,(?=\d{3}))+'                      # 견준 말 — '🔴 +1,234.5%'의 쉼표는 지나간다


def _figure(rows: list, name: str) -> tuple:
    """실적 줄에서 (금액, 지난해와 견준 말) — '영업이익 11.8억원 (전분기 대비 …, 전년 대비 흑자 전환)'"""
    r = next((r for r in rows if r.startswith(name + ' ')), '')
    m = re.match(re.escape(name) + r' (-?[\d,.]+[^(]*?)(?: \((.*)\))?$', r)
    if not m:
        return '', ''
    note = re.search(rf'전년 대비 ({_VS})', m[2] or '') or re.search(rf'^전년 .*?, ((?:[🔴🔵]|적자|흑자){_VS})', m[2] or '')
    return m[1].strip(), note[1].strip() if note else ''


@rule('실적|^매출액또는손익|^사업보고서|^반기보고서|^분기보고서')
def _earnings(f):
    name = next((n for n, p in f.parts.items() if re.search(r'실적(?: \(.*\))?$', n) and p.more and not n.startswith('최근 분기')), '')
    if not name:
        rows = f.rows('국가별 매출액')
        if 2 <= len(rows) <= 6 and all('전년 대비' in r for r in rows):
            each = [f"{re.split('[ (]', r)[0]} {re.search(f'전년 대비 ({_VS})', r)[1]}" for r in rows]
            m = re.match(r'(\d{4})-(\d\d)', f.peek('실적 기간'))
            return f"{f'{m[1]}년 {int(m[2])}월 ' if m else ''}매출액 전년 대비: {', '.join(each)}"
        rows = next(((n, f.rows(n)) for n in f.parts if n.endswith(' 전망')), None)
        return rows and rows[1] and len(rows[1]) <= 3 and f"{rows[0]}: {', '.join(rows[1])}"
    rows, when = f.rows(name), re.sub(r'\s*(?:가장 최근 )?실적|\s*\((?:별도|연결)\)', '', name).strip()
    if not re.match(r'\d{4}', when):             # '연결 실적' — 기간은 결산기간 줄에
        y = re.search(r'(\d{4})-(\d\d)-\d\d ~ (\d{4})-(\d\d)-\d\d', f.peek('결산기간'))
        months = (int(y[3]) - int(y[1])) * 12 + int(y[4]) - int(y[2]) + 1 if y else 0
        when = f"{y[3]}년{'' if months > 9 else ' 상반기' if months == 6 and y[4] == '06' else f' {int(y[2])}~{int(y[4])}월'}" if y else ''
    out = []
    for item in ('영업이익', '매출액'):
        a, vs = _figure(rows, item)
        if a:
            out.append(f"{item} {a}{_note(vs and ('' if out else '전년 대비 ') + vs)}")
    if not out and rows:                         # 매출액이 아닌 것을 달마다 알리는 회사 — 합계가 있으면 합계를
        first = re.sub(r'^(?:총 ?|합 ?)?계 (?=\d)', '합계 ', next((r for r in rows if re.match(r'(?:총 ?|합 ?)?계 \d', r)), rows[0]))
        m = re.match(r'^(\S+(?: \([^)]*\))?) (-?[\d,.]+[^(]*?) \((.*)\)$', first)
        vs = re.search(f'전년 대비 {_VS}', m[3]) if m else None
        out = [f"{m[1]} {m[2]}{_note('올해 누적' if '올해 누적' in m[3] else '', vs and vs[0])}"] if m else []
    return out and f"{when} {', '.join(out)}".strip()


@rule(r'^감사보고서|^검토보고서|감사의견|검토(?:\(감사\))?의견')
def _audit(f):
    v = f('감사의견', '검토의견')
    return v and f"{'감사' if f.peek('감사의견') else '검토'}의견 {_lead(v)}"


@rule('^(?:정기|임시)?주주총회결과')
def _meeting_done(f):
    part = next((f.parts[n] for n in ('의안', '의안 결과') if n in f.parts), None)
    votes = [m.groups() for m in (re.match(r'^\s*[•·-] (.+?)\s*(?::|→)\s*(?:원안대로 |수정 ?)?(가결|부결|미결|폐기|철회)(.*)$', ln) for ln in (part.more if part else [])) if m]
    kind, got = (re.search('정기|임시', f.kind) or [''])[0] + '주주총회', {v for _, v, _ in votes}
    if not votes:
        return ''
    if len(got) == 1:
        v, why = got.pop(), re.match(r'^ \((?!찬성)([^()]{2,30})\)$', votes[0][2])
        return f"{kind} 의안 {f'{len(votes)}건 모두 ' if len(votes) > 1 else ''}{v}{_note(why and why[1])}"
    lost = [n for n, v, _ in votes if v == '부결']
    if not lost:
        return f"{kind} 의안 {len(votes)}건 중 {sum(v == '가결' for _, v, _ in votes)}건 가결"
    return f"{kind} 의안 {len(votes)}건 중 {len(lost)}건 부결{_note(lost[0] if len(lost) == 1 and len(lost[0]) < 50 else '')}"


@rule('^주주총회소집(?:결의|공고)')
def _meeting(f):
    kind, when = f('주주총회'), f('일시')
    return (kind or when) and f"{kind if '총회' in kind else '주주총회'} {when}".strip()


@rule('^기업설명회')
def _ir(f):
    when, at = f('일시'), f('장소')
    return when and f"기업설명회 {_lead(when)}{f', {at}' if 0 < len(at) <= 24 else ''}"


@rule('^조회공시요구.*답변|^풍문또는보도에대한해명')
def _answer(f):
    how = re.search(r'\((미확정|중요정보없음|부인|확정|사실무근|일부확정)\)', f.kind)
    how = {'중요정보없음': '중요한 정보 없음', '부인': '사실 아님'}.get(how[1], how[1]) if how else ''
    if f.kind.startswith('풍문'):
        v = re.sub(r'\s*\([^()]*\)$', '', f('보도 내용'))
        return v and f"보도 해명{_note(how)}: {v}"
    v = re.sub(r'^[^,]{2,24}(?:,|\(주\),?)\s*', '', f('제목'))
    v = re.sub(r'\s*(?:관련)?에?\s*(?:대한|대하여)?\s*조회공시\s*(?:요구)?.*$', '', v).strip()
    if '시황변동' in f.kind:
        return f"주가 급변 조회공시 답변: {how or v}"
    return v and f"조회공시 답변{_note(how)}: {v}"


@rule('^조회공시요구')
def _asked_if(f):
    v = f.tail or f('거래소가 물은 것')
    return v and f"거래소 조회공시 요구: {v}" if len(v) <= 70 else ''


@rule('^타인에대한(채무보증|담보제공)결정')
def _guarantee(f):
    who, what = f.who('채무자'), '채무보증' if '채무보증' in f.kind else '담보 제공'
    v = f('보증 금액') or next((r[7:] for r in f.rows('담보제공 내역') if r.startswith('담보설정금액 ')), '')
    return who and _amount(v) and f"{who}에 {_amount(v)} {what}{_note(_ratio(v))}"


@rule('^금전대여|^특수관계인에대한자금대여')
def _loan(f):
    who, v = f.who('빌리는 곳', '거래 상대', '거래상대방'), f('대여금액', '거래금액')
    return who and _amount(v) and f"{who}에 {_amount(v)} 대여{_note(_ratio(v))}"


@rule('^단기차입금증가')
def _borrow(f):
    v = f('늘리는 단기차입금')
    return _amount(v) and f"단기차입금 {_amount(v)} 늘림{_note(_ratio(v))}"


@rule('^타법인주식및출자증권(취득|처분|양수|양도)')
def _stake(f):
    what = f.kind[10:12]
    many = re.match(r'^1[.)]\s*(.+?)\s+2[.)]\s', f.peek('대상 회사'))
    who, v = f'{_who(many[1], 30)} 등' if many and _who(many[1], 30) else _who(f('대상 회사'), 30), f(f'{what} 금액')
    return who and _amount(v) and f"{who} 주식 {_amount(v)}어치 {what}{_note(_ratio(v))}"


@rule('^유형자산(취득|처분|양수|양도)')
def _asset(f):
    what = f.kind[4:6]
    rows = f.rows(f'{what}내역', f'{what} 내역')
    a = next((_amount(r.split(' ', 1)[1]) for r in rows if re.match(rf'{what}(?:금액|가액) \d', r)), '')
    rate = next((r.split(' ', 1)[1] for r in rows if re.match(r'자산총액대비 [\d.]+%', r)), '')
    thing = f.peek('처분물건 구분') or f.peek('취득물건 구분') or f.peek('자산구분')
    if thing.startswith('기타'):                 # '기타 유형자산'보다 이름이 말해 준다 — 'GPU 및 부대설비'
        name = next((r[6:] for n in ('처분물건 구분', '취득물건 구분') for r in f.rows(n) if r[2:6] == '물건명 '), '')
        thing = name if 0 < len(name) <= 30 else thing
    return a and f"{_lead(thing) or '유형자산'} {a}에 {what}{_note(rate and f'자산총액의 {rate}')}"


@rule('^신규시설투자')
def _facility(f):
    what, v = re.sub(r'\s*투자$', '', re.sub(r'\s*\([^()]*\)$', '', f('투자 내용'))), f('투자 금액')
    return _amount(v) and f"{f'{what}, ' if 0 < len(what) <= 50 else ''}{_amount(v)} 투자{_note(_ratio(v))}"


@rule('^영업(양수|양도)결정')
def _business(f):
    what = f.kind[2:4]
    v, a = f(f'{what}영업'), f.amount(f'{what}가액', f'{what} 가액')
    return v and len(v) <= 50 and f"{v} {what}{_note(a)}"


@rule('^회사합병결정')
def _merger(f):
    rows = f.rows('합병 방법') or [f('합병 방법')]
    v = _plain_firms(rows[0] if rows else '').strip(' .')
    return v if '합병' in v and len(v) <= 70 else ''


@rule('^회사분할결정')
def _divide(f):
    new = re.sub(r'(?<=[가-힣)])\s*\(?[A-Z][A-Za-z&.,\' -]{6,}.*$', '', f.peek('새로 생기는 회사'))      # 뒤에 붙은 영문 이름
    new, how = _who(new, 30), '\n'.join(f.rows('분할 방법')) + f.peek('분할 방법')
    kind = '물적분할' if '물적' in how else '인적분할' if '인적' in how else '분할'
    return new and f'{kind}로 {new} 신설' if kind != '분할' else new and f'회사를 나눠 {new} 신설'


@rule('가액의?조정')
def _reprice(f):
    names = [n for n in f.parts if re.match(r'^(?:제\d+회 )?(?:전환|행사|교환)가액$', n)]
    if not names:
        return ''
    v = re.sub(r', (?:현재가|종가|\d\d/\d\d 종가) [\d,]+원.*$', '', f.peek(names[0]))
    if not f.beside.get(names[0]):
        f(names[0])
    kind = '전환주식 ' if f.kind.startswith('전환주식') else ''
    return f"{kind}{names[0]} {v}{f' 등 {len(names)}건' if len(names) > 1 else ''}{_note(f.said(names[0]))}"


@rule('^전환청구권|^신주인수권행사$|^신주인수권행사\\(|^교환청구권|^전환주식의전환청구권')
def _exercised(f):
    v = f('행사한 주식')
    sort = f.peek('구분') or f.kind
    what = '신주인수권' if '신주인수권' in sort else '전환주식' if '전환주식' in sort else '교환사채' if '교환' in sort else '전환사채'
    return v and f"{what} {_lead(v)} {'행사' if what == '신주인수권' else '청구권 행사'}{_note(_ratio(v))}"


@rule('^자기(?:전환|신주인수권부|교환)?사채(?:만기전취득|매도)|만기전사채취득')
def _buyback(f):
    m = re.search(r'(제\s?\d+회).*?(전환사채|신주인수권부사채|교환사채)', f.peek('사채'))
    bond = f'{m[1]} {m[2]}' if m else '자기 사채'
    a = f.amount('취득 금액', '매도 금액')
    if '매도' in f.kind:
        return a and f'{bond} {a}에 매도'
    why = re.sub(r'(?:에 (?:따른|의한)|[을를] 통한|로 인한)? (?:만기 ?전 ?)?(?:사채 ?)?(?:조기 ?)?(?:취득|중도 ?상환)(?: ?결정)?$', '', f('취득 사유'))
    return a and f"{bond} {a}에 만기 전 취득{_note(why if len(why) <= 24 else '')}"


@rule('^대표이사')
def _chief(f):
    v = f('대표이사')
    return '→' in v and f'대표이사 {v}'


@rule('^주식매수선택권부여')
def _option(f):
    v, p, who = _lead(f('부여 주식')).replace('보통주 ', ''), f.amount('행사가격'), f('받는 사람')
    return v and f"스톡옵션 {v} 부여{f', 행사가격 {p}' if p else ''}{_note(who if len(who) <= 30 else '')}"


@rule('^소송등의')
def _suit(f):
    v = f('사건의 명칭')
    if not v or len(v) > 50:
        return ''
    if '판결' in f.base:
        rows = [f.peek('판결·결정내용'), *(re.sub(r'^\s*[-•·] ', '', ln) for ln in (f.parts['판결·결정내용'].more if '판결·결정내용' in f.parts else []))]
        if any(re.search('나머지.*(?:기각|각하)', r) for r in rows):      # 일부만 받아들였다 — '나머지를 기각'만 옮기면 뜻이 뒤집힌다
            return f'{v} 결정: 일부 인용'
        got = next((re.sub(r'^주문\s*[:：]\s*', '', r).strip(' .') for r in rows if len(r) <= 45 and re.search('기각|각하|인용|취소한다|금지한다|허가한다', r)), '')
        return got and f'{v} 결정: {got}'
    a = f('청구금액')
    return f"소송 제기·신청: {v}{_note(_amount(a) and f'청구금액 {_amount(a)}', _ratio(a))}"


@rule('^동일인등출자계열회사와의|^특수관계인과의내부거래')
def _deal(f):
    who, v = f.who('거래 상대'), f('거래금액', '총거래금액')
    if not v:                                    # 상대가 여럿이면 회사 이름이 항목 이름이다
        many = [n for n in f.parts if re.match(r'[\d,.조억만 ]+원 \((?:매입|매출|자금|거래)', f.peek(n))]
        who, v = (_who(many[0]), f(many[0])) if many else ('', '')
        if len(many) > 1:
            return who and f"계열사 {who} 등 {len(many)}곳과 거래 ({who} {_amount(v)})"
    m = re.search(r'매출액 대비 [\d.]+%', v)
    return who and _amount(v) and f"계열사 {who} 거래 {_amount(v)}{_note(m and m[0])}"


_KIN = {'기타유가증권매수': '유가증권 매수', '부동산임대': '부동산 임대', '부동산임차': '부동산 임차', '담보제공': '담보 제공', '채권매수': '채권 매수',
        '주식의취득': '주식 취득', '예ㆍ적금거래': '예·적금', '보험거래': '보험 거래', '자금차입': '자금 차입'}


@rule('^특수관계인(?:에대한|으로부터|과의)')
def _kin(f):
    raw = re.sub('^특수관계인(?:에대한|으로부터|과의)', '', f.base)
    what = _KIN.get(raw, raw)
    who = f.who('거래 상대', '매수상대방', '증여받는 곳', '보험회사', '예·적금 수신회사')
    rows = [r for n in f.parts if n.endswith('내역') for r in f.rows(n)]
    a = f.amount('증여가액', '거래 금액', '거래금액', '예·적금 금액') or next((_amount(r.split(' ', 1)[1]) for r in rows if re.match(r'(?:거래금액|출자금액|담보금액|취득금액|보험료) [\d]', r)), '')
    if raw == '주식의취득':
        who = f.who('취득주식의 발행회사')
        return who and a and f'{who} 주식 {a}어치 취득 (특수관계인 거래)'
    return who and a and (f'{who}에 {a} 증여' if raw == '증여' else f'계열사 {who} {what} {a}')


@rule('^약관에의한금융거래')
def _finance(f):
    who, rows = f.who('거래 상대'), f.rows('거래 내역')
    return who and rows and len(rows[0]) <= 60 and f"계열사 {who} 금융거래: {rows[0]}{f' 등 {len(rows)}건' if len(rows) > 1 else ''}"


@rule('^유동성공급계약')
def _liquid(f):
    to, when = _with(f.who('계약체결 투자중개업자')), f('유동성공급기간')
    return to and when and f'{to} 유동성공급계약 ({_lead(when)})'


@rule('^(?:독립|사외)이사의선임')
def _outside(f):
    left = f.rows('독립이사 퇴임', '사외이사 퇴임', '독립이사 해임', '사외이사 해임')
    if left and not f.peek('독립이사 선임') and not f.peek('사외이사 선임') and len(left[0]) <= 40:
        return f"독립이사 {re.sub(r' [(]', ' 퇴임 (', left[0], count=1)}{f' 등 {len(left)}명' if len(left) > 1 else ''}"
    n, names = f.peek('독립이사 선임') or f.peek('사외이사 선임'), [r.split(' (')[0] for r in f.rows('독립이사 선임', '사외이사 선임')]
    return names and f"독립이사 {', '.join(names)} 선임" if len(names) <= 4 and all(len(x) <= 12 for x in names) else n and f'독립이사 {n} 선임'


@rule('^본점소재지변경')
def _moved(f):
    to = f('옮긴 곳')
    return to and _wide(to) <= 40 and f'본점 이전: {to}'


@rule('^주식매수선택권행사')
def _option_used(f):
    v = f('행사한 주식')
    return v and f"스톡옵션 {_lead(v)} 행사{_note(_ratio(v))}"


@rule('^상장채권기한의이익상실')
def _due(f):
    name, a, why = _lead(f('상장채권명')), f.amount('상장잔액'), f('기한이익 상실 사유')
    return name and f"{name} 기한의 이익 상실{f', {a}' if a else ''}{_note(why if len(why) <= 30 else '')}"


@rule('^파생상품거래손실')
def _derivative(f):
    v = f('손실누계잔액(기신고분 제외)')
    return _amount(v) and f"파생상품 손실 {_amount(v)}{_note(_ratio(v))}"


@rule('^거래처와의거래중단')
def _cut_off(f):
    who, v = f.who('거래처명'), f('당해 거래처에 대한 매출액')
    return who and f"{who} 거래 중단{_note(_ratio(v))}"


def _row(f, part: str, name: str) -> str:
    """묶음 안의 줄 하나 — _row(f, '취득내역', '취득금액') → '500억원 (자기자본 …의 18.22%)'"""
    return next((r[len(name) + 1:] for r in f.rows(part) if r.startswith(name + ' ')), '')


@rule('^횡령')
def _theft(f):
    v = next((f.peek(n) for n in f.parts if re.match('횡령 ?등 ?금액', n)), '') or _row(f, '횡령 등 관련사항', '발생금액')
    what = next((b for a, b in (('혐의진행', '혐의 진행사항'), ('혐의', '혐의 발생'), ('사실확인', '사실 확인')) if a in f.kind), '')
    return _amount(v) and what and f"횡령·배임 {what}, {_amount(v)}{_note(_ratio(v))}"


@rule('회생절차|회생계획|^파산')
def _court(f):
    box = next((n for n in f.parts if re.search('법인 ?내역$', n)), '')
    firm, what, v = _who(re.sub(r'^회사명\s*', '', next((r for r in f.rows(box) if r.startswith('회사명')), ''))), f.peek('신청구분') or f.peek('신청내역 구분'), f.peek('보증·담보총액')
    if firm:
        return what and len(what) <= 40 and f"{firm}, {what}{_note(_amount(v) and f'보증·담보 {_amount(v)}', _ratio(v))}"
    what = re.sub(r'\s+', ' ', re.sub('(개시|종결|폐지|신청|결정|인가|기각|취하|선고)', r' \1', f.base)).strip()
    who = _who(f.peek('신청인 (회사와의 관계)') or f.peek('신청인(회사와의 관계)'))
    return len(what) <= 24 and f"{what}{_note(who and who != _who(f.corp) and f'신청인 {who}', f('관할법원'), f('결정일자', '기각일자', '신청일자'))}"


@rule('^대출원리금연체')
def _late(f):
    v = _row(f, '대출원리금 연체금액', '합계')
    return _amount(v) and f"대출 원리금 {_amount(v)} 연체{_note(_ratio(v))}"


@rule('^영업(?:일부)?정지|^생산(?:중단|재개)')
def _stopped(f):
    what = '생산 재개' if '재개' in f.base else '생산 중단' if '생산' in f.base else '영업정지'
    name = next((n for n in f.parts if re.match('(?:영업정지|생산중단|생산재개) ?분야$', n)), '')
    where = re.sub(r'^종속회사인 .{2,24}? ?의 ', '', re.sub(r'\s+', ' ', _FIRM.sub(' ', f(name))).strip())
    share = _row(f, '영업정지내역', '매출액대비')
    rate = share and f'매출액의 {share}' or next((_ratio(f.peek(n)) for n in f.parts if n.endswith('분야의 매출액')), '')
    if where and where == _who(f.peek('자회사') or f.peek('종속회사'), 45):
        where = ''                               # 자회사가 통째로 멈춘다 — 이름은 앞에 있다
    return len(where) <= 45 and f"{where if where.endswith(what) else f'{where} {what}'}{_note(rate)}".strip()


@rule('^중대재해발생')
def _accident(f):
    at, hurt = _row(f, '중대재해내용', '발생 장소'), next((f'{r[:2]} {m[1]}' for r in f.rows('중대재해내용') if (m := re.match(r'(?:사망|부상)자 ?수? ([1-9]\d*명)', r))), '')
    return f"중대재해 발생{_note(at if len(at) <= 30 else '', hurt)}"


@rule('^벌금등의부과')
def _fined(f):
    v, by = _row(f, '벌금 등 부과내역', '부과금액'), f('부과기관')
    return _amount(v) and f"{f'{by}에서 ' if 0 < len(by) <= 20 else ''}{_row(f, '벌금 등 부과내역', '종류') or '벌금 등'} {_amount(v)} 부과{_note(_ratio(v))}"


@rule('^금융기관경영개선')
def _ordered(f):
    by, v = f('조치기관'), f('조치유형')
    return by and v and f'{by}, {v} 조치'


@rule('^채무인수결정')
def _taken_over(f):
    who, v = f.who('원채무자'), _row(f, '채무인수내역', '채무인수금액')
    return who and _amount(v) and f"{who}의 채무 {_amount(v)} 인수{_note(_ratio(v))}"


@rule('^선급금지급결정')
def _advance(f):
    who, v = _who(f('지급 상대'), 30), _row(f, '선급금 지급 내역', '선급금 지급 금액')
    return who and _amount(v) and f"{who}에 선급금 {_amount(v)} 지급{_note(_ratio(v))}"


@rule('^주권관련사채권의(?:취득|처분|양수|양도)결정')
def _their_bond(f):
    what = re.search('취득|처분|양수|양도', f.kind)[0]
    who = _who(re.sub(r'^회사명\S*\s*', '', next((r for r in f.rows('사채권 발행회사') if r.startswith('회사명')), '')))
    v, sort = _row(f, f'{what}내역', f'{what}금액'), re.sub('채권$', '채', f.peek('주권 관련 사채권의 종류'))
    return who and _amount(v) and f"{who} {sort or '사채'} {_amount(v)} {what}{_note(_ratio(v))}"


@rule('^해산사유발생')
def _dissolved(f):
    v = f('해산사유')
    return f"해산{_note(v if len(v) <= 40 else '')}"


@rule('^지주회사의자회사(?:탈퇴|편입)')
def _family(f):
    who = _who(_row(f, '자회사내역', '회사명'), 30)
    return who and f"{who}, 자회사{'에서 탈퇴' if '탈퇴' in f.kind else '로 편입'}"


@rule('^소액공모공시서류')
def _small(f):
    a, p, how = f.amount('모집 금액'), f.amount('1주당 가격'), f('모집 방법')
    return a and f"{a} 소액공모{_note(how if len(how) <= 20 else '', f.said('모집 금액'))}{f', 1주당 {p}' if p else ''}{_note(p and f.said('1주당 가격'))}"


@rule('^감자완료')
def _reduced(f):
    v = f('보통주식')
    return '→' in v and f'감자 완료, 보통주 {v}'


@rule('^자산재평가결과')
def _revalued(f):
    text = '\n'.join(p.text() for p in f.parts.values())
    m = re.search(r'합계: 장부가액 ([\d,.조억만 -]+원), 재평가금액 ([\d,.조억만 -]+원), 재평가차액 ([\d,.조억만 -]+원)', text)
    return m and f'자산 재평가 차액 {m[3]} (장부가액 {m[1]} → {m[2]})'


@rule('^의결권대리행사권유')
def _proxy(f):
    raw, day = f.peek('권유자'), re.match(r'\d{4}-\d\d-\d\d', f.peek('주주총회'))
    who = _who(raw, 30)
    return who and f"의결권 위임 권유: {who}{_note('회사 본인' if re.search(r'관계: ?본인', raw) else '', day and f'주주총회 {day[0]}')}"


@rule('^공개매수에관한의견표명서')
def _opinion(f):
    v = f('이사회 의견')
    return v and len(v) <= 50 and f'공개매수에 대한 이사회 의견: {v}'


@rule('^반기또는분기매출액미달')
def _short_sales(f):
    v, got = f('매출액 미달 구분'), next((r for n in f.parts for r in f.rows(n) if re.match(r'(?:분기|반기) 매출액 \d', r)), '')
    return v and f'{v}{_note(got)}'


@rule('^사채원리금미지급')
def _default(f):
    a = f.amount('미지급 금액')
    return a and f'사채 원리금 {a} 미지급'


@rule('^불성실공시법인')
def _warned(f):
    v, m = f('불성실공시 유형', '유형'), re.match(r'^불성실공시법인(미?지정)(예고)?', f.kind)
    return m and f"불성실공시법인 {m[1]}{' 예고' if m[2] else ''}{_note(v)}"


@rule('^공개매수(?:신고서|설명서)')
def _tender(f):
    who, p, v = f.who('공개매수하는 곳'), re.search(r'([\d,]+원)', f('매수 가격')), f('매수 예정 수량')
    own = who == _who(f.corp)                    # 회사가 제 주식을 산다
    return who and p and f"{'' if own else f'{who}, '}1주당 {p[1]}에 {'자사주 ' if own else ''}공개매수{_note(_ratio(v.replace('발행주식총수', '발행주식')), f.said('매수 가격'))}"


@rule('^공개매수결과')
def _tendered(f):
    who, m = f.who('공개매수한 곳'), re.search(r'중 ([\d,]+주) 응모, ([\d,]+주) 매수', f.peek('응모 결과'))
    return who and m and f'{who}의 공개매수 결과: {m[1]} 응모, {m[2]} 매수'


@rule('^결산실적공시예고')
def _soon(f):
    day = f('결산실적 공시예정일')
    return day and f'결산 실적 {day} 발표 예정'


@rule('^투자설명서|^일괄신고|^증권신고서')
def _offer(f):
    a, rows = f.amount('모집 금액', '발행 예정 금액'), f.rows('발행할 채권')
    m = re.match(r'(제\S+회) (.+?) [\d,.]+(?:조|억)', rows[0]) if rows else None
    if m:
        return a and f"{m[1]}{f' 등 {len(rows)}건' if len(rows) > 1 else ''} {m[2]} {a} 발행"
    what = re.sub(r'\s+', ' ', _FIRM.sub(' ', f('상품', '발행할 증권'))).strip()
    return what and a and len(what) <= 60 and f"{what}, {'발행 예정' if f.kind.startswith('일괄신고서') else '모집'} {a}"


# ── 정정 — 바뀐 값이 그 자체로 뜻이 통하면 값을, 아니면 정정 사유를 ────────────────

_KEYS = [(re.compile(rf'^• (?:.*?[\s_])?({k}) (.+?) → (.+)$'), s) for k, s in (
    (r'(?:확정 |전체 )?계약금액|해지금액', ''), (r'투자금액|취득금액|처분금액|소각 ?예정 ?금액|(?:채무)?보증금액|대여금액|양수금액|양도금액|거래금액|모집\(매출\)총액', ''), (r'권면(?:\(전자등록\))?\s?총액', '발행 금액'),
    (r'전환가액|행사가액|교환가액|주당 모집\(매출\)가액|모집가액|1주당 배당금', ''), (r'신주 발행가액', '발행가액'),
    (r'계약 종료일|계약기간', ''), (r'투자기간[ _]종료일', '투자 종료일'), (r'(?:채무)?보증기간 종료일', '보증 종료일'),
    (r'(?:주금)?납입일|취득 ?예정일자|처분 ?예정일자|변경 ?예정일자|양[수도] ?예정일자|소각 ?예정일|합병기일|분할기일|신주 ?배정 ?기준일|공시 유보 기한', ''), (r'(?:신주의? ?)?상장 ?예정일', '신주 상장 예정일'),
    (r'(?:일시 )?날짜', '주주총회 날짜'), ('계약 상대|대금 지급 조건', ''))]
_FILLED = re.compile(r'^• (?:.*?[\s_])?((?:계약|투자기간|보증기간) ?종료일|(?:주금)?납입일|계약금액|계약 상대) (.{4,30}?) \(새로 적음\)$')
_DULL = re.compile(r'^(?:단순|자진|일부|기재|기입|내용|사항|정정|오기입|오기|오류|수정|변경|보완|추가|문구|누락|표시|오탈자|착오|및|의|에|로|인한|따른|계약서|공시|금액|숫자|단위|재|\s)+$')
_SINCE = r'(?:\d{4}-\d\d-\d\d(?:, )?)+ 공시를 정정[^()]*'
_FIXED = re.compile(r'\s*(?:기재)?\s*정정(?:공시|신고)?(?:입니다|임|함)?\.?$')
_VERB = re.compile(r'(?:변경|추가|확정|연장|해지|취소|감소|증가|만료|완료|삭제|수정|반영|오류|누락|철회|부결|교체|첨부|제출|상환|안내|체결|승인|결정|해제|연기|조정|인용|합의|재발행|축소|확대|감액|증액|예정|수령|행사|공유|권고|발생|청구|종결|접수|등|함|음|됨|임)\)?$')


def _reason(why: str) -> str:
    """정정 사유 → 결론에 넣을 말. '소각 예정일 정정' → '소각 예정일 고침', '○○ 해지에 따른 기재정정' → '○○ 해지'"""
    why = re.sub(r'^정정공시(?:로 인한|에 따른) ', '', why)
    s = _FIXED.sub('', why).rstrip(' .')
    if s == why.rstrip(' .'):
        return s
    t = re.sub(r'\s*(?:에|으로|로)\s*(?:따른|따라|인한|의한)$|하기 위한$|(?:이므로|이기 때문에)$', '', s)
    return t if t != s or not t or _VERB.search(t) else f'{t} 고침'


def _restated(rows: list) -> str:
    """고친 실적·전망 — '2026년 전망 매출액 1,118억원 → 990억원, 영업이익 265억원 → 122억원'"""
    m = next((m for m in (re.match(r'^• 영업실적 전망 내용: (?:(\d{4}) ?사업연도 )?(.+ → .+)$', ln) for ln in rows) if m), None)
    if m and len(m[2]) <= 70:
        return f"{m[1] + '년 ' if m[1] else ''}전망 {m[2]}"
    return ', '.join(ln[2:] for k in ('영업이익', '매출액') for ln in rows if re.match(rf'^• {k} -?[\d,.]+[^(]{{0,12}} → [^(]+$', ln))


def _amended(f: Facts) -> str:
    """정정 공시의 결론"""
    rows = [ln for ln in (f.changes.more if f.changes else []) if ln.startswith('• ')]
    why = re.sub(rf' \({_SINCE}\)$', '', f.reason.value) if f.reason and f.reason.name == '정정 사유' else ''
    if not why and f.changes:                    # 주요사항보고서는 바뀐 항목마다 사유를 적는다
        each = [x for x in dict.fromkeys(ln[8:] for ln in f.changes.more if ln.startswith('  - 사유: ')) if len(x) <= 45 and not re.match(r'[가-하]\.', x) and not _DULL.match(x)]
        why = each[0] if each else ''
    if f.changes and '철회' in f.changes.value:
        return f"정정: {f.sub}{re.sub(r'[(].*$', '', f.kind)} 철회"
    got = [x for x in [re.search('실적|손익', f.kind) and _restated(rows)] if x]
    for rx, shown in _KEYS if not got else ():
        for ln in rows:
            m = rx.match(ln)
            if m and len(m[2]) <= 34 and len(m[3]) <= 34 and '삭제' != m[3] and not any(m[1] in g for g in got) and not (shown.startswith('주주총회') and '총회' not in f.kind):
                old = m[2] if m[1] in ('계약 상대', '대금 지급 조건') else re.sub(r'^[^\d]{1,12} (?=\d)', '', m[2])      # '금액 1,154억원'
                got.append(f'{shown or m[1]} {old} → {m[3]}')
                break
    if not got:                                  # 비어 있던 칸을 채웠다 — '계약 종료일 2026-12-14 (새로 적음)'
        note = _reason(why) if 0 < len(why) <= 36 and not _DULL.match(why) else ''
        got = [f"{m[1]} {m[2]} ({note if note and not note.endswith('고침') else '새로 적음'})" for m in (_FILLED.match(ln) for ln in rows) if m][:1]
    text = ''
    if got:
        text = got[0] + (f', {got[1]}' if len(got) > 1 and _wide(got[0] + got[1]) <= 44 and '상장 예정일' not in got[1] else '')
    elif why and len(why) <= 90 and not _DULL.match(why):
        text = _reason(why)
        f.used.add('정정 사유')
    else:
        names = [m[1].strip() for m in (re.match(r'^• ([^:→\d(]{2,26}?)(?::|\s(?=[\d(-])|에 추가|$)', ln) for ln in rows) if m]
        if names:
            text = re.sub(r'\s+', ' ', re.sub(r'(?:^|(?<=\s))(?:[가-하]|\d{1,2})[.)]\s', '', names[0])) + (f' 등 {len(rows)}곳' if len(rows) > 1 else '') + ' 고침'
        elif len(_FIXED.sub('', why)) > 1 and len(why) <= 90:
            text = why
            f.used.add('정정 사유')
    return text and f'정정: {f.sub}{text}'


def headline(f: Facts) -> str:
    """결론 한 줄. 지을 수 없으면 ''"""
    text = _amended(f) if f.amended else ''
    if text:
        return text
    for rx, fn in _RULES:
        if rx.search(f.kind):
            text, sub = fn(f), f.sub
            if text and sub.endswith(', ') and text.startswith(sub[4:-2]):
                return f'자회사 {text}'          # '자회사 네오위즈, 네오위즈가 …' → '자회사 네오위즈가 …'
            return f'{sub}{text}' if text else ''
    return ''


# ══════════════════════════════════════════════
#  먼저 보일 것과 접을 것
# ══════════════════════════════════════════════

_ASIDE = re.compile(r'^(?:참고사항|참고|투자 유의|관련 공시|이전 공시|관련 자료|근거|기타|기업집단|원문에 더 있는 내용|보유자별 지분|보유 주식에 걸린 계약|계약 주요 내용|취득 자금|사채를 사는 회사|'
                    r'배정받는 회사|새 최대주주|새 최대주주 회사|사람별 지분 변화|지금 보유|담보 계약|남은 담보 계약|채무자별 보증 잔액|채무자 재무|상대 회사 재무|발행회사의 요약 재무상황|자금 사용 계획|.* 참고|'
                    r'정보제공내역|추가공시 사항|최근 공급계약|전환가액 결정 방법|조정 근거와 방법|이미 발행해 남은 사채|할인·할증 근거|증권신고서를 안 내는 이유|자사주를 살 수 있는 한도|유보 사유|이사회 결의일)$')
_CONTRACT_ASIDE = {'계약금액', '계약일', '공급지역', '상대 회사 사업', '상대 회사 매출', '동종 계약', '공급 방식', '공시 유보'}
_ALWAYS = re.compile(r'^지난 [13]년 ')      # dart_past가 끼운 한 줄 — 앞의 긴 조건이 접혀도 보인다
_MAIN = re.compile(r'^(?:주요 ?내용|정보내용|회사 답변|회사 해명|의안|바뀐 내용)?$')      # '' = 이름 없이 글머리만 있는 안내문


def _said(value: str, head: str) -> bool:
    """값이 결론에 모두 들어 있나"""
    flat = re.sub(r'\W+', '', head)
    return all(w in flat for w in re.findall(r'\w+', _FIRM.sub(' ', value)))


def _cut(p: Part, room: int) -> tuple:
    """긴 항목을 글머리 경계에서 둘로 — (바로 보일 항목, 접을 줄). 나눌 수 없으면 (항목, [])"""
    at, size = 0, 3
    for mark in ('• ', '  - ', '    · '):
        best = next((i for i in range(len(p.more) - 1, 0, -1)
                     if p.more[i].startswith(mark) and not p.more[i].startswith('  - 후: ') and _lines('\n'.join(p.more[:i])) <= room), 0)
        if best and _lines('\n'.join(p.more[:best])) > size:
            at, size = best, _lines('\n'.join(p.more[:best]))
        if size >= room * 0.6:
            break
    if not at or _lines('\n'.join(p.more[at:])) <= 5:
        return p, []
    rest, up = p.more[at:], []
    for mark in ('  - ', '• ')[0 if rest[0].startswith('    · ') else 1 if rest[0].startswith('  - ') else 2:]:
        ln = next((x for x in p.more[at - 1::-1] if x.startswith(mark)), '')
        if ln and len(ln) <= 40:                 # 안쪽 단계에서 나누면 어느 항목의 이야기인지 다시 적는다
            up.insert(0, ln)
    q = Part(p.text().split('\n')[0])
    q.more = p.more[:at]
    return q, up + rest


def _go_on(p: Part, rest: list) -> Part:
    """나눈 항목의 나머지 — 이름이 있으면 '○○ 이어서'"""
    r = Part(bold(f'{p.name} 이어서') if p.name else rest[0])
    r.more = rest if p.name else rest[1:]
    return r


def _fit(parts: list, room: int) -> tuple:
    """긴 묶음에서 room에 들어가는 만큼 — (바로 보일 항목들, 접을 항목들)"""
    for i, p in enumerate(parts):
        size = _lines(p.text())
        if size > room:
            q, rest = _cut(p, room) if p.more and room >= 6 else (p, [])
            if rest:
                return parts[:i] + [q], [_go_on(p, rest), *parts[i + 1:]]
            i += p.more != [] and size <= room + 6      # 조금 넘칠 뿐이면 나누지 않는다
            return parts[:i], parts[i:]
        room -= size
    return parts, []


_SIGNED = re.compile(r'^\((추가|새로 적음|삭제)\) ')


def _order(p: Part):
    """바뀐 내용 — '(추가) …'·'(삭제) …'를 '참고사항에 추가: …'·'참고사항에서 뺌: …'으로 풀고, 말만 고쳐 쓴 것(제목 · 전/후 문장)은 뒤로"""
    units, out = [], []
    for ln in p.more:
        if ln.startswith('• ') or not units:
            units.append([ln])
        else:
            units[-1].append(ln)
    for first, *more in units:
        m = re.match(r'^• ([^→]{1,60}?): (\((?:추가|새로 적음|삭제)\) .+)$', first)
        name, kids = (m[1], [[f'  - {m[2]}']]) if m else (first[2:], [])
        for ln in more:
            if re.match(r'^  - (?!후: )', ln) or not kids:
                kids.append([ln])
            else:
                kids[-1].append(ln)
        kids.sort(key=lambda k: k[0].startswith('  - 전: '))
        sign = [(_SIGNED.match(k[0][4:]) or ['', ''])[1] for k in kids]
        if not any(sign) or not first.startswith('• ') or not m and (len(name) > 60 or re.search('→|: ', name)):
            out.append([first, *(ln for k in kids for ln in k)])
            continue
        name = re.sub(r'^\[([^\[\]]+)\]$', r'\1', name.rstrip(' .'))
        for word, signs in (('에 추가', ('추가', '새로 적음')), ('에서 바뀜', ('',)), ('에서 뺌', ('삭제',))):
            some = [[_SIGNED.sub('', k[0][4:]), *k[1:]] for k, s in zip(kids, sign) if s in signs]
            if len(some) == 1 and not some[0][0].startswith('전: '):
                out.append([f'• {name}{word}: {some[0][0]}', *(ln[2:] for ln in some[0][1:])])
            elif some:
                out.append([f'• {name}{word}', *(ln for k in some for ln in (f'  - {k[0]}', *k[1:]))])
    out.sort(key=lambda u: bool(re.match(r'^• 제목\b', u[0])))
    p.more = [ln for u in out for ln in u]


def view(body: str, report_nm: str, corp: str = '', price_line: str = '') -> View:
    """본문 → 결론 · 공시 이름 · 바로 보일 글 · 접을 글. 글자는 B…E 표시를 단 채로 돌려준다."""
    try:
        return _view(body, report_nm, corp, price_line)
    except Exception:                            # 앞모습을 못 꾸며도 알림은 나가야 한다
        log.exception(f'⚠️ 공시 글 앞모습 실패: {corp} {report_nm}')
        return View(re.sub(r'\s+', ' ', report_nm).strip(), '', body, '')


def _view(body: str, report_nm: str, corp: str, price_line: str) -> View:
    blocks = _read(body) if body else []
    f = Facts(blocks, report_nm, corp, Quote(price_line))
    _compare(f)
    head = headline(f) or ''
    if len(head) > _LONG:
        head = ''
    shown = f'{head} {corp} {f.title}'          # 결론 · 회사 이름 · 공시 이름에 그대로 있는 줄은 되풀이하지 않는다
    drop = {n for n in f.used | {'제목'} if n in f.parts and not f.parts[n].more and _said(f.parts[n].value, shown)} if head else set()
    contract = f.kind.startswith('단일판매')
    if contract and head:
        _tidy_contract(f, head, drop)
    if f.changes:
        _amend_body(f, head, drop)

    # 이름 줄 — 결론이 '정정:'이면 머리표는 떼고, 결론에 옮긴 꼬리말도 뗀다. 결론이 없으면 이름이 결론 자리로
    mark = '' if head.startswith('정정: ') else ' '.join(re.findall(r'^\s*((?:\[[^\]]*\]\s*)+)', report_nm)).strip()
    name = f'{mark} {f.title}'.strip()
    if f.tail and not (head and _said(f.tail, head)):
        name += f'\n{f.tail}' if head and len(f.tail) > 24 else f' ({f.tail})'
    if not head:
        head, name = name.replace('\n', ' '), ''

    # 지난 분기와 견주는 표(main이 붙인다)는 이번 실적 바로 다음에. 기간과 기준은 결론에 있으니 접는다
    trend = next((b for b in blocks if b[0].name.startswith('최근 분기 실적')), None)
    now = next((i for i, b in enumerate(blocks) if b is not trend and re.search(r'실적(?: \(.*\))?$', b[0].name)), None)
    if trend and now is not None:
        blocks.remove(trend)
        blocks.insert(now + 1, trend)
    aside = {'실적 기간', '기준'} if head and '실적' in f.kind and not f.amended else set()
    if head and f.kind.startswith('회사분할'):      # 결론에 있는 것을 법률 문장으로 길게 쓴 묶음 — 목적과 일정이 먼저다
        aside = {'분할 방법'}
    if contract:                                 # 계약금액은 결론에 있을 때만 접는다
        aside = _CONTRACT_ASIDE if head and not f.amended else _CONTRACT_ASIDE - {'계약금액'}

    top, fold, room, over, last = [], [], ROOM, False, 'top'
    changed_at = next((i for i, b in enumerate(blocks) if f.changes in b), -1) if f.changes else -1
    for i, block in enumerate(blocks):
        parts = [p for p in block if not (p.name in drop and f.parts.get(p.name) is p) and p.text().strip() and getattr(p, 'gone', False) is False]
        away = [p for p in parts if _ASIDE.match(p.name) or p.name in aside]
        keep = [p for p in parts if p not in away]
        if keep:
            size = _lines('\n'.join(p.text() for p in keep))
            first = keep[0]
            after = changed_at >= 0 and i > changed_at      # 정정 공시에서 바뀐 내용 다음은 이미 낸 공시의 내용이다
            if not first.name and i and i != changed_at + 1 and re.search('보고서|공고|참고서류', report_nm):
                away, keep = parts, []           # 보고서의 이름 없는 묶음은 각주다
            elif not first.name and i and not first.value.startswith('• ') and last == 'fold':
                away, keep = parts, []
            elif i == 0 or first is f.changes or _MAIN.match(first.name) and not after:
                if size > room and first.more:
                    q, rest = _cut(first, max(room, 8))
                    if rest:
                        keep, away, over = [q, *keep[1:]], [_go_on(first, rest), *away], True
            elif block is not trend and not _ALWAYS.match(first.name) and (over or size > min(room, 14)):
                main_next = any(b[0].name and _MAIN.match(b[0].name) for b in blocks[i + 1:])
                some, rest = _fit(keep, room) if not over and not after and not main_next and ROOM - room <= 8 else ([], [])
                keep, away, over = some, [*rest, *away] if some else parts, True      # 보인 것이 거의 없으면 들어가는 만큼은 보인다
        if keep:
            room -= _lines('\n'.join(p.text() for p in keep)) + 1
            if top and len(keep) < len(parts) and all(p.name and not p.more for p in top[-1] + keep):
                top[-1] += keep                  # 접고 남은 한 줄짜리는 앞 묶음에 붙인다
            else:
                top.append(keep)
        last = 'top' if keep else 'fold'
        if away:
            fold.append(away)
    while fold and top and not contract and not f.changes and (shown := sum(_lines(p.text()) for ps in top for p in ps)) <= 4 \
            and shown + _lines('\n'.join(p.text() for p in fold[0])) <= 9:
        top.append(fold.pop(0))                  # 보일 것이 거의 없으면 접지 않는다
    if not fold or sum(_lines('\n'.join(p.text() for p in ps)) for ps in fold) <= 5:
        everything = [[p for p in b if not (p.name in drop and f.parts.get(p.name) is p) and p.text().strip() and getattr(p, 'gone', False) is False] for b in blocks]
        return View(head, name, _write(everything), '')
    return View(head, name, _write(top), _write(fold, tight=True))


def _write(groups: list, tight: bool = False) -> str:
    """항목 묶음 → 글. tight면 한 줄짜리만 있는 이웃 묶음을 붙여 쓴다(접은 글)"""
    out = []
    for ps in groups:
        if not ps:
            continue
        one = tight and all(p.name and not p.more for p in ps)
        text = '\n'.join(p.text() for p in ps)
        if one and out and out[-1][1]:
            out[-1] = (out[-1][0] + '\n' + text, True)
        else:
            out.append((text, one))
    return '\n\n'.join(t for t, _ in out)


def _tidy_contract(f: Facts, head: str, drop: set):
    """공급계약 — '(공사수주)'는 결론에 있고, 계약금·선급금은 대금 지급 조건 옆에"""
    p, q, r = (f.parts.get(n) for n in ('계약 내용', '대금 지급 조건', '계약금·선급금'))
    if p and '공사 수주' in head:
        p.value = re.sub(r' \(공사수주\)$', '', p.value)
    if q and r and not q.more and not r.more and len(q.value) + len(r.value) <= 60 and q.value:
        q.value += f' (계약금·선급금 {r.value})'
        drop.add('계약금·선급금')


def _amend_body(f: Facts, head: str, drop: set):
    """정정 — 사유를 결론에 썼으면 날짜만 '바뀐 내용' 옆으로, 바뀐 값이 결론에 다 있으면 그 목록은 뺀다"""
    _order(f.changes)
    rows, why = f.changes.more, f.reason
    if head.startswith('정정: ') and rows and all(ln.startswith('• ') and _said(ln[2:], head) for ln in rows):
        f.changes.gone = True
        return
    m = re.match(rf'^(.*?)\s?\(({_SINCE})\)$', why.value, re.S) if why and why.name == '정정 사유' else None
    if m and not why.more and not f.changes.value and rows:
        if '정정 사유' in f.used:
            f.changes.value = f'({m[2]})'
            why.gone = True
        elif len(m[1]) <= 40:
            f.changes.value = f'({m[2]}, 사유: {m[1]})'
            why.gone = True
