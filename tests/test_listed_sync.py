# -*- coding: utf-8 -*-
"""상장사 동기화(collect_listed_companies) 매일 실행 — 2026-12-23.

토요일 주 1회라 그 주에 상장한 다비오(12-18)·인터엑스(12-21)·데스틴파워(12-22)·엠디에스코리아(12-23)가 빠져 있었다.
엠디에스코리아는 상장 첫날이라 DART 목록에도 없었다. DB · KIS · DART는 가짜(외부 의존 없음).
"""
import datetime as dt
import io
import re
import zipfile

import pytest

import collect_listed_companies as c

FILLER = {f'{i:05d}0': (f'{i:08d}', f'회사{i}') for i in range(1, 2101)}   # 목록이 2,000곳을 넘어야 돈다


class Table:
    """companies 한 표만 흉내 — select · update · upsert."""
    def __init__(self, rows, writes):
        self.rows, self.writes, self.f, self.upd = rows, writes, [], None

    def select(self, *a, **k): return self
    def order(self, *a, **k): return self
    def range(self, *a): return self
    def eq(self, k, v): self.f.append((k, v)); return self
    def update(self, p): self.upd = p; return self

    def upsert(self, batch, **k):
        self.writes += [('new', r['code']) for r in batch]
        self.rows += [{'id': len(self.rows) + 1 + i, **r} for i, r in enumerate(batch)]
        return self

    def execute(self):
        hit = [r for r in self.rows if all(r.get(k) == v for k, v in self.f)]
        if self.upd is not None:
            for r in hit:
                r.update(self.upd); self.writes.append(('upd', r['code'], dict(self.upd)))
        return type('R', (), {'data': hit, 'count': len(hit)})()


@pytest.fixture
def world(monkeypatch):
    rows = [{'id': i, 'name': n, 'code': k, 'corp_code': cc, 'market': 'KOSDAQ', 'monitoring_level': 'data',
             'is_monitored': False, 'active': True} for i, (k, (cc, n)) in enumerate(FILLER.items(), 1)]
    w = {'rows': rows, 'writes': [], 'dart': dict(FILLER), 'gone': set(),
         'kis': {k: {'name': n, 'market': 'KOSDAQ', 'group': 'ST'} for k, (_, n) in FILLER.items()}}
    monkeypatch.setattr(c, '_get_sb', lambda: type('SB', (), {'table': lambda s, t: Table(w['rows'], w['writes'])})())
    monkeypatch.setattr(c, '_fetch_all_pages', lambda q: [dict(r) for r in w['rows']])
    monkeypatch.setattr(c, '_load_kis_listed', lambda: w['kis'])
    monkeypatch.setattr(c, '_load_dart_corp', lambda: w['dart'])
    monkeypatch.setattr(c, '_is_delisted', lambda code: code in w['gone'])
    monkeypatch.setattr(c.time, 'sleep', lambda s: None)
    for k in ('DART_API_KEY', 'SB_URL', 'SB_SERVICE_KEY'):
        monkeypatch.setattr(c, k, 'x')
    return w


def kis(w, code, name, group='ST', market='KOSDAQ'):
    w['kis'][code] = {'name': name, 'market': market, 'group': group}


def row(w, code):
    return next((r for r in w['rows'] if r['code'] == code), None)


def test_nothing_changed_writes_nothing(world):
    res = c.run()
    assert world['writes'] == [] and res['new'] == [] and res['updated'] == 0


def test_listing_day_then_dart_next_day(world):
    """첫날은 KIS 이름으로 넣고, 다음 날 DART에 뜨면 회사명 · corp_code를 채운다. 그 사이 상폐 후보로 보지 않는다."""
    kis(world, '0159M0', '엠디에스코리아')
    world['gone'].add('0159M0')            # 상폐 판정까지 가면 바로 드러나게
    assert c.run()['new'] == [('엠디에스코리아', '0159M0')]
    assert row(world, '0159M0')['corp_code'] == '' and row(world, '0159M0')['active'] is True
    res = c.run()                          # 같은 날 다시 돌아도(저녁 재처리) 그대로
    assert res['new'] == [] and res['deactivated'] == [] and row(world, '0159M0')['active'] is True
    world['dart']['0159M0'] = ('01999999', '엠디에스코리아')
    world['writes'].clear()
    assert c.run()['renamed'] == []
    assert world['writes'] == [('upd', '0159M0', {'corp_code': '01999999'})]


@pytest.mark.parametrize('code,name,group', [
    ('000885', '한화우', 'ST'), ('0220W5', '새회사2우B', 'ST'),      # 우선주 — 끝자리가 0이 아니다
    ('0177X0', 'KODEX 새ETF', 'EF'), ('0188R0', '새리츠', 'RT'),
    ('0199S0', '한국제99호스팩', 'ST'),
])
def test_not_common_stock_is_not_added(world, code, name, group):
    kis(world, code, name, group)
    assert c.run()['new'] == [] and row(world, code) is None


