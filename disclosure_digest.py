"""
disclosure_digest.py — 메인 채널 저녁 공시 다이제스트 (매일 19:00)

오늘 봇이 발송한 공시(notice_history)를 주요·긴급 등급만 골라 카테고리별로 요약.
실적/계약/청약/상장폐지는 원문 재파싱(get_disclosure_detail)으로 핵심 수치 enrich.

jobs_briefing.job_disclosure_digest 가 generate()를 호출해 DEFAULT_CHAT_ID로 발송.
"""
import re
import logging
import datetime
from collections import OrderedDict

log = logging.getLogger(__name__)

_KST = datetime.timezone(datetime.timedelta(hours=9))
_WD = ['월', '화', '수', '목', '금', '토', '일']


def _amt_num(s: str) -> float:
    """'6조 3,322억' / '598억' → 정렬용 대략치(억 단위)."""
    n = 0.0
    if mo := re.search(r'([\d.]+)\s*조', s):
        n += float(mo.group(1)) * 1e4
    if me := re.search(r'([\d,]+)\s*억', s):
        n += float(me.group(1).replace(',', ''))
    return n


def _earn_metric(detail: str, label: str):
    """잠정실적 본문 '  매출: 3조 4,139억 / QoQ +5.1% / YoY +12.9%' → ('3조 4,139억', '+12.9%').

    금액은 첫 '/' 앞까지 통째로 — 예전 정규식([\\d,조억]+)은 공백에서 멈춰 '3조 4,139억'이
    '3조'로 나갔다(한화오션·HD현대일렉트릭 2026-10-27). YoY는 증감률 또는 흑자/적자 전환 문구."""
    m = re.search(rf'^\s*{label}:\s*([^/\n]+?)\s*(?:/(.*))?$', detail, re.M)
    if not m:
        return '', ''
    y = re.search(r'YoY\s*([+\-]?[\d.]+%|[흑적]자\s*[전지][환속](?:\s*\(손실 [축확][소대]\))?)', m.group(2) or '')
    return m.group(1).strip(), (y.group(1) if y else '')


def _detail_line(detail: str, key: str) -> str:
    for ln in detail.split('\n'):
        head = ln.split(':', 1)[0]
        if key in head:
            return ln.strip()
    return ''


def _field(detail: str, key: str) -> str:
    """'💰 계약금액: 1,439억원 (…)' 같은 항목 줄의 값. 콜론 있는 항목 줄만 본다 — 낱말만 들어간
    줄(지급조건 목록의 '• … / 계약금액 유보기간 종료 후 공개예정 / …')을 집어 원문째 나가던 것 방지."""
    m = re.search(rf'^[^\S\n]*(?:\S+\s)?{key}\s*:\s*(.+)$', detail, re.M)
    return m.group(1).strip() if m else ''


def _contract_amount(detail: str) -> str:
    """계약금액 — 숫자가 없으면(공시유보) '금액 비공개'."""
    a = _field(detail, '계약금액')
    if a and re.search(r'\d', a):
        return a
    return '금액 비공개(유보)' if '유보' in detail else ''


# ── 공시 이름 → 요약에 쓸 말 ─────────────────────────────────────────────────
# 공시 이름을 낱말로 뭉뚱그리면 뜻이 뒤집힌다. '실질심사 대상 제외 결정'·'파산신청 기각'·'불성실공시법인
# 미지정'이 모두 나쁜 소식처럼 나갔다(2026-12-08~21 긴급 63줄 중 20줄). 그래서 이름이 스스로 말하는 내용을
# 그대로 쓰고, 이름만으론 결론을 모르는 거래소 안내문만 원문 해석의 '결과:' 줄을 가져온다.
_PAREN = re.compile(r'\(((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)')
_PAREN_NOISE = re.compile(r'^(?:자율공시|공정공시|풍문\s*또는\s*보도|담보|(?:자회사|종속회사)의\s*주요\s*경영사항)$')
# 이름 몸통이 껍데기뿐이라 괄호 안이 실제 내용인 공시
_WRAPPER = re.compile(r'^(?:기타시장안내|투자유의안내|기타\s?(?:주요)?경영사항|투자판단관련주요경영사항|주요사항보고서)$')


