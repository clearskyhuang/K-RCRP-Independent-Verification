#!/usr/bin/env python3
"""Independent fixed-solution validator for the single-objective K-RCRP.

Based on the submitted manuscript's schedule-construction equations (1)--(4)
and the Supplementary Material E-K-RCRP / R-K-RCRP formulations.

It never calls Gurobi or a DRL/GA cost function. It does NOT optimize routes or
repair ownership: it audits an explicitly supplied candidate solution.

Commands:
  python k_rcrp_independent_validator.py validate --instance I.json --solution S.json --out audit.json
  python k_rcrp_independent_validator.py extract-gurobi --log gurobi.txt --depot 3 --sink 10 --out gurobi_solution.json
  python k_rcrp_independent_validator.py demo --out-dir examples

Limitations:
- Input must provide original edge traversal/repair times; the raw Gurobi text
  is not enough because it does not include edge times.
- When a broken road is used by several crews, restoration ownership must be
  supplied explicitly or be recoverable from the full GA action order.
- Earliest feasible execution is reconstructed. This certifies the minimum TC
  for the specified routes and repair assignments, not necessarily the
  original solver's unarchived per-crew time variables.
- For a relaxed R-K-RCRP solution, relaxed TC is the travel+repair objective;
  any separately computed E-K-RCRP TC must never be called the relaxed optimum.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
from collections import defaultdict, deque
from decimal import Decimal, getcontext
import json
from pathlib import Path
import re
from typing import Any

getcontext().prec = 35
ZERO = Decimal(0)


class ValidationError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def load_json(path: str) -> dict:
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f, parse_float=Decimal)


def save_json(path: str, obj: Any) -> None:
    def converter(value: Any):
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError(type(value).__name__)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('w', encoding='utf-8') as f:
        json.dump(obj, f, indent=2, ensure_ascii=False, default=converter)
        f.write('\n')


def d(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def edge_key(u: int, v: int) -> tuple[int, int]:
    return (min(int(u), int(v)), max(int(u), int(v)))


def checked_nonnegative(value: Any, description: str) -> Decimal:
    ans = d(value)
    if not ans.is_finite() or ans < ZERO:
        raise ValidationError('INVALID_INSTANCE', f'{description} must be finite and nonnegative')
    return ans


def prepare_instance(raw: dict) -> dict:
    nodes = [int(x) for x in raw['nodes']]
    if not nodes or len(set(nodes)) != len(nodes):
        raise ValidationError('INVALID_INSTANCE', 'nodes must be a nonempty list of unique IDs')
    depot = int(raw['depot'])
    if depot not in nodes:
        raise ValidationError('INVALID_INSTANCE', 'depot is missing from nodes')
    sink = raw.get('sink')
    sink = None if sink is None else int(sink)
    if sink is not None and sink in nodes:
        raise ValidationError('INVALID_INSTANCE', 'artificial sink must not be a physical node')
    edges = {}
    for item in raw['edges']:
        u, v = int(item['u']), int(item['v'])
        if u not in nodes or v not in nodes or u == v:
            raise ValidationError('INVALID_INSTANCE', f'Invalid road ({u},{v})')
        key = edge_key(u, v)
        if key in edges:
            raise ValidationError('INVALID_INSTANCE', f'Duplicate undirected road {key}')
        travel = checked_nonnegative(item['travel'], f'edge {key} travel')
        broken = bool(item['damaged'])
        repair = checked_nonnegative(item.get('repair', 0), f'edge {key} repair')
        if not broken and repair != ZERO:
            raise ValidationError('INVALID_INSTANCE', f'Intact road {key} should have repair=0')
        edges[key] = dict(travel=travel, repair=repair, damaged=broken)
    return dict(instance_id=raw.get('instance_id'), nodes=nodes, depot=depot,
                sink=sink, edges=edges)


def normalize_routes(instance: dict, sol: dict) -> list[list[int]]:
    depot, sink = instance['depot'], instance['sink']
    fmt = sol.get('route_format', 'with_depot')
    if fmt not in ('with_depot', 'without_depot'):
        raise ValidationError('INVALID_SOLUTION', 'route_format must be with_depot or without_depot')
    output = []
    for k, raw_route in enumerate(sol['routes']):
        if not isinstance(raw_route, list):
            raise ValidationError('INVALID_SOLUTION', f'Team {k} route must be a list')
        route = [int(x) for x in raw_route]
        if not route:
            route = [depot]
        elif fmt == 'without_depot':
            route.insert(0, depot)
        if sink is not None and len(route) >= 2 and route[-1] == sink:
            route.pop()
        if route[0] != depot:
            raise ValidationError('INVALID_ROUTE', f'Team {k} does not start at depot {depot}')
        if depot in route[1:]:
            raise ValidationError('INVALID_ROUTE', f'Team {k} returns to depot within route')
        for u, v in zip(route, route[1:]):
            if edge_key(u, v) not in instance['edges']:
                raise ValidationError('INVALID_ROUTE', f'Team {k} uses nonexistent road ({u},{v})')
        output.append(route)
    if not output:
        raise ValidationError('INVALID_SOLUTION', 'No teams supplied')
    return output


def infer_repairs_from_team_orders(instance: dict, routes: list[list[int]], sol: dict) -> list[dict]:
    orders = sol['team_orders']
    if len(orders) != len(routes):
        raise ValidationError('INVALID_TEAM_ORDER', 'team_orders must have one list per team')
    actions = []
    for k, (route, crew_orders) in enumerate(zip(routes, orders)):
        if len(crew_orders) != len(route) - 1:
            raise ValidationError('INVALID_TEAM_ORDER', f'Team {k}: action count differs from traversals')
        ranks = [int(x) for x in crew_orders]
        if ranks != sorted(ranks) or len(set(ranks)) != len(ranks):
            raise ValidationError('INVALID_TEAM_ORDER', f'Team {k}: order must be strictly increasing')
        for p, rank in enumerate(ranks):
            actions.append((rank, k, p, route[p], route[p+1]))
    all_ranks = sorted(a[0] for a in actions)
    n = len(all_ranks)
    if all_ranks not in (list(range(n)), list(range(1, n+1))):
        raise ValidationError('INVALID_TEAM_ORDER', 'team_orders must represent a unique global action rank')
    owned = {}
    for rank, k, p, u, v in sorted(actions):
        e = edge_key(u, v)
        if instance['edges'][e]['damaged'] and e not in owned:
            owned[e] = dict(u=u, v=v, team=k, step=p, origin='inferred_from_global_action_order')
    return list(owned.values())


def parse_repairs(instance: dict, routes: list[list[int]], sol: dict) -> dict:
    has_explicit = 'repairs' in sol
    has_order = 'team_orders' in sol
    if not has_explicit and not has_order:
        broken_used = set()
        for route in routes:
            for u, v in zip(route, route[1:]):
                e = edge_key(u, v)
                if instance['edges'][e]['damaged']:
                    broken_used.add(e)
        if broken_used:
            raise ValidationError('MISSING_REPAIR_ASSIGNMENT',
                                  'Broken roads are traversed but neither repairs nor team_orders were supplied')
        return {}
    items = sol['repairs'] if has_explicit else infer_repairs_from_team_orders(instance, routes, sol)
    mapped = {}
    for item in items:
        u, v, k = int(item['u']), int(item['v']), int(item['team'])
        e = edge_key(u, v)
        if e not in instance['edges'] or not instance['edges'][e]['damaged']:
            raise ValidationError('INVALID_REPAIR', f'Road {e} is not a damaged road')
        if e in mapped:
            raise ValidationError('DUPLICATE_REPAIR', f'Road {e} assigned more than once')
        if not (0 <= k < len(routes)):
            raise ValidationError('INVALID_REPAIR', f'Invalid owner team {k} for road {e}')
        matches = [p for p, (a, b) in enumerate(zip(routes[k], routes[k][1:]))
                   if edge_key(a, b) == e]
        if 'step' in item:
            p = int(item['step'])
            if p not in matches:
                raise ValidationError('INVALID_REPAIR', f'Team {k} does not traverse road {e} at step {p}')
        elif len(matches) == 1:
            p = matches[0]
        else:
            raise ValidationError('AMBIGUOUS_REPAIR_OCCURRENCE',
                                  f'Team {k} traverses road {e} {len(matches)} times; step required')
        if (routes[k][p], routes[k][p+1]) != (u, v):
            raise ValidationError('DIRECTION_MISMATCH',
                                  f'Assigned direction ({u},{v}) conflicts with route step {p}')
        mapped[e] = dict(u=u, v=v, team=k, step=p,
                         origin=item.get('origin', 'explicit'))
    if has_explicit and has_order:
        inferred = {edge_key(x['u'], x['v']):(x['team'], x['step'])
                    for x in infer_repairs_from_team_orders(instance, routes, sol)}
        for e, owner in mapped.items():
            if e not in inferred or inferred[e] != (owner['team'], owner['step']):
                raise ValidationError('REPAIR_ORDER_MISMATCH', f'Repair owner for {e} conflicts with team_orders')
    for k, route in enumerate(routes):
        for u, v in zip(route, route[1:]):
            e = edge_key(u, v)
            if instance['edges'][e]['damaged'] and e not in mapped:
                raise ValidationError('UNRESTORED_TRAVERSAL',
                                      f'Team {k} uses damaged road {e} without assigned repair')
    return mapped


def check_connectivity(instance: dict, owners: dict) -> bool:
    parent = {n:n for n in instance['nodes']}
    rank = {n:0 for n in instance['nodes']}
    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    def union(a,b):
        a, b = root(a), root(b)
        if a == b:
            return
        if rank[a] < rank[b]: a,b = b,a
        parent[b] = a
        if rank[a] == rank[b]: rank[a] += 1
    for (u, v), edge in instance['edges'].items():
        if not edge['damaged'] or (u, v) in owners:
            union(u, v)
    return len({root(n) for n in instance['nodes']}) == 1


def compute_earliest(instance: dict, routes: list[list[int]], owners: dict) -> dict:
    # Events (team, position) are the times immediately before/after each arc.
    vertices = [(k, p) for k, r in enumerate(routes) for p in range(len(r))]
    indeg = {v:0 for v in vertices}
    next_events = defaultdict(list)
    def add_arc(a, b, weight):
        next_events[a].append((b, weight))
        indeg[b] += 1
    # Team progression edges, with restoration charged only at the owner step.
    base_travel = ZERO
    base_repair = ZERO
    for k, route in enumerate(routes):
        for p, (u, v) in enumerate(zip(route, route[1:])):
            e = edge_key(u, v)
            info = instance['edges'][e]
            base_travel += info['travel']
            owned_here = e in owners and owners[e]['team'] == k and owners[e]['step'] == p
            step_repair = info['repair'] if owned_here else ZERO
            base_repair += step_repair
            add_arc((k, p), (k, p+1), info['travel'] + step_repair)
    # Consistent with manuscript Eq. (4): release at owner's post-traversal event.
    for k, route in enumerate(routes):
        for p, (u, v) in enumerate(zip(route, route[1:])):
            e = edge_key(u, v)
            if not instance['edges'][e]['damaged']:
                continue
            owner = owners[e]
            if (k,p) != (owner['team'],owner['step']):
                # Other traversals may depart no earlier than owner route segment's end.
                add_arc((owner['team'],owner['step']+1),
                        (k,p+1), instance['edges'][e]['travel'])
    queue = deque(v for v in vertices if indeg[v] == 0)
    times = {v:ZERO for v in vertices}
    visited = 0
    while queue:
        a = queue.popleft()
        visited += 1
        for b, weight in next_events[a]:
            candidate = times[a] + weight
            if candidate > times[b]:
                times[b] = candidate
            indeg[b] -= 1
            if indeg[b] == 0:
                queue.append(b)
    if visited < len(vertices):
        raise ValidationError('DEPENDENCY_CYCLE',
                              'Fixed repair ownership creates a cyclic event dependency; '
                              'earliest feasible schedule cannot be certified')
    waiting_total = ZERO
    teams = []
    for k, route in enumerate(routes):
        travel_k = repair_k = wait_k = ZERO
        events = []
        for p, (u, v) in enumerate(zip(route, route[1:])):
            e = edge_key(u, v)
            edge = instance['edges'][e]
            is_owner = e in owners and owners[e]['team'] == k and owners[e]['step'] == p
            repair = edge['repair'] if is_owner else ZERO
            wait = times[(k,p+1)] - times[(k,p)] - edge['travel'] - repair
            if wait < ZERO:
                raise ValidationError('INTERNAL_ERROR', 'Computed negative waiting time')
            travel_k += edge['travel']
            repair_k += repair
            wait_k += wait
            events.append(dict(step=p, edge=[u,v], start=times[(k,p)],
                               end=times[(k,p+1)], travel=edge['travel'],
                               repair=repair, waiting=wait, is_repair_owner=is_owner))
        finish = times[(k,len(route)-1)]
        if travel_k+repair_k+wait_k != finish:
            raise ValidationError('INTERNAL_ERROR', 'Breakdown disagrees with completion time')
        waiting_total += wait_k
        teams.append(dict(team=k, route=route, travel=travel_k, repair=repair_k,
                          waiting=wait_k, completion=finish, events=events))
    tc = sum((x['completion'] for x in teams), ZERO)
    if tc != base_travel + base_repair + waiting_total:
        raise ValidationError('INTERNAL_ERROR', 'Total cost accounting identity failed')
    return dict(tc=tc, base_travel=base_travel, base_repair=base_repair,
                waiting=waiting_total, teams=teams)



def verify_reported_event_schedule(instance: dict, routes: list[list[int]],
                                   owners: dict, observed: Any,
                                   tolerance: Decimal) -> dict:
    """Audit a supplied complete event-time schedule, without optimizing it."""
    if len(observed) != len(routes):
        raise ValidationError('INVALID_OBSERVED_SCHEDULE',
                              'reported_event_times must have one vector per team')
    t = {}
    for k, (route, row) in enumerate(zip(routes, observed)):
        if len(row) != len(route):
            raise ValidationError('INVALID_OBSERVED_SCHEDULE',
                                  f'Team {k} needs {len(route)} event times')
        for p, value in enumerate(row):
            t[(k,p)] = checked_nonnegative(value, f'time of team {k}, event {p}')
        if abs(t[(k,0)]) > tolerance:
            raise ValidationError('INVALID_OBSERVED_SCHEDULE',
                                  f'Team {k} must start at time 0')
    violations = []
    for k, route in enumerate(routes):
        for p, (u, v) in enumerate(zip(route, route[1:])):
            e = edge_key(u, v)
            edge = instance['edges'][e]
            owner = owners.get(e)
            repair_here = owner is not None and (owner['team'],owner['step']) == (k,p)
            min_end = t[(k,p)] + edge['travel'] + (edge['repair'] if repair_here else ZERO)
            if t[(k,p+1)] + tolerance < min_end:
                violations.append(f'Team {k} step {p}: event time shorter than required operation')
            if edge['damaged'] and not repair_here:
                release = t[(owner['team'],owner['step']+1)]
                if t[(k,p+1)] + tolerance < release + edge['travel']:
                    violations.append(f'Team {k} step {p}: passes damaged edge before its release')
    cost = sum((t[(k,len(route)-1)] for k,route in enumerate(routes)), ZERO)
    return dict(feasible=len(violations)==0, violations=violations,
                original_event_schedule_tc=cost)

def canonical_instance_fingerprint(instance: dict) -> str:
    def number_str(value: Decimal) -> str:
        return format(value.normalize(), 'f')
    payload = {
        'nodes': sorted(instance['nodes']),
        'depot': instance['depot'],
        'sink': instance['sink'],
        'edges': [
            {'u':u,'v':v,'travel':number_str(detail['travel']),
             'repair':number_str(detail['repair']),'damaged':detail['damaged']}
            for (u,v),detail in sorted(instance['edges'].items())
        ]
    }
    serialized = json.dumps(payload, sort_keys=True, separators=(',',':'))
    return hashlib.sha256(serialized.encode('utf-8')).hexdigest()


def verify_instance_solution(raw_instance: dict, raw_solution: dict) -> dict:
    instance = prepare_instance(raw_instance)
    out = dict(instance_id=instance['instance_id'],
               instance_sha256=canonical_instance_fingerprint(instance),
               method=raw_solution.get('method', 'unspecified'),
               status='INVALID', errors=[], verified_tc=None)
    try:
        if raw_solution.get('instance_id') is not None and instance['instance_id'] is not None:
            if raw_solution['instance_id'] != instance['instance_id']:
                raise ValidationError('INSTANCE_ID_MISMATCH',
                                      f"Instance {instance['instance_id']} and solution {raw_solution['instance_id']} differ")
        routes = normalize_routes(instance, raw_solution)
        if 'team_count' in raw_instance and len(routes) != int(raw_instance['team_count']):
            raise ValidationError('TEAM_COUNT_MISMATCH', 'Number of routes differs from selected K')
        owners = parse_repairs(instance, routes, raw_solution)
        connected = check_connectivity(instance, owners)
        if not connected:
            raise ValidationError('NOT_CONNECTED', 'Intact plus assigned restored roads do not connect all physical nodes')
        out['normalized_routes'] = routes
        out['repairs'] = [dict(edge=list(e), **details) for e, details in sorted(owners.items())]
        out['connectivity_valid'] = True
        base = sum((instance['edges'][edge_key(u,v)]['travel']
                    for route in routes for u,v in zip(route,route[1:])), ZERO)
        base += sum((instance['edges'][e]['repair'] for e in owners), ZERO)
        out['relaxed_cost'] = base
        is_relaxed = raw_solution.get('method', '').upper().replace('_','-') in ('R-K-RCRP','R--K--RCRP')
        try:
            earliest = compute_earliest(instance, routes, owners)
            out['full_schedule_feasible'] = True
            out['earliest_full_tc'] = earliest['tc']
            out['waiting_cost'] = earliest['waiting']
            out['teams'] = earliest['teams']
        except ValidationError as e:
            if e.code != 'DEPENDENCY_CYCLE':
                raise
            out['full_schedule_feasible'] = False
            out['full_schedule_error'] = str(e)
            if not is_relaxed:
                raise
        out['verified_tc'] = base if is_relaxed else out['earliest_full_tc']
        out['objective_model'] = 'R-K-RCRP (travel + repair; no waiting)' if is_relaxed else 'E-K-RCRP (sum of earliest team completion times)'
        if 'reported_tc' in raw_solution:
            reported = d(raw_solution['reported_tc'])
            out['reported_tc'] = reported
            out['difference_verified_minus_reported'] = out['verified_tc']-reported
        if 'reported_event_times' in raw_solution:
            observed = verify_reported_event_schedule(
                instance, routes, owners, raw_solution['reported_event_times'],
                d(raw_solution.get('schedule_tolerance', '0.000001')))
            out['original_event_schedule_audit'] = observed
            if not observed['feasible']:
                raise ValidationError('OBSERVED_SCHEDULE_INFEASIBLE',
                                      '; '.join(observed['violations']))
        if 'reported_team_times' in raw_solution and out.get('full_schedule_feasible'):
            obs = [d(x) for x in raw_solution['reported_team_times']]
            if len(obs) != len(routes):
                raise ValidationError('INVALID_SOLUTION', 'reported_team_times length differs from team count')
            out['reported_team_times'] = obs
            out['team_time_differences'] = [x['completion']-v for x,v in zip(out['teams'],obs)]
        bounds = raw_solution.get('certified_lower_bounds', {})
        if bounds:
            tolerance = d(raw_solution.get('bound_tolerance', '0.000001'))
            out['bound_checks'] = {}
            for label, value in bounds.items():
                bound = d(value)
                # Only E-K feasible solutions should be tested against E/R valid bounds.
                if not is_relaxed:
                    holds = out['verified_tc'] + tolerance >= bound
                    out['bound_checks'][label] = dict(best_bound=bound, passed=holds,
                                                       margin=out['verified_tc']-bound)
                    if not holds:
                        raise ValidationError('CERTIFIED_BOUND_VIOLATION',
                                              f'Verified TC {out["verified_tc"]} below certified {label} bound {bound}')
        out['status'] = 'VERIFIED'
        return out
    except ValidationError as e:
        out['errors'].append(dict(code=e.code, message=str(e)))
        return out


def extract_gurobi_log(log_text: str, depot: int, sink: int | None) -> dict:
    instance = re.search(r'^Instance\s*=\s*(\S+)\s*$', log_text, re.M)
    total = re.search(r'^Total\s*#\s*of\s*teams\s*=\s*(\d+)', log_text, re.M)
    objective = re.search(r'^Objective function\s*=\s*([-+\deE.]+)', log_text, re.M)
    if not total:
        raise ValidationError('INVALID_LOG', 'Could not parse total teams from Gurobi log')
    n = int(total.group(1))
    routes = [None] * n
    for match in re.finditer(r'^Team\s+(\d+)\s*=\s*(\[[^\n]*\])', log_text, re.M):
        k = int(match.group(1))
        if k >= n:
            raise ValidationError('INVALID_LOG', f'Team index {k} >= K={n}')
        route = ast.literal_eval(match.group(2))
        if not isinstance(route, list):
            raise ValidationError('INVALID_LOG', 'Team route not a list')
        if route and route[0] != depot:
            raise ValidationError('INVALID_LOG', f'Team {k} does not start at depot')
        if sink is not None and route and route[-1] == sink:
            route = route[:-1]
        routes[k] = route
    if any(r is None for r in routes):
        raise ValidationError('INVALID_LOG', 'Missing a team route in Gurobi log')
    repairs = []
    for match in re.finditer(r'^z\[(\d+),(\d+),(\d+)\]\s*=\s*([-+\deE.]+)', log_text, re.M):
        u, v, k = map(int, match.groups()[:3])
        if d(match.group(4)) > Decimal('0.5'):
            repairs.append(dict(u=u, v=v, team=k))
    return dict(instance_id=instance.group(1) if instance else None,
                method='E-K-RCRP', route_format='with_depot', routes=routes,
                repairs=repairs, reported_tc=objective.group(1) if objective else None,
                source='Gurobi final solution log; artificial sink removed')


def write_demo(out_dir: str):
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    instance = dict(instance_id='toy-waiting', depot=0, sink=4, nodes=[0,1,2,3],
                    edges=[dict(u=0,v=1,travel=1,repair=0,damaged=False),
                           dict(u=1,v=2,travel=2,repair=3,damaged=True),
                           dict(u=2,v=3,travel=1,repair=0,damaged=False)])
    sol = dict(instance_id='toy-waiting', method='GAT-DRL-GA',
               route_format='with_depot', routes=[[0,1,2],[0,1,2,3]],
               team_orders=[[1,2],[3,4,5]], reported_tc='15',
               certified_lower_bounds={'illustrative_relaxed_lower_bound':'10'})
    save_json(str(folder/'toy_instance.json'), instance)
    save_json(str(folder/'toy_ga_solution.json'), sol)
    result = verify_instance_solution(instance, sol)
    save_json(str(folder/'toy_validation.json'), result)
    return result


def main():
    ap = argparse.ArgumentParser(description='Independent K-RCRP fixed-solution validator')
    sub = ap.add_subparsers(dest='command', required=True)
    parser = sub.add_parser('validate')
    parser.add_argument('--instance', required=True)
    parser.add_argument('--solution', required=True)
    parser.add_argument('--out', required=True)
    parser = sub.add_parser('extract-gurobi')
    parser.add_argument('--log', required=True)
    parser.add_argument('--depot', required=True, type=int)
    parser.add_argument('--sink', type=int, default=None)
    parser.add_argument('--out', required=True)
    parser = sub.add_parser('demo')
    parser.add_argument('--out-dir', default='example_isv')
    args = ap.parse_args()
    if args.command == 'validate':
        result = verify_instance_solution(load_json(args.instance), load_json(args.solution))
        save_json(args.out, result)
        print('STATUS:', result['status'])
        print('VALIDATED TC:', result['verified_tc'])
        if result['errors']:
            print('ERRORS:', result['errors'])
    elif args.command == 'extract-gurobi':
        raw = Path(args.log).read_text(encoding='utf-8')
        result = extract_gurobi_log(raw, args.depot, args.sink)
        save_json(args.out, result)
        print(f"Extracted {len(result['routes'])} team routes and {len(result['repairs'])} repairs")
    else:
        result = write_demo(args.out_dir)
        print('Example status:', result['status'], 'TC:', result['verified_tc'])
        print('Relaxed travel+repair cost:', result['relaxed_cost'])
        print('Crew completion times:', [x['completion'] for x in result.get('teams',[])])


if __name__ == '__main__':
    main()
