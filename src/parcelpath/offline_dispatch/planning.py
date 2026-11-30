"""多乡离线规划：候选去向生成与容量约束下的精确优化。

每个乡沿用在线检索/硬约束流水线得到「赶得上截单」的可行网点；对每个可行
网点在同一道路图上用有界 DFS 求 k 条无环简单邮路，使「绕路换共用路段」的
次优路径也能进入组合搜索，再在包容量（格数）约束下选择组合，使各乡总车程
最短。共用路段只计一格：格 = 被采用去向上出现的去重网点 ∪ 去重路段。
"""

from collections import Counter
from heapq import heappop, heappush

from ..acceptance_window.service import assess
from ..dispatch_request.parsing import instant
from ..dispatch_request.service import parse
from ..road_schedule.service import snapshot
from ..route_neighbors.service import retrieve
from .contracts import (CoverageGap, PlanningLimitError, PlanningResult, Segment,
                        StationCard, TownshipOption, TownshipPlan)

MAX_TOWNSHIPS = 50
MAX_CAPACITY = 10_000
SEARCH_NODE_BUDGET = 200_000
PATH_EXPAND_BUDGET = 20_000
MAX_PATH_HOPS = 12
PATHS_PER_STATION = 4
SCHEMA_VERSION = 1


def _adjacency(world, closed):
    graph = {}
    for station in world:
        for left, right, name, cost in station['routes']:
            if name in closed or cost <= 0:
                continue
            graph.setdefault(left, []).append((right, cost, name))
            graph.setdefault(right, []).append((left, cost, name))
    for neighbours in graph.values():
        neighbours.sort(key=lambda edge: edge[1])
    return graph


def k_shortest_paths(origin, target, graph, k, ready, cutoff):
    """有界 DFS 求至多 k 条简单（无环）邮路，按车程升序，只保留赶得上截单的路径。

    邮路绕环只会增加车程，因此只考虑简单路径；用访问集杜绝环，用展开预算和
    最大跳数保证在任意道路图上都能终止。
    """
    if origin == target or target not in graph or origin not in graph:
        return []
    found = []
    state = {'expansions': 0}

    def dfs(node, visited, path, cost):
        if len(found) >= k or state['expansions'] > PATH_EXPAND_BUDGET or len(path) > MAX_PATH_HOPS:
            return
        if node == target:
            if ready + cost + 10 < cutoff:  # 与 acceptance_window 的严格截单规则一致
                heappush(found, (-cost, tuple(path)))
                if len(found) > k:
                    heappop(found)
            return
        state['expansions'] += 1
        for nxt, edge_cost, _ in graph.get(node, ()):
            if nxt in visited:
                continue
            new_cost = cost + edge_cost
            if len(found) == k and new_cost >= -found[0][0]:  # 下界剪枝
                continue
            visited.add(nxt)
            path.append(nxt)
            dfs(nxt, visited, path, new_cost)
            path.pop()
            visited.remove(nxt)

    dfs(origin, {origin}, [origin], 0)
    ordered = sorted(((-score, nodes) for score, nodes in found), key=lambda item: (item[0], item[1]))
    return [(nodes, cost) for cost, nodes in ordered]


def validate_build_request(payload):
    if not isinstance(payload, dict):
        raise ValueError('离线包请求应为对象')
    problems = {}
    if not isinstance(payload.get('townships'), list) or not payload['townships']:
        problems['townships'] = '至少包含一个乡'
    elif len(payload['townships']) > MAX_TOWNSHIPS:
        problems['townships'] = f'一次最多规划 {MAX_TOWNSHIPS} 个乡'
    capacity = payload.get('capacity_slots')
    if type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY:
        problems['capacity_slots'] = f'容量应为 1 到 {MAX_CAPACITY} 的整数'
    try:
        moment = instant(payload.get('as_of'))
    except ValueError as error:
        moment = None
        problems['as_of'] = str(error)
    names = set()
    for index, township_row in enumerate(payload.get('townships', []) or []):
        if not isinstance(township_row, dict) or not isinstance(township_row.get('township'), str) \
                or not township_row['township'].strip() or len(township_row['township']) > 64:
            problems[f'townships[{index}].township'] = '乡名称应为 1 至 64 字的文本'
            continue
        name = township_row['township'].strip()
        if name in names:
            problems[f'townships[{index}].township'] = f'乡名称重复：{name}'
        names.add(name)
        if 'criteria' not in township_row:
            problems[f'townships[{index}].criteria'] = '缺少业务条件'
    if problems:
        raise ValueError('；'.join(f'{key}: {value}' for key, value in problems.items()))
    return moment, capacity, payload['townships']