def _strip_tag(nm: str) -> str:
    """앞의 '[기재정정]'·'[첨부정정]' 꼬리표를 뗀 이름."""
    return re.sub(r'^\s*(?:\[[^\]]*\]\s*)+', '', nm).strip()


def _name_parts(nm: str):
    """공시 이름 → (몸통, [괄호 안 내용], 누구 일인지, 정정 여부).
    누구 일인지: 지주·모회사가 대신 낸 공시면 '자회사 '/'종속회사 ', 본인 일이면 ''."""
    s = _strip_tag(nm)
    m = re.search(r'(자회사|종속회사)의\s*주요\s*경영사항', s)
    notes = [re.sub(r'\s+', ' ', x).strip() for x in _PAREN.findall(s)]
    notes = [x for x in notes if x and not _PAREN_NOISE.match(x)]
    base = re.sub(r'\s+', ' ', _PAREN.sub('', s)).strip()
    return base, notes, f'{m.group(1)} ' if m else '', '정정]' in nm


# 공시 이름(공백 뺀 것)에 들어 있는 말 → 요약에 쓸 말. 위에서부터 먼저 맞는 것을 쓴다
_URGENT_NAMES = (
    ('출자법인',                 '출자법인 회생·파산 절차'),
    ('피보증',                   '보증해 준 회사의 회생·파산 신청'),
    ('회생절차개시신청기각',       '회생절차 개시신청 기각'),
    ('회생절차개시신청',           '회생절차 개시신청'),
    ('회생절차개시결정',           '회생절차 개시결정'),
    ('회생절차종결신청',           '회생절차 종결신청'),
    ('회생절차종결결정',           '회생절차 종결결정'),
    ('회생절차폐지',               '회생절차 폐지결정'),
    ('파산신청기각',               '파산신청 기각'),
    ('파산신청',                   '파산신청'),
    ('불성실공시법인미지정',        '불성실공시법인 미지정'),
    ('불성실공시법인지정예고',      '불성실공시법인 지정예고'),
    ('불성실공시법인지정',          '불성실공시법인 지정'),
    ('배임혐의발생',               '횡령·배임 혐의 발생'),
    ('배임혐의진행',               '횡령·배임 혐의 진행사항'),
    ('배임사실확인',               '횡령·배임 사실 확인'),
    ('공개매수결과',               '공개매수 결과'),
    ('공개매수에관한의견표명',      '공개매수 의견표명'),
    ('공개매수',                   '공개매수'),
    ('실질심사관련주요개선계획',    '실질심사 관련 주요 개선계획'),
    ('감사보고서',                 '감사의견 비적정'),     # 긴급 등급은 의견이 '적정'이 아닐 때만 붙는다(main.py)
    ('검토보고서',                 '검토의견 비적정'),
)


def _title_label(nm: str, who: str = None) -> str:
    """공시 이름이 스스로 말하는 내용 그대로 한 줄."""
    base, notes, w, amended = _name_parts(nm)
    who = w if who is None else who
    tail = ' (정정)' if amended else ''
    note = ' '.join(notes)
    flat = re.sub(r'\s+', '', base)
    if '조회공시요구' in flat:         # '(…파산신청설)' 조회공시를 '파산신청'으로 적지 않게
        ask = '조회공시 답변' if '답변' in flat else '조회공시 요구'
        return ask + (f'({", ".join(notes)})' if notes else '') + tail
    if '이전상장' in note:             # 코넥스 → 코스닥 이전 때 나오는 '상장폐지결정'은 나쁜 소식이 아니다
        return f'{note}에 따른 상장폐지' + tail
    wrapped = bool(_WRAPPER.match(base)) and bool(notes)
    if not wrapped or base == '주요사항보고서':
        key = re.sub(r'\s+', '', note) if wrapped else flat
        for k, label in _URGENT_NAMES:
            if k in key:
                extra = f'({note})' if note and not wrapped and len(note) <= 20 else ''
                return f'{who}{label}{extra}{tail}'
    text = note if wrapped else base + (f'({note})' if note and len(note) <= 30 else '')
    return f'{who}{text}{tail}'


