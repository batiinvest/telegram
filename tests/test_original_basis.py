# -*- coding: utf-8 -*-
"""원본 기준 장부 — 업종 계산의 재료(확정 거래대금 · 명단 밖 종목 · 그날 소속)가 원본과 같은 규칙인지 (2026-12-27). 숫자는 지어낸 시험용."""
import io
import zipfile

import pytest

import collect_flow_empty as fe
import collect_leading as cl
import collect_sector_flow as sf
import original_basis as ob

D = [f'2026-09-{d:02d}' for d in range(1, 21)]


def row(code, day, **kw):
    return {'stock_code': code, 'base_date': day, 'corp_name': '가나', 'price': 100, 'market_cap': 10_000, 'trading_value': 100,
            'foreign_net_buy': 0, 'institution_net_buy': 0, 'pef_buy_amt': 1, 'trust_buy_amt': 0, 'pension_buy_amt': 0, 'foreign_buy_amt': 0, **kw}


# ── ① 지난 날 거래대금은 확정값으로 ──────────────────────────────────────────

class FakeDB:
    """market_data 읽기 흉내 — 가장 최근 날 한 줄과 구간 읽기만."""

    def __init__(self, rows):
        self.rows, self.latest = rows, False

    def table(self, _): return FakeDB(self.rows)
    def select(self, *_a, **_k): return self
    def in_(self, *_a): return self
    def gte(self, *_a): return self

    def order(self, *_a, desc=False):
        self.latest = self.latest or desc
        return self

    def limit(self, _n): return self

    def execute(self):
        return type('R', (), {'data': sorted(self.rows, key=lambda r: r['base_date'])[-1:] if self.latest else self.rows})()


@pytest.fixture
def synced(monkeypatch):
    def go(db_rows, kis):
        out = {}
        monkeypatch.setattr(fe, 'SYNC_DAYS', 5000)
        monkeypatch.setattr(fe, '_fetch_daily_raw', lambda code, ymd: kis)
        monkeypatch.setattr(fe, '_thread_client', lambda: FakeDB(db_rows))
        monkeypatch.setattr(fe, 'fetch_all_pages', lambda q: q.execute().data)
        monkeypatch.setattr(fe, '_patch_rows', lambda sb, rows, label: out.setdefault(label, rows) and len(rows))
        monkeypatch.setattr(fe, '_write_tv', lambda sb, rows: out.setdefault('확정 거래대금', rows) and len(rows))
        fe.sync_buy(FakeDB(db_rows), ['A'])
        return out
    return go


def test_past_trading_value_is_replaced_and_latest_day_is_kept(synced):
    db = [row('A', D[0], trading_value=95), row('A', D[1], trading_value=80), row('A', D[2], trading_value=70), row('A', D[3], trading_value=60)]
    kis = {D[0]: {'acml_tr_pbmn': '100'}, D[1]: {'acml_tr_pbmn': '80'}, D[2]: {'acml_tr_pbmn': '0'}, D[3]: {'acml_tr_pbmn': '99'}}
    got = synced(db, kis)['확정 거래대금']
    assert got == [{'stock_code': 'A', 'base_date': D[0], 'corp_name': '가나', 'trading_value': 100}]      # 같은 값 · 0 · 가장 최근 날은 쓰지 않는다


def test_write_counts_only_rows_the_db_really_changed(monkeypatch):
    """12-27 — 모르는 칸을 보낸 저장 함수가 행 수만 돌려줘 15만 행을 고친 줄 알았다. 돌아온 값이 같은 행만 센다."""
    sent = []

    class DB:
        def table(self, _n): return self

        def upsert(self, rows, on_conflict):
            assert on_conflict == 'stock_code,base_date'
            sent.extend(rows)
            return self

        def execute(self):
            return type('R', (), {'data': [dict(sent[0]), {**sent[1], 'trading_value': 70}]})()
    rows = [{'stock_code': c, 'base_date': D[0], 'corp_name': '가나', 'trading_value': 100} for c in 'AB']
    assert fe._write_tv(DB(), rows) == 1 and sent == rows


def test_buy_amounts_are_still_written_apart(synced):
    db = [row('A', D[0]), row('A', D[1])]
    got = synced(db, {D[0]: {'acml_tr_pbmn': '100', 'pe_fund_shnu_tr_pbmn': '9'}})
    assert got['매수대금'][0]['pef_buy_amt'] == 9 and 'trading_value' not in got['매수대금'][0] and '확정 거래대금' not in got


# ── ② 명단 밖 종목 ────────────────────────────────────────────────────────────

