"""
dart_parser.py — DART 공시 원문 구조화 파서 (공개 인터페이스·파사드)

공시 HTML에서 핵심 필드를 추출하여 텔레그램 메시지용 텍스트로 반환.
파싱 실패 / HTML 없으면 빈 문자열 반환 (graceful fallback).

[구조 — 2026-07-17 3분할]
  dart_doc.py      원문 취득(document.xml→zip.do→뷰어) · _build_kv · 공용 유틸
  dart_parsers.py  카테고리별 파서 30여 종 + _PARSER_MAP 등록제
  dart_form.py     원문 표·문단을 항목으로 읽기 → dart_layout.py  유형별 배치(방에 보내는 글)
  dart_parser.py   get_disclosure_body · get_disclosure_detail · get_audit_opinion · PARSER_STATS
                   (+기존 임포트 하위호환 재수출)
"""
import re
import logging
from collections import Counter

import dart_layout
from dart_doc import (          # 사용 + 하위호환 재수출
    _fetch_html, fetch_original, _build_kv, parse_all_fields,
    _fetch_dart_list_item, _fetch_dart_reporter, _fetch_dart_majorstock,
    _get, _trunc, _trunc_clean,
)
from dart_parsers import *      # parse_* 전 파서 재수출 (하위호환)
from dart_parsers import _PARSER_MAP, _SKIP_DETAIL_TYPES, parse_amendment
from dart_parse_helpers import _tidy_lines, strip_item_emoji  # noqa: F401 (main 발송 조립용 재수출)

log = logging.getLogger(__name__)


# 파서 적중률 통계 — get_disclosure_detail이 증가, 공시봇 일일요약이 읽고 clear.
# 키: 카테고리 파서명 / 'amendment' / 'fallback' / 'empty' / 'no_html' / 'skip_type' / 'error'
PARSER_STATS: Counter = Counter()


_AUDIT_OPINION_PAT = re.compile(
    r'(?:감사의견|검토의견)[^가-힣]{0,20}(의견\s*거절|부적정|비적정|한정|적정)')


def get_audit_opinion(rcept_no: str) -> str | None:
    """감사·검토보고서 제출 공시에서 감사의견(+부가 위험 항목) 추출.

    제목엔 의견이 드러나지 않아('감사보고서제출') 비적정 여부는 원문에서만
    판별 가능 — 공시봇이 skip 등급을 urgent로 승격할 때 사용.
    의견이 적정이라도 실질심사·관리종목 사유가 되는 부가 항목(계속기업
    존속불확실성 해당, 횡령ㆍ배임 기재, 내부회계 비적정)이 있으면
    '적정(사유)' 형태로 반환 → 호출측 '적정' 비교에서 승격됨.
    반환: '적정' | '적정(…)' | '한정' | '부적정' | '비적정' | '의견거절' | None.
    """
    html = _fetch_html(rcept_no)
    if not html:
        return None
    txt = re.sub(r'<[^>]+>', ' ', html)
    txt = re.sub(r'\s+', ' ', txt)
    m = _AUDIT_OPINION_PAT.search(txt)
    opinion = m.group(1).replace(' ', '') if m else None
    if opinion == '적정':
        flags = []
        # '해당여부 해당'만 매칭 ('미해당'은 '미' 뒤 '해당'이라 매칭 안 됨)
        if re.search(r'존속\s*불확실성\s*사유\s*해당\s*여부\s*해당', txt):
            flags.append('계속기업 불확실성')
        if re.search(r'횡령[ㆍ·]?\s*배임사항\s*기재\s*여부\s*예', txt):
            flags.append('횡령·배임 기재')
        if re.search(r'내부회계관리제도\s*감사\(검토\)의견\s*비적정\s*등\s*여부\s*해당', txt):
            flags.append('내부회계 비적정')
        if flags:
            return f"적정({'·'.join(flags)})"
    return opinion


def _attach_amend_summary(kv: dict) -> list:
    """[첨부정정] 경량 요약 — 정정대상 서류 + 정정내용(핵심 변경).

    첨부정정은 하위 보고서 파서가 실패하면 폴백이 정정표 헤더셀(항목/정정전/후)까지
    노이즈로 쏟아냄. 정정대상 서류만 담긴 소형 KV일 때 이 요약으로 대체.
    (보로노이 전환사채 매도청구권 행사자 지정 취소 등)"""
    doc = _get(kv, '정정대상 공시서류')
    if not doc:
        return []
    hdr = f'🔄 [첨부정정] {_trunc(doc, 40)}'
    if date := _get(kv, '최초제출일'):
        hdr += f' (최초 {date})'
    lines = [hdr]
    # 정정내용 — 헤더/날짜/서류명·의사록이 아닌, 실제 변경 설명(취소·변경·지정 등)
    for k, v in kv.items():
        if k.startswith('_'):
            continue
        vs = re.sub(r'\s+', ' ', v or '').strip()
        if (len(vs) > 8 and any(w in vs for w in ('취소', '변경', '해지', '지정', '추가', '철회'))
                and '의사록' not in vs and vs not in ('정 정 후', '정정후')):
            lines.append(f'📋 정정내용: {_trunc(vs, 90)}')
            break
    return lines


