# -*- coding: utf-8 -*-
"""정답지 시험 — 원본에 저장된 숫자와 우리 계산을 견준다 (2026-12-27). 계산 식이나 재료를 바꾸면 반드시 돌릴 것.

정답지에는 원본의 숫자가 들어 있어 저장소와 서버에 올리지 않는다 — 사용자 PC의 '원본 정답지/answers.json.gz'에만 있고, 없으면 건너뛴다.
다른 곳에 두었으면 환경변수 BATI_ANSWERS로 알려 준다. 만든 방법과 지금 점수는 docs/original_logic.md 6.
아래 기준 수는 지금 맞는 칸 수다. 점수가 오르면 기준도 올리고, 내려가면 바꾼 것을 되돌린다.
"""
import gzip
import json
import os
import shutil
import subprocess

import pytest

import collect_leading as cl
import collect_sector_flow as sf
import collect_sector_market as sm
import original_basis as ob

HERE = os.environ.get('BATI_ANSWERS') or os.path.join(os.path.expanduser('~'), 'OneDrive', '앱', 'BatiInvest', '원본 정답지', 'answers.json.gz')
pytestmark = pytest.mark.skipif(not os.path.exists(HERE), reason='원본 정답지가 이 컴퓨터에 없음')
COLS = ('stock_code', 'base_date', 'price', 'market_cap', 'trading_value', 'foreign_net_buy', 'institution_net_buy', 'pef_buy_amt', 'trust_buy_amt', 'pension_buy_amt')


@pytest.fixture(scope='module')
def key():
    with gzip.open(HERE, 'rt', encoding='utf-8') as f:
        return json.load(f)


@pytest.fixture(scope='module')
def day(key):
    q = key['d0928']
    basis = ob.Basis(q['lists'], q['outside'], {c: tuple(v) for c, v in q['names'].items()})
    return q, basis, [dict(zip(COLS, r)) for r in q['rows']]


def test_sector_trading_value(key, day):
    q, basis, rows = day
    now = {c: s[:5] for c, s in q['small'].items()}
    every, mids = rows + basis.market_rows(q['days']), basis.mid_of(q['target'], now)
    got = cl.sector_interest(every, mids, q['target'])
    after = cl.sector_interest(every, mids, '2026-09-29')          # 다음 거래일에서 보면 09-28 것이 '하루 전'
    gaps, buys = [], 0
    for mid, (*tv, buy) in key['answers']['sector'].items():
        for k, o in zip(('tv_now', 'tv_avg5', 'tv_avg20'), tv):
            gaps.append(abs(got[mid][k] / 1e8 / o - 1))
        buys += after[mid]['buy_date'] == q['target'] and abs(after[mid]['buy3_now'] / 1e8 - buy) <= max(1, .02 * buy)
    assert len(gaps) == 84 and sum(g <= .005 for g in gaps) >= 82 and max(gaps) <= .02
    assert buys == 28                                            # 연기금 · 사모 · 투신 하루 매수대금(09-28 하루치 자료)


def test_sector_buy_columns_are_the_original(key, day):
    """'업종비중' 시트가 보여 주는 두 칸 — 하루 전 거래일에 산 금액, 그 금액 − 세 투자자 × 5일 15칸의 평균."""
    path = os.path.join(os.path.dirname(HERE), 'sector_buy.json.gz')
    if not os.path.exists(path):
        pytest.skip('정답지에 업종 매수 칸이 없음')
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        ans = json.load(f)
    q, basis, rows = day
    now = {c: s[:5] for c, s in q['small'].items()}
    got = cl.sector_interest(rows + basis.market_rows(q['days']), basis.mid_of(q['target'], now), q['target'])
    assert ans['target'] == q['target'] and len(ans['answers']) == 28
    gaps = []
    for mid, (_d5, _d20, buy, over) in ans['answers'].items():
        g = got[mid]
        assert g['buy_date'] == ans['buy_date'] == '2026-09-23'
        gaps.append(max(abs(g['buy3_now'] / 1e8 - buy), abs((g['buy3_now'] - g['buy3_avg5']) / 1e8 - over)))
    # 나머지 하나는 다각화된금융(1.5억) — 09-28 뒤에 만든 우리 명단에 없는 코스닥 종목 몫. 식이 아니라 재료의 차이
    assert sum(g <= .1 for g in gaps) >= 27 and max(gaps) <= 2


