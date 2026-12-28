# -*- coding: utf-8 -*-
"""업종별 거래대금 변화 세 장(sector_tv.py) — 원본 숫자와 견주는 시험은 test_original_answers.py"""
import pytest

import original_basis as ob
import sector_tv as tv

D = [f'2026-11-{d:02d}' for d in range(2, 22)]
BANKS = [f'B{i:02d}' for i in range(20)]
SMALL = {'반': 'G453010', '핸': 'G452015', '낡': 'G451030', '음': 'G302010', '담': 'G302030', **{b: 'G401010' for b in BANKS}}
MARKET = {'반': 'KOSDAQ', '핸': 'KOSPI', '낡': 'KOSDAQ', '음': 'KOSPI', '담': 'KOSPI', **{b: 'KOSPI' for b in BANKS}}
LISTS = {'mid': {'G4530': '반 낡', 'G4520': '핸', 'G3020': '음 담', 'G4010': ' '.join(BANKS)},
         'wi': {'WI620': '반', 'WI610': '핸', 'WI400': '음 담', 'WI500': ' '.join(BANKS), 'WSI0103': '음 우'}}


def row(code, day, tv_, buy):
    return {'stock_code': code, 'base_date': day, 'trading_value': tv_, 'pef_buy_amt': buy, 'trust_buy_amt': 0, 'pension_buy_amt': 0}


@pytest.fixture
def basis():
    out = {d: {'팩': [1, 1, 3e8, 0, 0, 0, 0, 0, 0], '우': [1, 1, 5e8, 0, 0, 0, 0, 0, 0], '리': [1, 1, 7e8, 0, 0, 0, 0, 0, 0]} for d in D}
    return ob.Basis({D[-1]: LISTS}, out, {'팩': ('가스팩', 'spac', 'KOSDAQ'), '우': ('음우', 'pref', 'KOSPI'), '리': ('가리츠', 'reit', 'KOSPI')})


def test_every_stock_goes_to_its_groups(basis):
    b = tv.belong(basis, SMALL, MARKET, D[-1])
    assert set(b['반']) == {('wics', 'G45'), ('wics', 'G4530'), ('wics', 'G453010'), ('ksq', 'G45'), ('ksq', 'G4530'), ('ksq', 'G453010'), ('wi', 'WI620'), ('wi', 'WI62010')}
    # 그날 공식 중분류가 앞선다 — 소분류가 어긋나면 갈 곳이 하나뿐인 중분류에서만 바로잡는다
    assert ('wics', 'G453010') in b['낡'] and ('wics', 'G4510') not in b['낡']
    assert ('wi', 'WI40010') in b['음'] and ('wi', 'WI40020') in b['담'] and ('wi', 'WI40020') not in b['음']
    assert ('wics', 'G403020') in b['팩'] and ('ksq', 'G403020') in b['팩'] and ('wics', 'G405020') in b['리'] and ('wi', 'WI50020') in b['리']
    assert b['우'] == (('wi', 'WSI0103'),)                    # 우선주는 업종에 세지 않고 지수 목록에만


def test_four_columns_and_empty_groups_last(basis, monkeypatch):
    monkeypatch.setattr(tv, 'MIN_ROWS', {'wics': 1, 'ksq': 1, 'wi': 1})
    rows = [row(c, d, 10e8 if d < D[-1] else 30e8, 100 if d < D[-2] else 400) for d in D for c in SMALL]
    p = tv.compute(rows + basis.market_rows(D), basis, SMALL, MARKET, D[-1])
    assert (p['date'], p['buy_date']) == (D[-1], D[-2])
    w = {r[0]: r[1:] for r in p['wics']}
    # 판정일 30억 · 앞날 10억 → 30 − 14 = 16, 30 − 11 = 19 · 산 금액은 하루 전 4억, 15칸 평균은 (1 × 4 + 4) / 15
    assert w['G452015'] == ['핸드셋', 16.0, 19.0, 4.0, round(4 - 8 / 15, 2)]
    assert w['G4530'][1] == 32.0 and w['G403020'][1:3] == [0.0, 0.0]
    assert [r[2] for r in p['wics'] if r[2] is not None] == sorted((r[2] for r in p['wics'] if r[2] is not None), reverse=True)
    assert p['wics'][-1][2:] == [None] * 4 and len(p['wics']) == 117 and len(p['ksq']) == 114 and len(p['wi']) == 81
    assert {r[0]: r[2] for r in p['wi']}['WSI0103'] == 16.0


def test_thin_material_or_no_ledger_writes_nothing(basis):
    rows = [row(c, d, 1e8, 1) for d in D for c in SMALL]
    assert tv.run(None, rows, None, SMALL, MARKET, D[-1]) is None
    assert tv.run(None, rows, ob.Basis({}, {}, {}), SMALL, MARKET, D[-1]) is None
    assert tv.run(None, rows, basis, SMALL, MARKET, D[-1]) is None


def test_parts_cover_their_parents():
    assert {v[0] for v in ob.WI_PARTS.values()} <= set(ob.WI28) and set(ob.WI28) | set(ob.WI_PARTS) == set(tv.WI)
    assert set(tv.THEMES) == set(ob.WTHEME)
    for parent in ob.WI28:
        subs = [s for v in ob.WI_PARTS.values() if v[0] == parent for s in v[1:]]
        assert len(subs) == len(set(subs)) and all(s in tv.WICS for s in subs), parent
