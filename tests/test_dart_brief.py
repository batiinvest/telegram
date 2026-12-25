# -*- coding: utf-8 -*-
"""공시 글의 앞모습(dart_brief) — 결론 한 줄, 먼저 보일 것과 접을 것, 주가·시총과 견준 값 (2026-12-25).

본문은 dart_layout이 만든 글의 모양 그대로 적고, 굵은 이름만 <이름>으로 쓴다. 본문의 글 자체는 test_dart_layout이 본다.
회사와 사람 이름은 지어낸 것이다. 외부 의존 없음.
"""
import re
from pathlib import Path

import pytest

import dart_brief
from dart_brief import Quote, view
from dart_layout import B, E, render
from managers import TelegramBotManager

DOCS = Path(__file__).parent / 'dart_docs'
PRICE = '12/22 종가 800원 (🔴1.42%) | 시총 1조 2,000억'


def mark(text):
    return re.sub(r'^<([^<>]+)>', f'{B}\\1{E}', text.strip('\n'), flags=re.M)


def show(s):
    return s.replace(B, '<').replace(E, '>')


def front(name, text, price=PRICE, corp='가나다'):
    v = view(mark(text), name, corp, price)
    return v._replace(**{k: show(getattr(v, k)) for k in v._fields})


CONTRACT = '''
<자회사> 하늘건설(주)
<계약 내용> 잠실 복합공간 조성 민간투자사업 건설공사 (공사수주)
<계약금액> 1조 333억원 (최근 매출액 4조 1,470억원의 24.9%)
<계약 상대> 바람마이스 주식회사 (당사가 주요주주)
<계약기간> 공사착수일로부터 62개월

<계약일> 2026-12-24
<공급지역> 서울특별시 올림픽로 25
<계약금·선급금> 없음
<대금 지급 조건> 기성불

<참고사항>
• 계약금액은 총 도급금액 중 당사지분 28%에 해당하는 금액이며, 부가가치세 제외 금액임
• 향후 인허가 신청 진행과정에서 사업진행 여부가 변경될 수 있음

<관련 공시> 2021-12-13 기타 경영사항(자율공시)
'''


# ── 고르신 모양 ─────────────────────────────────────────────────────────────

def test_contract_starts_with_its_conclusion_and_folds_the_rest():
    v = front('단일판매ㆍ공급계약체결(자회사의 주요경영사항)', CONTRACT)
    assert v.head == '자회사 하늘건설, 1조 333억원 공사 수주 (최근 매출액의 24.9%)'
    assert v.name == '단일판매ㆍ공급계약체결(자회사의 주요경영사항)'
    assert v.top == ('<계약 내용> 잠실 복합공간 조성 민간투자사업 건설공사\n<계약 상대> 바람마이스 주식회사 (당사가 주요주주)\n'
                     '<계약기간> 공사착수일로부터 62개월\n<대금 지급 조건> 기성불 (계약금·선급금 없음)')
    assert v.fold.split('\n')[:3] == ['<계약금액> 1조 333억원 (최근 매출액 4조 1,470억원의 24.9%)', '<계약일> 2026-12-24', '<공급지역> 서울특별시 올림픽로 25']
    assert '<참고사항>\n• 계약금액은 총 도급금액 중' in v.fold and v.fold.endswith('기타 경영사항(자율공시)')


