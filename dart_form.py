"""
dart_form.py — DART 공시 원문을 '항목 이름 → 값' 그대로 읽는 서식 판독기

dart_doc._build_kv는 한 행의 칸을 둘씩 짝지어 사전에 담는다 — 같은 이름의 항목이 덮이고
('소유주식수' 변경전/변경후), 병합된 칸·여러 줄 표에서 이름과 값이 한 칸씩 밀린다.
여기서는 표를 격자로 펴서(rowspan·colspan) 원문 순서대로 항목 경로와 값을 읽는다.
원문에 있는 값은 모두 Form에 남고, 무엇을 어떻게 보여 줄지는 dart_layout이 정한다.

원문 서식은 네 가지이고 '항목 칸'과 '값 칸'의 표시가 서로 다르다.
  krx   거래소 전자공시      값 = <span class="xforms_input">, 나머지 칸이 항목
  fss   금감원 서식(XML)     값 = <TE>/<TU>, 항목 = 서식이 찍어 둔 <TD ENG= / AUPDATECONT="N">
  th    거래소 시장조치      항목 = <TD class="TH">
  plain 공정위 서식·작성 표   표시 없음 — 칸의 글자(번호·알려진 이름)로 가린다

문서 트리를 만들지 않고 태그를 흘려 읽는다(html.parser) — 큰 문서에서도 메모리를 거의 안 쓴다
(BeautifulSoup은 문서 크기의 20배, dart_doc._MAX_DOC_BYTES 참고).
"""
import re
import threading
from html.parser import HTMLParser

__all__ = ['Cell', 'Item', 'Grid', 'Text', 'Form', 'read_form', 'apart']

_WS = re.compile(r'[^\S\n]+')
_ENT = re.compile(r'&[a-zA-Z]{1,8};')
# 값이 없다는 뜻의 글자 — 항목을 만들되 blank로 표시해 화면에서 뺀다
_BLANK = re.compile(r'^(?:[-–—~.\s]*|해당\s*사항\s*없음\.?|해당\s*없음\.?|없음\.?|N/?A)$', re.I)


def clean_text(s: str) -> str:
    """칸·문단 글자 정리 — 줄바꿈은 살리고 나머지 공백은 하나로."""
    s = _ENT.sub(' ', (s or '').replace('\xa0', ' ').replace('\r', '\n').replace('\u200b', ''))
    out, gap = [], False
    for ln in s.split('\n'):
        if ln := _WS.sub(' ', ln).strip():
            if gap and out and hasattr(_seams, 'pairs'):
                _seams.pairs.add(_seam(out[-1], ln))
            out.append(ln)
        gap = not ln
    return '\n'.join(out)


# 빈 줄은 지우지만 어디서 떨어져 있었는지는 기억한다 — '…안전성과 내약성을 평가' 다음에 한 줄 띄고 쓴
# '제 1b상 (용량 확장 단계)'가 폭에 맞춰 끊긴 줄처럼 앞 문장에 붙었다(2026-12-24 리가켐바이오).
_seams = threading.local()


def _seam(above: str, below: str) -> tuple:
    return re.sub(r'\W', '', above)[-10:], re.sub(r'\W', '', below)[:10]


def apart(above: str, below: str) -> bool:
    """지금 읽은 원문에서 이 두 줄 사이에 빈 줄이 있었는가"""
    return _seam(above, below) in getattr(_seams, 'pairs', ())


def is_blank(v: str) -> bool:
    return not v or bool(_BLANK.match(v))


class Cell:
    __slots__ = ('text', 'value', 'rows', 'cols', 'code')

    def __init__(self, text='', value=False, rows=1, cols=1, code=''):
        self.text, self.value, self.rows, self.cols, self.code = text, value, rows, cols, code

    def __repr__(self):
        return f"{'V' if self.value else 'L'}:{self.text!r}"


class Item:
    """항목 하나 — path는 원문 이름 그대로의 경로('1. 변경내용', '변경전', '최대주주등')."""
    __slots__ = ('path', 'value', 'used', 'code')

    def __init__(self, path, value, code=''):
        self.path, self.value, self.code, self.used = tuple(path), value, code, False

    @property
    def blank(self):
        return is_blank(self.value)

    def __repr__(self):
        return f"{' > '.join(self.path)} = {self.value!r}"