def master(rows, tail):
    text = '\n'.join(f'{c:<9}{"KR" + c:<12}{n}{g}{"0" * (tail - 2)}' for c, n, g in rows)
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w') as z:
        z.writestr('m.mst', text.encode('cp949'))
    return b.getvalue()


def test_outside_codes_are_listed_spacs_and_reits_only(monkeypatch):
    import requests
    kq = [('0209J0', '가나제34호스팩', 'ST'), ('0205H0', '다라증권제14호기업인수목적', 'ST'), ('206400', '아인스팩씨엔에스', 'ST'), ('999990', '스팩모음', 'EF')]
    ks = [('111110', '가나리츠', 'RT'), ('222220', '다라리얼티', 'MF'), ('333330', '보통회사', 'ST'), ('444440', '마바리츠', 'RT')]

    class R:
        def __init__(self, url):
            self.content = master(kq, 221) if 'kosdaq' in url else master(ks, 227)

        def raise_for_status(self):
            pass
    monkeypatch.setattr(requests, 'get', lambda url, timeout: R(url))
    got = ob.outside_codes({'206400', '444440'})
    assert {c: v[1:] for c, v in got.items()} == {'0209J0': ('spac', 'KOSDAQ'), '0205H0': ('spac', 'KOSDAQ'), '111110': ('reit', 'KOSPI'), '222220': ('reit', 'KOSPI')}


def test_day_rows_keep_trading_days_and_blank_stays_blank():
    hist = {D[0]: {'stck_clpr': '50', 'acml_tr_pbmn': '0', 'frgn_ntby_qty': '-3', 'orgn_ntby_qty': '', 'fund_shnu_tr_pbmn': '7'}, '2026-09-30': {'stck_clpr': '50'}}
    got = ob.day_rows(hist, 200, {D[0]})
    assert list(got) == [D[0]] and dict(zip(ob.COLS, got[D[0]])) == {
        'price': 50, 'market_cap': 10_000, 'trading_value': 0, 'foreign_net_buy': -3, 'institution_net_buy': None,
        'pef_buy_amt': None, 'trust_buy_amt': None, 'pension_buy_amt': 7, 'foreign_buy_amt': None}


def test_outside_stocks_count_in_sector_trading_value_only():
    banks = [f'은행{i}' for i in range(20)]                     # 매수대금이 '대부분 종목에 있는 날'을 세므로 종목이 넉넉해야 한다
    ours = [row(c, d) for d in D for c in ['벤처', *banks]]
    basis = ob.Basis({}, {D[-2]: {'스팩': [100, 10_000, 0, 0, 0, 1, 0, 0, 0]}, D[-1]: {'스팩': [100, 10_000, 1000, 0, 0, 9, 0, 0, 0], '리츠': [100, 10_000, 30, 0, 0, 0, 0, 0, 0]}},
                     {'스팩': ('가스팩', 'spac', 'KOSDAQ'), '리츠': ('가리츠', 'reit', 'KOSPI')})
    now = {'벤처': 'G4030', **{c: 'G4010' for c in banks}}
    a, b = cl.sector_interest(ours, now, D[-1]), cl.sector_interest(ours + basis.market_rows(D), basis.mid_of(D[-1], now), D[-1])
    assert b['G4030']['tv_now'] == 1100 and b['G4030']['tv_avg5'] == 300 and b['G4030']['tv_avg20'] == 150 and b['G4030']['buy3_now'] == 2e6
    assert b['G4050']['tv_now'] == 30 and a['G4010'] == b['G4010'] and 'G4050' not in a
    # 산 금액은 판정일 값이 이미 들어와 있어도 하루 전 것, 평균은 세 투자자 × 5일 15칸 (원본 '업종비중' 시트의 식)
    assert b['G4030']['buy_date'] == D[-2] and b['G4030']['buy3_avg5'] == 6e6 / 15


# ── ③ 그날 소속 ──────────────────────────────────────────────────────────────

LISTS = {'from': D[0], 'mid': {'G4530': 'A B', 'G4520': 'C'}, 'wi': {'WI620': 'A B', 'WI610': 'C', 'WI500': 'K', 'WI300': 'P Q', 'WTI0401': 'C'}, 'etf': {'091160': 'A'}}
SMALL = {'A': 'G453010', 'B': 'G453010', 'N': 'G453010', 'C': 'G452010', 'K': 'G401010', 'P': 'G251010', 'Q': 'G251020', 'Z': 'G999999'}
MARKET = {'A': 'KOSPI', 'B': 'KOSDAQ', 'N': 'KOSDAQ', 'C': 'KOSPI', 'K': 'KOSPI', 'P': 'KOSDAQ', 'Q': 'KOSPI', 'Z': 'KOSDAQ', 'S': 'KOSDAQ', 'R': 'KOSPI'}


