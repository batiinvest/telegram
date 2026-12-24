"""
dart_doc.py — DART 공시 원문 취득·KV 추출 코어

dart_parser.py(파사드)에서 분리한 문서 계층:
  API 조회(list/majorstock) · 원문 fetch 3단 폴백(document.xml → zip.do →
  뷰어 스크래핑+UTF-8 손상 복구) · _build_kv 테이블 파싱 · _get/_trunc
  공용 유틸 · parse_all_fields 범용 파서
  원문 크기 상한(_MAX_DOC_BYTES): 이보다 큰 문서는 받는 즉시 버리고 해석하지 않는다(상세 생략, 제목만 발송).
"""
import re
import logging
import threading
from contextlib import contextmanager
from bs4 import BeautifulSoup
from managers import global_session as _session

log = logging.getLogger(__name__)

_DART_API_BASE = 'https://opendart.fss.or.kr/api'

# 원문 크기 상한 — 압축을 푼 본문 기준. 이보다 크면 해석하지 않는다.
#   BeautifulSoup은 문서 크기의 20배 넘게 메모리를 쓴다. SK이노베이션 합병 증권신고서(본문 25MB · 표 8,026개)는
#   +561MB · 29초(11-26 실측)가 들었다. 공시봇이 이걸 통째로 해석하다 e2-micro(958MB)가 스왑에 갇혀,
#   11-25 · 26 봇 전체가 몇 시간씩 멈췄다(그동안 공시 알림 0건).
#   보통 공시는 1MB 미만이다(합병결정 주요사항보고서 0.08MB). 증권신고서 · 투자설명서 같은 수십 MB 문서만 걸린다.
_MAX_DOC_BYTES = 5 * 1024 * 1024


class _DocTooLarge(Exception):
    """원문이 _MAX_DOC_BYTES보다 크다 — 해석하지 않고, 다른 경로로 같은 문서를 다시 받지도 않는다."""


def _check_doc_size(size: int, rcept_no: str, where: str) -> None:
    if size > _MAX_DOC_BYTES:
        log.info(f'[DART 파서] 원문 {size / 1e6:.1f}MB > {_MAX_DOC_BYTES / 1e6:.1f}MB — 해석 생략({where}, {rcept_no})')
        raise _DocTooLarge(rcept_no)

# 원문 줄바꿈(<br>·</p>) 표지 — 정규식 \s·str.strip/split()에선 공백으로 취급돼 기존 매칭은 그대로,
# 공백 접기(re.sub(r'\s+', ' '))를 거친 값에선 사라짐(=예전과 동일). 살아남은 표지는 최종 렌더
# (_tidy_lines)에서 줄바꿈(목록·긴 문단) 또는 공백으로 바뀐다. 예전엔 '- 회사 소개<br>- 경영 실적'
# 같은 원문 목록이 '- 회사 소개 - 경영 실적 - 질의응답' 한 줄로 붙어 나갔음(10-05 가독성 검토).
_BR = '\x1f'
_BR_RAW = ''      # HTML 단계 임시 표지 — 공백이 아니어야 get_text(strip=True)에 안 지워짐
_BR_LIST = re.compile(r'(?:[-–·•▶○●□■※*]|\(?\d{1,2}[.)）](?!\d)|[가-하][.)]|[①-⑳]|\[[^\]]{1,15}\])\s*')


def _ws(s: str) -> str:
    '''공백 접기 — 줄바꿈 표지(_BR)는 보존(연속 표지·주변 공백은 하나로).'''
    s = re.sub(r'[^\S\x1f]+', ' ', s or '')
    return re.sub(r' ?\x1f[\s\x1f]*', _BR, s).strip()


def _br_text(t: str) -> str:
    '''셀 텍스트의 임시 표지 → 목록(하위 줄 2개+가 '-'·'1.'·'①' 등으로 시작)이거나 120자 넘는
    문단일 때만 _BR로 보존, 아니면 공백 — 짧은 값(이름·날짜·금액)은 예전과 똑같이.'''
    parts = [p for p in (re.sub(r'\s+', ' ', x).strip() for x in t.split(_BR_RAW)) if p]
    flat = ' '.join(parts)
    if len(parts) > 1 and (sum(1 for p in parts if _BR_LIST.match(p)) >= 2 or len(flat) > 120):
        return _BR.join(parts)
    return flat


def _fetch_dart_list_item(rcept_no: str) -> dict:
    """
    DART OpenAPI list.json에서 rcept_no에 해당하는 공시 항목 반환.
    flr_nm(제출인명), corp_code 등 포함.
    """
    try:
        from config import DART_API_KEY
        if not DART_API_KEY:
            return {}
        date = rcept_no[:8]
        for page in range(1, 8):
            resp = _session.get(
                f'{_DART_API_BASE}/list.json',
                params={
                    'crtfc_key': DART_API_KEY,
                    'bgn_de': date,
                    'end_de': date,
                    'page_count': 100,
                    'page_no': page,
                },
                timeout=6,
            )
            if resp.status_code != 200:
                break
            data = resp.json()
            if data.get('status') != '000':
                break
            items = data.get('list', [])
            if not items:
                break
            for item in items:
                if item.get('rcept_no') == rcept_no:
                    return item
    except Exception as e:
        log.debug(f'[DART API] list 조회 실패 ({rcept_no}): {e}')
    return {}


def _fetch_dart_reporter(rcept_no: str) -> str:
    """list.json에서 flr_nm(공시제출인명) 반환. 하위호환용."""
    return (_fetch_dart_list_item(rcept_no).get('flr_nm') or '').strip()


