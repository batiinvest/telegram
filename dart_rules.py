"""
dart_rules.py — 공시 중요도 분류·채널 라우팅 정책 (순수 로직)

main.py(수집·발송 오케스트레이션)에서 정책만 분리한 모듈.
classify_disclosure / decide_targets 는 부수효과 없는 순수 함수라
test_dart_rules.py 로 회귀 테스트 가능.

키워드·필터는 app_config 이 단일 출처(load_dart_filters 로 로드).
컨테이너는 in-place 갱신하므로 'from dart_rules import X' 참조가 안전
(config.py 공유 컨테이너와 동일 규약).

등급 → 채널:
  URGENT  → 메인(시총 1000억↑) + 산업 + 기업
  MAJOR   → 산업 + 기업 (+ 공급계약·수주/시장속보/대형주 구조 이벤트는 메인)
  NORMAL  → 산업 + 기업
  SKIP    → 기업만
  모니터링 밖 회사(산업·기업방 없음)는 outside_floor가 정한 시총 이상이면 메인만 (잔 일은 is_minor가 뺀다)
"""
import logging
import re

# ══════════════════════════════════════════════
#  키워드 기본값 (app_config에서 덮어씀)
# ══════════════════════════════════════════════

URGENT_KEYWORDS = [
    "거래정지", "매매거래정지",
    "상장폐지", "관리종목",
    "횡령", "배임",
    "공개매수",
    "불성실공시",
    "영업정지",
    "회생절차", "파산", "감자",
    "상장적격성",   # 상장적격성 실질심사 사유 발생/결과 — 상폐 심사 단계
]

MAJOR_KEYWORDS = [
    "공급계약", "수주",
    # 실제 제목은 "영업(잠정)실적" — '잠정실적' 연속 매칭 불가라 '잠정' 사용
    "잠정", "매출액",
    "무상증자",
    "유상증자",
    "최대주주변경",
    "합병", "분할", "인수",
    "전환사채", "신주인수권부사채",
    "소송", "분쟁",
    "특허", "임상",
    "사업보고서", "분기보고서", "반기보고서",
    "영업양수", "영업양도", "주식소각", "액면", "배당",
    # 투자판단관련주요경영사항 — 회사가 '투자판단에 중요'하다고 자진 신고하는 카테고리.
    # 라이선스·기술이전 등 중대 계약이 많아 주요로 취급(메인 승격은 계약 키워드 조건부).
    "투자판단",
]

# 산업/메인 채널에서 스킵 (기업채널은 정상 발송)
SKIP_FOR_BROADCAST = [
    "주식등의대량보유상황보고",
    "임원ㆍ주요주주특정증권등소유상황보고서",
    "임원·주요주주특정증권등소유상황보고서",
    "소유상황보고",
    "소유주식변동신고서",  # 최대주주/임원 지분변동 상세 — 지분보고 계열(control change는 별도)
    "기업설명회",
    "IR개최",
    "감사보고서",
    "주주총회소집공고",
    "주주총회결과",
    "의결권대리행사권유",
    "증권발행실적보고서",  # 증자 완료 후 결과 보고
    "투자설명서",          # 공모 관련 중간 서류
    "자기주식취득결과보고서",
    "자기주식처분결과보고서",
]

# 대형주(시총 1조↑) major를 메인 채널로 승격할 구조적 이벤트
# (분기보고서·특허·소송 등 일상성 major는 제외 — 메인 노이즈 방지)
MAIN_MAJOR_KEYWORDS = [
    "유상증자", "무상증자", "합병", "분할", "최대주주변경",
    "영업양수", "영업양도", "잠정",
    "전환사채", "신주인수권부사채", "주식소각",
    # 임상시험'결과'만 (계획승인·개시·변경은 '결과' 없어 제외) — 대형주 3상 탑라인 등
    "임상시험결과",
]

# 기업 필터 (app_config에서 로드 — in-place 갱신)
DART_BLACKLIST: set = set()    # 기업명 정확 일치 차단
DART_TITLE_FILTER: list = []   # 공시 제목 부분일치 차단
DART_CORP_FILTER: list = []    # 기업명 부분일치 차단

# 시총 임계값
CAP_MAIN  = 100_000_000_000      # 메인 채널 최소 시총: 1000억
CAP_LARGE = 1_000_000_000_000    # 대형주 major 메인 승격: 1조