def _risk_name(corp: str, notes) -> str:
    """'(동양1우선주 관리종목지정 우려 예고)'처럼 우선주 얘기면 회사 이름 대신 그 종목 이름."""
    note = notes[0] if notes else ''
    m = re.match(r'([가-힣A-Za-z0-9&]+\s?\d?우선주(?:\(신형\))?)\s', note)
    if m:
        return re.sub(r'\s+', '', m.group(1))
    return f'{corp} 우선주' if note.startswith('우선주') else corp


def _risk_reason(text: str) -> str:
    for k, label in (('시가총액', '시총 미달'), ('주가', '주가 미달'), ('거래량', '거래량 미달')):
        if k in text:
            return f'({label})'
    return ''


def _halt_reason(notes) -> str:
    """거래정지·해제 사유 '(…)' — 이름의 괄호 안을 짧게. 사유가 없으면 ''."""
    t = notes[0] if notes else ''
    t = re.sub(r'주식의 병합, 분할.*', '병합·분할', t)
    t = re.sub(r'\s*주권\s*변경상장.*$', '', t)
    t = re.sub(r'\s*\((?:무액면주식|사유\s?발생)\)', lambda m: ' 사유 발생' if '사유' in m.group(0) else '', t)
    t = re.sub(r'상장적격성\s*실질심사\s*대상\s+사유 발생', '실질심사 사유 발생', t)
    t = re.sub(r'상장적격성\s*', '', t).replace('단일판매공급계약', '공급계약')
    t = re.sub(r'회생절차(?=[가-힣])', '회생절차 ', t).strip()
    return f'({t})' if t else ''


def _fetch_rows(sb, day: datetime.date = None):
    """오늘(KST) 발송된 공시 notice_history — (level, corp, report_nm, rcept) 중복제거.

    19:00 실행 순간의 일시적 네트워크 끊김(httpx 'Server disconnected')으로 그날
    다이제스트가 통째로 누락되던 사례(2026-10-02) 방지 — DB 조회를 3회까지 재시도.
    발송 전 단계라 재시도에 중복 발송 위험 없음.
    """
    import time as _time
    day = day or datetime.datetime.now(_KST).date()
    since = f'{day.isoformat()}T00:00:00+09:00'
    until = f'{(day + datetime.timedelta(days=1)).isoformat()}T00:00:00+09:00'
    res = None
    for attempt in (1, 2, 3):
        try:
            # 시간순 — 예전엔 정렬이 없어 같은 회사·같은 종류 중 어느 건이 남을지 그때그때 달랐다
            res = (sb.table('notice_history').select('target,content')
                   .gte('created_at', since).lt('created_at', until).like('content', '[공시/%')
                   .order('created_at').limit(2000).execute().data or [])
            break
        except Exception as e:
            if attempt == 3:
                log.error(f"[공시 다이제스트] notice_history 조회 3회 실패: {e}")
                raise
            log.warning(f"[공시 다이제스트] notice_history 조회 재시도 {attempt}/2: {e}")
            _time.sleep(2 * attempt)
    seen, items = set(), []
    for x in res:
        m = re.match(r'\[공시/(\w+)\]\s*(.+?)\s*#(\d+)', x.get('content', ''))
        if not m:
            continue
        lvl, nm, rc = m.group(1), re.sub(r'\s+', ' ', m.group(2)).strip(), m.group(3)
        # 같은 회사가 같은 이름으로 낸 공시는 한 건만(정정도 원공시와 한 건). 괄호 안까지 봐야 한다 — 예전엔
        # 괄호를 떼고 견줘서 같은 날의 다른 거래소 안내문·주요사항보고서가 한 건으로 합쳐져 사라졌다.
        # 단 공급계약·수주는 건마다 다른 계약이고(코오롱글로벌 10-26 1,384억·973억 중 하나가 빠졌음),
        # 잠정실적은 별도·연결·자회사 서식을 골라 써야 해서 다 남긴다
        if '공급계약' in nm or '수주' in nm or '잠정' in nm:
            key = (x.get('target', ''), rc)
        else:
            key = (x.get('target', ''), re.sub(r'\s+', '', _strip_tag(nm)))
        if key in seen:
            continue
        seen.add(key)
        items.append((lvl, x.get('target', ''), nm, rc))
    return items


