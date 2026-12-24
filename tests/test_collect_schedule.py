"""collect_schedule — 날짜 읽기 · 달력 해석 · 뉴스 검사 · 합치기 (네트워크 없음)"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import collect_schedule as C

T = date(2026, 12, 25)


def _w(s, y='2027년'):
    a, b, p = C.parse_when(s, y)
    return a.isoformat(), b.isoformat(), p


def test_parse_when_days():
    assert _w('1월 26~27일 (미국)') == ('2027-01-26', '2027-01-27', 2)
    assert _w('1월 30일~2월 4일 (미국)') == ('2027-01-30', '2027-02-04', 2)
    assert _w('2월 17일~19일') == ('2027-02-17', '2027-02-19', 2)
    assert _w('1월 6일 00:00 (한국)') == ('2027-01-06', '2027-01-06', 2)
    assert _w('1월 27일 14:00 ET (미국·공식 예정)') == ('2027-01-27', '2027-01-27', 2)
    assert _w('12월 31일까지 (미국)', '2026년') == ('2026-12-31', '2026-12-31', 2)
    assert _w('~8월 14일 (예상)') == ('2027-08-14', '2027-08-14', 2)
    assert _w('1월 4일부터 (미국·조건부)') == ('2027-01-04', '2027-01-31', 2)


def test_parse_when_wide():
    assert _w('12월 말~2027년 1월 초 (보도 전망)', '2026년') == ('2026-12-21', '2027-01-10', 1)
    assert _w('1~2월 (기업별 미확정)') == ('2027-01-01', '2027-02-28', 1)
    assert _w('1월 초~중순 (정부안)') == ('2027-01-01', '2027-01-20', 1)
    assert _w('2월') == ('2027-02-01', '2027-02-28', 1)
    assert _w('1분기까지 (목표)') == ('2027-01-01', '2027-03-31', 0)
    assert _w('하반기') == ('2027-07-01', '2027-12-31', 0)
    assert _w('2027년 초 (계약일 미확정)') == ('2027-01-01', '2027-02-28', 0)
    assert _w('여름 (시점 미정)') == ('2027-06-01', '2027-08-31', 0)
    assert _w('2027년 연중 (월 미정)') == ('2027-01-01', '2027-12-31', 0)
    assert C.parse_when('일정 미정', '2027년') is None or C.parse_when('일정 미정', '2027년')[2] == 0


def test_parse_news_when():
    f = lambda s, r=T: (lambda w: (w[0].isoformat(), w[1].isoformat(), w[2]))(C.parse_news_when(s, r))
    assert f('내년 1월 7일') == ('2027-01-07', '2027-01-07', 2)
    assert f('다음달 4일') == ('2027-01-04', '2027-01-04', 2)
    assert f('다음 달 1일부터 4일까지') == ('2027-01-01', '2027-01-04', 2)
    assert f('내년 1월 11일부터 14일까지') == ('2027-01-11', '2027-01-14', 2)
    assert f('새해 12월')[1] == '2027-12-31'
    assert f('오는 29일') == ('2026-12-29', '2026-12-29', 2)
    assert f('오는 5일') == ('2027-01-05', '2027-01-05', 2)
    assert f('12월 31일') == ('2026-12-31', '2026-12-31', 2)
    assert f('1월 25일') == ('2027-01-25', '2027-01-25', 2)      # 연도 없이 — 지난 1월이 아니다
    assert f('내년 6월') == ('2027-06-01', '2027-06-30', 1)
    assert f('내년 상반기')[2] == 0


ART = {'base_date': '2026-12-23', 'corp_name': '메지온', 'title': '메지온 주가 7%대 상승…1월 7일 FDA 미팅', 'link': 'https://x.kr/1',
       'description': '메지온은 내년 1월 7일 FDA와 미팅을 한다.'}


def test_check_news_keeps_only_what_the_article_says():
    ok = {'i': 0, 'when': '내년 1월 7일', 'corp': '메지온', 'what': 'FDA 미팅', 'kind': '임상·허가', 'sure': '예정'}
    ev, why = C.check_news(ok, ART, T)
    assert ev and (ev['d0'], ev['시기'], ev['관련종목 및 업종']) == ('2027-01-07', '1월 7일', '메지온 FDA 미팅') and ev['내용'] == ART['title']
    assert C.check_news({**ok, 'when': '내년 1월 9일'}, ART, T)[0] is None          # 글에 없는 날짜
    assert C.check_news({**ok, 'corp': '메디톡스'}, ART, T)[0] is None              # 글에 없는 회사
    assert C.check_news({**ok, 'kind': '기타'}, ART, T)[0] is None
    assert C.check_news({**ok, 'when': '내년'}, {**ART, 'description': '내년 승인'}, T)[0] is None   # 달보다 자세하지 않다


def test_check_news_year_word_left_out_by_ai():
    art = {**ART, 'corp_name': '삼성전자', 'title': 'EU 규제 대응 삼성전자 전담 TF', 'description': '삼성전자가 TF를 꾸렸다. 새해 12월 CRA 전면 시행을 앞두고'}
    x = {'i': 0, 'when': '12월', 'corp': '삼성전자', 'what': 'CRA 전면 시행', 'kind': '정책·규제', 'sure': '확정'}
    ev, _ = C.check_news(x, art, T)
    assert (ev['연도'], ev['시기'], ev['d1']) == ('2027년', '12월', '2027-12-31')
    assert C.check_news(x, {**art, 'description': '삼성전자는 12월 CRA 시행'}, T)[1] == '올해인지 내년인지 모름'
    assert C.check_news({**x, 'when': '새해 12월', 'what': '특수합금 공급계약 종료'}, art, T)[0] is None


def test_base_sure_follows_the_sheet():
    f = C.base_sure
    assert f('1월 7일 (미국·확정)', '') == '확정' and f('2월 (일자 미확정)', '') == '전망' and f('1월 14일 (예정)', '') == '예정'
    assert f('3월 10일 (법률 시행 확정)', '') == '확정' and f('2월 4일 (미국·조건부 발효)', '') == '전망' and f('1월 13일 (공시 예정일)', '') == '예정'
    assert f('1월 6~9일', '[CTA 공식 확정] 1/6~9') == '확정' and f('1월', '') == '예정'


def test_same_keeps_precise_date_next_to_vague_row():
    base = C.base_rows([{'연도': '2027년', '시기': '1월 말 (예상)', '관련종목 및 업종': '테슬라 4Q26 실적', '내용': ''},
                        {'연도': '2027년', '시기': '연중 (미확정)', '관련종목 및 업종': '삼성전자 통신장비 공급사 선정', '내용': ''},
                        {'연도': '2027년', '시기': '1월 27일 (네덜란드·확정)', '관련종목 및 업종': 'ASML 2026년 4분기 실적 발표', '내용': ''}])
    e = lambda n, d: C.event('실적', f'earn:{n}', d, d, f'{n} 실적 발표', '', cat='earn', names=(n,))
    rows = C.merge(base, [], {'실적': [e('테슬라', date(2027, 1, 28)), e('ASML', date(2027, 1, 27))]}, T)
    assert [r['관련종목 및 업종'] for r in rows if r['src'] == '실적'] == ['테슬라 실적 발표']
    m = C.event('뉴스', 'n', date(2027, 3, 1), date(2027, 3, 31), '삼성전자 HBM4E 양산', '', cat='news', names=('삼성전자',))
    assert any(r['src'] == '뉴스' for r in C.merge(base, [], {'뉴스': [m]}, T))      # '연중' 줄에 가려지지 않는다


def test_name_must_be_a_word():
    assert not C._named('스피어', '웍스피어가 대표를 영입했다')
    assert C._named('스피어', '코스닥 시장에서 스피어는 내렸다')


FED = ('<h4>2027 FOMC Meetings</h4><div class="fomc-meeting__month col"><strong>January</strong></div><div class="fomc-meeting__date col">26-27</div>'
       '<div class="fomc-meeting__month col"><strong>Apr/May</strong></div><div class="fomc-meeting__date col">30-1*</div>')


def test_official_calendars():
    a, b = C.parse_fed(FED)
    assert (a['d0'], a['d1'], a['시기']) == ('2027-01-26', '2027-01-27', '1월 26~27일 (미국)')
    assert (b['d0'], b['d1']) == ('2027-04-30', '2027-05-01') and '점도표' in b['내용']
    e = C.parse_ecb('03/02/2027\nGoverning Council of the ECB: monetary policy meeting in Frankfurt (Day 1)\n'
                    '04/02/2027\nGoverning Council of the ECB: monetary policy meeting in Frankfurt (Day 2), followed by press conference\n'
                    '24/02/2027\nGoverning Council of the ECB: non-monetary policy meeting (virtual)')
    assert [x['d0'] for x in e] == ['2027-02-04']
    j = C.parse_boj('Table : 2027 Date of MPM Jan. 21 (Thurs.), 22 (Fri.) Jan. 22 (Fri.) Feb. 1 (Mon.) Mar. 26 (Fri.) Apr. 30 (Fri.), May 1 (Sat.) x')
    assert [(x['d0'], x['d1']) for x in j] == [('2027-01-21', '2027-01-22'), ('2027-04-30', '2027-05-01')]
    k = C.parse_bok('회의일자\n01월 15일(목)\n결정문\n02월 26일(목)\n주 : 1) 의사록은 03월 10일(화)', 2026)
    assert [x['d0'] for x in k] == ['2026-01-15', '2026-02-26']


def test_nyfed_time_is_korean():
    t = 'Friday\n01\nISM Manufacturing\n(10:00)\n04\nEmployment Situation\n(08:30)\nMichigan Consumer Survey (Preliminary)\n(10:00)\n07\n08'
    a, b = C.parse_nyfed(t, 2026, 12, 'u')
    assert a['시기'] == '12월 2일 00:00 (한국)' and a['관련종목 및 업종'] == '미국 11월 ISM 제조업지수 발표'
    assert b['시기'] == '12월 4일 22:30 (한국)' and b['d0'] == '2026-12-04'


def test_disc_dates():
    rule = lambda s: next(r for r in C.DISC if C.re.search(r[0], s))
    d = lambda s, kv: [(a, b.isoformat(), c.isoformat()) for a, b, c in C.disc_dates(rule(s), kv)]
    assert d('주요사항보고서(회사합병결정)', {'10. Merger schedule': '2026-12-24', 'Merger date': '2027-02-23'}) == [('합병기일', '2027-02-23', '2027-02-23')]
    assert d('주요사항보고서(무상증자결정)', {'8. Scheduled listing date of new shares': '2027-01-27'})[0][1] == '2027-01-27'
    assert d('기업설명회(IR)개최(안내공시)', {'2027-01-07': '--:--', '7. 결정일자': '2026-12-24'}) == [('기업설명회(IR)', '2027-01-07', '2027-01-07')]
    assert d('기업설명회(IR)개최', {'2027-01-07': '2027-01-08'})[0][2] == '2027-01-08'
    assert d('공개매수신고서', {'공개매수기간': '2026.12.24. ~ 2027.01.22 (결제일: 2027.01.26)'})[0][1] == '2027-01-22'
    assert d('주주총회소집결의 (임시주주총회)', {'날짜': '2027-02-03', '3. 의결권행사기준일': '2027-01-01'})[0][1] == '2027-02-03'


BASE = [{'연도': '2026년', '시기': '12월 23일 (미국·발표 완료)', '관련종목 및 업종': '지난 일', '내용': ''},
        {'연도': '2026년', '시기': '12월 24일 (미국)', '관련종목 및 업종': '미국 뉴욕증시 조기폐장', '내용': ''},
        {'연도': '2027년', '시기': '1월 7일 (미국·확정)', '관련종목 및 업종': '메지온 ADPKD 치료제 FDA Pre-IND 미팅', '내용': ''},
        {'연도': '2027년', '시기': '1월 26~27일 (미국)', '관련종목 및 업종': '미국 FOMC 정례회의 — 2027년 1월', '내용': ''},
        {'연도': '2027년', '시기': '1월 말 (예상)', '관련종목 및 업종': '조선 / 수주', '내용': ''}]


def _news(corp, d, subj='x'):
    return C.event('뉴스', f'news:{corp}:{d}:{d}', d, d, f'{corp} {subj}', 't', cat='news', names=(corp,))


def test_merge_drops_past_and_duplicates_and_sorts():
    fresh = {'연준': C.parse_fed(FED), '뉴스': [_news('메지온', date(2027, 1, 7)), _news('한화', date(2027, 1, 20))]}
    rows = C.merge(C.base_rows(BASE), [], fresh, T)
    names = [r['관련종목 및 업종'] for r in rows]
    assert '지난 일' not in names and names[0] == '미국 뉴욕증시 조기폐장'            # 미국 날짜는 하루 더 둔다
    assert not any(r['src'] == '뉴스' and '메지온' in r['관련종목 및 업종'] for r in rows)   # 바탕에 이미 있다
    assert sum('FOMC' in n for n in names) == 2                                     # 1월은 바탕 것, 4~5월은 새로
    assert names.index('한화 x') < names.index('미국 FOMC 정례회의 — 2027년 1월') < names.index('조선 / 수주')
    assert all(r['added'] == '2026-12-25' for r in rows if r['src'] != '원저자')


def test_merge_keeps_yesterday_and_replaces_moved_dates():
    day1 = [r for r in C.merge([], [], {'연준': C.parse_fed(FED), '뉴스': [_news('한화', date(2027, 1, 20))]}, T) if r['src'] != '원저자']
    moved = C.parse_fed(FED.replace('26-27', '27-28'))
    rows = C.merge([], day1, {'연준': moved}, date(2026, 12, 26))
    assert [r['d0'] for r in rows if r['cat'] == 'fomc'] == ['2027-01-27', '2027-04-30']      # 옛 날짜는 남지 않는다
    h = next(r for r in rows if '한화' in r['관련종목 및 업종'])
    assert h['added'] == '2026-12-25'                                                # 뉴스를 못 읽은 날에도 남는다
    # 공시 날짜가 바뀌면 같은 열쇠라 새 날짜로
    d = lambda x: C.event('공시', 'disc:1:합병기일', x, x, '갑 합병기일', '', cat='disc', names=('갑회사',))
    r1 = C.merge([], [], {'공시': [d(date(2027, 2, 1))]}, T)
    r2 = C.merge([], r1, {'공시': [d(date(2027, 3, 1))]}, date(2026, 12, 28))
    assert [(r['d0'], r['added']) for r in r2] == [('2027-03-01', '2026-12-28')]


def test_precise_news_wins_over_month():
    m = C.event('뉴스', 'news:갑사:m', date(2027, 1, 1), date(2027, 1, 31), '갑사 출시', 't', cat='news', names=('갑사',))
    rows = C.merge([], [], {'뉴스': [m, _news('갑사', date(2027, 1, 7))]}, T)
    assert [r['d0'] for r in rows] == ['2027-01-07']