def test_correction_says_what_was_added_changed_and_removed():
    v = front('[기재정정]투자판단관련주요경영사항(임상시험계획승인신청)(항체 LCB99의 제 1a/1b상 임상시험 계획 승인 신청)', '''
<정정 사유> 해외(캐나다) 임상시험계획 승인신청에 따른 내용 추가 (2026-12-21 공시를 정정)

<바뀐 내용>
• 제목: 항체 LCB99의 제 1a/1b상 (삭제: 미국) 임상시험계획 승인 신청
• 주요내용 임상시험승인기관에 추가: 캐나다 보건부 (Health Canada)
• 참고사항
  - 전: 상기 신청일은 한국 시간 기준임
  - 후: 상기 신청일은 미국 임상시험계획 승인 신청 기준임
  - (추가) 당사는 2026년 12월 24일 캐나다 보건부에 신청서 제출이 완료되었음을 확인함.
  - (삭제) 미국 신청은 별도로 공시할 예정임.

<주요내용>
• 임상시험단계 제 1a/1b상 임상시험
• 대상질환 재발성 다발성골수종 환자 가운데 앞선 치료를 세 번 넘게 받은 사람
• 임상시험목적 안전성과 내약성을 평가하고 2상에 쓸 용량을 정함
''')
    assert v.head == '정정: 해외(캐나다) 임상시험계획 승인신청에 따른 내용 추가'
    assert v.name.startswith('투자판단관련주요경영사항') and '[기재정정]' not in v.name      # '정정:'이 이미 말했다
    lines = v.top.split('\n')
    assert lines[0] == '<바뀐 내용> (2026-12-21 공시를 정정)'                       # 사유는 결론에 있으니 날짜만 남는다
    assert '• 참고사항에 추가: 당사는 2026년 12월 24일 캐나다 보건부에 신청서 제출이 완료되었음을 확인함.' in lines
    assert '• 참고사항에서 뺌: 미국 신청은 별도로 공시할 예정임.' in lines and '(추가)' not in v.top + v.fold
    both = (v.top + '\n' + v.fold).split('\n')
    at = next(i for i, ln in enumerate(both) if '전: 상기 신청일은' in ln)
    assert '후: 상기 신청일은 미국' in both[at + 1]                                 # 전과 후는 붙어 다닌다
    assert both.index(next(ln for ln in both if ln.startswith('• 제목'))) > at        # 말만 고친 제목은 뒤로


# ── 버리지 않는다 ───────────────────────────────────────────────────────────

@pytest.mark.parametrize('no', sorted(p.stem for p in DOCS.glob('*.html')))
def test_nothing_is_lost(no):
    """본문의 값은 결론·이름·보이는 글·접은 글 어딘가에 모두 있다(값이 결론으로 간 줄은 항목 이름만 빠진다)"""
    name = (DOCS / f'{no}.txt').read_text(encoding='utf-8').split('\n')[0]
    body = render((DOCS / f'{no}.html').read_text(encoding='utf-8'), name)
    v = view(body, name, '가나다', PRICE)
    flat = re.sub(r'\W', '', ' '.join(v))
    for p in (p for block in dart_brief._read(body) for p in block if p.name != '정정 사유'):
        said = re.sub(r'^\s*[•·-] \((?:추가|삭제|새로 적음)\)', '', '\n'.join([p.value, *p.more]), flags=re.M)
        assert not [w for w in re.findall(r'\w+', dart_brief._FIRM.sub(' ', said)) if w not in flat], p.name
    assert v.top and dart_brief._lines(v.top) <= 32                                # 한 화면 남짓


def test_long_text_is_cut_at_a_bullet_and_goes_on_in_the_fold():
    rows = '\n'.join(f'• {i}번째 항목은 시험을 위해 길게 적은 내용이며 끝까지 그대로 나가야 합니다' for i in range(1, 25))
    v = front('기타경영사항(자율공시)', f'<제목> 사업 진행 안내\n\n<주요 내용>\n{rows}')
    assert v.head == '사업 진행 안내' and v.fold.startswith('<주요 내용 이어서>\n• ')
    got = [ln for ln in (v.top + '\n' + v.fold).split('\n') if ln.startswith('• ')]
    assert got == rows.split('\n')


RULING = '<사건번호> 2026카합1\n<원고·신청인> 바람홀딩스\n\n<판결·결정내용>\n{}\n\n<참고사항>\n• 확인일자는 결정문을 받은 날짜임\n• 앞으로의 절차는 정해지면 다시 공시할 예정임'
ORDER = '• {}번 주문은 시험을 위해 길게 적은 내용이며 끝까지 그대로 나가야 합니다'


def test_what_matters_shows_as_much_as_fits():
    """긴 묶음을 통째로 접으면 보이는 것이 사건번호뿐이었다(오스코텍 20261221900525)"""
    v = front('소송등의판결ㆍ결정', RULING.format('\n'.join(ORDER.format(i) for i in range(1, 16))))
    assert '<판결·결정내용>\n• 1번 주문은' in v.top and '<판결·결정내용 이어서>\n• ' in v.fold
    assert [ln for ln in (v.top + '\n' + v.fold).split('\n') if '번 주문은' in ln] == [ORDER.format(i) for i in range(1, 16)]
    v = front('소송등의판결ㆍ결정', RULING.format('\n'.join(ORDER.format(i) for i in range(1, 6))))      # 다 들어가면 나누지 않는다
    assert '이어서' not in v.top + v.fold and '5번 주문은' in v.top


