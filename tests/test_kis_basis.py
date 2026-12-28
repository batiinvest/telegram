"""KRX 로그인 없이 KIS로 받는 지수 구성 · ETF 좌수 · ETF 구성 · 공매도 · 다음 날 아침 매수대금."""
import os
import sys
import types
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kis_etf      # noqa: E402
import kis_master   # noqa: E402


class Db:
    """표마다 행 목록을 들고 있는 흉내 DB — 거르기 · 차례 · 개수 · 덮어쓰기만 안다."""

    def __init__(self, **tables):
        self.t = {k: [dict(r) for r in v] for k, v in tables.items()}

    def table(self, name):
        return Q(self, name)


class Q:
    def __init__(self, db, name):
        self.db, self.name, self.f, self.o, self.n, self.write, self.neg, self.cnt = db, name, [], [], None, None, False, False

    @property
    def not_(self):
        self.neg = True
        return self

    def _add(self, fn):
        neg, self.neg = self.neg, False
        self.f.append((lambda r: not fn(r)) if neg else fn)
        return self

    def select(self, _c, count=None):
        self.cnt = bool(count)
        return self

    def eq(self, c, v): return self._add(lambda r: r.get(c) == v)
    def is_(self, c, _v): return self._add(lambda r: r.get(c) is None)
    def lt(self, c, v): return self._add(lambda r: r[c] < v)
    def lte(self, c, v): return self._add(lambda r: r[c] <= v)
    def gte(self, c, v): return self._add(lambda r: r[c] >= v)
    def in_(self, c, v): return self._add(lambda r: r[c] in v)
    def range(self, *_): return self

    def order(self, c, desc=False):
        self.o.append((c, desc))
        return self

    def limit(self, n):
        self.n = n
        return self

    def upsert(self, rows, on_conflict=''):
        self.write = ('put', rows if isinstance(rows, list) else [rows], on_conflict.split(','))
        return self

    def delete(self):
        self.write = ('del', None, None)
        return self

    def execute(self):
        rows = self.db.t.setdefault(self.name, [])
        if self.write and self.write[0] == 'put':
            for new in self.write[1]:
                rows[:] = [r for r in rows if any(r.get(k) != new.get(k) for k in self.write[2])] + [dict(new)]
            return types.SimpleNamespace(data=self.write[1], count=None)
        hit = [r for r in rows if all(f(r) for f in self.f)]
        if self.write:
            rows[:] = [r for r in rows if r not in hit]
        for c, desc in reversed(self.o):
            hit.sort(key=lambda r: r[c], reverse=desc)
        return types.SimpleNamespace(data=hit[:self.n], count=len(hit) if self.cnt else None)


# ── 종목 마스터 ───────────────────────────────────────────────────────────────

def line(code, name, tail, group='ST', **at):
    info = list(group.ljust(tail, '0' if tail == 221 else ' '))
    for pos, v in at.items():
        i = int(pos[1:])
        info[i:i + len(v)] = v
    return code.ljust(9) + f'KR7{code}00'.ljust(12) + name + ''.join(info)


def test_master_reads_group_index_and_shares():
    kospi = '\n'.join([
        line('005930', '삼성전자', 227, p2='1', p18='5', p113='000005919637922'),
        line('0126Z0', '삼성에피스홀딩스', 227, p2='2', p18='0', p113='000000000000100'),
        line('445290', 'KODEX 로봇액티브', 227, group='EF', p113='000000000012300'), 'x'])
    k = kis_master.parse(kospi, 'KOSPI', 227)
    s = k['005930']
    assert (s.name, s.group, s.size, s.k200, s.shares) == ('삼성전자', 'ST', '1', True, 5919637922000)
    assert not k['0126Z0'].k200 and k['445290'].shares == 12_300_000 and k['445290'].group == 'EF' and len(k) == 3
    q = kis_master.parse(line('247540', '에코프로비엠', 221, p35='Y') + '\n' + line('000250', '삼천당제약', 221, p35='N'), 'KOSDAQ', 221)
    assert q['247540'].kq150 and not q['000250'].kq150 and q['247540'].shares is None and not q['247540'].k200