def _notice_result(rc: str, nm: str) -> str:
    """거래소 안내문·가처분 공시의 결론 — 원문 해석(dart_parsers_status._mkt_verdict)이 붙인 '결과: …' 또는
    '… 불복 — …' 줄. 없으면 ''."""
    from dart_parser import get_disclosure_detail
    try:
        d = get_disclosure_detail(rc, nm) or ''
    except Exception:
        return ''
    m = re.search(r'^\S+ (?:결과: (.+)|(.+ 불복 — .+))$', d, re.M)
    return (m.group(1) or m.group(2)).strip().replace(' — ', ', ') if m else ''


def _whose(rc: str, nm: str) -> str:
    """정정 공시는 이름에서 '(자회사의 주요경영사항)'이 빠진 채 오기도 한다 — 'HDC 회생절차 개시결정'으로 읽히지
    않게(2026-12-11, 실제는 자회사) 본문 해석의 '대상: 자회사 …' 줄(dart_parser._hidden_subject)을 본다."""
    from dart_parser import get_disclosure_detail
    try:
        d = get_disclosure_detail(rc, nm) or ''
    except Exception:
        return ''
    m = re.search(r'^🏢 대상: ((?:자회사|종속회사) .+)$', d, re.M)
    return re.sub(r'\s*(?:\(주\)|㈜|주식회사)\s*', ' ', m.group(1)).strip() + ' ' if m else ''