# ══════════════════════════════════════════════
#  공개 인터페이스
# ══════════════════════════════════════════════

def _hidden_subject(kv: dict, report_nm: str) -> list:
    """지주·모회사가 대신 낸 공시인데 이름에 '(자회사의 주요경영사항)'이 없으면 실제 주인공을 첫 줄로.
    정정 공시에서 그 꼬리가 빠져 '[HDC] 회생절차개시결정'이 HDC 본인 일로 읽혔다(2026-12-11, 실제는
    자회사 아이파크영창). 원문 표의 '자회사인 | 아이파크영창(주) | 의 주요경영사항신고'에서 이름을 얻는다."""
    if '자회사' in report_nm or '종속회사' in report_nm:
        return []
    for who in ('자회사', '종속회사'):
        name = (kv.get(f'{who}인') or '').strip()
        if name and len(name) <= 40:
            return [f'🏢 대상: {who} {name}']
    return []


# 방에 보내는 글에 본문을 싣지 않는 문서 — 책 한 권 분량이라 제목과 링크만 보낸다
_NO_BODY = ('대규모기업집단현황', '기업지배구조보고서')
_PERIODIC = ('사업보고서', '반기보고서', '분기보고서')      # 원본은 실적 요약만(main), 정정이면 바뀐 내용을 싣는다


def get_disclosure_body(rcept_no: str, report_nm: str) -> str:
    """방에 보내는 공시 본문 — 원문 항목을 모두 읽어 유형별로 배치한 글(dart_layout, 2026-12-23).
    굵은 글자는 제어문자(dart_layout.B·E)로 표시돼 있어 main._build_msg가 <b>로 바꾼다.
    원문이 없거나 배치에 실패하면 '' → 부르는 쪽이 옛 글(get_disclosure_detail)로 대신한다."""
    nm = re.sub(r'\s+', '', report_nm)
    if any(k in nm for k in _NO_BODY) or any(k in nm for k in _PERIODIC) and not re.match(r'\[[^\]]*정정', nm):
        return ''
    html = fetch_original(rcept_no)
    if not html:
        return ''
    try:
        if html.count('\ufffd') > 2:             # 마지막 수단인 화면 HTML(viewer.do)은 금감원 서식의 한글이 깨져 온다
            log.warning(f'[DART 배치] 원문 글자가 깨져 와 옛 글로 대신함 ({rcept_no} {report_nm})')
            body = ''
        else:
            body = dart_layout.render(html, report_nm)
    except Exception:
        log.exception(f'[DART 배치] 실패 — 옛 글로 대신함 ({rcept_no} {report_nm})')
        body = ''
    PARSER_STATS['layout' if body else 'layout_fail'] += 1
    return body