def test_main_text_is_not_crowded_out_by_the_block_before_it():
    long = '\n'.join(ORDER.format(i) for i in range(1, 16))
    v = front('지속가능경영보고서등관련사항(자율공시)', f'<보고서 명칭> 2026 보고서\n\n<작성기준>\n{long}\n\n<주요내용>\n• 기후 변화 대응과 준법 경영을 담음')
    assert v.top.endswith('<주요내용>\n• 기후 변화 대응과 준법 경영을 담음') and v.fold.startswith('<작성기준>\n')


def test_split_shows_the_purpose_before_the_legal_method():
    law = '\n'.join(f'• 상법 제530조의{i} 규정이 정하는 바에 따라 물적분할의 방법으로 분할하며 책임을 나누어 정함' for i in range(2, 9))
    v = front('주요사항보고서(회사분할결정)', f'<분할 방법>\n{law}\n\n<분할 목적> 사업 전문성을 높임\n<새로 생기는 회사> 주식회사 가나다페이지')
    assert v.head == '물적분할로 가나다페이지 신설' and v.top.startswith('<분할 목적> 사업 전문성을 높임') and v.fold.startswith('<분할 방법>\n')


def test_before_and_after_are_never_parted():
    rows = '\n'.join(f'• {i}번 항목\n  - 전: 시험을 위해 길게 적은 옛 문장 {i}번이며 두 줄이 넘어갑니다\n  - 후: 시험을 위해 길게 적은 새 문장 {i}번이며 두 줄이 넘어갑니다'
                     for i in range(1, 12))
    v = front('[기재정정]기타경영사항(자율공시)', f'<정정 사유> 기재 오류 (2026-12-21 공시를 정정)\n\n<바뀐 내용>\n{rows}')
    assert v.fold and not re.search(r'^  - 후: ', v.fold.split('\n')[1]) and v.top.count('- 전: ') == v.top.count('- 후: ')


def test_small_leftover_is_not_folded():
    v = front('권리락(유상증자)', '<권리락 실시일> 2026-12-28\n<기준가> 1,710원\n\n<참고사항>\n• 기준가는 바뀔 수 있음')
    assert not v.fold and v.top.endswith('<참고사항>\n• 기준가는 바뀔 수 있음')


def test_filing_name_takes_the_place_of_a_conclusion_that_cannot_be_made():
    v = front('[첨부정정]처음 보는 공시(자율공시)', '<항목> 값')
    assert (v.head, v.name, v.top) == ('[첨부정정] 처음 보는 공시(자율공시)', '', '<항목> 값')
    assert front('처음 보는 공시', '') == ('처음 보는 공시', '', '', '')


def test_a_failure_still_sends_the_whole_text(monkeypatch):
    monkeypatch.setattr(dart_brief, '_view', lambda *a: 1 / 0)
    assert front('단일판매ㆍ공급계약체결   (자율공시)', CONTRACT) == ('단일판매ㆍ공급계약체결 (자율공시)', '', CONTRACT.strip('\n'), '')