# ══════════════════════════════════════════════
#  순수 함수 — 분류·라우팅
# ══════════════════════════════════════════════

def classify_disclosure(report_nm: str) -> str:
    """
    공시 중요도 분류.
    반환: 'urgent' | 'major' | 'skip' | 'normal'
    """
    # 관리종목 지정'우려'(기타시장안내 사전경고)는 실제 지정이 아닌 사전경고이므로
    # URGENT '관리종목' 매칭 전에 major로 분류(2026-08-05 편집 결정) — 비보유 소형주가
    # 시장속보로 도배되는 걸 막음. 실제 '관리종목지정'·상장폐지·실질심사는 '지정우려'
    # 문자열이 없어 아래 URGENT 그대로 긴급 유지.
    if '지정우려' in report_nm:
        return 'major'
    # 긴급 최우선 — skip 키워드와 한 제목에서 겹칠 때 긴급이 이겨야 함
    # (키워드는 app_config에서 운영 변경되므로 겹침을 전제로 방어)
    if any(k in report_nm for k in URGENT_KEYWORDS):
        return 'urgent'
    if any(k in report_nm for k in SKIP_FOR_BROADCAST) or any(k in report_nm for k in ROUTINE_FILING_KEYWORDS):
        return 'skip'
    if any(k in report_nm for k in MAJOR_KEYWORDS):
        return 'major'
    return 'normal'


# 증권사 파생결합증권(ELS·DLS) 등 일상 발행 서류 — 기업방만(산업·메인 방송 제외).
# SKIP_FOR_BROADCAST는 app_config 'dart_skip'이 통째로 덮어써서(이미 시드됨) 기본값에 넣어도 안 먹으니 따로 둔다.
# 2026-10-28: 미래에셋증권(우주 테마) '일괄신고추가서류(파생결합증권)'가 보통 등급으로 우주 산업방에 나감.
ROUTINE_FILING_KEYWORDS = ("일괄신고추가서류", "일괄신고서")

# 긴급 공시의 후속 안내 — 같은 회사 긴급이 이미 메인에 나갔으면 메인엔 다시 안 보낸다(기업·산업방은 그대로).
# 2026-10-28 피델릭스: 거래정지 → 정지기간변경 → 기타시장안내가 40분 안에 메인 3통.
URGENT_FOLLOWUP_KEYWORDS = ("기간변경", "기타시장안내")


def is_urgent_followup(report_nm: str) -> bool:
    return any(k in report_nm for k in URGENT_FOLLOWUP_KEYWORDS)


_LETTER = dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ', '에이 비 씨 디 이 에프 지 에이치 아이 제이 케이 엘 엠 엔 오 피 큐 알 에스 티 유 브이 더블유 엑스 와이 제트'.split()))


def _sound(name: str) -> str:
    """'CJ CGV' → '씨제이씨지브이' — 공시마다 로마자와 한글로 달리 적는 회사 이름을 맞춘다"""
    return re.sub('[A-Z]', lambda m: _LETTER[m[0]], re.sub('[^0-9A-Z가-힣&]', '', name.upper())).replace('&', '앤')


def twin_of(report_nm: str, corp: str, head: str) -> tuple:
    """지주사가 '(자회사의 주요경영사항)'으로 또 낸 같은 사건을 결론 줄로 알아보는 재료 → (열쇠들, (회사, 자회사 공시인가, 일의 주인)).
    '자회사 미원스페셜티케미칼, 자사주 50,000주 소각, 69.8억원 (…)' = '자사주 50,000주 소각, 69.8억원 (…)'.
    괄호 속 비교는 뺀다(모회사와 자회사의 시총이 다르다). '회사합병 결정 철회'·'배당 기준일 2026-12-31'처럼
    남의 것과 겹칠 수 있는 결론은 열쇠로 쓰지 않는다."""
    m = re.match(r'^(정정: )?(자회사 (?:공시: )?)?(.*)$', re.sub(r'\([^()]*(?:\([^()]*\)[^()]*)*\)', '', head))
    child, keys = bool(re.search('(?:자회사|종속회사)의', report_nm)), []
    for s in [m[3], m[3].partition(', ')[2]] if m[2] else [m[3]]:
        days, rest = len(re.findall(r'\d{4}-\d\d-\d\d', s)), re.sub(r'\d{4}-\d\d-\d\d', '', s)
        key = (m[1] or '') + re.sub(r'\W', '', s)
        if len(key) >= (10 if re.search(r'\d', rest) or days > 1 else 16) and (rest.strip() != s.strip() or days == 0 or days > 1):
            keys.append(key)
    actor = (re.match(r'^(.{1,40}?)(?:, |[이가은는] |$)', m[3]) or ['', ''])[1] if child and m[2] else '' if child else corp
    return keys, (corp, child, _sound(actor))


