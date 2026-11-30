"""多乡离线包：规划、容量、共用计数、截单与缺口的单元测试。"""

import itertools

import pytest

from parcelpath.dispatch_request.parsing import instant
from parcelpath.dispatch_request.service import parse
from parcelpath.offline_dispatch.planning import (
    PATHS_PER_STATION, _option_tokens, build_edge_table, k_shortest_paths,
    plan_bundle, township_candidates)
from parcelpath.road_schedule.service import snapshot

AS_OF = '2026-11-29T11:00:00+08:00'


def station(station_id, node, routes, fee=9, cutoff=900, types=('普邮',)):
    return {'id': station_id, 'revision': 1, 'published_at': '2026-11-20T08:00:00+08:00',
            'effective_from': '2026-11-20T08:00:00+08:00', 'effective_to': None, 'status': 'live',
            'title': f'网点{station_id}', 'index_text': f'普邮 {node}', 'group': f'G{station_id}',
            'facts': {'node': node, 'routes': routes, 'types': list(types), 'cutoff': cutoff,
                      'capacity': 9000, 'last_mile': '乡邮', 'fee': fee, 'reliability': 0.9}}


def criteria(origin, budget=50, closed=(), ready=600):
    return {'origin': origin, 'parcel': '普邮', 'ready': ready, 'weight': 100,
            'max_cost': budget, 'closed': list(closed)}


def build_request(townships, capacity, as_of=AS_OF):
    return {'as_of': as_of, 'capacity_slots': capacity,
            'townships': [{'township': name, 'criteria': crit} for name, crit in townships]}


def test_k_shortest_paths_are_simple_and_ordered():
    ledger = [station('W-1', 'A', [['H', 'M', '汇路', 4], ['M', 'A', '共廊', 3], ['H', 'A', '快线', 5]])]
    view = snapshot(ledger, instant(AS_OF))
    graph = {}
    for row in ledger:
        for left, right, name, cost in row['facts']['routes']:
            graph.setdefault(left, []).append((right, cost, name))
            graph.setdefault(right, []).append((left, cost, name))
    paths = k_shortest_paths('H', 'A', graph, PATHS_PER_STATION, 600, 900)
    assert paths[0] == (('H', 'A'), 5)  # 最快是私有快线
    costs = [cost for _, cost in paths]
    assert costs == sorted(costs)
    for nodes, _ in paths:  # 全部为无环简单路径
        assert len(nodes) == len(set(nodes))


def test_shared_segment_and_station_count_once():
    # 两个乡都到 A 站、走同一条边：网点 1 格 + 路段 1 格 = 2 格
    ledger = [station('W-1', 'A', [['H', 'A', '共用道', 10]])]
    req = build_request([('甲乡', criteria('H')), ('乙乡', criteria('H'))], capacity=10)
    result = plan_bundle(req, ledger)
    assert result.feasible
    assert result.used_slots == 2
    assert len(result.segments) == 1 and len(result.stations) == 1
    assert result.total_drive_minutes == 20


def test_every_covered_township_meets_cutoff():
    # 截单 615：车程 10、600 出发、加 10 分钟交接 = 610 < 615 才放行
    ledger = [station('W-1', 'A', [['H', 'A', '路', 10]], cutoff=615)]
    ok = build_request([('赶得上', criteria('H', ready=600))], capacity=5)
    assert plan_bundle(ok, ledger).feasible
    miss = build_request([('赶不上', criteria('H', ready=610))], capacity=5)
    result = plan_bundle(miss, ledger)
    assert not result.plans and result.gaps[0].township == '赶不上'


def test_capacity_exceeded_rejects_publication():
    # 两个不同网点 + 两条不同边，最少 4 格；容量 3 必须拒绝
    ledger = [station('W-1', 'A', [['H1', 'A', '甲线', 5]], fee=10),
              station('W-2', 'B', [['H2', 'B', '乙线', 6]], fee=20)]
    req = build_request([('甲乡', criteria('H1', budget=10)),
                         ('乙乡', criteria('H2', budget=20))], capacity=3)
    result = plan_bundle(req, ledger)
    assert not result.feasible
    assert result.used_slots == 0 and result.rejected_reason