# ── 결론 ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('name, text, want', [
    ('단일판매ㆍ공급계약해지', '<계약 상대> 바람구역 재개발조합\n\n<판매·공급계약 해지 구분> 공사수주\n\n<해지금액> 1,312억원 (최근매출액 1조 1,554억원의 11.35%)',
     '바람구역 재개발조합과 맺은 1,312억원 공사 계약 해지 (최근 매출액의 11.35%)'),
    ('주권매매거래정지(단일판매공급계약)', '<정지 사유> 단일판매공급계약\n<정지 시작> 2026-12-14 10:43:00', '2026-12-14부터 매매거래 정지 (단일판매공급계약)'),
    ('주요사항보고서(전환사채권발행결정)', '<발행 금액> 120억원 (사모)\n<사채 종류> 제2회 무기명식 이권부 무보증 사모 전환사채\n<전환가액> 1,000원',
     '120억원 전환사채 발행 (시총의 1.0%), 전환가액 1,000원 (12/22 종가보다 25.0% 높음)'),
    ('주요사항보고서(유상증자결정)', '<새로 발행할 주식> 보통주 100,000주 (지금 발행주식의 10.1%)\n<발행가액> 720원\n<조달 금액> 7,200만원 (운영자금)\n<증자 방식> 제3자배정증자',
     '7,200만원 제3자배정 유상증자 (발행주식의 10.1%), 1주당 720원 (12/22 종가보다 10.0% 낮음)'),      # 시총의 0.01%도 안 되면 주식 수로
    ('주요사항보고서(자기주식처분결정)', '<처분할 주식> 보통주 514,981주\n<처분 금액> 120억원 (1주당 22,450원)', '자사주 514,981주 처분, 120억원 (시총의 1.0%)'),
    ('주식소각결정', '<소각할 주식> 보통주 99,868주 (발행주식의 1.12%)\n<소각 예정 금액> 100억원', '자사주 99,868주 소각, 100억원 (발행주식의 1.12%)'),
    ('현금ㆍ현물배당결정', '<배당 종류> 결산배당\n<1주당 배당금> 보통주 40원', '1주당 보통주 40원 결산배당 (12/22 종가의 5.0%)'),
    ('주식등의대량보유상황보고서(일반)', '<보고자> 바람 홀딩스(주) (최대주주)\n<보유 비율> 17.68% → 23.26% (🔴 +5.58%p)', '최대주주 바람 홀딩스, 보유 비율 17.68% → 23.26%'),
    ('임원ㆍ주요주주특정증권등소유상황보고서', '<보고자> 홍길동 (대표이사, 등기임원)\n<소유 비율> 1.20% → 1.25% (🔴 +0.05%p)\n\n<변동 내역>\n• 2026-12-22 장내매수 🔴 +1,000주, 평균 800원',
     '홍길동 대표이사, 장내매수 +1,000주 (지분 1.20% → 1.25%)'),
    ('임원ㆍ주요주주특정증권등소유상황보고서', '<보고자> 바람증권(주) (10% 이상 주주)\n<소유 비율> 56.00% 그대로\n\n<변동 내역>\n• 2026-12-01 장내매수 🔴 +225주\n• 2026-12-09 장내매도 🔵 -225주',
     '바람증권(10% 이상 주주), 사고팔아 주식 수 그대로 (지분 56.00%)'),
    ('최대주주변경을수반하는주식양수도계약체결', '<양도인> 홍길동 (최대주주)\n<양수인> 주식회사 바람홀딩스\n<양수도 주식> 1,500,000주 (1주당 1,000원, 총 15억원)',
     '홍길동 → 바람홀딩스, 최대주주 지분 15억원에 매각 계약 (1주당 1,000원, 12/22 종가보다 25.0% 높음)'),
    ('조회공시요구(풍문또는보도)에대한답변(미확정)', '<제목> (주)가나다, 최대주주 변경설에 대한 조회공시 답변', '조회공시 답변 (미확정): 최대주주 변경설'),
    ('임시주주총회결과', '<의안>\n• 정관 변경 → 가결\n• 감사 선임 → 부결', '임시주주총회 의안 2건 중 1건 부결 (감사 선임)'),
    ('횡령ㆍ배임혐의발생', '<횡령 등 금액> 211.8억원 (자기자본 9,500억원의 2.23%)', '횡령·배임 혐의 발생, 211.8억원 (자기자본의 2.23%)'),
    ('회생절차개시신청', '<신청인 (회사와의 관계)> (주)가나다 (본인)\n<관할법원> 서울회생법원\n<신청일자> 2026-12-18', '회생절차 개시 신청 (서울회생법원, 2026-12-18)'),
    ('소송등의판결ㆍ결정', '<사건의 명칭> 회계장부 열람 가처분\n<판결·결정내용>\n  - 채무자는 장부를 열람하게 하라\n  - 채권자의 나머지 신청을 기각한다', '회계장부 열람 가처분 결정: 일부 인용'),
    ('감사보고서제출', '<감사의견> 의견거절', '감사의견 의견거절'),
    ('장래사업ㆍ경영계획(공정공시)', '<장래계획 사항> 베트남 생산법인 및 현지 공장 설립\n<추진 일정> 2027년', '베트남 생산법인 및 현지 공장 설립'),
    ('유형자산취득결정', '<취득물건 구분> 토지 및 건물\n• 취득물건명 바람시 하늘로 1 번지\n\n<취득내역>\n• 취득가액 2,549억원\n• 자산총액대비 3.53%', '토지 및 건물 2,549억원에 취득 (자산총액의 3.53%)'),
    ('유형자산취득결정', '<취득물건 구분> 기타 유형자산\n• 취득물건명 GPU 및 부대설비\n\n<취득내역>\n• 취득가액 2,770억원', 'GPU 및 부대설비 2,770억원에 취득'),
    ('주요사항보고서(유무상증자결정)', '<무상 배정> 1주당 보통주 0.2주\n<증자방식> 주주배정후 실권주 일반공모\n<자금조달의 목적 운영자금> 400억원 (4,000,000주)',
     '400억원 주주배정후 실권주 일반공모 유상증자, 1주당 보통주 0.2주 무상증자'),
    ('영업정지', '<영업정지분야> 합금철부문 일시 영업정지\n<영업정지내역>\n• 매출액대비 28.9%', '합금철부문 일시 영업정지 (매출액의 28.9%)'),
    ('영업정지(자회사의 주요경영사항)', '<자회사> 바람건설(주)\n<영업정지분야> 종속회사인 바람건설(주)의 토목건축공사업\n<영업정지내역>\n• 매출액대비 17.8%', '자회사 바람건설, 토목건축공사업 영업정지 (매출액의 17.8%)'),
    ('회사합병결정(자회사의 주요경영사항)', '<자회사> 구름게임즈(주)\n<합병 방법> 구름게임즈(주)가 바람게임즈(주)와 하늘팝(주)를 흡수합병', '자회사 구름게임즈가 바람게임즈와 하늘팝을 흡수합병'),
    ('회사합병결정', '<합병 방법> 하늘솔루션(주)가 바람도시개발(주)를 흡수합병', '하늘솔루션이 바람도시개발을 흡수합병'),
    ('회사분할결정', '<새로 생기는 회사> 바람식품(가칭) (Baram Foods Co., Ltd. (가칭))\n<분할 방법> 인적분할', '인적분할로 바람식품(가칭) 신설'),
    ('타법인주식및출자증권취득결정', '<대상 회사> 1. Baram Solution Global Pte. Ltd 2. Haneul New York Corp ※ 두 회사를 함께 취득\n<취득 금액> 3,306억원 (자기자본의 40.19%)',
     'Baram Solution Global Pte. Ltd 등 주식 3,306억원어치 취득 (자기자본의 40.19%)'),
    ('주식소각결정', '<소각할 주식> 보통주 1,588주 (발행주식의 0.00%)\n<소각 예정 금액> 392만원', '자사주 1,588주 소각, 392만원'),
    ('주식소각결정', '<소각할 주식> 보통주 5,941주 (발행주식의 0.01%)\n<소각 예정 금액> 14.2억원\n\n<참고사항>\n• 소각예정금액(원)은 이사회 결의일 현재 소각대상 자기주식의 장부가액 기준입니다.',
     '자사주 5,941주 소각, 장부가 14.2억원 (발행주식의 0.01%)'),
    ('주식소각결정', '<소각할 주식> 보통주 5,941주 (발행주식의 0.01%)\n<소각 예정 금액> 14.2억원\n\n<참고사항>\n• 소각예정금액은 이사회 결의일 전일 종가 기준이며 장부가액과 다를 수 있습니다.',
     '자사주 5,941주 소각, 14.2억원 (발행주식의 0.01%)'),
    ('주식소각결정', '<소각할 주식> 보통주 7,000주 (발행주식의 0.20%)\n<소각 예정 금액> 295억원\n\n<참고사항> 장부가 기준 총 소각예정금액은 29,506,513,796원임', '자사주 7,000주 소각, 장부가 295억원 (발행주식의 0.20%)'),
    ('불성실공시법인지정', '<유형> 공시번복\n<지정일> 2026-12-15', '불성실공시법인 지정 (공시번복)'),
])
def test_conclusions(name, text, want):
    assert front(name, text).head == want


