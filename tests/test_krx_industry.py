"""KRX 업종 이름(일별 수급 표) · 외국인 범위."""
import pytest

import collect_flow_empty as fe
import collect_krx_industry as K


def test_foreign_is_registered_only():
    """원본의 KRX '외국인' = 투자등록 외국인. frgn_shnu_tr_pbmn은 기타외국인까지 더한 값이다."""
    assert fe.BUY_COLS['foreign_buy_amt'] == 'frgn_reg_bidp_pbmn'


def test_build_groups_codes_and_counts_the_unnamed():
    p = K.build({'005930': '전기·전자', '000660': '전기·전자', '004970': '', '030520': 'IT 서비스'})
    assert p == {'n': 3, 'all': 4, 'of': {'IT 서비스': ['030520'], '전기·전자': ['000660', '005930']}}
    assert K.name_of({'bstp_kor_isnm': ' 화학 '}) == '화학' and K.name_of({'bstp_kor_isnm': None}) == K.name_of(None) == ''


def test_a_broken_reply_does_not_replace_yesterday(monkeypatch):
    class Sb:
        def table(self, _):
            return self

        def __getattr__(self, name):
            assert name != 'upsert', '이름이 대부분 비면 저장하지 않는다'
            return lambda *a, **k: self
    monkeypatch.setattr(K, 'get_supabase_client', Sb)
    monkeypatch.setattr(K, 'fetch_all_pages', lambda q: [{'code': f'{i:06d}'} for i in range(10)])
    monkeypatch.setattr(K, 'fetch', lambda codes: {c: '화학' if i < 8 else '' for i, c in enumerate(codes)})
    with pytest.raises(RuntimeError, match='저장하지 않았습니다'):
        K.run()