def test_optimizer_matches_brute_force_including_detour_to_share():
    # 私有快线最快但边多；共用主廊慢但可共享，容量受限时被迫绕路
    ledger = []
    for j in range(1, 5):
        ledger.append(station(f'W-{j}', f'S{j}', [
            [f'H{j}', f'X{j}', f'私A{j}', 2], [f'X{j}', f'Y{j}', f'私B{j}', 2],
            [f'Y{j}', f'S{j}', f'私C{j}', 2], [f'H{j}', 'M', f'汇{j}', 3],
            ['M', 'Center', '共用主廊', 2], [f'Center', f'S{j}', f'末{j}', 2]], fee=10 * j))
    towns = [(f'乡{j}', criteria(f'H{j}', budget=10 * j)) for j in range(1, 5)]
    view = snapshot(ledger, instant(AS_OF))
    edge_table = build_edge_table(view)
    options = {}
    for name, crit in towns:
        order = parse({'text': '', 'as_of': AS_OF, 'top_k': 30, 'criteria': crit})
        options[name] = township_candidates(order, view, edge_table)[0]
    for capacity in (16, 14, 13, 12):
        brute = None
        for combo in itertools.product(*options.values()):
            used = set()
            for option in combo:
                used |= _option_tokens(option)
            drive = sum(option.drive_minutes for option in combo)
            if len(used) <= capacity and (brute is None or drive < brute[0]):
                brute = (drive, len(used))
        result = plan_bundle(build_request(towns, capacity), ledger)
        if brute is None:
            assert not result.feasible
        else:
            assert result.feasible
            assert (result.total_drive_minutes, result.used_slots) == brute
    # 容量 14 装不下独立最快（16 格），最优解必须出现绕路（车程高于独立最快 24）
    forced = plan_bundle(build_request(towns, 14), ledger)
    assert forced.used_slots <= 14
    assert forced.total_drive_minutes > forced.independent_total_drive_minutes


def test_uncovered_township_is_recorded_not_dropped():
    # 只有一个网点，费用 50；预算 10 的乡必然落空但要留痕
    ledger = [station('W-1', 'A', [['H1', 'A', '路', 5]], fee=50),
              station('W-2', 'B', [['H2', 'B', '路', 5]], fee=5)]
    req = build_request([('可达乡', criteria('H2', budget=10)),
                         ('落空乡', criteria('H1', budget=10))], capacity=10)
    result = plan_bundle(req, ledger)
    assert result.feasible  # 有可行网点的乡仍发布
    assert [plan.township for plan in result.plans] == ['可达乡']
    gap = result.gaps[0]
    assert gap.township == '落空乡' and gap.reasons


def test_closed_road_is_excluded_from_offline_paths():
    ledger = [station('W-1', 'A', [['H', 'A', '快线', 5],
                                   ['H', 'M', '汇路', 4], ['M', 'A', '慢线', 3]])]
    opened = build_request([('甲乡', criteria('H'))], capacity=5)
    closed = build_request([('甲乡', criteria('H', closed=('快线',)))], capacity=5)
    assert plan_bundle(opened, ledger).plans[0].option.drive_minutes == 5
    detour = plan_bundle(closed, ledger).plans[0]
    assert detour.option.drive_minutes == 7
    assert '快线' not in {segment.name for segment in detour.option.segments}
    assert detour.option.route_nodes == ('H', 'M', 'A')


def test_invalid_build_request_rejected():
    with pytest.raises(ValueError):
        plan_bundle({'as_of': AS_OF, 'capacity_slots': 0, 'townships': []}, [])
    with pytest.raises(ValueError):
        plan_bundle({'as_of': AS_OF, 'capacity_slots': 5,
                     'townships': [{'township': '甲', 'criteria': criteria('H')},
                                   {'township': '甲', 'criteria': criteria('H')}]}, [])