def test_results_put_profit_first_and_keep_big_percentages():
    v = front('연결재무제표기준영업(잠정)실적(공정공시)', '''
<실적 기간> 2026-07-01 ~ 2026-09-30 (3개월)
<기준> 연결 재무제표, 확정 전 잠정치

<2026년 3분기 실적>
• 매출액 1조 37억원 (전분기 대비 🔴 +6.2%, 전년 대비 🔴 +1,258.6%)
• 영업이익 11.8억원 (전분기 대비 🔴 +290.7%, 전년 대비 흑자 전환)

<최근 분기 실적 (연결)> 매출액 / 영업이익 / 순이익 순
• 2026년 3분기 1조 37억원 / 11.8억원 / 3억원 (이번 발표)
''')
    assert v.head == '2026년 3분기 영업이익 11.8억원 (전년 대비 흑자 전환), 매출액 1조 37억원 (🔴 +1,258.6%)'


def test_monthly_sales_lead_with_the_total():
    """현대차·기아의 판매 대수, 한국가스공사의 판매 물량 — 매출액이 아닌 달마다의 숫자는 합계를 말한다"""
    v = front('영업(잠정)실적(공정공시)', '''
<실적 기간> 2026-06-01 ~ 2026-06-30 (30일)
<기준> 별도 재무제표, 확정 전 잠정치

<2026년 6월 실적>
• 국내 58,232대 (전달 대비 🔴 +28.4%, 전년 대비 🔵 -6.2%)
• 해외 280,081대 (전달 대비 🔵 -0.1%, 전년 대비 🔵 -5.8%)
• 계 338,313대 (전달 대비 🔴 +3.8%, 전년 대비 🔵 -5.9%)
''')
    assert v.head == '2026년 6월 합계 338,313대 (전년 대비 🔵 -5.9%)'