def build_edge_table(view):
    """汇总快照内全部路段，按无向端点去重；同端点取耗时最低、名称最稳定的一条。"""
    table = {}
    for row in view.rows:
        for left, right, road, cost in row.facts['routes']:
            if cost <= 0:
                continue
            token = frozenset((left, right))
            candidate = Segment(left, right, road, cost)
            current = table.get(token)
            if current is None or (cost, road, left, right) < (current.drive_minutes, current.name,
                                                                min(current.left, current.right),
                                                                max(current.left, current.right)):
                table[token] = candidate
    return table


def _station_card(view, station_id):
    row = next(item for item in view.rows if item.key == station_id)
    facts = row.facts
    return StationCard(row.key, row.title, facts['node'], row.revision, row.group,
                       facts['cutoff'], facts['capacity'], facts['fee'],
                       tuple(facts['types']), facts['reliability'], facts['last_mile'])


def township_candidates(order, view, edge_table):
    """复用在线召回与截单裁决，对每个可行网点求 k 条赶得上截单的邮路作为候选去向。"""
    recall = retrieve(order, view)
    eligibility = assess(order, view, recall)
    world = tuple(row.business_row() for row in view.rows)
    graph = _adjacency(world, set(order.parcel_requirements['closed']))
    ready = order.parcel_requirements['ready']
    origin = order.parcel_requirements['origin']
    options = []
    for decision in eligibility.admitted:
        cutoff = decision.business_row['cutoff']
        target = decision.business_row['node']
        for nodes, drive in k_shortest_paths(origin, target, graph, PATHS_PER_STATION, ready, cutoff):
            segments = tuple(edge_table[frozenset(pair)] for pair in zip(nodes, nodes[1:])
                             if frozenset(pair) in edge_table)
            if len(segments) != len(nodes) - 1:
                raise PlanningLimitError('离线规划邮路引用了快照外路段')
            options.append(TownshipOption(
                station_id=decision.key, drive_minutes=drive, arrival_minute=ready + drive,
                cutoff_minute=cutoff, slack_minutes=cutoff - (ready + drive) - 10,
                route_nodes=tuple(nodes), segments=segments))
    options.sort(key=lambda option: (option.drive_minutes, option.station_id, option.route_nodes))
    reasons = tuple(dict.fromkeys(
        reason for decision in eligibility.rejected for reason in decision.reasons))
    return options, len(recall.results), reasons


def _option_tokens(option):
    return {('S', option.station_id)} | {('E', segment.key()) for segment in option.segments}


def _greedy_incumbent(ordered, capacity):
    """按可选去向数从少到多落子，优先不新增格、其次最短车程，给 DFS 一个上界。"""
    used = set()
    chosen = {}
    for index, (_, options) in enumerate(ordered):
        best = min(options, key=lambda option: (len(_option_tokens(option) - used),
                                                option.drive_minutes, option.station_id))
        used |= _option_tokens(best)
        if len(used) > capacity:
            return None
        chosen[index] = best
    return chosen, used