class Grid:
    """머리행이 있는 여러 줄 표. head = 열 이름(윗줄 이름을 이어 붙임), rows = 값(칸 글자)."""
    __slots__ = ('head', 'rows', 'title', 'used')

    def __init__(self, head, rows=None, title=''):
        self.head, self.rows, self.title, self.used = head, rows or [], title, False

    @property
    def blank(self):
        return all(is_blank(c) for r in self.rows for c in r)

    def dicts(self):
        return [dict(zip(self.head, r)) for r in self.rows]

    def __repr__(self):
        return f"<Grid {self.title!r} {self.head} x{len(self.rows)}>"


class Text:
    """표 밖 문단·표 안의 항목 이름 없는 글. level: 제목이면 1 이상."""
    __slots__ = ('text', 'level', 'used')

    def __init__(self, text, level=0):
        self.text, self.level, self.used = text, level, False

    blank = property(lambda self: is_blank(self.text))

    def __repr__(self):
        return f"<Text {self.level} {self.text[:60]!r}>"


# ══════════════════════════════════════════════
#  태그 읽기 → 표(칸 목록)와 문단
# ══════════════════════════════════════════════

_CELL = {'td', 'th', 'te', 'tu'}
_BREAK = {'br', 'p', 'div', 'pre', 'li'}
# 화면에 안 보이는 것 — 문서 정보, 작성 도구가 남긴 안내('◆click◆ 『본문』 삽입')와 그 파일 이름, 그림 이름
_HIDDEN = {'style', 'script', 'summary', 'formula-version', 'company-name', 'document-name', 'comment', 'librarylist', 'filename', 'warning', 'img-caption'}


class _Reader(HTMLParser):
    """문서 순서대로 ('table', rows) · ('text', 글, 제목 여부)를 nodes에 쌓는다."""

    def __init__(self, kind, heads=False):
        super().__init__(convert_charrefs=True)
        self.kind = kind
        self.heads = heads
        self.nodes = []
        self.stack = []          # 열린 표들 — [rows, 지금 행, 지금 칸, 칸 글자, 칸에 값 표시가 있나]
        self.inner = []          # 공정위·신고서 서식의 칸 안에 든 표 — 바깥 표 다음에 놓는다(글이 '아래와 같습니다'로 가리킨다)
        self.out = []            # 표 밖 글자
        self.skip = 0            # <style>·<script>·<title>(html) 안
        self.title = 0

    # ── 표 밖 글 ──
    def _flush(self, level=0):
        t = clean_text(''.join(self.out))
        self.out = []
        if t:
            self.nodes.append(('text', t, level))

    def handle_starttag(self, tag, attrs):
        if tag in _HIDDEN:
            self.skip += 1
            return
        if tag == 'title' and self.kind in ('krx', 'th'):   # html 머리의 <title> = 회사명/제목/날짜
            self.skip += 1
            return
        a = dict(attrs)
        if tag == 'table':
            if self.stack:
                pass                     # 칸 안의 표 — 바깥 칸 글자는 두고 따로 읽는다
            else:
                self._flush()
            self.stack.append([[], None, None, [], False])
            return
        if self.stack:
            top = self.stack[-1]
            if tag == 'tr':
                self._end_cell(top)
                top[1] = []
                top[0].append(top[1])
            elif tag in _CELL:
                self._end_cell(top)
                if top[1] is None:
                    top[1] = []
                    top[0].append(top[1])
                top[2] = Cell(value=self._marks_value(tag, a), rows=_span(a.get('rowspan')),
                              cols=_span(a.get('colspan')), code=(a.get('acode') or a.get('aunit') or '').upper())
                top[3], top[4] = [], False
                top[1].append(top[2])
            elif top[2] is not None:
                if tag in _BREAK:
                    top[3].append('\n')
                elif 'xforms_input' in (a.get('class') or '') or (tag == 'a' and a.get('href')):
                    top[4] = True            # 링크도 값이다('※ 관련공시'의 지난 공시 목록)
                    top[3].append(' ')
            return
        if tag in ('title', 'cover-title', 'section-1', 'section-2', 'section-3'):
            self._flush()
            self.title = 1 if tag in ('title', 'cover-title') else 0
        elif tag in _BREAK:
            self._flush() if tag == 'p' else self.out.append('\n')

    def handle_startendtag(self, tag, attrs):
        if tag in _BREAK:
            (self.stack[-1][3] if self.stack else self.out).append('\n')

    def _marks_value(self, tag, a):
        if tag == 'th' and self.heads:
            return False                 # 작성 도구가 만든 표의 열 이름 칸
        if self.kind == 'fss':
            if tag in ('te', 'tu'):
                return True
            # 서식이 찍어 둔 칸은 AUPDATECONT="N"(또는 영문 이름) — 없으면 작성자가 쓴 칸
            return not (a.get('eng') or (a.get('aupdatecont') or '').upper() == 'N')
        if self.kind == 'th':
            return 'TH' not in (a.get('class') or '').split()
        return self.heads                # krx는 칸 안 span으로, plain은 나중에 글자로 가린다(<TH>로 밝혀 둔 표는 그대로)

    def _end_cell(self, top):
        if top[2] is None:
            return
        top[2].text = clean_text(''.join(top[3]))
        if self.kind == 'krx':
            top[2].value = top[4]
        top[2], top[3], top[4] = None, [], False

    def handle_endtag(self, tag):
        if tag in _HIDDEN or (tag == 'title' and self.kind in ('krx', 'th')):
            self.skip = max(0, self.skip - 1)
            return
        if self.stack:
            top = self.stack[-1]
            if tag in _CELL:
                self._end_cell(top)
            elif tag == 'tr':
                self._end_cell(top)
                top[1] = None
            elif tag == 'table':
                self._end_cell(top)
                self.stack.pop()
                rows = [r for r in top[0] if r]
                outer = self.stack[-1] if self.stack else None
                if outer and outer[2] is not None and _is_amend(outer[0]):
                    outer[3].append('\n' + '\n'.join(_flat(rows)) + '\n')      # 정정 전·후 칸에 그대로 옮겨 붙인 표
                    outer[4] = True
                elif rows and outer and self.kind == 'plain':
                    self.inner.append(('table', rows))
                elif rows:
                    self.nodes.append(('table', rows))
                if not outer:
                    self.nodes, self.inner = self.nodes + self.inner, []
            elif tag in _BREAK and top[2] is not None:
                top[3].append('\n')
            return
        if tag in ('title', 'cover-title'):
            self._flush(level=1)
            self.title = 0
        elif tag == 'p':
            self._flush()
        elif tag in _BREAK:
            self.out.append('\n')

    def handle_data(self, data):
        if self.skip:
            return
        if self.stack:
            top = self.stack[-1]
            if top[2] is not None:
                # 소스 줄바꿈은 글의 줄바꿈이 아니다(<pre> 산문은 _prep이 표지로 바꿔 둔다)
                top[3].append(data.replace('\n', ' '))
        else:
            self.out.append(data.replace('\n', ' '))

    def close(self):
        super().close()
        self._flush()