def test_past_filings_stay_in_sight_and_the_list_of_them_is_folded():
    """'지난 1년 공급계약 공시 …' 한 줄은 늘 보이고, 최근 다섯 건은 접은 쪽 — 이것도 버리지 않는다"""
    past = '<지난 1년 공급계약 공시> 12건, 합계 9,812억원 (이번이 가장 큼), 해지 1건\n<최근 공급계약>\n• 2026-12-08 바람도시공사 812억원\n• 2026-09-11 구름 300.9억원\n\n<참고사항>'
    v = front('단일판매ㆍ공급계약체결(자회사의 주요경영사항)', CONTRACT.replace('<참고사항>', past))
    assert '<지난 1년 공급계약 공시> 12건, 합계 9,812억원 (이번이 가장 큼), 해지 1건' in v.top.split('\n') and '최근 공급계약' not in v.top
    assert '<최근 공급계약>\n• 2026-12-08 바람도시공사 812억원\n• 2026-09-11 구름 300.9억원' in v.fold
    issue = front('주요사항보고서(전환사채권발행결정)', BOND.format('1,000') + '\n\n<지난 3년 증자·사채 발행 결정> 6건 (유상증자 3건, 전환사채 3건, 최근 2026-03-06)')
    assert '<지난 3년 증자·사채 발행 결정> 6건' in issue.top


@pytest.mark.parametrize('rows, why, want', [
    ('• 계약금액 93.8억원 → 80억원\n• 계약 종료일 2026-12-31 → 2027-06-30', '계약 변경', '정정: 계약금액 93.8억원 → 80억원, 계약 종료일 2026-12-31 → 2027-06-30'),
    ('• 계약금액 3,806억원 (새로 적음)', '유보기간 만료에 따른 공시유보 해제', '정정: 계약금액 3,806억원 (유보기간 만료에 따른 공시유보 해제)'),
    ('• 비고: 가 → 나', '소각 예정일 정정', '정정: 소각 예정일 고침'),
    ('• 비고: 가 → 나\n• 참고사항에 추가: 다', '단순 기재 오류 정정', '정정: 비고 등 2곳 고침'),
])
def test_correction_leads_with_values_then_reason(rows, why, want):
    text = f'<정정 사유> {why} (2026-12-01 공시를 정정)\n\n<바뀐 내용>\n{rows}\n\n<계약 내용> 부품 공급'
    assert front('[기재정정]단일판매ㆍ공급계약체결', text).head == want