def is_twin(a: tuple, b: tuple) -> bool:
    """결론이 같은 두 공시가 같은 회사의 같은 일인가. 한화솔루션과 DL케미칼이 여천NCC에 같은 금액을 넣은 것은 다른 일이다(2026-12-10)."""
    (x, y) = a[2], b[2]
    return a != b and (a[1] or b[1]) and bool(x and y) and (x[:2] == y[:2] or x[-3:] == y[-3:])


def is_secondary_earnings(report_nm: str, has_consolidated: bool) -> bool:
    """연결 실적을 따로 내는 회사의 별도(개별)·자회사 잠정실적 — 산업·메인 방송에서 뺀다(기업방만).
    2026-10-28 HD한국조선해양 별도·연결·자회사 잠정실적 3건 + HD현대중공업 2건이 조선방·메인에 5통씩 나갔다.
    has_consolidated: 그 회사에 연결(CFS) 재무가 있는가(financials)."""
    return has_consolidated and '잠정' in report_nm and '연결' not in report_nm


def event_fingerprint(report_nm: str, detail: str):
    """다른 회사가 같은 사건을 또 공시한 것(지주사 '…(자회사의 주요경영사항)')을 알아보는 열쇠.
    공급계약·수주 = 계약금액, 잠정실적 = 매출·영업이익, 투자판단 = 제목(파싱된 본문 기준). 못 뽑으면 None.
    2026-10-26·28: 코오롱·코오롱글로벌, HL홀딩스·HL D&I 같은 계약이 메인방에 두 통씩."""
    nm, d = report_nm or '', detail or ''
    if '공급계약' in nm or '수주' in nm:
        m = re.search(r'계약금액\s*:\s*([^\n(]+)', d)
        if m and re.search(r'\d', m.group(1)):
            return ('계약', re.sub(r'\s+', '', m.group(1)))
        return None
    if '잠정' in nm:
        rev = re.search(r'^\s*매출:\s*([^/\n]+)', d, re.M)
        if rev:
            op = re.search(r'^\s*영업이익:\s*([^/\n]+)', d, re.M)
            return ('실적', rev.group(1).strip(), op.group(1).strip() if op else '')
    if '투자판단' in nm:       # 지주사는 자회사의 공시를 제목까지 그대로 다시 낸다(2026-12-14 HDC · 18 DL)
        m = re.search(r'^\s*📌\s*(.+)', d, re.M)
        title = re.sub(r'\W', '', m.group(1)) if m else ''
        return ('판단', '정정' in nm, title) if len(title) > 5 else None
    return None