def _is_amend(rows) -> bool:
    """정정 전·후를 견주는 표인가(머리행에 '정정전')."""
    return any(re.sub(r'\s+', '', c.text) in ('정정전', '정정후') for r in rows[:3] for c in r)


def _flat(rows) -> list:
    """칸 안에 든 표 → 줄 목록. 이름과 값은 '이름 : 값'으로 잇는다."""
    out = []
    for ln in _expand(rows):
        cells = [c for c, _, _ in ln if c.text]
        labels = [c.text.replace('\n', ' ') for c in cells if not c.value]
        values = [c.text.replace('\n', ' ') for c in cells if c.value]
        if not labels and len(values) > 1 and re.match(r'^[-–]$|^[\d,.%()\s원주]+$', values[-1]) and not any(re.match(r'^[-–\d]', v) for v in values[:-1]):
            labels, values = values[:-1], values[-1:]            # 작성자가 넣은 표 — '예정발행가 | 보통주식 (원) | 9,120'
            out.append(f"{' '.join(labels)} : {values[0]}")
        elif labels and len(values) == 1 and not cells[0].value:
            out.append(f"{' '.join(labels)} : {values[0]}")
        elif cells:
            out.append(' | '.join(c.text.replace('\n', ' ') for c in cells))
    return out


def _span(v):
    try:
        return max(1, min(200, int(re.sub(r'\D', '', v or '') or 1)))
    except ValueError:
        return 1


def _kind(html: str) -> str:
    if 'xforms_input' in html:
        return 'krx'
    if re.search(r'<(?:TE|TU)\b', html):
        return 'fss'
    if re.search(r'class="TH"', html):
        return 'th'
    return 'plain'


_PRE = re.compile(r'(?is)(<pre\b[^>]*>)(.*?)(</pre>)')