def test_corrected_outlook_shows_the_new_numbers():
    v = front('[기재정정]영업실적등에대한전망(공정공시)', '''
<정정 사유> 전망 예측 변경에 따른 정정 (2026-02-05 공시를 정정)

<바뀐 내용>
• 영업실적 전망 내용: 2026 사업연도 매출액 1,118억원 → 990억원, 영업이익 265억원 → 122억원
• 전망 또는 예측의 근거: 당사의 3분기까지 실제 영업실적을 반영함
''')
    assert v.head == '정정: 2026년 전망 매출액 1,118억원 → 990억원, 영업이익 265억원 → 122억원'
    assert v.top.startswith('<바뀐 내용> (2026-02-05 공시를 정정, 사유: 전망 예측 변경에 따른 정정)')


# ── 견준 값 ─────────────────────────────────────────────────────────────────

def test_price_line_is_read():
    q = Quote('12/22 종가 71,200원 (🔴1.42%) | 시총 1조 2,345억')
    assert (q.price, q.word, q.cap) == (71200, '12/22 종가', 1.2345e12)
    assert (Quote('종가 790원 (0.00%) | 시총 39억').word, Quote('').price, Quote('시세 없음').cap) == ('종가', 0, 0)
    assert Quote('현재가 1,000원').beside(1000, full=False) == '현재가와 같음'


BOND = '<발행 금액> 120억원 (사모)\n<사채 종류> 제2회 전환사채\n<전환가액> {}원\n<만기일> 2032-01-08'


@pytest.mark.parametrize('name, price, line, said', [
    ('주요사항보고서(전환사채권발행결정)', '1,000', PRICE, True),
    ('주요사항보고서(전환사채권발행결정)', '1,000', '', False),                       # 시세를 못 받았다
    ('전환사채권발행결정(자회사의 주요경영사항)', '1,000', PRICE, False),               # 시세는 모회사 것이다
    ('주요사항보고서(전환사채권발행결정)', '80,000', PRICE, None),                     # 백 배 — 병합·분할로 단위가 다르다
])
def test_what_is_compared_with_the_price(name, price, line, said):
    v = front(name, BOND.format(price), line)
    assert ('시총의 1.0%' in v.head) == (said is not False)
    assert ('종가보다' in v.head) == bool(said) and ('종가 800원보다 25.0% 높음' in v.top) == bool(said)


def test_preferred_shares_are_not_compared_with_the_common_price():
    v = front('주요사항보고서(유상증자결정)', '<새로 발행할 주식> 기타주식 100,000주 (지금 발행주식의 1.0%)\n<발행가액> 1,000원\n<조달 금액> 1억원\n<증자 방식> 제3자배정증자')
    assert '종가' not in v.head + v.top


# ── 긴 글 나누기 ────────────────────────────────────────────────────────────

def test_folded_text_is_closed_and_reopened_where_a_long_message_is_split():
    fold = '\n'.join(f'• {i}번째 줄은 접은 글이 두 통에 걸치는지 보려고 길게 적은 문장입니다' for i in range(1, 260))
    msg = f'머리\n\n본문\n\n<blockquote expandable>{fold}</blockquote>\n\n🔗 링크'
    parts = TelegramBotManager._split_text(msg)
    assert len(parts) == 3 and all(len(p) <= 4096 for p in parts)
    assert all(p.count('<blockquote expandable>') == p.count('</blockquote>') == 1 for p in parts)
    assert parts[1].startswith('<blockquote expandable>• ') and parts[0].endswith('</blockquote>') and parts[2].endswith('</blockquote>\n\n🔗 링크')
    assert [ln for p in parts for ln in re.sub('</?blockquote[^>]*>', '', p).split('\n') if ln.startswith('• ')] == fold.split('\n')


def test_split_leaves_other_messages_as_they_were():
    msg = '\n'.join(f'{i}번째 줄 <b>굵게</b> 적은 보통 글입니다' for i in range(400))
    assert '\n'.join(TelegramBotManager._split_text(msg)) == msg
    assert TelegramBotManager._split_text('<blockquote expandable>짧은 글</blockquote>') == ['<blockquote expandable>짧은 글</blockquote>']