def optimize(rows, capacity):
    """rows: [(township_key, (options, ...))]，返回 (chosen dict, stats) 或在无解时返回 (None, stats)。"""
    ordered = sorted(rows, key=lambda item: (len(item[1]), item[0]))
    lower_bounds = [min(option.drive_minutes for option in options) for _, options in ordered]
    stats = {'townships': len(rows), 'option_counts': {key: len(options) for key, options in rows},
             'lower_bound_drive_minutes': sum(lower_bounds), 'nodes_visited': 0, 'pruned': Counter()}
    greedy = _greedy_incumbent(ordered, capacity)
    best = None
    best_cost = None
    if greedy is not None:
        best, best_used = greedy
        best_cost = sum(option.drive_minutes for option in best.values())
        stats['greedy_used_slots'] = len(best_used)

    memo = {}

    def dfs(index, used, cost, chosen):
        nonlocal best, best_cost
        stats['nodes_visited'] += 1
        if stats['nodes_visited'] > SEARCH_NODE_BUDGET:
            raise PlanningLimitError('规划搜索超过节点预算，无法给出最优性证明')
        if index == len(ordered):
            if best_cost is None or cost < best_cost:
                best_cost, best = cost, dict(chosen)
            return
        if best_cost is not None and cost + sum(lower_bounds[index:]) >= best_cost:
            stats['pruned']['lower_bound'] += 1
            return
        state = (index, frozenset(used))
        if memo.get(state, 10**18) <= cost:
            stats['pruned']['memo'] += 1
            return
        memo[state] = cost
        _, options = ordered[index]
        for option in sorted(options, key=lambda item: (item.drive_minutes, item.station_id)):
            tokens = _option_tokens(option)
            next_used = used | tokens
            if len(next_used) > capacity:
                stats['pruned']['capacity'] += 1
                continue
            chosen[index] = option
            dfs(index + 1, next_used, cost + option.drive_minutes, chosen)
            del chosen[index]

    dfs(0, set(), 0, {})
    if best is None:
        return None, stats
    return {ordered[index][0]: option for index, option in best.items()}, stats


def plan_bundle(payload, source):
    moment, capacity, township_rows = validate_build_request(payload)
    view = snapshot(source, moment)
    edge_table = build_edge_table(view)
    origin_by_name = {entry['township'].strip(): entry['criteria']['origin'] for entry in township_rows}
    rows = []
    gaps = []
    independent_total = 0
    for entry in township_rows:
        name = entry['township'].strip()
        document = {'text': entry.get('text', ''), 'as_of': moment.isoformat(),
                    'top_k': 30, 'criteria': entry['criteria']}
        order = parse(document)
        options, considered, reasons = township_candidates(order, view, edge_table)
        if not options:
            gaps.append(CoverageGap(name, order.parcel_requirements['origin'], considered, reasons))
            continue
        independent_total += options[0].drive_minutes
        rows.append((name, tuple(options)))

    plans = ()
    stations = ()
    segments = ()
    used_slots = 0
    total_drive = 0
    rejected_reason = None
    stats = {'independent_fastest_fits': None}
    if rows:
        chosen, optimizer_stats = optimize(rows, capacity)
        stats.update(optimizer_stats)
        if chosen is None:
            rejected_reason = (f'容量超限：任何满足全部 {len(rows)} 个有可行网点乡的组合都超过 {capacity} 格，'
                               '拒绝发布')
        else:
            plans = tuple(TownshipPlan(name, origin_by_name[name], chosen[name])
                          for name, _ in sorted(rows))
            chosen_station_ids = {plan.option.station_id for plan in plans}
            stations = tuple(sorted((_station_card(view, station_id) for station_id in chosen_station_ids),
                                    key=lambda card: card.id))
            segment_tokens = {segment.key() for plan in plans for segment in plan.option.segments}
            segments = tuple(sorted((edge_table[token] for token in segment_tokens),
                                    key=lambda segment: (segment.name, segment.left, segment.right)))
            used_slots = len(stations) + len(segments)
            total_drive = sum(plan.option.drive_minutes for plan in plans)
            stats['independent_fastest_fits'] = independent_total == total_drive
            if used_slots > capacity:
                raise PlanningLimitError('内部一致性校验失败：格数超限')
    feasible = rejected_reason is None
    return PlanningResult(feasible, plans, tuple(sorted(gaps, key=lambda gap: gap.township)),
                          stations, segments, used_slots, capacity, total_drive,
                          independent_total, rejected_reason, stats)