_GAP = re.compile(r'([가-힣]{1,12}) {3,}([가-힣]{1,12})')


def _heal(html: str) -> str:
    """좁은 칸에 맞추려고 낱말 가운데에 넣은 빈칸('일부 또     는 전부') — 그 낱말이 문서 어딘가에 붙어 적혀 있을 때만 잇는다"""
    known = {'또는': True}

    def join(m):
        word = m.group(1) + m.group(2)
        if word not in known:
            stem = re.sub(r'(?<=..)(?:으로|에게|은|는|이|가|을|를|의|에|와|과|로)$', '', word)
            known[word] = len(known) < 300 and (word in html or len(stem) > 3 and stem in html)
        return word if known[word] else m.group(0)
    return _GAP.sub(join, html)


def _prep(html: str) -> str:
    html = re.sub(r'(?i)&cr;', '<br/>', html).replace('&nbsp;', ' ')
    return _PRE.sub(lambda m: m.group(1) + m.group(2).replace('\r', '').replace('\n', '<br/>') + m.group(3), html)


# ══════════════════════════════════════════════
#  표 → 항목·여러 줄 표
# ══════════════════════════════════════════════

def _expand(rows):
    """rowspan·colspan을 펴서 행마다 [(칸, 위에서 이어진 칸인가)] — 같은 칸은 행에 한 번만."""
    out, hang = [], {}
    for cells in rows:
        line, col, i, seen = [], 0, 0, set()
        while i < len(cells) or col in hang:
            if col in hang:
                c, left = hang[col]
                if id(c) not in seen:
                    seen.add(id(c))
                    line.append((c, True, col))
                if left <= 1:
                    del hang[col]
                else:
                    hang[col] = (c, left - 1)
                col += 1
                continue
            c = cells[i]
            i += 1
            line.append((c, False, col))
            seen.add(id(c))
            for _ in range(c.cols):
                if c.rows > 1:
                    hang[col] = (c, c.rows - 1)
                col += 1
        out.append(line)
    return out


HANGUL_NO = '가나다라마바사아자차카타파하'       # 번호로 쓰는 글자만([가-하]는 '(주)'의 '주'까지 잡는다)


def _plain_label(text: str) -> bool:
    """표시가 없는 서식(공정위)에서 항목 이름으로 볼 칸 — 번호가 붙은 짧은 글·알려진 이름."""
    t = re.sub(r'\s+', '', text)
    if not t or len(t) > 45:
        return False
    if re.match(rf'^(?:\d{{1,2}}(?:-\d+)?\.|[{HANGUL_NO}]\.)\D', t):
        return True
    return t.lstrip('-※*') in _PLAIN_NAMES


# 두 칸짜리인데 첫 줄이 열 이름인 표
_PLAIN_HEADS = frozenset(('제3자배정근거가되는정관규정', '정관규정'))


def _columnar(rows) -> bool:
    """첫 줄이 열 이름인 표인가 — 이름과 값이 번갈아 오는 표라면 이름 자리(첫째·셋째 칸 …)에 숫자만 적힌 열은 없다"""
    head, body = rows[0], rows[1:]
    if not body or any(c.rows > 1 or c.cols > 1 for r in rows for c in r) or any(len(r) != len(head) for r in body):
        return False
    if re.sub(r'\s+', '', head[0].text) in _PLAIN_HEADS:
        return True
    figure = lambda s: re.match(r'^[\d,.%()\s]*\d[\d,.%()\s]*$', s)
    return len(head) > 2 and all(c.text and not figure(c.text) for c in head) and \
        any(all(figure(r[k].text) or r[k].text in ('', '-') for r in body) and any(figure(r[k].text) for r in body) for k in range(0, len(head), 2))