def test_sector_index_flow(key, day):
    q, basis, rows = day
    # 그날 소분류 — answers의 small은 뒤에 받은 것이라 몇 종목이 다르다(sector_tv 정답지에 바로잡아 둠)
    path = os.path.join(os.path.dirname(HERE), 'sector_tv.json.gz')
    if not os.path.exists(path):
        pytest.skip('정답지에 그날 소분류가 없음')
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        small = {c: v for c, v in json.load(f)['small'].items() if c in q['small']}
    ins = sf._inside(basis, q['days'], small, q['market'])
    s = sf.defaultdict(lambda: sf.defaultdict(lambda: [0, 0, 0]))
    sf.add_up(s, rows, ins)
    sf.add_up(s, basis.market_rows(q['days']), ins)
    ans, last, near, sign, n = key['answers']['index'], q['target'], 0, 0, 0
    assert len(ans) == 70
    for k, by in ans.items():
        near += k[:4] not in ('IKS0', 'IKQ0') and abs(s[k][last][2] / 1e8 / by[last][0] - 1) <= .005
        for i in range(4, len(q['days'])):
            a, b = sum(s[k][d][0] for d in q['days'][i - 4:i + 1]), by[q['days'][i]][1]      # 원본 칸은 이미 5일 누적
            n, sign = n + 1, sign + ((a > 0) == (b > 0))
    assert near >= 65                                            # 68개 중 — 나머지 셋은 고배당 70 · 30종목까지만 보이는 ETF · 코스닥 우주항공
    assert abs(s['IKS001'][last][2] / 1e8 / ans['IKS001'][last][0] - 1) < .0001 and abs(s['IKQ001'][last][2] / 1e8 / ans['IKQ001'][last][0] - 1) < .0005
    assert sign / n >= SIGN, f'{sign}/{n}'


SIGN = .989          # 1,108 / 1,120


def test_buy_lists_and_rising_trading_value(key):
    hit = {'buy': [0, 0], 'up': [0, 0]}
    for d, ans in key['answers']['lists'].items():
        rows = [dict(zip(('stock_code', 'market_cap', 'trading_value', 'price_change_rate', 'pef_buy_amt', 'trust_buy_amt', 'pension_buy_amt', 'foreign_buy_amt'), r))
                for r in key['lists_rows'][d]]
        got = cl.buy_lists(rows)
        for k in 'caf':
            hit['buy'][0] += len(set(ans[k]) & set(got[k][:ans['n'][k]]))
            hit['buy'][1] += len(ans[k])
        up = [r['stock_code'] for r in sorted((r for r in rows if r['trading_value'] and (r['price_change_rate'] or 0) > 0), key=lambda r: -r['trading_value'])[:ans['n']['u']]]
        hit['up'][0] += len(set(ans['u']) & set(up))
        hit['up'][1] += len(ans['u'])
    assert hit['buy'][0] / hit['buy'][1] >= BUY and hit['up'][0] / hit['up'][1] >= UP, hit


BUY, UP = .98, .89     # 292 / 296 · 168 / 188 — 거래대금 목록은 원본이 장중에 뽑은 날이 있어 시각이 다르다


# ── 업종 쏠림지수 · 상관관계 (정답지 = 같은 폴더의 crowd.json.gz) ─────────────────────
CROWD = os.path.join(os.path.dirname(HERE), 'crowd.json.gz')
NAMES = ('spread', 'spread_idx', 'macd', 'sig', 'osc')


@pytest.fixture(scope='module')
def crowd():
    if not os.path.exists(CROWD):
        pytest.skip('쏠림지수 정답지가 이 컴퓨터에 없음')
    with gzip.open(CROWD, 'rt', encoding='utf-8') as f:
        return json.load(f)


def _gap(crowd, got, k, days):
    return max(abs(got[d][NAMES[k]] - crowd['ans'][d][k]) for d in days if crowd['ans'][d][k] is not None)


def test_crowding_formula_is_the_original(crowd, monkeypatch):
    """원본 재료를 넣으면 다섯 칸이 모두 원본 숫자다 — 우리 식에 원본과 다른 곳이 없다"""
    monkeypatch.setattr(sm, 'CORR_N', 10 ** 6)
    before = {c: {'2021-11-02': 1.0, **v} for c, v in crowd['close'].items()}          # 원본 표의 첫 줄에도 등락률이 있다
    got = {r['base_date']: r for r in sm.compute(before, crowd['ret'])}
    assert sorted(got) == sorted(crowd['ans']) and len(got) == 1199
    for k in range(5):
        assert _gap(crowd, got, k, got) < 1e-4                                          # 우리는 여섯째 자리(지수화는 넷째)까지 적는다


