# -*- coding: utf-8 -*-
"""여러 페이지로 나눠 읽을 때 정렬이 항상 붙는지 — 정렬이 없으면 줄이 겹치고 빠진다(2026-12-21 업종 등락률)."""
import types

import db_utils


class _Params(dict):
    def get_list(self, k): return self.get(k, [])


class _Q:
    def __init__(self, table, order=None):
        self.request = types.SimpleNamespace(path=f'https://x.supabase.co/rest/v1/{table}', params=_Params())
        if order:
            self.request.params['order'] = [order]

    def order(self, col, desc=False):
        cur = self.request.params.get('order', [''])[0]
        self.request.params['order'] = [f'{cur},{col}.asc'.strip(',')]
        return self

    def range(self, a, b): return self
    def execute(self): return types.SimpleNamespace(data=[])


def _order(table, order=None):
    q = _Q(table, order)
    db_utils.fetch_all_pages(q)
    return q.request.params.get('order')


def test_order_is_added_or_completed():
    assert _order('market_data') == ['base_date.asc,stock_code.asc']
    assert _order('market_data', 'base_date.desc') == ['base_date.desc,stock_code.asc']   # 부르는 쪽 정렬이 먼저
    assert _order('companies') == ['id.asc']
    assert _order('financials', 'id.asc') == ['id.asc']


def test_unknown_table_is_left_alone():
    assert _order('new_table') is None
    assert _order('new_table', 'ym.asc') == ['ym.asc']