def _mark_plain(rows):
    """항목 표시가 없는 서식 — 칸의 자리(구역 제목·머리행·이름과 값의 짝)로 항목 칸을 가린다."""
    if len({c.value for r in rows for c in r}) > 1:
        return                                   # <TH>로 열 이름을 밝혀 둔 표
    if _columnar(rows):
        for i, r in enumerate(rows):
            for c in r:
                c.value = bool(i)
        return
    head, grid, titled, span, amend = 0, False, False, 0, False     # span = 왼쪽에 여러 행 걸친 이름이 아직 걸려 있는 행 수
    for i, r in enumerate(rows):
        names = [re.sub(r'\s+', '', c.text) for c in r]
        first = names[0]
        if len(r) == 1 and span <= 0:
            # 구역 제목('5. 상품ㆍ용역 거래내역') — 바로 다음은 머리행
            r[0].value = not re.match(r'^\d{1,2}\.', first) or len(first) > 60
            head, grid, titled = 0, False, not r[0].value
            continue
        spans = [c.rows for c in r]
        amend = amend or '정정전' in names
        is_head = (titled and (len(r) > 2 or max(spans) > 1)) or '정정전' in names or \
            (i == 0 and len(r) > 2 and max(spans) > 1 and all(c.rows > 1 or c.cols > 1 for c in r))
        if head > 0 or is_head:
            for c in r:
                c.value = False
            head = max(head - 1, max(spans) - 1)
            grid, titled, span = True, False, 0
            continue
        titled = False
        if grid and (amend or not re.match(r'^\d{1,2}\.', first) and first not in _PLAIN_NAMES):
            for c in r:
                c.value = True
            continue
        grid = False
        # 이름·값 행 — 여러 행에 걸친 첫 칸은 묶음 이름, 나머지는 이름과 값이 번갈아 온다
        cells = list(r)
        if cells[0].rows > 1 and len(cells) > 2:
            cells[0].value = False
            span = cells[0].rows
            cells = cells[1:]
            if cells[0].rows > 1 and len(cells) > 2:
                cells[0].value = False
                cells = cells[1:]
        for j, c in enumerate(cells):
            c.value = not _plain_label(c.text) if len(cells) % 2 else bool(j % 2)
        if len(cells) % 2 and len(cells) > 1 and all(c.value for c in cells):
            cells[0].value = False
        span -= 1


_HEADISH = re.compile(r'^(?:구\s*분|항\s*목|내\s*용|순\s*번|연\s*번|일\s*자|날\s*짜|차입처|성\s*명|부여\S*|종\s*류|회\s*차)$')
_NUMBERISH = re.compile(r'^(?!\s*년\s*월\s*일\s*$)[\d\s,.()%△▲~\-–:/년월일]+$')


def _mark_author(rows):
    """작성자가 직접 넣은 표(서식 표시가 하나도 없다) — 첫 행이 열 이름인지, 첫 칸이 항목 이름인지 가린다."""
    if len(rows) < 2 or any(not c.value for r in rows for c in r):
        return
    if len(rows) > 2 and len(rows[0]) == 1 and len(rows[1]) > 2 and len(rows[0][0].text) < 50:
        rows[0][0].value = False                 # 표 제목
        rows = rows[1:]
    first = rows[0]
    named = lambda c: c.text and len(c.text) < 40 and not _NUMBERISH.match(c.text)
    if all(named(c) for c in first) and (len(first) > 2 or len(first) == 2 and _HEADISH.match(first[0].text)):
        for r in rows[:max(c.rows for c in first)]:
            for c in r:
                c.value = False
    elif all(len(r) == 2 and named(r[0]) for r in rows):
        for r in rows:
            r[0].value = False


_PLAIN_NAMES = frozenset('''
기업집단명 회사명 공시일자 관련법규 사외이사참석여부 참석(명) 불참(명) 감사(감사위원)참석여부 년도 거래기간
매출액(B) 매입액(C) 합계액(D=B+C) 매출액대비(D/A,%) 상품ㆍ용역계약명 거래금액 매출 매입 거래대상 거래조건 거래목적
계약체결방식 주요거래대상 계약방식별거래내역 구분 비고 이사회의결일 관련공시일 회사와의관계
'''.split())


_YEAR = re.compile(r"^['’‘`]?\d{2,4}\s*(?:\.\s*\d{1,2})?\s*(?:년.{0,8})?$|^합\s*계$|^\d차\s*년도$|^[-–]$")
_LETTER = re.compile(r'^\(?[A-Z](?:\s*[+\-=/]\s*[A-Z])*\)?$')       # '(A)' · '(B)' — 계산식 표시


class Form:
    """원문 한 건. nodes = 원문 순서의 Item·Grid·Text."""

    def __init__(self, kind, nodes, tables=()):
        self.kind, self.nodes, self._tables = kind, nodes, tables

    @property
    def tables(self) -> list:
        """표마다 [[(글, 값 칸인가), …], …] — 두 해를 견주는 표처럼 행 그대로 읽어야 하는 서식용"""
        return [[[(c.text, c.value) for c, _, _ in ln] for ln in _expand(rows)] for rows in self._tables]

    items = property(lambda self: [n for n in self.nodes if isinstance(n, Item)])
    grids = property(lambda self: [n for n in self.nodes if isinstance(n, Grid)])
    texts = property(lambda self: [n for n in self.nodes if isinstance(n, Text)])