def world(n200=200, n150=150, n100=100):
    out = {f'{i:06d}': kis_master.Row('KOSPI', f'가{i}', '', 'ST', '1' if i < n100 else '2', i < n200, False, 1000) for i in range(300)}
    out.update({f'9{i:05d}': kis_master.Row('KOSDAQ', f'나{i}', '', 'ST', '1', False, i < n150, None) for i in range(300)})
    return out


def test_index_members_stop_when_the_file_changed_shape():
    m = kis_master.index_members(world())
    assert {k: len(v) for k, v in m.items()} == {'k200': 200, 'kq150': 150, 'klarge': 100} and m['klarge'][0] == '000000'
    assert len(kis_master.index_members(world(n200=198))['k200']) == 198          # 합병 · 거래정지로 잠깐 모자란 날
    with pytest.raises(RuntimeError, match='k200'):
        kis_master.index_members(world(n200=0))


def test_sio_uses_the_members_it_is_given(monkeypatch):
    import collect_sio
    assert [k for k, _ in collect_sio.GROUPS] == list(kis_master.SIZE)


# ── 어느 날 값인가 ────────────────────────────────────────────────────────────

FRI, MON, TUE = '2026-12-18', '2026-12-21', '2026-12-22'


def test_belongs_waits_for_a_change_then_takes_it_next_morning():
    db = Db()
    assert kis_etf.belongs(db, 'x', MON, same=False, last=FRI, today=MON)            # 저녁에 바뀌어 있으면 그날 값
    assert not kis_etf.belongs(db, 'x', MON, same=False, last=FRI, today=TUE)        # 저녁에 본 적 없는 날은 모른다
    assert not kis_etf.belongs(db, 'x', MON, same=True, last=FRI, today=MON)         # 아직 앞날 그대로
    assert not kis_etf.belongs(db, 'x', MON, same=True, last=FRI, today=TUE)
    assert kis_etf.belongs(db, 'x', MON, same=False, last=FRI, today=TUE)            # 다음 날 아침에 바뀜
    assert kis_etf.belongs(db, 'x', TUE, same=False, last=MON, today=TUE)            # 앞날이 적혔으면 이어서 정상


@pytest.mark.parametrize('same', [True, False])
def test_belongs_reports_when_values_lag_more_than_a_day(same):
    db = Db()
    kis_etf.belongs(db, 'x', MON, same=True, last=FRI, today=MON)
    with pytest.raises(RuntimeError, match='밀려'):
        kis_etf.belongs(db, 'x', TUE, same=same, last=FRI, today=TUE)


# ── ETF 구성 ──────────────────────────────────────────────────────────────────

def answer(stocks, n, nav, cu, total):
    return {'output1': {'etf_cnfg_issu_cnt': str(n + 1), 'nav': str(nav), 'etf_cu_unit_scrt_cnt': str(cu), 'etf_cnfg_issu_avls': str(total)},
            'output2': [{'stck_shrn_iscd': c, 'hts_kor_isnm': c, 'etf_cu_unit_scrt_cnt': str(q), 'stck_prpr': str(p), 'etf_cnfg_issu_avls': str(q * p)}
                        for c, q, p in stocks] + [{}]}


def test_components_counts_cash_out_and_drops_empty_lines():
    got = kis_etf.parse_components(answer([('005930', 10, 100), ('000660', 5, 300)], 2, 52, 50, 1))
    assert got['n'] == 2 and got['nav_cu'] == 2600 and [s['code'] for s in got['stocks']] == ['005930', '000660']
    assert kis_etf.parse_components({'output1': {}, 'output2': [{}]}) is None and kis_etf.parse_components(None) is None