def test_crowding_from_our_source(crowd):
    """우리가 받는 재료로도 같은 말을 하나 — 전날보다 오르고 내린 방향, 최근 값, 상관관계"""
    out = sm.compute(crowd['grid_close'], crowd['grid_ret'], '2025-07-01')
    got = {r['base_date']: r for r in out}
    late = [d for d in sorted(crowd['ans']) if d in got]
    assert len(late) == 304 and _gap(crowd, got, 4, late) < .0005
    ans = [crowd['ans'][d][4] for d in late]
    assert all((got[b]['osc'] > got[a]['osc']) == (y > x) for a, b, x, y in zip(late, late[1:], ans, ans[1:]))
    assert max(abs(got[d]['corr30'] - crowd['corr'][d]) for d in late) < .0002


# ── 꾸준히 오른 종목 · 코스닥 업종 상관관계 (정답지 = 같은 폴더의 momentum_kosdaq.json.gz) ──────────
MK = os.path.join(os.path.dirname(HERE), 'momentum_kosdaq.json.gz')


@pytest.fixture(scope='module')
def mk():
    if not os.path.exists(MK):
        pytest.skip('모멘텀 · 코스닥 상관 정답지가 이 컴퓨터에 없음')
    with gzip.open(MK, 'rt', encoding='utf-8') as f:
        return json.load(f)


def test_stock_momentum_table_is_the_original(mk):
    """원본 자료 엑셀 셋(2026-09-28)에 원본 코드를 돌려 나온 표와 600칸 모두 같다. 원본 엑셀에는 결과가 저장돼 있지 않다."""
    import stock_momentum as mo
    for k, v in mk['momentum'].items():
        closes = {c: {d: p for d, p in zip(v['days'], px) if p} for c, px in v['px'].items()}      # 상장 전 0은 빈칸
        days, table, _ = mo.rank(closes, v['days'])
        assert len(days) == 10 and table == v['top'], k


def test_kosdaq_corr_formula_is_the_original(mk):
    """원본이 저장한 코스닥 업종지수를 넣으면 원본 상관관계 1,169일과 모두 같다"""
    import kosdaq_corr as kc
    q = mk['kosdaq']
    ret = {b: [y / x - 1 for x, y in zip(q['close'][a], q['close'][b])] for a, b in zip(q['days'], q['days'][1:])}
    got = dict(zip(*kc.corr_series(ret)))
    both = [d for d in q['corr'] if d in got]
    assert len(both) == 1169 and max(abs(got[d] - q['corr'][d]) for d in both) < 1e-5


# ── 눌림 뒤 반등 · 정배열 · 짝 종목 괴리 (정답지 = 같은 폴더의 stock_tables.json.gz) ─────────────
ST = os.path.join(os.path.dirname(HERE), 'stock_tables.json.gz')


@pytest.mark.skipif(not os.path.exists(ST), reason='종목 표 정답지가 이 컴퓨터에 없음')
def test_stock_tables_are_the_original():
    """원본 자료 엑셀 셋(2026-09-28)에 원본 코드를 돌린 결과와 종목 · 차례 · 값이 모두 같다 — 상장 전은 우리 종가 이력처럼 없는 채로 넣는다."""
    pytest.importorskip('pandas')
    import collect_leading as cl
    import stock_tables as st
    with gzip.open(ST, 'rt', encoding='utf-8') as f:
        ans = json.load(f)
    for k, v in ans.items():
        closes = {c: {d: p for d, p in zip(v['days'], col) if p > 0} for c, col in v['px'].items()}
        kospi, last = dict(zip(v['days'], v['kospi'])), v['days'][-1]
        rs = {c: (cl.stock_rs(x, kospi, last) or (None,))[0] for c, x in closes.items()}
        assert rs == {c: v['rs'].get(c) for c in closes}, k                  # 상장 60일째인 매드업은 값이 있고 52일째인 레메디는 없다
        px = st.frame(closes, v['days'])
        got = st.pullback(px, rs, v['vol'])
        assert [r[0] for r in got] == [r[0] for r in v['pull']] and len(got) == 30, k
        assert max(abs(g[1] - a[1]) for g, a in zip(got, v['pull'])) <= .0051
        assert st.pairs(px) == v['pair'], k
        al = {r[0]: r[1:] for r in st.alignment(px)}
        assert al.keys() == v['align'].keys() and all(al[c][:2] == a[:2] and abs(al[c][2] - a[2]) <= .0051 for c, a in v['align'].items()), k


