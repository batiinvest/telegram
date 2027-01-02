"""원본 수출 파일의 첫 시트 '반도체 수출 판가 증가율' — 시트에 저장된 값으로 확인."""
import collect_exports as ce


def test_last_price_is_carried_forward_like_the_sheet():
    price = {'2025-09': 10.0, '2025-10': 20.0, '2026-09': 30.0}
    rows = {r[0]: r for r in ce.dram_rows({'2026-10': 268500.0}, price, '2026-11')}
    assert rows['2026-09'] == ['2026-09', None, 30.0, 2.0]
    assert rows['2026-10'] == ['2026-10', 268500.0, 30.0, 0.5]          # 아직 안 나온 달 = 마지막 판가
    assert rows['2026-11'][2] == 30.0 and rows['2026-11'][3] is None


def test_hole_in_the_middle_stays_empty():
    rows = {r[0]: r for r in ce.dram_rows({}, {'2007-01': 2282.167, '2007-03': 1436.064, '2008-01': 1000.0}, '2008-01')}
    assert rows['2007-02'][2] is None and rows['2008-01'][3] == round(1000 / 2282.167 - 1, 4) and len(rows) == 13


def test_no_price_at_all():
    assert ce.dram_rows({}, {}, '2007-02') == [['2007-01', None, None, None], ['2007-02', None, None, None]]
