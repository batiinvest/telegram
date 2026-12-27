# -*- coding: utf-8 -*-
"""정답지 시험 — 원본에 저장된 숫자와 우리 계산을 견준다 (2026-12-27). 계산 식이나 재료를 바꾸면 반드시 돌릴 것.

정답지에는 원본의 숫자가 들어 있어 저장소와 서버에 올리지 않는다 — 사용자 PC의 '원본 정답지/answers.json.gz'에만 있고, 없으면 건너뛴다.
다른 곳에 두었으면 환경변수 BATI_ANSWERS로 알려 준다. 만든 방법과 지금 점수는 docs/original_logic.md 6.
아래 기준 수는 지금 맞는 칸 수다. 점수가 오르면 기준도 올리고, 내려가면 바꾼 것을 되돌린다.
"""
import gzip
import json
import os

import pytest

import collect_leading as cl
import collect_sector_flow as sf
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
    got = cl.sector_interest(rows + basis.market_rows(q['days']), basis.mid_of(q['target'], now), q['target'])
    gaps, buys = [], 0
    for mid, (*tv, buy) in key['answers']['sector'].items():
        for k, o in zip(('tv_now', 'tv_avg5', 'tv_avg20'), tv):
            gaps.append(abs(got[mid][k] / 1e8 / o - 1))
        buys += abs(got[mid]['buy3_now'] / 1e8 - buy) <= max(1, .02 * buy)
    assert len(gaps) == 84 and sum(g <= .005 for g in gaps) >= 82 and max(gaps) <= .02
    assert buys == 28                                            # 연기금 · 사모 · 투신 하루 매수대금


def test_sector_index_flow(key, day):
    q, basis, rows = day
    ins = sf._inside(basis, q['days'], q['small'], q['market'])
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
    assert near >= 64                                            # 68개 중 — 나머지 넷은 목록이 공개되지 않은 세부 지수와 30종목까지만 보이는 ETF
    assert abs(s['IKS001'][last][2] / 1e8 / ans['IKS001'][last][0] - 1) < .0001 and abs(s['IKQ001'][last][2] / 1e8 / ans['IKQ001'][last][0] - 1) < .0005
    assert sign / n >= SIGN, f'{sign}/{n}'


SIGN = .985          # 1,106 / 1,120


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