def test_active_rows_use_official_close_and_order_like_krx():
    import collect_active_etf as ae
    comp = kis_etf.parse_components(answer([('A00001', 10, 100), ('A00002', 5, 300)], 2, 52, 50, 1))
    rows = ae.rows_of(MON, 'E', comp, {'A00001': 200}, {'A00001': ('가', 'STK'), 'A00002': ('나', 'KSQ'), ae.CASH: ('원화예금', None)})
    assert [(r['item_code'], r['amount'], r['seq'], r['mkt']) for r in rows] == [
        ('A00001', 2000, 1, 'STK'), ('A00002', 1500, 2, 'KSQ'), (ae.CASH, -900, 3, None)]
    assert rows[-1]['item_name'] == '원화예금' and rows[0]['weight'] == 76.92          # 2000 / 2600 — 현금까지 넣은 분모


def test_active_rows_fold_everything_beyond_the_top_30():
    import collect_active_etf as ae
    stocks = [(f'A{i:05d}', 1, 1000 - i) for i in range(30)]
    top = sum(p for _, _, p in stocks)
    d = answer(stocks, 45, 4000, 10, 0)
    d['output1']['etf_cnfg_issu_avls'] = str((top + 5000) / 10_000)
    rows = ae.rows_of(MON, 'E', kis_etf.parse_components(d), {c: p * 2 for c, _, p in stocks}, {})
    rest, cash = rows[-2:]
    assert len(rows) == 32 and rest['item_code'] == ae.REST and rest['item_name'] == '그 밖 15종목'
    assert rest['amount'] == 10_000 and cash['amount'] == 40_000 - 2 * top - 10_000    # KIS 현재가로 잰 합을 공식 종가로 맞춤


def test_same_composition_ignores_names_moving_in_and_out_of_the_top_30():
    import collect_active_etf as ae
    comp = {'E': {'stocks': [{'code': 'A', 'qty': 10.0}, {'code': 'B', 'qty': 3.0}]}}
    assert ae.same_as(comp, {'E': {'A': ('가', 10, None), 'C': ('다', 1, None)}})
    assert not ae.same_as(comp, {'E': {'A': ('가', 11, None)}})


# ── ETF 좌수 ──────────────────────────────────────────────────────────────────

@pytest.fixture
def shares(monkeypatch):
    import collect_etf_shares as es
    import market_close
    days = ['2026-12-21', '2026-12-22', '2026-12-23', '2026-12-24', '2026-12-28']
    state = types.SimpleNamespace(day=days[-1], now={f'E{i}': [f'KODEX 업종{i}', 100 + i] for i in range(3)}, today=days[-1])
    db = Db(market_data=[{'stock_code': '005930', 'base_date': d} for d in days],
            market_snapshot=[{'kind': es.RAW, 'base_date': '2026-12-24', 'payload': {'etf': {f'E{i}': [f'KODEX 업종{i}', 100] for i in range(3)}}}])
    monkeypatch.setattr(es, 'get_supabase_client', lambda: db)
    monkeypatch.setattr(market_close, 'latest_full_day', lambda sb: (state.day, 2500))
    monkeypatch.setattr(es, 'fetch_now', lambda: state.now)
    monkeypatch.setattr(kis_etf, 'kst_today', lambda: date.fromisoformat(state.today))
    seen = []
    monkeypatch.setattr(es, 'compute', lambda hist, ds: seen.append((hist, ds)) or {
        'asof': ds[-1], 'observations': len(ds), 'n_etf': 3, 'n_target': 3, 'sort_basis': '1일', 'n_positive': 2, 'table': []})
    return es, db, state, seen


def kinds(db, kind):
    return [r['base_date'] for r in db.t['market_snapshot'] if r['kind'] == kind]