# ── 종목별 거래대금 변화 (정답지 = 같은 폴더의 trading_change.json.gz) ─────────────────────
TC = os.path.join(os.path.dirname(HERE), 'trading_change.json.gz')


@pytest.mark.skipif(not os.path.exists(TC), reason='거래대금 변화 정답지가 이 컴퓨터에 없음')
def test_trading_change_is_the_original():
    """원본 「거래비중」에 저장된 네 칸(2026-09-28)과 모든 종목이 같다 — 오늘 거래대금은 원본이 쓴 그날 저녁 값."""
    import trading_change as tc
    with gzip.open(TC, 'rt', encoding='utf-8') as f:
        q = json.load(f)
    cols = ('stock_code', 'base_date', 'trading_value', 'market_cap', 'pef_buy_amt', 'trust_buy_amt', 'pension_buy_amt')
    p = tc.compute([dict(zip(cols, r)) for r in q['rows']], q['target'], top=10000)
    got = {r[0]: r[1:5] for r in p['rows']}
    assert p['buy_date'] == '2026-09-23' and got.keys() == q['answers'].keys() and len(got) >= 687
    # 큰 종목은 확정값과 원본의 끝자리가 조금 다르다 — 견준 금액의 0.5% 또는 5천만원 안
    size = {r[0]: r[2] / 1e8 for r in q['rows'] if r[1] == q['target']}
    for c, a in q['answers'].items():
        assert all(abs(g - x) <= max(.5, .005 * size[c]) for g, x in zip(got[c], a)), (c, got[c], a)
    top = lambda v: sorted(v, key=lambda c: -v[c][0])[:50]                                      # noqa: E731
    assert top(got) == top(q['answers'])


def test_sector_trading_change_is_the_original(key):
    """'업종비중' 시트 세 장(전체 117줄 · 코스닥 114줄 · 업종지수와 테마 81줄)의 네 칸 — sector_tv.py"""
    import sector_tv as tv
    path = os.path.join(os.path.dirname(HERE), 'sector_tv.json.gz')
    if not os.path.exists(path):
        pytest.skip('정답지에 업종 거래대금 세 장이 없음')
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        s = json.load(f)
    q, t = key['d0928'], s['target']
    lists = {**q['lists'], t: {**q['lists'][t], 'wi': {**q['lists'][t]['wi'], **s['lists']}}}
    outside = {d: {**v, **{c: r[d] for c, r in s['pref'].items() if d in r}} for d, v in q['outside'].items()}
    basis = ob.Basis(lists, outside, {**{c: tuple(v) for c, v in q['names'].items()}, **{c: (c, 'pref', 'KOSPI') for c in s['pref']}})
    p = tv.compute([dict(zip(COLS, r)) for r in q['rows']] + basis.market_rows(q['days']), basis, s['small'], {**q['market'], **s['market']}, t)
    assert p['buy_date'] == '2026-09-23'
    hit = {}
    for tab, ans in s['answers'].items():
        got = {('G2' + r[0][1:] if tab == 'ksq' else r[0]): r[2:] for r in p[tab]}
        assert set(got) == set(ans)
        n = [0, 0, 0, 0, 0]                                  # 거래대금 두 칸 · 산 금액 두 칸 · 견준 줄 수
        for k, o in ans.items():
            if got[k][0] is None:                            # 종목이 없는 줄 — 원본에는 0이나 엉뚱한 값
                assert o[2:] == [0, 0]
                continue
            near = max(1, .005 * s['size'][tab][k])          # 거래대금은 그 업종 거래대금의 0.5%까지(받은 시각이 조금 다름)
            for i in range(4):
                n[i] += abs(got[k][i] - o[i]) <= (near if i < 2 else .2)
            n[4] += 1
        hit[tab] = n
    assert hit['wics'][4] == 116 and hit['ksq'][4] == 105 and hit['wi'][4] == 81
    assert hit == TV3, hit


# 못 맞춘 칸 — 거래대금: 코스닥 보험 · 손해보험(원본의 평균이 0), 고배당 70(원본의 오늘 값이 제 평균과 어긋남), 게임 테마 20일 하나
# 산 금액: 창업투자가 든 줄 셋씩 · 업종지수 둘(우리 명단에 없는 스팩 한 종목 1.4억)
TV3 = {'wics': [116, 116, 113, 113, 116], 'ksq': [103, 103, 102, 102, 105], 'wi': [80, 79, 79, 79, 81]}