def get_disclosure_detail(rcept_no: str, report_nm: str) -> str:
    """
    공시 원문을 파싱하여 핵심 필드 텍스트 반환.
    파싱 실패 또는 필드 없으면 빈 문자열 반환 (graceful fallback).

    ⚠️ 방에 보내는 글은 get_disclosure_body다. 이 글의 줄 모양('계약금액: …'·'매출: …')은
    dart_rules.event_fingerprint(같은 사건 판정)와 disclosure_digest(저녁 요약)가 다시 읽으므로 바꾸지 말 것.
    """
    # 카테고리 판정용 제목 ([기재정정] 등 접두어 제거)
    clean_nm = re.sub(r'^\[[^\]]+\]', '', report_nm).strip()

    # 상세 불필요 공시 — 원문 fetch 전에 판정 (정기보고서류는 문서가 커서 fetch 자체 생략)
    if any(skip in clean_nm for skip in _SKIP_DETAIL_TYPES):
        PARSER_STATS['skip_type'] += 1
        return ''

    html = _fetch_html(rcept_no)
    if not html:
        PARSER_STATS['no_html'] += 1
        log.debug(f'[DART 파서] HTML 없음 ({rcept_no})')
        return ''

    try:
        kv = _build_kv(html, br=True)   # 원문 줄바꿈 보존 → 최종 _tidy_lines가 줄로 펼침
        if not kv:
            # 표 없는 산문 문서(KRX 기타시장안내 등) — 조기 반환하지 않고
            # 카테고리 파서의 _html 폴백에 기회를 준다
            log.debug(f'[DART 파서] KV 없음 — 산문 폴백 시도 ({report_nm})')
        kv['_html'] = html        # 일부 파서에서 원문 직접 파싱 용도
        kv['_rcept_no'] = rcept_no  # API fallback용 접수번호
        kv['_report_nm'] = report_nm  # 연결/별도 등 제목 기반 판정용

        if report_nm.startswith('[기재정정]'):
            log.debug(f'[DART 파서] 기재정정 kv 키: {list(kv.keys())[:10]}')

        # 매칭 파서 전부(등록 순서, 중복 제거) — 첫 파서가 빈 결과면 다음 매칭 파서로.
        # 이오플로우(2026-09-29): 제목의 '매매거래정지'로 거래정지 파서에 걸렸으나 산문형
        # 기타시장안내라 빈 결과 → 시장조치 파서를 건너뛰고 본문 0줄로 발송되던 문제.
        parsers = []
        for keywords, fn in _PARSER_MAP:
            if any(k in clean_nm for k in keywords) and fn not in parsers:
                parsers.append(fn)

        def _run_chain():
            for fn in parsers:
                try:
                    out = fn(kv)
                except Exception as e:   # 한 파서 예외가 다음 후보·범용 폴백을 막지 않게
                    log.warning(f'[DART 파서] {fn.__name__} 실패 ({report_nm}): {e}')
                    continue
                if out:
                    return fn, out
            return None, None

        is_amendment = report_nm.startswith('[기재정정]')

        # [기재정정]: 변경 항목만 보여주는 전용 파서 우선 사용
        if is_amendment:
            lines = parse_amendment(kv)
            if lines:
                has_changes = any(l.startswith('🔧') for l in lines)
                lines.insert(0, '🔄 정정 내용')
                # 카테고리 파서 또는 범용 파서로 원문 내용 추가
                # 금감원 서식(정정대상 공시서류)은 전용 파서가 없으면 헤더가 있어도 범용 본문 유지 —
                # 의결권대리행사권유·증권신고서 등에서 일시·장소·전자투표 기간이 사라지지 않도록
                _fss = any('정정대상 공시서류' in k for k in kv)
                sub = _run_chain()[1] or (parse_all_fields(kv) if (not has_changes or _fss) else None)
                if sub:
                    # 정정사유가 원공시 블록의 '사유' 필드로 중복 노출되는 것 제거
                    # (예: 정정 내용 '📋 사유: 오기 정정' + 시장조치 '🚨 사유: 오기 정정')
                    _rsn = {l.split(': ', 1)[1].strip()
                            for l in lines if l.startswith('📋 사유: ')}
                    if _rsn:
                        sub = [l for l in sub
                               if not (l.startswith(('🚨 사유: ', '📋 사유: '))
                                       and l.split(': ', 1)[1].strip() in _rsn)]
                if sub:
                    # 변경내역 ↔ 원공시 내용 블록 구분 — 구분선 앞뒤 빈 줄(가독성)
                    lines.extend(['', '════════════', ''])
                    lines.extend(sub)
                lines = _hidden_subject(kv, report_nm) + lines
                PARSER_STATS['amendment'] += 1
                return '\n'.join(_tidy_lines(lines))

        fn, lines = _run_chain()
        if lines:
            PARSER_STATS[fn.__name__] += 1
            log.debug(f'[DART 파서] 카테고리 파서 사용 ({report_nm})')
            return '\n'.join(_tidy_lines(_hidden_subject(kv, report_nm) + lines))

        # [첨부정정] 경량 요약 — 하위 파서 실패 시 정정표 노이즈 대신 정정대상·내용만
        if report_nm.startswith('[첨부정정]'):
            alines = _attach_amend_summary(kv)
            if alines:
                PARSER_STATS['attach_amend'] += 1
                return '\n'.join(_tidy_lines(alines))

        # 범용 파서 fallback
        lines = parse_all_fields(kv)
        PARSER_STATS['fallback' if lines else 'empty'] += 1
        if not lines:
            log.debug(f'[DART 파서] 파싱 결과 없음 ({report_nm})')
        return '\n'.join(_tidy_lines(lines))

    except Exception as e:
        PARSER_STATS['error'] += 1
        log.warning(f'[DART 파서] 파싱 실패 ({report_nm}): {e}')
        return ''
