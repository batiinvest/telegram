"""종목별 거래대금 변화(trading_change) — 식이 원본에서 벗어나지 않게. 자료 없이 돈다."""
import trading_change as tc

DAYS = [f'2026-09-{d:02d}' for d in range(1, 22)]
T = DAYS[-1]


def _row(c, d, tv, cap=100, buys=(0, 0, 0), chg=1.0):
    return {'stock_code': c, 'base_date': d, 'trading_value': tv, 'market_cap': cap, 'price_change_rate': chg, **dict(zip(tc.BUYERS, buys))}


def _by(p):
    return {r[0]: r[1:] for r in p['rows']}


def test_formula_is_the_original():
    """거래대금은 오늘을 넣은 5 · 20일 평균과 견주고, 산 금액은 하루 전 것에서 15칸 평균을 뺀다"""
    rows = [_row('A', d, 1e8 * (i + 1), buys=(100, 200, 300 + 100 * i)) for i, d in enumerate(DAYS)]      # 오늘 21억
    p = tc.compute(rows, T)
    d5, d20, b, b5, chg = _by(p)['A']
    assert (d5, d20, chg) == (21 - 19, 21 - 11.5, 1.0) and p['buy_date'] == DAYS[-2]
    assert b == 3 + (300 + 100 * 19 - 0) / 100 - 0 and round(b - b5, 2) == round(sum(3 + 3 + k for k in range(15, 20)) / 15, 2)


def test_order_range_and_gaps():
    rows = []
    for i, d in enumerate(DAYS):
        rows += [_row('UP', d, 9e8 if d == T else 1e8, 300), _row('DOWN', d, 0 if d == T else 5e8, 200), _row('SMALL', d, 1e8, 1),
                 _row('HALT', d, None, 250)]
        if i >= 10:
            rows.append(_row('YOUNG', d, 1e8, 400))
        if i >= 18:
            rows.append(_row('NEW', d, 1e8, 500))
    p = tc.compute(rows, T, top=5)
    assert [r[0] for r in p['rows']] == ['UP', 'HALT', 'YOUNG', 'DOWN']      # 상위 5 안의 NEW는 5거래일이 안 돼 빠지고 SMALL은 범위 밖
    by = _by(p)
    assert by['HALT'][:2] == [0, 0] and by['YOUNG'][1] is None and by['DOWN'][:2] == [-4.0, -4.75]


def test_buy_day_waits_until_filled():
    """하루 전 매수대금이 아직 안 들어왔으면 채워진 마지막 날을 쓰고 그 날짜를 적는다. 판정일 것이 있어도 쓰지 않는다"""
    rows = [_row(c, d, 1e8, buys=(100, 0, 0)) for c in 'ABCDEFGHIJ' for d in DAYS]
    assert tc.compute(rows, T)['buy_date'] == DAYS[-2]
    for r in rows:
        if r['base_date'] == DAYS[-2] and r['stock_code'] != 'A':
            r.update(dict.fromkeys(tc.BUYERS))
    assert tc.compute(rows, T)['buy_date'] == DAYS[-3]


def test_needs_twenty_days():
    assert tc.compute([_row('A', d, 1e8) for d in DAYS[:19]], DAYS[18]) is None