def test_members_follow_original_groups():
    m = ob.members(LISTS, SMALL, MARKET, {'S': 'spac', 'R': 'reit'})
    assert m['WI620'] == {'A', 'B', 'N'}                        # 목록에 아직 없는 N은 같은 소분류가 든 지수로
    assert m['G24530'] == m['WI262010'] == {'B', 'N'}           # 코스닥만
    assert m['WI500'] == {'K', 'R'} and m['IKR102'] == {'A'} and m['WTI0401'] == {'C'}
    assert m['WI30020'] == {'P'} and m['WI30010'] == {'Q'} and m['WI230020'] == {'P'}
    assert m['IKS001'] == {'A', 'C', 'K', 'Q', 'R'} and m['IKQ001'] == {'B', 'N', 'P', 'Z', 'S'}
    assert not any('Z' in v for k, v in m.items() if k != 'IKQ001')


def test_original_order_and_names():
    assert len(ob.INDEXES) == 70 and [x[0] for x in ob.INDEXES[:4]] == ['IKS001', 'IKQ001', 'WSI0103', 'WTI0501'] and ob.INDEXES[-1][1] == '생명보험'
    assert {x[2] for x in ob.INDEXES} == {'market', 'theme', 'etf', 'wi', 'small', 'sub'} and len(ob.ETFS) == 14 and len(ob.MIDS) == 28


def test_mid_of_the_day_beats_today():
    b = ob.Basis({D[0]: LISTS, D[5]: {**LISTS, 'mid': {'G4530': 'A B C'}}}, {}, {'R': ('가리츠', 'reit', 'KOSPI')})
    now = {'A': 'G4530', 'C': 'G4530', 'K': 'G4010'}
    assert b.mid_of(D[0], now)['C'] == 'G4520' and b.mid_of(D[6], now)['C'] == 'G4530'
    assert b.mid_of(D[0], now)['K'] == 'G4010' and b.mid_of(D[0], now)['R'] == 'G4050'
    assert b.list_of(D[3]) is b.lists[D[0]] and b.list_of('2026-08-01') is b.lists[D[0]] and ob.Basis({}, {}, {}).list_of(D[0]) is None


def test_missing_lists_are_carried_from_the_day_before():
    got = {'mid': {'G4530': 'A'}, 'wi': {}, 'miss': ['G4520', 'WI620']}
    r = ob.merge_lists(LISTS, got, {'091160': 'A B'}, D[1])
    assert r['from'] == D[1] and r['mid'] == {'G4530': 'A', 'G4520': 'C'} and r['wi'] == LISTS['wi'] and r['etf'] == {'091160': 'A B'} and r['miss']
    assert ob.merge_lists(LISTS, None, None, D[1])['from'] == D[0]                    # 당일 목록이 아직 없다 — 다음 회차에 다시 받는다


def test_holiday_or_not_yet_published_is_none(monkeypatch):
    monkeypatch.setattr(ob, '_list', lambda c, d: [])
    monkeypatch.setattr(ob.time, 'sleep', lambda s: None)
    assert ob.fetch_lists(D[0]) is None


# ── 매일 맞추기 ───────────────────────────────────────────────────────────────

@pytest.fixture
def ledger(monkeypatch):
    saved = {ob.LISTS: {d: {**LISTS, 'from': d} for d in D[:-1]}, ob.ROWS: {D[-2]: {'rows': {'S': [100, 1, 1, 0, 0, 0, 0, 0, 0]}, 'names': {'S': ['가스팩', 'spac', 'KOSDAQ']}}}}
    wrote = {}
    monkeypatch.setattr(ob, '_read', lambda sb, kind, since: {d: p for d, p in saved[kind].items() if d >= since})
    monkeypatch.setattr(ob, '_write', lambda sb, kind, by: wrote.setdefault(kind, by))
    monkeypatch.setattr(ob, 'prune_snapshot', lambda *a: True)
    monkeypatch.setattr(ob, 'WI28', ('WI620',))
    monkeypatch.setattr(ob, 'WTHEME', ('WTI0401',))
    monkeypatch.setattr(ob, 'fetch_etfs', lambda: {'091160': 'A B'})
    monkeypatch.setattr(ob, 'fetch_lists', lambda d: None)
    monkeypatch.setattr(ob, 'outside_codes', lambda active, pref=(): {'S': ('가스팩', 'spac', 'KOSDAQ')})
    monkeypatch.setattr(ob, 'fetch_outside', lambda codes, days, anchors: ({'S': {D[-1]: [100, 1, 5, 0, 0, 0, 0, 0, 0]}}, 0))
    return saved, wrote