def _fetch_dart_majorstock(rcept_no: str) -> dict:
    """
    DART majorstock.json으로 대량보유 상세 데이터 조회.
    반환 필드: repror, stkqy, stkrt, stkrt_irds, ctr_stkrt, report_resn 등.
    """
    try:
        from config import DART_API_KEY
        if not DART_API_KEY:
            return {}
        # corp_code 먼저 획득
        list_item = _fetch_dart_list_item(rcept_no)
        corp_code = list_item.get('corp_code', '')
        if not corp_code:
            return {}
        resp = _session.get(
            f'{_DART_API_BASE}/majorstock.json',
            params={'crtfc_key': DART_API_KEY, 'corp_code': corp_code},
            timeout=8,
        )
        if resp.status_code != 200:
            return {}
        data = resp.json()
        if data.get('status') != '000':
            return {}
        for item in data.get('list', []):
            if item.get('rcept_no') == rcept_no:
                return item
    except Exception as e:
        log.debug(f'[DART API] majorstock 조회 실패 ({rcept_no}): {e}')
    return {}


_DESKTOP_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'
)


def _fetch_zip_original(rcept_no: str) -> str | None:
    """DART 웹사이트 '원본파일 다운로드'(zip.do)로 공시 원문 획득.

    document.xml API는 접수 당일 status 014(미제공)지만, 웹사이트 원본 zip은
    접수 직후에도 제공되며 인코딩이 깨끗함(실측). 브라우저 흐름 재현 필수:
    뷰어(main.do, dcmNo 추출) → 다운로드 팝업(쿠키/Referer) → zip.do.

    strict 디코딩(utf-8→cp949→euc-kr)이 성공할 때만 텍스트 반환.
    어떤 실패든 None → 호출측이 기존 뷰어 스크래핑으로 그대로 폴백.
    """
    import zipfile, io as _io
    base = 'http://dart.fss.or.kr'
    h = {'User-Agent': _DESKTOP_UA}
    try:
        viewer_url = f'{base}/dsaf001/main.do?rcpNo={rcept_no}'
        idx = _session.get(viewer_url, headers=h, timeout=8)
        if idx.status_code != 200:
            return None
        m = re.search(r'viewDoc\("(\d+)",\s*"(\d+)"',
                      idx.content.decode('utf-8', errors='replace'))
        if not m:
            return None
        rcp, dcm = m.group(1), m.group(2)

        popup_url = f'{base}/pdf/download/main.do?rcp_no={rcp}&dcm_no={dcm}'
        _session.get(popup_url, headers={**h, 'Referer': viewer_url}, timeout=8)

        zr = _session.get(
            f'{base}/pdf/download/zip.do?rcp_no={rcp}&dcm_no={dcm}',
            headers={**h, 'Referer': popup_url}, timeout=12)
        if zr.status_code != 200 or zr.content[:2] != b'PK':
            return None

        z = zipfile.ZipFile(_io.BytesIO(zr.content))
        # 본문 파일 선택: xml/html 우선, 그중 최대 크기
        names = [n for n in z.namelist()
                 if n.lower().endswith(('.xml', '.html', '.htm'))] or z.namelist()
        if not names:
            return None
        name = max(names, key=lambda n: z.getinfo(n).file_size)
        _check_doc_size(z.getinfo(name).file_size, rcept_no, 'zip.do')   # 풀기 전에 크기부터
        raw = z.read(name)
        if len(raw) < 100:
            return None
        # strict 디코딩 성공 시에만 채택 (손상 콘텐츠 반환 방지)
        for enc in ('utf-8', 'cp949', 'euc-kr'):
            try:
                text = raw.decode(enc)
                # DART 원본 XML 전용 엔티티 — 이중 이스케이프(&amp;cr;)까지. 뷰어/API 경로엔 없다.
                # 줄바꿈(&cr;)은 남긴다: 새 배치는 줄을 나누는 데 쓰고, 옛 파서에는 _fetch_html이 빈칸으로 바꿔 준다.
                return re.sub(r'&(?:amp;)?(?:lf|tab);', ' ', text).replace('&amp;cr;', '&cr;')
            except (UnicodeDecodeError, LookupError):
                continue
        return None
    except _DocTooLarge:
        raise
    except Exception as e:
        log.debug(f'[DART 파서] zip.do 원본 실패 ({rcept_no}): {e}')
        return None


# ══════════════════════════════════════════════
#  HTML 가져오기
# ══════════════════════════════════════════════