def test_shares_pile_up_day_by_day(shares):
    es, db, state, seen = shares
    assert es.run()['payload']['asof'] == '2026-12-28'
    assert seen[0][1] == ['2026-12-24', '2026-12-28'] and seen[0][0][0]['E1'] == ('KODEX 업종1', 100)      # 성탄절을 건너 이어지는 거래일
    assert kinds(db, es.RAW) == ['2026-12-24', '2026-12-28'] and kinds(db, es.KIND) == ['2026-12-28']
    assert es.run() == {'date': '2026-12-28', 'done': True} and len(seen) == 1                            # 다시 돌아도 그대로


def test_shares_do_not_write_yesterdays_values_as_todays(shares):
    es, db, state, seen = shares
    state.now = {f'E{i}': [f'KODEX 업종{i}', 100] for i in range(3)}
    assert es.run()['waiting'] and not seen and kinds(db, es.RAW) == ['2026-12-24']
    state.today, state.now = '2026-12-29', {**state.now, 'E0': ['KODEX 업종0', 130]}                        # 다음 날 아침에 바뀜
    assert es.run()['payload']['asof'] == '2026-12-28' and seen[0][0][1]['E0'] == ('KODEX 업종0', 130)


def test_shares_never_span_a_missing_day(shares):
    es, db, state, seen = shares
    db.t['market_snapshot'][0]['base_date'] = '2026-12-23'                    # 12-24를 못 받음
    assert es.run()['waiting'] and not seen and '2026-12-28' in kinds(db, es.RAW)
    assert es.joined(['a', 'b', 'c', 'd'], {'a': 1, 'c': 1, 'd': 1}) == ['c', 'd']


# ── 공매도 ────────────────────────────────────────────────────────────────────

@pytest.fixture
def short(monkeypatch):
    cs = pytest.importorskip('collect_short')
    db = Db(companies=[{'code': c, 'is_monitored': True} for c in ('005930', '000660')], short_selling_history=[])
    data = {}

    def call(tr_id, path, code, extra_params):
        a, b = extra_params['FID_INPUT_DATE_1'], extra_params['FID_INPUT_DATE_2']
        assert extra_params['FID_COND_MRKT_DIV_CODE'] == 'UN'
        return {'output2': [{}] + [{'stck_bsop_date': d, 'ssts_vol_rlim': str(r), 'ssts_cntg_qty': str(v), 'acml_vol': str(t)}
                                   for d, r, v, t in data.get(code, []) if a <= d <= b]}
    monkeypatch.setitem(sys.modules, 'managers', types.SimpleNamespace(kis_auth=types.SimpleNamespace(call_api=call)))
    monkeypatch.setattr(cs, 'get_supabase_client', lambda: db)
    monkeypatch.setattr(cs, 'fetch_all_pages', lambda q: q.execute().data)
    monkeypatch.setattr(cs, 'batch_upsert', lambda sb, t, rows, key, chunk: len(sb.table(t).upsert(rows, on_conflict=key).execute().data))
    return cs, db, data


def test_short_waits_until_today_is_really_there(short):
    cs, db, data = short
    old = [('20261223', 1.5, 10, 100), ('20261222', 1.0, 9, 100)]
    data.update({'005930': list(old), '000660': list(old)})
    assert cs.run('20261224') == 'wait' and not db.t['short_selling_history']
    data['005930'].append(('20261224', 0, 0, 100))                             # 줄은 생겼지만 아직 0
    assert cs.run('20261224') == 'wait'
    data['005930'][-1], data['000660'] = ('20261224', 2.0, 20, 100), old + [('20261224', 3.0, 30, 0), ('20261221', 1, 1, 0)]
    assert cs.run('20261224') == 'saved'
    got = db.t['short_selling_history']
    assert {r['base_date'] for r in got} == {'2026-12-22', '2026-12-23', '2026-12-24'} and len(got) == 5      # 거래 없던 날은 뺌
    data['000660'][2] = ('20261224', 3.0, 30, 100)
    assert cs.run('20261224') == 'saved' and cs.run('20261224') == 'have'       # 모자란 날은 다시 받고, 다 찬 날은 건너뜀