def test_evening_uses_yesterdays_list_then_replaces_it(ledger, monkeypatch):
    saved, wrote = ledger
    b = ob.sync(None, {'A'}, D)
    assert set(wrote[ob.LISTS]) == {D[-1]} and b.lists[D[-1]]['from'] == D[-2] and b.lists[D[-1]]['etf'] == {'091160': 'A B'}
    assert set(wrote[ob.ROWS]) == {D[-1]} and wrote[ob.ROWS][D[-1]]['names'] == {'S': ['가스팩', 'spac', 'KOSDAQ']}
    saved[ob.LISTS][D[-1]] = b.lists[D[-1]]
    wrote.clear()
    asked = []
    monkeypatch.setattr(ob, 'fetch_lists', lambda d: asked.append(d) or {'mid': {'G4530': 'A'}, 'wi': {'WI620': 'A', 'WTI0401': 'C'}, 'miss': []})
    b = ob.sync(None, {'A'}, D)
    assert asked == [D[-1]] and b.lists[D[-1]]['from'] == D[-1] and b.lists[D[-1]]['mid']['G4530'] == 'A' and b.lists[D[-1]]['etf'] == {'091160': 'A B'}


def test_failures_fall_back_to_what_is_saved(ledger, monkeypatch):
    _, wrote = ledger

    def boom(*a):
        raise RuntimeError('끊김')
    for f in ('fetch_etfs', 'fetch_lists', 'outside_codes'):
        monkeypatch.setattr(ob, f, boom)
    b = ob.sync(None, {'A'}, D)
    assert b.lists[D[-1]]['mid'] == LISTS['mid'] and b.rows[D[-2]]['S'][2] == 1 and not wrote[ob.ROWS]


def test_merged_spac_is_not_counted_twice(ledger):
    b = ob.sync(None, {'A', 'S'}, D)
    assert all('S' not in r for r in b.rows.values()) or 'S' not in b.rows.get(D[-1], {})


def test_dry_run_writes_nothing(ledger):
    _, wrote = ledger
    ob.sync(None, {'A'}, D, dry=True)
    assert not wrote


# ── 업종지수 수급 ─────────────────────────────────────────────────────────────

def test_sums_use_the_days_own_members():
    moved = {**LISTS, 'wi': {**LISTS['wi'], 'WI620': 'A', 'WI610': 'B C'}}
    b = ob.Basis({D[0]: LISTS, D[1]: moved}, {D[1]: {'R': [10, 500, 0, 2, 3, 0, 0, 0, 0]}}, {'R': ('가리츠', 'reit', 'KOSPI')})
    small = {k: v for k, v in SMALL.items() if k != 'N'}
    ins = sf._inside(b, D[:3], small, MARKET)
    assert ins[D[1]] is ins[D[2]]                               # 목록이 같으면 함께 쓴다
    s = sf.defaultdict(lambda: sf.defaultdict(lambda: [0, 0, 0]))
    sf.add_up(s, [row('B', D[0], foreign_net_buy=5), row('B', D[1], foreign_net_buy=5, institution_net_buy=None), row('A', D[1], foreign_net_buy=None, institution_net_buy=None)], ins)
    sf.add_up(s, b.market_rows(D[:2]), ins)
    assert s['WI620'][D[0]] == [500, 10_000, 10_000] and s['WI620'][D[1]] == [0, 0, 10_000] and s['WI610'][D[1]] == [500, 10_000, 10_000]
    assert s['WI500'][D[1]] == [50, 500, 500]


def test_payload_round_trip_and_order():
    days = [f'2026-{m:02d}-{d:02d}' for m in (8, 9, 10, 11) for d in range(1, 21)]
    v = {d: [sf.EOK * (i % 7 - 3), 900 * sf.EOK, 1000 * sf.EOK] for i, d in enumerate(days)}
    p = sf.build({'WI620': dict(v), 'IKS001': dict(v), 'WI100': {days[0]: v[days[0]]}}, {'WI620': [('A', '가', 2 * sf.EOK), ('B', '나', 5 * sf.EOK)]})
    assert [t['etf'] for t in p['themes']] == ['IKS001', 'WI620'] and p['themes'][1]['stocks'] == [['B', '나', 5], ['A', '가', 2]]
    t = p['themes'][1]
    assert t['osc'][-1] is not None and t['gauge']['p'] is not None and len(t['net']) == len(p['dates']) == 80 and t['etf_name']
    assert sf.unpack(p)['WI620'] == v and sf.unpack(None) == {}