def decide_targets(level: str, *, main_chat: str, ind_chat: str | None,
                   comp_chat: str | None, is_market_wide: bool,
                   report_nm: str, cap_ok_main: bool, cap_ok_large: bool) -> list:
    """
    등급 → 발송 채널 목록 (순서 보존, 중복 제거).

    cap_ok_main : 시총 1000억↑ 또는 시총 정보 없음 (메인 채널 기본 관문)
    cap_ok_large: 시총 1조↑ 확인됨 (대형주 major 메인 승격 — 정보 없으면 False)
    """
    targets = []
    if level == 'urgent':
        # 긴급: 메인(시총 관문) + 산업 + 기업
        if cap_ok_main:
            targets.append(main_chat)
        if ind_chat:
            targets.append(ind_chat)
        if comp_chat:
            targets.append(comp_chat)
    elif level == 'major':
        # 중요: 산업 + 기업 (+ 아래 조건 충족 시 메인)
        if ind_chat:
            targets.append(ind_chat)
        if comp_chat:
            targets.append(comp_chat)
        # major 기재정정은 메인(시장속보) 제외 — 정정은 '새 속보'가 아니라
        # 과거 공시의 정정이라 시장속보 프레임과 맞지 않고, 비보유 종목이면
        # 원공시 맥락도 없음. 보유 종목 공급계약 정정을 빼던 규칙을 시장속보에도 통일.
        # (urgent 정정은 사안 자체가 중대하므로 urgent 분기에서 그대로 메인 유지)
        is_amend = "기재정정" in report_nm
        # 메인 승격 키워드 — 공급계약·수주 + 라이선스·기술이전/수출/도입.
        _MAIN_PROMOTE = ("공급계약", "수주", "라이선스", "기술이전",
                         "기술수출", "기술도입")
        # 투자판단관련주요경영사항은 계약 여부와 무관하게 메인 승격(시총 관문 위).
        # 단 임상(clinical)은 제외 — 임상은 아래 MAIN_MAJOR_KEYWORDS('임상시험결과')로
        # 대형주 결과만 승격하는 기존 정책 유지(소형주·계획승인/개시는 메인 노이즈).
        _promote = (not is_amend) and (
            any(k in report_nm for k in _MAIN_PROMOTE)
            or ("투자판단" in report_nm and "임상" not in report_nm))
        to_main = (is_market_wide and not is_amend) or _promote
        # 시총 가중: 대형주(1조↑)의 구조적 이벤트(증자·합병 등)는 메인 포함
        if not to_main and cap_ok_large and not is_amend \
                and any(k in report_nm for k in MAIN_MAJOR_KEYWORDS):
            to_main = True
        if to_main and cap_ok_main:
            targets.append(main_chat)
    elif level == 'skip':
        # 잡공시: 기업채널만
        if comp_chat:
            targets.append(comp_chat)
    else:  # normal
        # 일반: 산업 + 기업 (메인 제외)
        if ind_chat:
            targets.append(ind_chat)
        if comp_chat:
            targets.append(comp_chat)
    # 같은 방 중복 발송 방지 (산업방=기업방 동일 설정 등) — 순서 보존 dedup
    return list(dict.fromkeys(targets))


# 모니터링 밖 회사는 산업방도 기업방도 없어, 메인 방에 보내지 않으면 어디에도 나가지 않는다.
# 2026-12-10~24: 셀트리온 유럽 승인 권고, 카카오 자회사 분할, DB손해보험 자사주 8,149억원 소각 등이 그렇게 빠졌다.
_AFTERMATH = re.compile(r'종료보고서|결과보고|증권신고서|(?:발행|청약)결과|만기전|매도결정|매수선택권|발행가액|권리락|미지정|특수관계인')      # 이미 알린 결정의 뒤처리, 계열사끼리의 신고
_BIG_ONLY = re.compile(r'자기주식취득결정|자기주식취득신탁계약체결|신규시설투자|타법인주식및출자증권(?:취득|양수|처분|양도)결정|유형자산(?:취득|양수|처분|양도)결정|'
                       r'풍문또는보도에대한해명|조회공시요구.*답변|실적등에대한전망|장래사업|생산중단|주식(?:분할|병합)결정')


def outside_floor(report_nm: str) -> int:
    """모니터링 밖 회사의 공시를 메인 방에 보낼 최소 시총 — 0이면 보내지 않는다.
    메인 방 규칙(decide_targets)에 맞는 결정(증자·사채·합병·주식소각·투자판단 …)은 1,000억,
    잠정실적·임상 결과와 그다음 무게의 공시(자사주 취득·시설투자·지분 취득·풍문 해명 …)는 1조.
    정정·첨부추가('[…]')와 앞선 결정의 뒤처리는 새 소식이 아니라 뺀다."""
    nm = re.sub(r'\s+', '', report_nm)
    if nm.startswith('[') or _AFTERMATH.search(nm):
        return 0
    if '교환사채권발행결정' in nm:
        return CAP_MAIN
    if decide_targets(classify_disclosure(report_nm), main_chat='main', ind_chat=None, comp_chat=None,
                      is_market_wide=False, report_nm=report_nm, cap_ok_main=True, cap_ok_large=True):
        return CAP_LARGE if '잠정' in nm or '임상' in nm else CAP_MAIN
    return CAP_LARGE if _BIG_ONLY.search(nm) else 0