def _fix_dart_utf8(content: bytes) -> bytes:
    """
    DART 서버의 UTF-8 변환 버그 복구.
    0xEB~0xED 리드 바이트가 0x3F(?)로 손상된 3바이트 UTF-8 시퀀스를 복원.

    DART 손상 패턴:
    - 3F+cont1+cont2: 리드 바이트만 3F로 치환된 경우 (복구 가능)
    - 3F+3F: EUC-KR 2바이트를 각 바이트별로 3F로 치환 (복구 불가)

    cont1 범위별 유효 리드 바이트:
    - 0x80–0x9E: EB/EC/ED 모두 한글 가능
    - 0x9F:      EB/EC (ED→U+D7C0+ 한글 범위 초과)
    - 0xA0–0xAF: EB/EC (EA→U+A800 이하, ED→U+D800+ 모두 한글 아님)
    - 0xB0–0xBF: EA/EB/EC (ED→U+D800+ 초과)

    우선순위 결정: 자주 등장하는 글자 집합으로 리드 바이트 추정.
    """
    # 임원/기업 문서에 자주 등장하는 ED 범위 한글 (U+D000–D7A3)
    _ED_PREF = frozenset(
        '현회해화호한히협허형행항혜힘특트터탈택탄태통투티팀'
        '포표편폐평필피하학할핵험혁헌헤헬확환활효후훈휴흔희'
        '턱턴털텀텅텐텔템토톤톨톱퇴툭툴툼튀튜틱틸틈틀'
    )
    # 자주 등장하는 EB 범위 한글 (U+B000–BFFF)
    _EB_PREF = frozenset(
        '나남내너네노농누능니다달담당대더데도독동두드디'
        '라락란랄람랍랑래랙랜랭량러럭런렁렇렉렌렐렙롯롱루룹릭릴리'
        '마막만말맘맙망매맥맨맹머먹먼멀멈멥명모목몬몰몸몹못몽무묵문물뭄므미'
        '바박반발밤밥방배백밴밸버벅번벌범법별병보복본볼봄봇봉부북분불뷰브비빅빈빌빔빗빙'
    )

    def _best_lead(cont1: int, cont2: int) -> int | None:
        """cont1/cont2로 최적 리드 바이트 결정."""
        # 후보 리드 바이트 결정
        if cont1 >= 0xB0:
            candidates = (0xEA, 0xEB, 0xEC)
        elif cont1 >= 0x9F:
            candidates = (0xEB, 0xEC)
        else:  # 0x80–0x9E
            candidates = (0xEB, 0xEC, 0xED)

        valids = []
        for lead in candidates:
            try:
                ch = bytes([lead, cont1, cont2]).decode('utf-8')
                if '가' <= ch <= '힣':
                    valids.append((lead, ch))
            except (UnicodeDecodeError, ValueError):
                pass

        if not valids:
            return None
        if len(valids) == 1:
            return valids[0][0]

        # 복수 후보: 선호 집합 → EC 기본 순으로 우선순위
        for lead, ch in valids:
            if lead == 0xED and ch in _ED_PREF:
                return 0xED
        for lead, ch in valids:
            if lead == 0xEB and ch in _EB_PREF:
                return 0xEB
        # 기본: EC (가장 넓은 한글 커버, DART 원래 버그 대상)
        for lead, _ in valids:
            if lead == 0xEC:
                return 0xEC
        return valids[0][0]

    buf = bytearray()
    i   = 0
    n   = len(content)
    while i < n:
        b = content[i]
        if (b == 0x3F
                and i + 2 < n
                and 0x80 <= content[i+1] <= 0xBF
                and 0x80 <= content[i+2] <= 0xBF):
            lead = _best_lead(content[i+1], content[i+2])
            if lead is not None:
                buf.extend(bytes([lead, content[i+1], content[i+2]]))
                i += 3
            else:
                buf.append(b)
                i += 1
        else:
            buf.append(b)
            i += 1
    return bytes(buf)


def _detect_encoding(content: bytes, headers: dict) -> str:
    """
    인코딩 감지 우선순위:
    1. XML 선언
    2. HTML meta charset
    3. Content-Type 응답 헤더
    4. 기본 euc-kr
    """
    if content[:6] in (b'<?xml ', b'<?XML '):
        m = re.search(rb'encoding=["\']([^"\']+)["\']', content[:300])
        if m:
            return m.group(1).decode('ascii', errors='ignore').lower()

    sample = content[:4096].lower()
    if b'charset=utf-8' in sample or b'charset="utf-8"' in sample:
        return 'utf-8'
    if b'charset=euc-kr' in sample or b'charset="euc-kr"' in sample:
        return 'euc-kr'

    ct = headers.get('Content-Type', '')
    if 'charset=' in ct.lower():
        enc = ct.lower().split('charset=')[-1].strip().split(';')[0].strip().rstrip('"\'')
        if enc:
            return enc

    return 'euc-kr'


# 공시 한 건을 처리하는 동안 같은 원문을 여러 곳이 쓴다(감사의견·옛 글·새 배치·실적 추이·서프라이즈).
# one_disclosure() 안에서는 한 번만 받아 돌려 쓰고, 나오면 바로 놓는다 — 서버 메모리가 1GB뿐이라 쌓아 두지 않는다.
# 스레드마다 따로라 저녁 다이제스트(스케줄러 스레드)와 섞이지 않는다.
_keep = threading.local()


@contextmanager
def one_disclosure():
    _keep.docs = {}
    try:
        yield
    finally:
        _keep.docs = None


def _fetch_html(rcept_no: str) -> str | None:
    """공시 본문 HTML — 옛 파서·감사의견·실적 추이용. 줄바꿈 표시(&cr;)는 빈칸으로 바꿔 준다."""
    html = fetch_original(rcept_no)
    return html.replace('&cr;', ' ') if html else html


def fetch_original(rcept_no: str) -> str | None:
    """공시 본문 원문 그대로(줄바꿈 표시 포함) — 새 배치용.
    one_disclosure() 안에서 이미 받은 공시면 그대로 돌려준다(못 받은 것도 되풀이하지 않는다)."""
    docs = getattr(_keep, 'docs', None)
    if docs is None:
        return _download_html(rcept_no)
    if rcept_no not in docs:
        docs.clear()
        docs[rcept_no] = _download_html(rcept_no)
    return docs[rcept_no]


_RESULT_SPAN = re.compile(r'당기\s*실적\D{0,60}?(\d{4})-(\d{2})-\d{2}\D{0,40}?(\d{4})-(\d{2})-\d{2}')


def result_months(html: str) -> int | None:
    """잠정실적 공시의 '당기실적' 칸이 몇 달 치인지(분기 3, 한 달 실적 1). 못 읽으면 None."""
    m = _RESULT_SPAN.search(re.sub(r'<[^>]+>|&nbsp;|\s+', ' ', html or ''))
    if not m:
        return None
    y1, m1, y2, m2 = map(int, m.groups())
    return (y2 - y1) * 12 + m2 - m1 + 1