def test_newly_watched_index_is_fetched_for_recent_days_only(ledger, monkeypatch):
    """지수를 더하면(WI28 · WTHEME) 이미 맞춘 날도 사흘까지는 다시 받는다."""
    asked = []
    monkeypatch.setattr(ob, 'WI28', ('WI620', 'WI700'))
    monkeypatch.setattr(ob, 'fetch_lists', lambda d: asked.append(d) or {'mid': {'G4530': 'A'}, 'wi': {'WI620': 'A', 'WI700': 'T', 'WTI0401': 'C'}, 'miss': []})
    b = ob.sync(None, {'A'}, D)
    assert sorted(asked) == D[-3:] and b.lists[D[-1]]['wi']['WI700'] == 'T'


def test_preferred_shares_are_asked_for_theme_lists_and_kept_out_of_index_sums(ledger, monkeypatch):
    saved, _ = ledger
    saved[ob.LISTS][D[-2]]['wi'] = {**LISTS['wi'], 'WTI0401': 'A 005935'}
    seen = {}
    monkeypatch.setattr(ob, 'outside_codes', lambda active, pref: seen.update(pref=pref) or {'005935': ('가우', 'pref', 'KOSPI')})
    monkeypatch.setattr(ob, 'fetch_outside', lambda codes, days, anchors: ({'005935': {D[-1]: [100, 1, 5, 0, 0, 0, 0, 0, 0]}}, 0))
    b = ob.sync(None, {'A'}, D)
    assert seen['pref'] == {'005935'} and b.kinds['005935'] == 'pref' and '005935' in b.rows[D[-1]]
    row = b.lists[D[-2]]
    assert '005935' in ob.wi_sets(row, SMALL, b.kinds)['WTI0401']                       # 업종별 거래대금 표는 센다
    m = ob.members(row, SMALL, {**MARKET, '005935': 'KOSPI'}, b.kinds)
    assert not any('005935' in v for v in m.values()) and '005935' not in b.mid_of(D[-2], {'A': 'G4530'})


def test_closing_amount_of_the_judgement_day_is_kept(ledger):
    """15:45에 적은 거래대금은 저녁 · 다음 날 아침 값으로 덮지 않고, 하루가 지나면 확정값으로 바뀐다."""
    saved, wrote = ledger
    saved[ob.ROWS][D[-1]] = {'rows': {'S': [99, 2, 3, None, None, None, None, None, None]}, 'names': {'S': ['가스팩', 'spac', 'KOSDAQ']}}
    b = ob.sync(None, {'A'}, D)
    assert b.rows[D[-1]]['S'] == [100, 1, 3, 0, 0, 0, 0, 0, 0] == wrote[ob.ROWS][D[-1]]['rows']['S']
    b = ob.sync(None, {'A'}, [*D, '2026-12-31'])
    assert b.rows[D[-1]]['S'][2] == 5


def test_mark_close_asks_only_around_the_close(ledger, monkeypatch):
    import datetime as dt
    import managers
    saved, wrote = ledger
    today = ob.date.today().isoformat()
    saved[ob.ROWS] = {ob._back(today, 1): {'rows': {'S': [1] * 9, 'R': [1] * 9}, 'names': {'S': ['가스팩', 'spac', 'KOSDAQ'], 'R': ['가리츠', 'reit', 'KOSPI']}},
                      today: {'rows': {'R': [5, 6, 7, None, None, None, None, None, None]}, 'names': {'R': ['가리츠', 'reit', 'KOSPI']}}}
    asked = []

    class Kis:
        def call_api(self, tr_id, path, code):
            asked.append(code)
            return {'output': {'stck_prpr': '10', 'lstn_stcn': '100', 'acml_tr_pbmn': '777'}}
    monkeypatch.setattr(managers, 'kis_auth', Kis())
    clock = {'h': 18}

    class Now(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2026, 12, 28, clock['h'], 50, tzinfo=tz)
    monkeypatch.setattr(dt, 'datetime', Now)
    assert ob.mark_close(None) == 0 and not asked
    clock['h'] = 15
    assert ob.mark_close(None) == 1 and asked == ['S']
    assert wrote[ob.ROWS][today]['rows'] == {'R': [5, 6, 7, None, None, None, None, None, None], 'S': [10, 1000, 777, None, None, None, None, None, None]}