def _render_urgent(urgent):
    """긴급 공시 — 한 종목 한 줄이 원칙이고, 사유만 다른 묶음(정리매매·우려·거래정지)은 이름을 나열한다."""
    if not urgent:
        return []
    notices, others = [], []           # (회사, 내용)
    g = {k: [] for k in ('정리매매', '상폐우려', '관리우려', '관리추가', '정지', '기간변경', '해제', '일시정지')}
    for lvl, corp, nm, rc in urgent:
        base, notes, who, amended = _name_parts(nm)
        flat, note = re.sub(r'\s+', '', base), ' '.join(notes)
        if '거래정지' in flat:
            why = _halt_reason(notes)
            if '정리매매' in note:
                g['정리매매'].append(corp + ('(재개)' if '재개' in note else ''))
            elif '정지및정지해제' in flat:
                kind = '조회공시' if '조회공시' in note else '중요 공시'
                g['일시정지'].append(f'{corp}({kind})')
            elif '기간변경' in flat:
                g['기간변경'].append((corp, why))
            else:
                g['해제' if '해제' in flat else '정지'].append((corp, why))
        elif '우려' in note and ('상장폐지' in note or '관리종목' in note or '관리종목' in flat):
            name = _risk_name(corp, notes)
            kind = ('관리추가' if re.search(r'사유\s*추가', note) else
                    '상폐우려' if '상장폐지' in note else '관리우려')
            g[kind].append(name + _risk_reason(note))
        elif flat in ('기타시장안내', '투자유의안내'):
            res = _notice_result(rc, nm)
            notices.append((corp, (res + (' (정정)' if amended else '')) if res else _title_label(nm)))
        else:
            if amended and not who and re.search(r'회생|파산|영업정지|횡령|감자', nm):
                who = _whose(rc, nm)
            text = ''
            if '가처분' in note and not re.search(r'신청|취하|기각|각하|인용|항고', note.split('가처분', 1)[1]):
                text = _notice_result(rc, nm)      # '(상장폐지결정 효력정지 가처분)' — 신청인지 결정인지 원문으로
            others.append((corp, text or _title_label(nm, who)))

    # 같은 날 거래소 안내문이 이미 말한 회사는 거래정지 쪽에서 되풀이하지 않는다
    # ('대상 제외 — …부터 거래 재개' + '거래정지 해제', '대상 결정' + '거래정지 기간 변경')
    told = {c for c, _ in notices}
    back = {c for c, t in notices if '거래 재개' in t}
    inj = {c for c, t in notices if '가처분' in t}       # 회사 공시(취하·기각)와 거래소 안내문이 같은 날 나온다
    others = [x for x in others if not (x[0] in inj and '가처분' in x[1])]
    g['기간변경'] = [x for x in g['기간변경'] if x[0] not in told]
    g['해제'] = [x for x in g['해제'] if x[0] not in back]

    lines = ['🚨 <b>긴급</b>']
    lines += [f'• {c} — {t}' for c, t in dict.fromkeys(notices)]
    for key, head, count in (('정리매매', '정리매매 개시', False), ('상폐우려', '상장폐지 우려', True),
                             ('관리우려', '관리종목 지정 우려', True), ('관리추가', '관리종목 지정사유 추가 우려', True),
                             ('정지', '매매거래정지', False), ('기간변경', '거래정지 기간 변경', False),
                             ('해제', '거래정지 해제', False), ('일시정지', '거래 일시 정지', False)):
        names = list(dict.fromkeys(''.join(x) if isinstance(x, tuple) else x for x in g[key]))
        if names:
            lines.append(f'• {head}{f" {len(names)}곳" if count else ""}: {"·".join(names[:8])}')
    lines += [f'• {c} — {t}' for c, t in dict.fromkeys(others)]
    return lines


# 지배구조·주주환원 — 공시 이름(공백 뺀 것)에 들어 있는 말 → 표시. 위에서부터 먼저 맞는 것.
# 예전엔 '최대주주변경'·'합병' 낱말만 봐서 담보계약 해제(알멕 12-15)가 '최대주주변경'으로 나갔다.
_GOV_NAMES = (
    ('최대주주변경을수반하는주식담보제공계약해제', '최대주주 지분 담보계약 해제'),
    ('최대주주변경을수반하는주식담보제공계약',     '최대주주 지분 담보계약 체결'),
    ('최대주주변경을수반하는주식양수도계약해제',   '최대주주 변경 주식양수도 계약 해제'),
    ('최대주주변경을수반하는주식양수도계약',       '최대주주 변경 주식양수도 계약 체결'),
    ('최대주주인명목회사',                       '최대주주(명목회사)의 최대주주 변경'),
    ('최대주주변경',                             '최대주주 변경'),
    ('합병등종료보고서(합병)',                    '합병 완료'),
    ('합병등종료보고서(자산양수도)',               '자산양수도 완료'),
    ('합병등종료보고서',                          '합병 등 완료'),
    ('효력발생안내',                             '합병 증권신고서 효력 발생'),
    ('증권신고서(합병)',                          '합병 증권신고서 제출'),
    ('소규모합병',                               '소규모합병'),
    ('합병결정',                                 '합병 결정'),
    ('합병',                                     '합병'),
    ('물적분할',                                 '물적분할'),
    ('인적분할',                                 '인적분할'),
    ('회사분할',                                 '회사분할 결정'),
    ('주식소각',                                 '주식소각 결정'),
)


def _gov_label(nm: str) -> str:
    """지배구조·주주환원 칸에 들어갈 공시면 '자회사 주식소각 결정' 같은 표시, 아니면 ''."""
    flat = re.sub(r'\s+', '', _strip_tag(nm))
    if '효력발생안내' in flat and '합병' not in flat:
        return ''
    for k, label in _GOV_NAMES:
        if k in flat:
            return _name_parts(nm)[2] + label
    return ''