def _build_nodes(rows, kind):
    """표 하나 → Item·Grid·Text 목록 (원문 순서)."""
    if kind == 'plain':
        _mark_plain(rows)
    elif kind == 'fss':
        _mark_author(rows)
    out, head, grid, pending = [], None, None, None
    lines = _expand(rows)
    width = max((sum(c.cols for c, _, _ in ln) for ln in lines), default=0)
    for ln in lines:
        cells = [(c, cont, col) for c, cont, col in ln]
        fresh = [(c, col) for c, cont, col in cells if not cont]
        if not fresh or not any(c.text for c, _ in fresh):
            continue
        if head is not None and grid is None and any(cont for _, cont, _ in cells) and any(c.value for c, _ in fresh) and \
                all(_YEAR.match(c.text) for c, _ in fresh if c.value) and any(re.search(r'[\d계]', c.text) for c, _ in fresh if c.value):
            for c, _ in fresh:
                c.value = False
        if kind == 'krx' and head is not None and len(fresh) > 2 and not any(c.value for c, _ in fresh) and \
                any(c.text[:1].isdigit() for c, _ in fresh[1:]) and all(re.match(r'^(?:[△▲-]?\d[\d,.]*%?|-)$', c.text) and not re.match(r'^(?:19|20)\d\d$', c.text) for c, _ in fresh[1:]):
            for c, _ in fresh[1:]:               # 서식이 미리 찍어 둔 숫자('1주당 가액(원) | 500 | 100')
                c.value = True
        values = [c for c, _ in fresh if c.value]
        labels = [c for c, _ in fresh if not c.value]
        if not values:
            # 항목 칸만 있는 행 — 하나뿐이면 다음 행 값의 이름(또는 소제목), 여럿이면 표 머리
            named = [c for c in labels if c.text]
            if len(named) == 1 and len(cells) == 1:
                if pending:
                    out.append(Text(pending, 1))
                pending, head, grid = named[0].text, None, None
            else:
                if pending:
                    out.append(Text(pending, 1))
                    title, pending = pending, None
                else:
                    title = ''
                if head is not None and any(cont for _, cont, _ in cells) and grid is None:
                    head = _merge_head(head, cells, width)
                else:
                    head = _head_row(cells, width)
                    head.append(title)
                grid = None
            continue
        if head is not None and _fits(cells, head[:-1]):
            if grid is None:
                grid = Grid([h for h, _ in _head_cols(head[:-1])], title=head[-1])
                grid_cols = [cs for _, cs in _head_cols(head[:-1])]
                out.append(grid)
            if not (grid.rows and any(cont and c.value for c, cont, _ in cells) and all(is_blank(c.text) for c, _ in fresh)):
                grid.rows.append(_grid_row(cells, grid_cols))      # 위 행의 값에 걸쳐 있기만 하고 제 칸은 모두 빈 행은 뺀다
            continue
        if head is not None and not pending and len(cells) == 1 and values and values[0].cols >= width > 2:
            out.append(Text(values[0].text))      # 표 가운데 한 줄로 적은 설명 — 머리행은 이어진다
            continue
        head = grid = None
        named = [c for c in labels if c.text]
        if not named and not any(cont and not c.value for c, cont, _ in cells):
            txt = ' '.join(c.text for c in values if c.text)
            if pending:
                out.append(Item((pending,), txt, values[0].code))
                pending = None
            elif txt:
                out.append(Text(txt))
            continue
        if pending:
            out.append(Text(pending, 1))
            pending = None
        out.extend(_row_items(cells))
    if pending:
        out.append(Text(pending, 1))
    for g in out:                                # 모든 행의 첫 칸이 왼쪽 이름 하나뿐이면 표 제목으로
        if isinstance(g, Grid) and len(g.head) > 2 and g.rows and re.match(r'^\d{1,2}\s*\.', g.head[0]) and all(r[0].replace('\n', ' ') in (g.head[0], '') for r in g.rows):
            g.title, g.head, g.rows = g.title or g.head[0], g.head[1:], [r[1:] for r in g.rows]
    if not out and head is not None:             # 제목과 단위만 든 표('… 주요 재무사항 | (단위 : 백만원)')
        names = [c.text.replace('\n', ' ') for r in rows for c in r if c.text]
        if len(names) <= 3 and any('단위' in t for t in names):
            out = [Text(t, 0 if '단위' in t else 1) for t in names]
    return out