def test_short_is_not_ready_when_only_some_stocks_arrived():
    cs = pytest.importorskip('collect_short')
    row = lambda d, v: {'base_date': d, 'short_volume': v}
    prev = [row('2026-12-23', 5)] * 10
    assert not cs.is_ready(prev + [row('2026-12-24', 5)] * 4 + [row('2026-12-24', 0)] * 6, '2026-12-24')
    assert cs.is_ready(prev + [row('2026-12-24', 5)] * 5, '2026-12-24') and not cs.is_ready(prev, '2026-12-24')


# ── 다음 날 아침 매수대금 ─────────────────────────────────────────────────────

@pytest.fixture
def morning(monkeypatch):
    import collect_flow_empty as fe
    import collect_leading
    import market_close
    db = Db(market_data=[{'stock_code': c, 'base_date': FRI, 'foreign_buy_amt': None, 'pef_buy_amt': None} for c in 'ABC'],
            market_snapshot=[])
    did = []

    def sync(sb, codes):
        did.append('sync')
        for r in db.t['market_data']:
            r.update(foreign_buy_amt=1, pef_buy_amt=0)

    def lead(keep_rs=False):
        did.append(('lead', keep_rs))
        return {'info': {}}
    monkeypatch.setattr(fe, 'get_supabase_client', lambda: db)
    monkeypatch.setattr(fe, '_active_companies', lambda sb: [{'code': c} for c in 'ABC'])
    monkeypatch.setattr(fe, 'sync_buy', sync)
    monkeypatch.setattr(fe, 'run', lambda sync: did.append(('concept', sync)) or 3)
    monkeypatch.setattr(collect_leading, 'run', lead)
    monkeypatch.setattr(market_close, 'latest_full_day', lambda sb: (FRI, 3))
    return fe, db, did


def test_morning_fills_buys_then_redoes_that_day_once(morning):
    fe, db, did = morning
    assert fe.finish_day()['buy'] and did == ['sync', ('concept', False), ('lead', True)]
    assert fe.finish_day()['skip'] == '이미 끝남' and len(did) == 3
    assert [(r['kind'], r['base_date']) for r in db.t['market_snapshot']] == [('finish_day', FRI)]


def test_morning_runs_again_when_it_broke_halfway(morning, monkeypatch):
    import collect_leading
    fe, db, did = morning
    ok = collect_leading.run
    monkeypatch.setattr(collect_leading, 'run', lambda keep_rs=False: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        fe.finish_day()
    monkeypatch.setattr(collect_leading, 'run', ok)
    assert fe.finish_day()['buy'] and did[-1] == ('lead', True)


def test_morning_leaves_verdicts_alone_once_a_new_day_started(morning):
    fe, db, did = morning
    db.t['market_data'].append({'stock_code': 'A', 'base_date': MON, 'foreign_buy_amt': None, 'pef_buy_amt': None})
    assert '저녁' in fe.finish_day()['skip'] and did == ['sync']


def test_morning_fails_loudly_when_kis_has_nothing(morning, monkeypatch):
    fe, db, did = morning
    monkeypatch.setattr(fe, 'sync_buy', lambda sb, codes: did.append('sync'))
    with pytest.raises(RuntimeError, match='매수대금'):
        fe.finish_day()
    assert did == ['sync']


def test_stored_strength_is_reused(monkeypatch):
    import collect_leading as cl
    db = Db(market_data=[{'stock_code': 'A', 'base_date': FRI, 'lead_flags': {'rs': 71, 'rsm': 3, 'sv': {'x': 1}}},
                         {'stock_code': 'B', 'base_date': FRI, 'lead_flags': {'rs': None}}, {'stock_code': 'C', 'base_date': FRI, 'lead_flags': None}])
    monkeypatch.setattr(cl, 'fetch_all_pages', lambda q: q.execute().data)
    assert cl._stored_rs(db, FRI) == ({'A': (71, 3), 'B': (None, None)}, {'A': {'x': 1}})