def generate(sb=None, day: datetime.date = None) -> str:
    """저녁 공시 다이제스트 메시지 생성. 발송할 게 없으면 빈 문자열.
    day: 지난 날짜 다시 만들기(검증용) — 기본은 오늘(KST)."""
    if sb is None:
        from supabase_bridge import bridge as _bridge
        sb = _bridge._get_client()
    if not sb:
        return ''

    from dart_parser import get_disclosure_detail
    items = _fetch_rows(sb, day)
    if not items:
        return ''

    n_urg = sum(1 for i in items if i[0] == 'urgent')
    n_maj = sum(1 for i in items if i[0] == 'major')
    n_skip = sum(1 for i in items if i[0] == 'skip')
    if n_urg + n_maj == 0:
        return ''

    urgent = [i for i in items if i[0] == 'urgent']
    earn, contract, subs, gov = OrderedDict(), [], [], OrderedDict()
    misc_increase = []

    # 잠정실적은 회사마다 한 건 — 연결 > 별도 > 자회사(지주가 낸 자회사 실적). 예전엔 먼저 온 서식을 써서
    # 지주사 줄에 자회사 숫자가 들어갈 수 있었다(HD한국조선해양 10-28: 자회사·별도·연결 3건이 1분 안에)
    earn_pick = {}
    for lvl, corp, nm, rc in items:
        if lvl != 'skip' and '잠정' in nm:
            pr = 0 if '자회사' in nm else (2 if '연결' in nm else 1)
            if corp not in earn_pick or pr > earn_pick[corp][0]:
                earn_pick[corp] = (pr, rc)

    for lvl, corp, nm, rc in items:
        if lvl == 'skip':
            continue
        try:
            if '잠정' in nm:
                if earn_pick.get(corp, (0, None))[1] != rc:
                    continue
                d = get_disclosure_detail(rc, nm)
                rev, rev_yoy = _earn_metric(d, '매출')
                op, op_yoy = _earn_metric(d, '영업이익')
                if rev:
                    earn[corp] = (rev, op, op_yoy, rev_yoy, earn_pick[corp][0] == 0)
            elif ('공급계약' in nm or '수주' in nm) and '정정' not in nm and len(contract) < 20:
                d = get_disclosure_detail(rc, nm)
                contract.append((corp, _contract_amount(d), '자회사' in nm))
            elif '청약결과' in nm:
                d = get_disclosure_detail(rc, nm)
                r = _detail_line(d, '청약률')
                subs.append((corp, re.sub(r'.*청약률:\s*', '', r) if r else ''))
            elif '유상증자결정' in nm and '정정' not in nm:
                # 금액 없이 이름만 나가 규모를 알 수 없었다(하이브 10-27) — 조달금액·방식을 붙인다
                d = get_disclosure_detail(rc, nm)
                amt = _field(d, '조달금액') or _field(d, '조달')   # 종속회사 서식은 '조달: 타법인취득자금 …'
                how = _field(d, '방식')
                tail = ' · '.join(x for x in (amt, how) if x)
                who = f'{corp}(종속회사)' if '종속회사' in nm else corp
                misc_increase.append(f'{who} 유상증자' + (f' {tail}' if tail else '결정'))
            elif lvl != 'urgent' and '정정' not in nm:   # 긴급(공개매수·거래정지)은 위 칸에 이미 있다
                if label := _gov_label(nm):
                    gov.setdefault(corp, []).append(label)
        except Exception:
            log.debug(f'[다이제스트] enrich 실패: {corp} {nm}')

    now = datetime.datetime.combine(day, datetime.time()) if day else datetime.datetime.now(_KST)
    head = (f"🌆 <b>오늘의 공시 요약</b> · {now.month}월 {now.day}일({_WD[now.weekday()]})\n"
            f"════════════\n"          # 다른 텔레그램 메시지와 같은 구분선(═×12)
            f"📮 주요·긴급 <b>{n_urg + n_maj}건</b> (🚨긴급 {n_urg} · 📌주요 {n_maj})")
    blocks = [head]

    u = _render_urgent(urgent)
    if u:
        blocks.append('\n'.join(u))

    if earn:
        # 지주가 낸 자회사 실적은 그 자회사가 따로 낸 실적(같은 매출)이 있으면 뺀다
        own_revs = {v[0] for v in earn.values() if not v[4]}
        rows = sorted(((c, v) for c, v in earn.items() if not (v[4] and v[0] in own_revs)),
                      key=lambda x: -_amt_num(x[1][0]))
        lines = ['📊 <b>잠정실적</b> (매출 / 영업익 · 영업익 YoY)']
        for corp, (rev, op, op_yoy, rev_yoy, is_sub) in rows[:10]:
            name = f'{corp}(자회사)' if is_sub else corp
            if op:
                lines.append(f'• {name}: {rev} / {op}' + (f' · YoY {op_yoy}' if op_yoy else ''))
            else:   # 영업익 칸이 '-'인 공시 — 예전엔 '?'로 나갔다
                lines.append(f'• {name}: {rev} / 영업익 미기재' + (f' · 매출 YoY {rev_yoy}' if rev_yoy else ''))
        if len(rows) > 10:
            lines.append(f'• 외 {len(rows) - 10}곳')
        blocks.append('\n'.join(lines))

    if contract:
        # 계약마다 한 줄(같은 회사 다른 계약도 따로 — 예전엔 회사당 1건만 남아 코오롱글로벌 1,384억이 빠졌음).
        # 같은 회사·같은 금액은 같은 계약의 다른 서식이라 한 줄. 지주가 낸 자회사 계약(…자회사의 주요경영사항)은
        # 자회사 공시(같은 금액)가 따로 있으면 빼고, 없으면 '(자회사)'·'자회사 매출대비'로 — 지주사 줄에 자회사
        # 매출 대비 비율이 그대로 붙어 오해를 샀다(코오롱 3.63%·HL홀딩스 14.58%, 10-26·28)
        _key = lambda a: (a or '').split('(')[0].strip()
        own = {_key(a) for c, a, sub in contract if not sub and re.search(r'\d', _key(a))}
        rows, seen_c = [], set()
        for c, a, sub in contract:
            k = _key(a)
            if sub and k in own:
                continue
            if (c, k) in seen_c:
                continue
            seen_c.add((c, k))
            rows.append((f'{c}(자회사)', (a or '').replace('(매출대비', '(자회사 매출대비')) if sub else (c, a))
        rows.sort(key=lambda x: -_amt_num(x[1]))
        lines = ['🤝 <b>공급계약·수주</b>']
        for corp, a in rows[:8]:
            lines.append(f'• {corp}: {a}' if a else f'• {corp}')
        if len(rows) > 8:
            lines.append(f'• 외 {len(rows) - 8}건')
        blocks.append('\n'.join(lines))

    if subs or misc_increase:
        lines = ['💰 <b>증자·청약</b>']
        for corp, r in subs:
            over = ' (초과청약)' if re.match(r'1[0-9][0-9]', r or '') else ''
            lines.append(f'• {corp} 청약률 {r}{over}' if r else f'• {corp} 청약결과')
        for x in misc_increase:
            lines.append(f'• {x}')
        blocks.append('\n'.join(lines))

    if gov:
        lines = ['🔄 <b>지배구조·주주환원</b>']
        for corp, labels in list(gov.items())[:8]:       # 회사마다 한 줄
            lines.append(f'• {corp} {", ".join(dict.fromkeys(labels))}')
        blocks.append('\n'.join(lines))

    if n_skip:
        blocks.append(f'<i>※ 잡공시(지분보고·소유상황 등) {n_skip}건 제외 · 상세는 종목 채널</i>')

    return '\n\n'.join(blocks)


if __name__ == '__main__':
    print(generate())