# ── 종목 수급 위치 (정답지 = 같은 폴더의 flow_position.json.gz) ─────────────────────────
FP = os.path.join(os.path.dirname(HERE), 'flow_position.json.gz')


@pytest.mark.skipif(not os.path.exists(FP), reason='수급 위치 정답지가 이 컴퓨터에 없음')
@pytest.mark.parametrize('last, zone, empty, extra', [('2026-12-23', 22, 8, ['950170']), ('2026-10-28', 39, 16, [])])
def test_flow_position_is_the_original(last, zone, empty, extra):
    """원본 1400종목 파일의 순매수 금액 · 시가총액을 우리 표의 모양(거래 없던 날 0, 멈춘 날 0/0, 그날만 표시)으로 넣은 결과.

    지난 날에 한쪽 투자자만 빈칸인 종목(약 120)을 빼면 전부 같다. 그 지난 빈칸은 KIS가 가려 주지 않아 0으로 센다 — 남은 차이는 이것뿐이다."""
    import collect_flow_empty as fe
    with gzip.open(FP, 'rt', encoding='utf-8') as f:
        q = json.load(f)[last]
    dates, cut = q['dates'], q['dates'][-fe.SPAN]
    band = lambda p: sum(p >= t for t in (10, 25, 75, 90))                                      # noqa: E731
    n = far = gone = 0
    ours = []
    for c, s in q['stocks'].items():
        days = {d: {'f': f or 0, 'i': i or 0, 'p': 1, 'cap': cap, 'v': None if f is None and i is None else 1}
                for d, f, i, cap in zip(dates, s['f'], s['i'], s['cap']) if cap}
        tag = ('f' if s['f'][-1] is None else '') + ('i' if s['i'][-1] is None else '')
        if tag and dates[-1] in days:
            days[dates[-1]]['b'] = tag
        got = (fe._stat(days, dates, cut)[0] or {}).get('gauge', {}).get('p')
        if s['p'] is None:
            ours += [c] if got is not None else []
            continue
        assert got is not None, c
        p = s['p'] * 100
        far += band(p) != band(got)
        gone += (p < fe.POS_EMPTY) != (got < fe.POS_EMPTY)
        if not any((f is None) != (i is None) for f, i in zip(s['f'][:-1], s['i'][:-1])):
            n += 1
            assert abs(got - p) <= .0501, (c, got, p)
    assert n >= 1230 and far <= zone and gone <= empty and ours == extra


# ── 투자노트 추정 목표가 · PBR (정답지 = 같은 폴더의 valuation.json.gz) — 식이 앱(js)에 있어 node로 돌린다 ───
VA = os.path.join(os.path.dirname(HERE), 'valuation.json.gz')
APP_JS = os.path.join(os.path.dirname(HERE), '..', 'BatiInvest', 'js', 'watchlist.js')


@pytest.mark.skipif(not (os.path.exists(VA) and os.path.exists(APP_JS) and shutil.which('node')),
                    reason='투자노트 정답지 · 앱 저장소 · node 가운데 하나가 이 컴퓨터에 없음')
def test_note_valuation_is_the_original():
    with gzip.open(VA, 'rt', encoding='utf-8') as f:
        a = json.load(f)
    with open(APP_JS, encoding='utf-8') as f:
        src = f.read()
    i = src.index('function _wlValuation(')
    js = src[i:src.index('\n}\n', i) + 3] + ('const r = JSON.parse(require("fs").readFileSync(0, "utf8"));'
                                             'console.log(JSON.stringify(r.map(_wlValuation)));')
    out = json.loads(subprocess.run(['node', '-e', js], input=json.dumps(a['rows']), capture_output=True,
                                    text=True, encoding='utf-8', check=True, timeout=30).stdout)
    n = dict.fromkeys(('pbrNow', 'tpb', 'tpe', 'estTp'), 0)
    for r, v in zip(a['rows'], out):
        for k in n:
            w = r['w'][k]
            if not w or (k != 'pbrNow' and not r['tp']) or (k == 'estTp' and r['nm'] in a['edited']):
                continue
            assert v[k] == pytest.approx(w, rel=1e-6), (r['nm'], k)
            n[k] += 1
    assert n == {'pbrNow': 416, 'tpb': 301, 'tpe': 301, 'estTp': 284}