def _download_html(rcept_no: str) -> str | None:
    """
    DART 공시 본문 HTML 가져오기.
    방에 보낼 글(one_disclosure 안)은 1.5순위부터 받는다 — API 원문은 줄바꿈이 지워져 '따른1주당'처럼 글이 붙고,
    그날 공시도 저녁이면 API가 준다(2026-12-24 22:34 실측). 저녁 요약·재무 수집은 홈페이지 부담을 줄이려고 API부터.
    1순위: DART OpenAPI document.xml (zip) — 인코딩 손상 없음.
           단, 접수 직후에는 status 014(파일 미존재)일 수 있다.
    1.5순위: DART 웹사이트 원본파일 다운로드(zip.do) — 접수 직후에도 제공,
           인코딩 깨끗(실측: viewer.do가 깨뜨린 문서도 zip.do는 손상 0).
           strict 디코딩 성공 시에만 반환 → 실패 시 기존 2순위로 그대로 폴백.
    2순위: 웹 뷰어 스크래핑 + _fix_dart_utf8 복구 (특정 XML 문서 인코딩 손상 가능)
    """
    site_first = getattr(_keep, 'docs', None) is not None
    if site_first:
        try:
            if zip_text := _fetch_zip_original(rcept_no):
                return zip_text
        except _DocTooLarge:
            return None

    # ── 1순위: DART document.xml API ────────────────────────────────────────
    try:
        from config import DART_API_KEY
        if DART_API_KEY:
            import zipfile, io as _io
            api_resp = _session.get(
                f'{_DART_API_BASE}/document.xml',
                params={'crtfc_key': DART_API_KEY, 'rcept_no': rcept_no},
                timeout=12,
            )
            if api_resp.status_code == 200:
                try:
                    z = zipfile.ZipFile(_io.BytesIO(api_resp.content))
                    first = z.infolist()[0]
                    _check_doc_size(first.file_size, rcept_no, 'document.xml')   # 풀기 전에 크기부터
                    xml_bytes = z.read(first)
                    decoded = xml_bytes.decode('utf-8', errors='replace')
                    log.debug(f'[DART 파서] document.xml API 사용 ({rcept_no})')
                    return decoded
                except _DocTooLarge:
                    raise
                except Exception as e:
                    log.debug(f'[DART 파서] document.xml zip 실패 ({rcept_no}): {e}')
    except _DocTooLarge:
        return None
    except Exception as e:
        log.debug(f'[DART 파서] document.xml API 접근 실패: {e}')

    # ── 1.5순위: 웹사이트 원본파일 다운로드 (당일 공시 대응) ────────────────
    try:
        zip_text = None if site_first else _fetch_zip_original(rcept_no)      # 앞에서 이미 해 봤다
    except _DocTooLarge:
        return None
    if zip_text:
        log.debug(f'[DART 파서] zip.do 원본파일 사용 ({rcept_no})')
        return zip_text

    # ── 2순위: 웹 뷰어 스크래핑 ─────────────────────────────────────────────
    headers = {'User-Agent': _DESKTOP_UA}
    base    = 'http://dart.fss.or.kr'
    try:
        idx_url = f'{base}/dsaf001/main.do?rcpNo={rcept_no}'
        idx = _session.get(idx_url, headers=headers, timeout=8)
        if idx.status_code != 200:
            log.warning(f'[DART 파서] 목차 fetch 실패 (status {idx.status_code}): {idx_url}')
            return None

        m = re.search(r'viewDoc\("(\d+)",\s*"(\d+)"', idx.content.decode('utf-8', errors='replace'))
        if not m:
            log.debug(f'[DART 파서] viewDoc 패턴 없음 ({rcept_no})')
            return None

        rcp_no_found = m.group(1)
        dcm_no       = m.group(2)

        doc_url = (f'{base}/report/viewer.do'
                   f'?rcpNo={rcp_no_found}&dcmNo={dcm_no}'
                   f'&eleId=0&offset=0&length=0&dtd=HTML')
        doc = _session.get(doc_url, headers=headers, timeout=8)
        if doc.status_code != 200:
            log.warning(f'[DART 파서] 본문 fetch 실패 (status {doc.status_code}): {doc_url}')
            return None

        raw = doc.content
        if len(raw) > _MAX_DOC_BYTES:
            log.info(f'[DART 파서] 원문 {len(raw) / 1e6:.1f}MB > {_MAX_DOC_BYTES / 1e6:.1f}MB — 해석 생략(viewer, {rcept_no})')
            return None
        enc = _detect_encoding(raw, doc.headers)
        is_xml_utf8 = (enc.lower().replace('-', '').replace('_', '') == 'utf8'
                       and raw[:6] in (b'<?xml ', b'<?XML '))

        if is_xml_utf8:
            # DART XML 문서: "encoding=utf-8" 선언이지만 0xEC/0xED 리드 바이트가
            # 0x3F(?)로 손상되어 있음 → _fix_dart_utf8 복구 후 errors='replace' 디코딩.
            # CP949 시도는 오히려 한자가 섞인 잘못된 결과를 내므로 사용 안 함.
            fixed = _fix_dart_utf8(raw)
            log.debug(f'[DART 파서] XML/utf-8 모드 ({rcept_no})')
            return fixed.decode('utf-8', errors='replace')

        # HTML 또는 non-utf8 문서: HTTP Content-Type 기준 인코딩 우선 시도
        candidates = [enc, 'cp949', 'euc-kr']
        for try_enc in candidates:
            try:
                return raw.decode(try_enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return raw.decode('utf-8', errors='replace')

    except Exception as e:
        log.warning(f'[DART 파서] HTML 요청 실패 ({rcept_no}): {e}')
    return None


# ══════════════════════════════════════════════
#  KV 추출
# ══════════════════════════════════════════════

def _build_kv(html: str, br: bool = False) -> dict:
    """
    테이블 모든 행에서 key→value 매핑 추출.
    - 2셀: (key, val)
    - 3셀: (key, val, unit) — unit이 짧으면 val에 합침
    - 4셀: (key1, val1, key2, val2)
    - 5셀+: 짝수 쌍으로 처리
    기재정정 공시의 경우 '정정전'/'정정후' 접두 키도 그대로 저장.
    """
    import warnings
    try:
        from bs4 import XMLParsedAsHTMLWarning
        warnings.filterwarnings('ignore', category=XMLParsedAsHTMLWarning)
    except ImportError:
        pass

    # DART XML 엔티티 정규화 (&cr; = 줄바꿈, &nbsp; 등)
    html = (html
            .replace('&cr;',   ' ')
            .replace('&CR;',   ' ')
            .replace('&nbsp;', ' ')
            .replace('\xa0',   ' '))
    if br:   # 원문 줄바꿈 보존(get_disclosure_detail 전용) — 값 셀의 목록·문단 구분
        html = re.sub(r'(?i)<br\b[^>]*>|</p\s*>', lambda m: m.group(0) + _BR_RAW, html)

    soup = BeautifulSoup(html, 'html.parser')
    kv: dict = {}
    # 영문 키(TD ENG 속성) → 같은 칸의 한글 이름. 전용 파서는 영문 키로 찾고, 범용 파서는
    # 이걸로 한글 이름을 쓴다 — 'Type of asset: 1'처럼 영어로 발송되던 것(2026-10 주요사항보고서)
    ko_labels: dict = {}

    def _cell_text(cell) -> str:
        """셀 텍스트 추출 + 잔여 XML 엔티티 정리."""
        t = cell.get_text(' ', strip=True)
        t = re.sub(r'&[a-zA-Z]{1,8};', ' ', t)
        if _BR_RAW in t:
            return _br_text(t)
        return re.sub(r'\s+', ' ', t).strip()

    def _fmt_aunit(aunit_val: str) -> str:
        """AUNITVALUE 포맷: YYYYMMDD→날짜, 순수숫자→천단위 구분."""
        v = (aunit_val or '').strip()
        if not v or v in ('-', '0', ''):
            return ''
        if re.match(r'^\d{8}$', v):          # 날짜
            return f'{v[:4]}-{v[4:6]}-{v[6:]}'
        if re.match(r'^-?\d{5,}$', v):       # 큰 숫자
            try:
                return f'{int(v):,}'
            except ValueError:
                pass
        return v

    # 기재정정 공시에서 [항목 | 정정전 | 정정후] 3컬럼 테이블 헤더를 만나면 True — 그 표를 벗어나면
    # 해제(예전엔 끝까지 유지돼 본문의 [구분|내용|이유] 3열 표까지 정정전_/정정후_로 저장 →
    # 대구백화점 소집결의 정정에 없던 '🔧 추가: 사업목적 27건 → 신규사업 계획에 따른…' 오표시)
    _in_amendment_cols = False
    _amend_table = None

    _fss_tbls = set()
    for row in soup.find_all('tr'):
        tds = row.find_all(['td', 'th'])
        if br:
            _tb = row.find_parent('table')
            if id(_tb) in _fss_tbls:
                continue
            _h = re.sub(r'\s+', '', ''.join(c.get_text() for c in tds))
            if '정정요구' in _h and '정정전' in _h and '정정후' in _h and len(_h) < 40:
                _fss_tbls.add(id(_tb))
                continue
        tus = row.find_all('tu')   # DART XML 전용 값 태그

        tes = row.find_all('te')   # DART XML 숫자/텍스트 입력 태그

        _SKIP = {'-', '없음', 'N/A', '해당없음', '해당 없음', '해당없음(√)'}

        if tus or tes:
            if not tds:
                # ── TE-only 행: TD 없는 데이터 행 (배정대상 테이블 등) ──
                # ACODE="PART" 배정대상자, ACODE="ALL_CNT" 배정주식수 처리
                row_acodes = {}
                for te in tes:
                    acode = (te.get('acode') or te.get('ACODE') or '').strip().upper()
                    val   = _cell_text(te)
                    if acode and val and val not in _SKIP:
                        row_acodes[acode] = val
                if 'PART' in row_acodes:
                    i = 0
                    while f'_allottee_{i}' in kv:
                        i += 1
                    kv[f'_allottee_{i}'] = row_acodes['PART']
                    if 'ALL_CNT' in row_acodes:
                        kv[f'_allot_cnt_{i}'] = row_acodes['ALL_CNT']
            else:
                # ── DART XML 방식: <TD ENG="..."> + <TU AUNITVALUE="..."> / <TE ACODE="..."> ──
                for td in tds:
                    eng   = (td.get('eng') or td.get('ENG') or '').strip()
                    label = eng if eng else _cell_text(td)
                    if not label:
                        continue
                    if eng and (ko := _cell_text(td)) and ko != eng:
                        ko_labels[eng] = ko

                    # 1순위: TU (날짜·선택값, AUNITVALUE)
                    val = ''
                    for tu in tus:
                        av  = (tu.get('aunitvalue') or tu.get('AUNITVALUE') or '').strip()
                        val = _fmt_aunit(av) if av else _cell_text(tu)
                        if val and val not in _SKIP:
                            break
                        val = ''

                    # 2순위: TE (숫자·텍스트 입력값)
                    if not val:
                        for te in tes:
                            val = _cell_text(te)
                            if val and val not in _SKIP:
                                break
                            val = ''

                    if val:
                        kv[label] = val
        else:
            # ── 기존 방식: <TD> 전용 행 ──
            cells = [_cell_text(c) for c in tds]
            cells = [c for c in cells if c]
            n = len(cells)
            if _in_amendment_cols and row.find_parent('table') is not _amend_table:
                _in_amendment_cols = False
            if n == 2:
                if cells[0] and cells[1]:
                    kv[cells[0]] = cells[1]
            elif n == 3:
                # [항목 | 정정전 | 정정후] 헤더 감지
                if '정정전' in cells and '정정후' in cells:
                    _in_amendment_cols = True
                    _amend_table = row.find_parent('table')
                elif _in_amendment_cols and cells[0] and (cells[1] or cells[2]):
                    # 정정전/후 데이터 행: 정정전_필드명 / 정정후_필드명 키로 저장
                    field = cells[0]
                    before = cells[1] if len(cells) > 1 else ''
                    after  = cells[2] if len(cells) > 2 else ''
                    if before:
                        kv[f'정정전_{field}'] = before
                    if after:
                        kv[f'정정후_{field}'] = after
                elif cells[0] and cells[1]:
                    if len(cells[2]) <= 6:
                        kv[cells[0]] = (cells[1] + ' ' + cells[2]).strip()
                    else:
                        kv[cells[0]] = cells[1]
                        if cells[1] and cells[2]:
                            kv[cells[1]] = cells[2]
            elif n == 4:
                if cells[0] and cells[1]:
                    kv[cells[0]] = cells[1]
                if cells[2] and cells[3]:
                    kv[cells[2]] = cells[3]
            elif n >= 5:
                for i in range(0, n - 1, 2):
                    if cells[i] and cells[i + 1]:
                        kv[cells[i]] = cells[i + 1]

    if br:   # 키엔 줄바꿈 불필요 — _get 부분일치('계약 금액')가 예전처럼 맞도록 공백으로
        kv = {(k.replace(_BR, ' ') if isinstance(k, str) else k): v for k, v in kv.items()}
    kv = _KvDict(kv)
    kv.ko_labels = ko_labels
    return kv


class _KvDict(dict):
    """_build_kv 결과 — 영문 키의 한글 이름표(ko_labels)를 항목이 아닌 속성으로 든다.
    kv 전체를 훑는 파서가 많아(값을 문자열로 가정) 딕셔너리를 항목으로 넣으면 깨진다
    (parse_stock_option이 TypeError로 범용 파서로 새던 것)."""
    ko_labels: dict = {}


# ' - ' 구분 없이 하위 항목명이 이어 붙은 정정 키용 — 거래소 공급계약 서식의 계약내역 하위 항목
# (에이직랜드 2026-10-13: '정정후_2. 계약내역 확정 계약금액 계약금액 총액(원) 매출액 대비(%)')
_SUB_LABELS = re.compile(r'확정\s*계약금액(?:\(원\))?|조건부\s*계약금액(?:\(원\))?|계약금액\s*총액(?:\(원\))?'
                         r'|최근\s*매출액(?:\(원\))?|매출액\s*대비(?:\(%\))?')
# 공백으로만 이어진 값 조각 — 숫자·날짜·'-'만 나눈다(서술형 값은 공백이 의미라 나누면 안 된다)
_VAL_TOKEN = re.compile(r'-|\d[\d,]*(?:\.\d+)?|\d{4}[-.]\d{2}[-.]\d{2}')


def _expand_sub_label(lab: str) -> list:
    '''괄호 여럿이 하위 칸인 항목('담보제공기간 (시작일) (종료일)') → 칸마다 하나씩.
    한 이름에 값이 둘이라 개수가 안 맞아 통째로 금액 하나만 나가던 것(서진시스템 2026-10-12).'''
    m = re.match(r'^(.*?)\s*((?:\([^()]+\)\s*){2,})$', lab)
    if not m:
        return [lab]
    return [f'{m.group(1).strip()} {x}'.strip() for x in re.findall(r'\(([^()]+)\)', m.group(2))]


def _sub_split(k: str):
    '''정정 접두 키 → (머리, [하위 항목]). ' - '로 나뉘면 그대로, 아니면 알려진 하위 항목명으로.'''
    body = k[4:]
    subs = [x.strip() for x in body.split(' - ')]
    if len(subs) >= 3:
        return subs[0], [x for s in subs[1:] for x in _expand_sub_label(s)]
    labs = list(_SUB_LABELS.finditer(body))
    if len(labs) >= 2:
        return body[:labs[0].start()].strip(), [m.group(0) for m in labs]
    return body.strip(), []


def _sub_parts(k: str, v: str):
    '''정정 접두 키가 하위 항목 여럿('정정후_… - 시작일 - 종료일 - 체결일')이고 값이 원문 줄마다
    하나면 [(하위 항목, 값)] — 줄 머리 대시('-2026-09-30')는 뗌. 해당 없으면 None.

    값이 줄 표지 없이 공백으로만 이어진 표('13,450,153,298 13,450,153,298 14.3')도 조각이
    전부 숫자·날짜일 때 나눈다 — 통째로 쓰면 공급계약 금액 둘이 붙어 '134501532981조
    3,450억원'으로 발송됐다(2026-10 에이직랜드·에이치브이엠·스피어).'''
    if not k.startswith(('정정전', '정정후')) or not v:
        return None
    _, labs = _sub_split(k)
    if _BR in v:
        vals = [re.sub(r'^-\s*(?=\d{4}[.-]|[가-힣(])|^-\s+(?=\d)', '', x.strip()) for x in v.split(_BR)]
    else:
        vals = v.split()
        if not all(_VAL_TOKEN.fullmatch(t) for t in vals):
            return None
    if len(labs) < 2 or len(vals) != len(labs):
        return None
    return list(zip(labs, vals))


def _get(kv: dict, *keys: str) -> str | None:
    """키 후보들 중 첫 번째로 부분일치하는 값 반환.
    기재정정 공시에서는 '정정후' 키를 우선 반환."""
    for key in keys:
        for k, v in kv.items():
            if key in k and '정정후' in k:
                clean = _ws(v)
                if sp := _sub_parts(k, clean):
                    clean = next((x for lab, x in sp if key in lab), clean)
                if clean and clean not in ('-', '—', '없음', 'N/A'):
                    return clean
        for k, v in kv.items():
            if key in k and '정정전' not in k:
                clean = _ws(v)
                if sp := _sub_parts(k, clean):
                    clean = next((x for lab, x in sp if key in lab), clean)
                if clean and clean not in ('-', '—', '없음', 'N/A'):
                    return clean
    return None


def _trunc(text: str, limit: int = 80) -> str:
    return text[:limit] + '…' if len(text) > limit else text


def _trunc_clean(text: str, limit: int) -> str:
    """limit 초과 시 마지막 공백 경계에서 끊어 '…' 추가 (숫자·괄호 중간 절단 방지)."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    idx = max(cut.rfind(' '), cut.rfind(_BR))
    if idx > limit * 0.5:
        cut = cut[:idx]
    return cut.rstrip(' ,(' + _BR) + '…'


# ══════════════════════════════════════════════
#  범용 파서 — 전체 필드 추출
# ══════════════════════════════════════════════

# 출력 제외할 키 패턴 (서명·연락처·절차성 정보 등 노이즈)
_SKIP_KEY_PATTERNS = [
    '날인', '서명', '인(印)', '확인자', '위임장',
    '본점소재지', '법인등록번호', '사업자등록번호',
    '전화번호', '팩스번호', '홈페이지', 'E-mail',
    '작성책임자', '공시담당자', '담당부서', '대표이사',
    '주민등록번호', '주소',
    # 투자정보 가치 없는 절차성 항목 (2026-07-17 가독성 감사)
    '참석여부', '참석(명)', '불참', '공정거래위원회', '공시유보', '유보사유', '대규모법인여부',
    # 기재정정 헤더 필드 — parse_amendment가 📄/📋로 이미 표시 (sub 출력 중복 방지)
    '정정관련', '정정사유', '정정일자',
    # 서식 머리말 — '금융위원회 / 한국거래소 귀중', '회 사 명 :', '(직 책) 상 무: (성 명) …'
    '귀중', '귀하', '회사명:', '(직책)', '(성명)',
    # 금감원 서식 정정표 머리 — 🔄 정정 헤더(📄 대상 서류·최초 제출일)가 이미 표시
    '정정대상', '최초제출일',
]

# 출력 제외할 값
_SKIP_VALUES = frozenset([
    '-', '—', '없음', 'N/A', '해당없음', '해당 없음', '없 음',
    'n/a', '해당사항없음', '해당사항 없음', '미정', '추후 결정', '추후결정',
    '□', '■', '○', '●', '해당없음(√)', '√', '', ' ',
])

# 값 최대 길이 (Telegram 메시지 길이 고려)
_MAX_VAL_LEN = 250

# 텔레그램 메시지 전체 최대 필드 수
_MAX_FIELDS = 20

# 값 끝 단위 라벨 — '차입금액(원)', '발행예정주식수(주)' 등 컬럼 헤더 판정용
_UNIT_PAREN = re.compile(r'\((원|주|%|명|건|회|백만원|천원|억원)\)$')

# 컬럼 헤더 어휘 — 모든 토큰이 이 어휘로만 구성된 값은 헤더로 판정
_HEADERISH = ('사업연도', '차입전', '차입후', '병합전', '병합후', '감자전', '감자후',
              '변경전', '변경후', '조정전', '조정후', '취득전', '취득후',
              '시작일', '종료일', '구분', '증감금액', '증감비율',
              '흑자적자전환여부', '당해', '직전', '발행일')


def _is_header_val(v: str) -> bool:
    """값이 데이터가 아니라 표의 컬럼 헤더로 보이는지 판정.

    다열 표에서 [헤더행|헤더행], [값|값] 쌍이 KV로 밀려 들어오면
    '1. 단기차입내역: 차입금액(원)', '결산기간: 당해사업연도 직전사업연도' 같은
    무의미 라인이 생긴다 — 숫자가 전혀 없는 짧은 라벨성 값만 보수적으로 거른다.
    """
    if len(v) > 30 or re.search(r'\d', v):
        return False
    if _UNIT_PAREN.search(v):
        return True
    if v.endswith('여부'):    # 값이 '~여부'면 헤더 ('미해당'/'예' 등이 실제 값)
        return True
    toks = [t for t in v.split() if t not in ('-', '–', '—')]   # 빈칸 대시 무시
    return bool(toks) and all(any(h in t for h in _HEADERISH) for t in toks)


# 다열 표의 컬럼 라벨이 값 자리로 밀려든 행('행사가격: 행사기간', '인수인: 증권의종류',
# '성명: 최대주주와의 관계') 판정용 라벨 어미
_LABEL_SUFFIX = ('일자', '개시일', '종료일', '납입일', '기준일', '시작일', '공고일', '예정일',
                 '기일', '금액', '총액', '가액', '가격', '수량', '주식수', '증권수', '총수', '건수',
                 '비율', '비중', '방법', '목적', '종류', '기간', '조건', '현황', '구분', '관계', '비고',
                 '대표자', '법인명', '회사명', '성명', '종목명', '명칭', '내용', '범위', '소재지',
                 '이자율', '수익률', '단가', '대가', '회차', '기타', '소유수', '보증료', '분담금',
                 '기관', '항목', '정정후', '정정전', '경력', '사유', '여부')


def _is_label_val(v: str) -> bool:
    """값이 실데이터가 아니라 컬럼 라벨인지 — 숫자 없고 20자 이하이며, 순번 표지('가. ')를
    뗀 뒤 라벨형 어미로 끝날 때만('공모'·'계열회사'·'장내매수' 같은 실값은 통과)."""
    if len(v) > 20 or re.search(r'\d', v):
        return False
    c = re.sub(r'\s+', '', re.sub(r'^(?:[가나다라마바사아자차카타파하][.)]|\(?[ivx]+\))\s*', '', v))
    return c.endswith(_LABEL_SUFFIX)


def _doc_unit(kv: dict):
    """공정거래법 기업집단 공시('기업집단명' 키)의 금액 단위 — 문서 내 '단위 : 백만원' 등이
    한 종류일 때만(표마다 단위가 다른 문서는 오표기 위험이라 None)."""
    if not any('기업집단명' in k for k in kv):
        return None
    txt = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', kv.get('_html', '')))
    units = {u + '원' for u in re.findall(r'단위\s*[:：]\s*(백만|억|천)\s*원', txt)}   # '(단위 : 백만 원)'
    return units.pop() if len(units) == 1 else None


_UNIT_MUL = {'백만원': 1_000_000, '억원': 100_000_000, '천원': 1_000}


def _unit_amount(num: str, unit: str) -> str:
    """문서 단위 숫자 → 원 환산 표기: '24,273' + 백만원 → '243억원', 1조 넘으면 '6조 2,650억원'."""
    n = int(num.replace(',', '')) * _UNIT_MUL[unit]
    if n < 100_000_000:
        return f'{n:,}원'
    jo, eok = divmod(round(n / 100_000_000), 10_000)
    return f'{jo}조 {eok:,}억원' if jo else f'{eok:,}억원'


def _with_unit(num: str, unit: str) -> str:
    """'24,273' + 백만원 → '24,273백만원 (243억원)'."""
    return f'{num}{unit} ({_unit_amount(num, unit)})'


def parse_all_fields(kv: dict) -> list:
    """
    범용 파서: DART HTML 테이블에서 추출한 전체 KV를 정리해 반환.

    - 노이즈 키/값 제거 (서명, 연락처, 빈값 등)
    - 중복 값 제거
    - 너무 긴 값 truncate
    - 최대 _MAX_FIELDS 개 출력 (Telegram 길이 제한 고려)
    """
    lines = []
    seen_vals: set = set()
    # 정규화 키 집합 — "값이 다른 행의 키와 동일" = 컬럼 헤더 짝밀림 판정용
    key_set = {re.sub(r'\s+', ' ', k).strip() for k in kv if not k.startswith('_')}
    unit = _doc_unit(kv)
    ko = getattr(kv, 'ko_labels', None) or {}

    for k, v in kv.items():
        # 내부 키(_html·_rcept_no 등) 노출 방지
        if k.startswith('_'):
            continue
        k = re.sub(r'\s+', ' ', ko.get(k, k)).strip()   # 영문 키는 원문 한글 이름으로
        v = _ws(v)
        # 선택형 칸의 코드값('자산구분: 1', '사채발행방법: 2', '회사와의 관계: 4') — 뜻을 알 수 없어 뺀다
        if re.fullmatch(r'\d', v) and re.search(r'구분|종류|방법|관계|Type|type', k):
            continue

        # 빈 값 / 의미없는 값 / 대시뿐인 값('- -') 제외
        if not v or v in _SKIP_VALUES or re.fullmatch(r'[\s\-—–~.]+', v):
            continue
        # 키가 너무 짧거나 없으면 제외
        if not k or len(k) < 2:
            continue
        # 노이즈 키 제외 (공백 변형 '참석 여부' 대응 — 공백 제거 후 매칭)
        k_flat = re.sub(r'\s+', '', k)
        if any(p in k_flat for p in _SKIP_KEY_PATTERNS):
            continue
        # 기재정정 원시 키 제외 — 변경 비교는 parse_amendment(🔧)가 담당,
        # 원시 쌍은 짝이 어긋난 채 노출되므로 범용 출력에서 제거
        if k.startswith(('정정전', '정정후')):
            continue
        # 표 짝밀림 행 제외 ①: 숫자·날짜 데이터가 키 자리로 밀린 경우
        # ('65,000,000,000: 85,000,000,000', '2026-01-01: 2025-07-01' 등)
        if re.match(r'^[\d,.\s\-/%()~:]+$', k):
            continue
        # 표 짝밀림 행 제외 ②: 값이 컬럼 헤더인 경우 ('결산기간: 당해사업연도 직전사업연도')
        if _is_header_val(v) or _is_label_val(v):
            continue
        # 표 짝밀림 행 제외 ③: 순한글 라벨값이 다른 행의 키와 동일
        # ('6. 합병상대회사: 회사명' — 실데이터는 '회사명: …' 행에 별도 존재)
        # ※ 순한글 한정: 영문 회사명 등 실데이터가 짝밀림으로 키에도 들어간 경우
        #    실데이터 행까지 지우는 오삭제 방지
        if len(v) <= 20 and v in key_set and re.fullmatch(r'[가-힣\s()·ㆍ]+', v):
            continue
        # 종속회사 서식 조각 ('(회사명): 의 주요경영사항 신고')
        if re.match(r'^의\s*주요경영사항', v):
            continue
        # 키와 값이 동일한 경우 (헤더가 KV로 잘못 추출된 경우)
        if k == v:
            continue
        # 중복 값 제외 (짧은 값이 여러 키로 반복되는 경우)
        v_norm = v.lower().strip()
        if v_norm in seen_vals and len(v) < 15:
            continue
        seen_vals.add(v_norm)

        # 기업집단 공시 금액 — 단위 없는 숫자('양도가액: 14,135')에 문서 단위·억 환산 부기.
        # 값 안에 항목명이 붙은 경우('가. 출자금액 24,273')와 한도·출자액·총액도 — 단위 없이
        # '출자금액 24,273'(=243억원)으로 나가던 것(한솔아이원스·한화솔루션 2026-10)
        if unit:
            m_v = re.fullmatch(r'(.*?(?:금액|가액|한도|출자액|총액|잔액))\s*:?\s*([\d,]+)', v)
            if re.search(r'금액|가액|한도|출자액|총액|잔액', k) and re.fullmatch(r'[\d,]+', v):
                v = _with_unit(v, unit)
            elif m_v:
                v = f'{m_v.group(1)} {_with_unit(m_v.group(2), unit)}'

        # 너무 긴 값 — 문장경계 절단(숫자·괄호 중간 절단 방지)
        if len(v) > _MAX_VAL_LEN:
            v = _trunc_clean(v, _MAX_VAL_LEN)

        # 끝 콜론은 출력에서만 뗀다('모집 또는 매출총액 :: …') — 필터('회사명:' 등)는 원래 키로 본다
        lines.append(f'{k.rstrip(" :：")}: {v}')

        if len(lines) >= _MAX_FIELDS:
            break

    return lines
