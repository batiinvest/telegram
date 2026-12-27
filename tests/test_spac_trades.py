# -*- coding: utf-8 -*-
"""스팩 거래대금 — 원본 업종비중 시트처럼 업종 거래대금에만 더해지는지 (2026-12-27). 숫자는 지어낸 시험용."""
import io
import zipfile

import collect_leading as cl
import spac_trades as sp

DAYS = {'2026-09-22', '2026-09-23'}


def master(rows, tail):
    text = '\n'.join(f'{c:<9}{"KR" + c:<12}{n}{g}{"0" * (tail - 2)}' for c, n, g in rows)
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w') as z:
        z.writestr('m.mst', text.encode('cp949'))
    return b.getvalue()


def test_spac_codes_skip_our_companies_and_other_groups(monkeypatch):
    import requests
    kq = [('0209J0', '가나제34호스팩', 'ST'), ('0205H0', '다라증권제14호기업인수목적', 'ST'),
          ('206400', '아인스팩씨엔에스', 'ST'), ('005930', '보통회사', 'ST'), ('999990', '스팩모음', 'EF')]

    class R:
        def __init__(self, url):
            self.content = master(kq, 221) if 'kosdaq' in url else master([], 227)

        def raise_for_status(self):
            pass
    monkeypatch.setattr(requests, 'get', lambda url, timeout: R(url))
    assert set(sp.spac_codes({'206400', '005930'})) == {'0209J0', '0205H0'}


def test_build_rows_keeps_our_trading_days_only():
    chart = [{'stck_bsop_date': '20260923', 'acml_tr_pbmn': '500'}, {'stck_bsop_date': '20260922', 'acml_tr_pbmn': '0'},
             {'stck_bsop_date': '20260919', 'acml_tr_pbmn': '900'}, {}]
    rows = sp.build_rows('0209J0', chart, {'2026-09-23': {'pe_fund_shnu_tr_pbmn': '7'}}, DAYS)
    assert [(r['base_date'], r['trading_value'], r['pef_buy_amt'], r['trust_buy_amt']) for r in rows] == [('2026-09-23', 500, 7, None)]


def test_failed_stock_does_not_drop_the_rest(monkeypatch):
    import collect_flow_empty
    import fill_new_listings
    monkeypatch.setattr(sp, 'spac_codes', lambda a: {'A': '가스팩', 'B': '나스팩'})
    monkeypatch.setattr(sp.time, 'sleep', lambda s: None)

    def chart(code, s, e):
        if code == 'A':
            raise RuntimeError('응답 없음')
        return [{'stck_bsop_date': '20260923', 'acml_tr_pbmn': '500'}]
    monkeypatch.setattr(fill_new_listings, 'fetch_chart', chart)
    monkeypatch.setattr(collect_flow_empty, '_fetch_daily_raw', lambda c, ymd: {})
    assert [r['stock_code'] for r in sp.load(set(), DAYS)] == ['B']


def test_added_to_sector_trading_value():
    ds = [f'2026-09-{d:02d}' for d in range(1, 21)]
    row = lambda c, d, tv: {'stock_code': c, 'base_date': d, 'trading_value': tv, 'pef_buy_amt': 1, 'trust_buy_amt': 0, 'pension_buy_amt': 0}
    banks = [f'은행{i}' for i in range(20)]      # 매수대금이 '대부분 종목에 있는 날'을 세므로 종목이 넉넉해야 한다
    ours = [row(c, d, 100) for d in ds for c in ['벤처', *banks]]
    spac = [row('스팩', ds[-1], 1000)]
    mids = {'벤처': 'G4030', '스팩': sp.MID, **{c: 'G4010' for c in banks}}
    a, b = cl.sector_interest(ours, mids, ds[-1]), cl.sector_interest(ours + spac, mids, ds[-1])
    assert b['G4030']['tv_now'] == 1100 and b['G4030']['tv_avg5'] == 300 and b['G4030']['tv_avg20'] == 150
    assert b['G4030']['buy3_now'] == 2e6 and a['G4010'] == b['G4010']