def is_minor(head: str, cap=None) -> bool:
    """모니터링 밖 회사의 공시를 결론 줄까지 보고 — 메인 방에 보낼 것까지는 아닌 일인가.
    ① 10억원도 발행주식의 0.1%도 안 되는 자사주 소각·취득 (2026-12-14 우리기술 1,588주 392만원).
       장부가는 예전에 산 값이라, 그때는 시총에 비율을 곱한 지금 값으로 본다 (12-22 HJ중공업 장부가 14.2억원 → 1억원)
    ② 자회사의 주주배정 증자 — 모회사가 제 자회사에 돈을 넣는 일이다. 큰돈이면 모회사의 출자 공시가 따로 나온다
       (12-17 NC와 Veroplay: 같은 1,683억원이 세 통)"""
    m = re.match(r'^(자회사 [^,]+, )?자사주 .*(?:소각|취득|처분), (장부가 )?(?:([\d,]+)조 ?)?(?:([\d,.]+)억)?', head)
    if m:
        share = re.search(r'\((?:발행주식|시총)의 ([\d.]+)%', head)
        pct = float(share[1]) if share else 0
        jo, eok = (float((x or '0').replace(',', '')) for x in (m[3], m[4]))
        won = jo * 1e12 + eok * 1e8
        if m[2] and pct and cap and not m[1]:      # 자회사 공시의 비율은 자회사 주식 기준이라 이 회사 시총과 곱할 수 없다
            won = cap * pct / 100
        return won < 1e9 and pct < 0.1
    return bool(re.match(r'^자회사 .+주주배정 유상증자', head))


# ══════════════════════════════════════════════
#  app_config 로드 (유일한 부수효과 함수)
# ══════════════════════════════════════════════

def load_dart_filters():
    """app_config에서 공시 등급 키워드 + 각종 필터 로드. DB에 없는 기본값은 최초 1회 시드.
    컨테이너는 in-place 갱신 — 'from dart_rules import X' 참조 유지."""
    try:
        from supabase_bridge import bridge as _bridge
    except Exception:
        return
    _bridge.seed_defaults({
        "dart_urgent":     ",".join(URGENT_KEYWORDS),
        "dart_major":      ",".join(MAJOR_KEYWORDS),
        "dart_skip":       ",".join(SKIP_FOR_BROADCAST),
        "dart_major_main": ",".join(MAIN_MAJOR_KEYWORDS),
    })
    try:
        client = _bridge._get_client()
        if not client:
            return
        keys = ['dart_blacklist', 'dart_urgent', 'dart_major', 'dart_skip',
                'dart_major_main', 'dart_title_filter', 'dart_corp_filter']
        res = client.table('app_config').select('key,value').in_('key', keys).execute()
        cfg = {r['key']: r['value'] for r in (res.data or [])}

        def _csv(key):
            return [k.strip() for k in (cfg.get(key) or '').split(',') if k.strip()]

        if kws := _csv('dart_blacklist'):
            DART_BLACKLIST.clear()
            DART_BLACKLIST.update(kws)
            logging.info(f"✅ [공시봇] 블랙리스트 {len(kws)}개 로드")
        if kws := _csv('dart_urgent'):
            URGENT_KEYWORDS[:] = kws
            logging.info(f"✅ [공시봇] 긴급 키워드 {len(kws)}개 로드")
        if kws := _csv('dart_major'):
            MAJOR_KEYWORDS[:] = kws
            logging.info(f"✅ [공시봇] 중요 키워드 {len(kws)}개 로드")
        if kws := _csv('dart_skip'):
            SKIP_FOR_BROADCAST[:] = kws
            logging.info(f"✅ [공시봇] 잡공시 키워드 {len(kws)}개 로드")
        if kws := _csv('dart_major_main'):
            MAIN_MAJOR_KEYWORDS[:] = kws
            logging.info(f"✅ [공시봇] 대형주 메인승격 키워드 {len(kws)}개 로드")
        if kws := _csv('dart_title_filter'):
            DART_TITLE_FILTER[:] = kws
            logging.info(f"✅ [공시봇] 제목 필터 {len(kws)}개 로드")
        if kws := _csv('dart_corp_filter'):
            DART_CORP_FILTER[:] = kws
            logging.info(f"✅ [공시봇] 기업명 필터 {len(kws)}개 로드")

    except Exception as e:
        logging.warning(f"⚠️ [공시봇] 필터 로드 실패 (기본값 사용): {e}")


# reload_flag 소비는 watchdog 단일 창구 — 재로드 시 공시 필터도 함께 갱신되도록 콜백 등록.
try:
    from config import on_reload as _on_reload
    _on_reload(load_dart_filters)
except Exception:
    pass