def test_dart_listed_foreign_company_still_added(world):
    """외국 회사(DR · FS)는 첫날 규칙엔 안 걸리지만 DART 목록에 뜨면 예전처럼 들어온다."""
    kis(world, '950990', '새외국회사', 'DR')
    assert c.run()['new'] == []
    world['dart']['950990'] = ('01888888', '새외국회사')
    assert c.run()['new'] == [('새외국회사', '950990')]


def test_only_changed_columns_written(world):
    world['dart']['000010'] = ('00000001', '새이름')
    world['kis']['000020']['market'] = 'KOSPI'
    res = c.run()
    assert res['renamed'] == [('회사1', '새이름')]
    assert sorted(world['writes']) == [('upd', '000010', {'name': '새이름'}), ('upd', '000020', {'market': 'KOSPI'})]


def test_delisted_when_missing_from_kis(world):
    del world['kis']['000030'], world['kis']['000040']
    world['gone'].add('000030')            # 000040은 시세가 살아 있다 = 거래정지
    res = c.run()
    assert res['deactivated'] == [('회사3', '000030')] and res['still_listed'] == 1
    assert row(world, '000030')['active'] is False and row(world, '000040')['active'] is True


def test_kis_master_group_and_name(monkeypatch):
    """코스피와 코스닥은 뒤쪽 고정 폭이 다르다 — 하나로 자르면 코스닥 증권그룹을 못 읽는다."""
    def line(code, name, group, tail): return (code.ljust(9) + 'KR7000000000' + name + ' ' * 20 + group).ljust(41 + len(name) + tail)
    lines = {'kospi': [line('005930', '삼성전자', 'ST', 227), line('069500', 'KODEX 200', 'EF', 227)],
             'kosdaq': [line('0159M0', '엠디에스코리아', 'ST', 221)]}

    def get(url, **k):
        b = io.BytesIO()
        with zipfile.ZipFile(b, 'w') as z:
            z.writestr('a.mst', '\n'.join(lines['kosdaq' if 'kosdaq' in url else 'kospi']).encode('cp949'))
        return type('R', (), {'content': b.getvalue(), 'raise_for_status': lambda s: None})()
    monkeypatch.setattr(c.requests, 'get', get)
    m = c._load_kis_listed()
    assert m['0159M0'] == {'name': '엠디에스코리아', 'market': 'KOSDAQ', 'group': 'ST'}
    assert m['005930'] == {'name': '삼성전자', 'market': 'KOSPI', 'group': 'ST'} and m['069500']['group'] == 'EF'


def _resp(body): return lambda url, **k: type('R', (), {'content': body, 'raise_for_status': lambda s: None})()


def test_dart_corp_list_read_fresh_every_time(monkeypatch):
    def body(*corps):
        x = ''.join(f'<list><corp_code>{a}</corp_code><corp_name>{b}</corp_name><stock_code>{s}</stock_code>'
                    '<modify_date>20261222</modify_date></list>' for a, b, s in corps)
        z = io.BytesIO()
        with zipfile.ZipFile(z, 'w') as f:
            f.writestr('CORPCODE.xml', f'<?xml version="1.0" encoding="UTF-8"?><result>{x}</result>')
        return z.getvalue()
    monkeypatch.setattr(c.requests, 'get', _resp(body(('00126380', '삼성전자', '005930'), ('00000001', '비상장', ' '))))
    assert c._load_dart_corp() == {'005930': ('00126380', '삼성전자')}
    monkeypatch.setattr(c.requests, 'get', _resp(body(('01706509', '다비오', '0012G0'))))
    assert c._load_dart_corp() == {'0012G0': ('01706509', '다비오')}


def test_dart_maintenance_is_recognised(monkeypatch):
    from job_infra import is_dart_maintenance
    monkeypatch.setattr(c.requests, 'get', _resp('<result><status>800</status><message>시스템 점검</message></result>'.encode()))
    with pytest.raises(RuntimeError) as e:
        c._load_dart_corp()
    assert is_dart_maintenance(e.value)


def test_new_high_skips_listing_day(monkeypatch):
    """상장 첫날은 견줄 이전 고가가 없다. 조회 실패(None)와는 구분한다 — 그쪽은 예전대로 남긴다."""
    import collect_market as m
    bars = {'첫날': [], '둘째날': [('2026-12-22', 100, 90)], '실패': None}
    monkeypatch.setattr(m, '_adjusted_daily_bars', lambda code, today: bars[code])
    rows = [{'code': k, 'name': k, 'd52_high': 120, 'd52_low': 80, 'day_low': 95} for k in bars]
    assert [r['name'] for r in m.filter_new_high_adjusted(rows, dt.date(2026, 12, 23))] == ['둘째날', '실패']


def test_schedule_is_daily():
    src = open('run_all.py', encoding='utf-8').read()
    assert len(re.findall(r'schedule\.\S+\.do\([^\n]*job_sync_listed', src)) == 1
    assert 'schedule.every().day.at("09:10").do(_threaded(job_sync_listed_companies))' in src