def _head_row(cells, width):
    cols = [''] * width
    for c, _, col in cells:
        for j in range(c.cols):
            if col + j < width:
                cols[col + j] = c.text.replace('\n', ' ')
    return cols


def _merge_head(head, cells, width):
    title = head[-1]
    cols = head[:-1]
    for c, cont, col in cells:
        if cont or not c.text:
            continue
        for j in range(c.cols):
            if col + j < width:
                up = cols[col + j]
                cols[col + j] = f'{up} {c.text}'.strip().replace('\n', ' ') if up != c.text else up
    return cols + [title]


def _head_cols(cols):
    """이름이 같은 이웃 열을 한 열로 → [(이름, 열 번호 목록)]"""
    out = []
    for i, h in enumerate(cols):
        if out and out[-1][0] == h and h:
            out[-1][1].append(i)
        else:
            out.append((h, [i]))
    return out


def _fits(cells, cols) -> bool:
    """머리행 아래 값 행인가 — 값 칸이 둘 이상이거나, 머리행과 같은 칸 배치."""
    vals = [(c, col) for c, cont, col in cells if c.value]
    labs = [(c, col, cont) for c, cont, col in cells if not c.value and c.text and not _LETTER.match(c.text)]
    if not vals:
        return False
    if labs and max(col for _, col, _ in labs) > min(col for _, col in vals):
        return False                          # 값 뒤에 다시 항목 — '이름 값 이름 값' 행
    if any(re.match(r'^\d{1,2}(?:-\d+)?\s*\.', c.text) for c, _, cont in labs if not cont):
        return False                          # 번호 붙은 새 항목
    n_head = sum(1 for _ in _head_cols(cols))
    return len(vals) >= 2 or (len(vals) + len(labs) >= n_head)


def _grid_row(cells, grid_cols):
    row = []
    for cs in grid_cols:
        got = []
        for c, _, col in cells:
            if any(col <= k < col + c.cols for k in cs) and c.text and c.text not in got and (c.value or not _LETTER.match(c.text)):
                got.append(c.text)
        row.append(' '.join(got))
    return row


def _row_items(cells):
    """[이름 … 값 이름 값 …] 행 → 항목들. 위에서 이어진(또는 여러 행에 걸친) 이름은 모든 값의 앞 경로."""
    group, names, out, joined = [], [], [], False
    for c, cont, _ in cells:
        if not c.value:
            t = c.text.replace('\n', ' ').strip()
            if not t:
                continue
            if t in ('~', '-') and out:       # 시작 ~ 종료
                joined = t == '~'
                continue
            if cont or c.rows > 1:
                group.append(t)
            else:
                names.append(t)
        else:
            if cont and c.rows > 1 and not names:
                continue                      # 위 행에서 이미 읽은 값
            if joined and out and not names:
                out[-1].value = f'{out[-1].value} ~ {c.text}'
                joined = False
                continue
            joined = False
            if not names and out:             # 이름 없이 이어진 값 — 앞 값에 붙인다('2026-12-16' '14:19')
                if c.text and not is_blank(c.text):
                    out[-1].value = c.text if out[-1].blank else f'{out[-1].value} {c.text}'
                continue
            out.append(Item(group + names, c.text, c.code))
            names = []
    if names and not out:
        out.append(Item(group + names, ''))
    return out


def read_form(html: str, heads: bool = False) -> Form:
    """공시 원문(HTML/XML 문자열) → Form. heads: 열 이름 칸을 <TH>로 밝혀 쓰는 신고서류"""
    kind = _kind(html)
    _seams.pairs = set()
    rd = _Reader(kind, heads)
    rd.feed(_prep(html if kind == 'krx' else _heal(html)))
    rd.close()
    nodes = []
    for n in rd.nodes:
        if n[0] == 'table':
            nodes.extend(_build_nodes(n[1], kind))
        else:
            nodes.append(Text(n[1], n[2]))
    return Form(kind, nodes, [n[1] for n in rd.nodes if n[0] == 'table'])
