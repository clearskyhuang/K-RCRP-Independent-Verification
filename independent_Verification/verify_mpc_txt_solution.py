#!/usr/bin/env python3
"""Independent audit of historical MPC-ARCP TXT instances and Gurobi TXT solutions.

Requires the companion k_rcrp_independent_validator.py from the existing ISV prototype.
Outputs a full-precision and a per-edge two-decimal travel-time audit to determine
which convention reproduces the archived MIP objective.

Run:
  python verify_mpc_txt_solution.py --instance MPC-10-20-14-5.txt \
    --solution MPC-ARCP_MPC-10-20-14-5_solution.txt --out-dir audit

This script never calls a solver or the original DRL/GA objective evaluator.
"""
from __future__ import annotations
import argparse
from decimal import Decimal, localcontext, ROUND_HALF_EVEN
from pathlib import Path
import re
import sys

from k_rcrp_independent_validator import (
    save_json, extract_gurobi_log, verify_instance_solution,
)

HEADINGS = (
    'NODE_COORD_SECTION', 'LIST_OF_ALL_EDGES_DATA_SECTION',
    'DAMAGED_EDGES_DATA_SECTION', 'COMPONENTS', 'TEAMS PER DEPOT',
)


def parse_mpc_file(text: str, mode: str, expected_sink: int | None = None) -> dict:
    if mode not in ('rounded_2', 'full_precision', 'explicit'):
        raise ValueError('Unsupported travel-time mode')
    current = None
    name = None
    speed = Decimal('1')
    coords: dict[int, tuple[Decimal,Decimal]] = {}
    roads: set[tuple[int,int]] = set()
    repairs: dict[tuple[int,int], Decimal] = {}
    depot_teams = []
    explicit_travel: dict[tuple[int, int], Decimal] = {}
    declared_sink = None
    for lineno,line in enumerate(text.splitlines(),1):
        line = line.strip()
        if not line:
            continue
        if line == 'NODE_COORD_SECTION':
            current = 'nodes'; continue
        if line.startswith('LIST_OF_ALL_EDGES_DATA_SECTION'):
            current = 'roads'; continue
        if line.startswith('DAMAGED_EDGES_DATA_SECTION'):
            current = 'damaged'; continue
        if line == 'COMPONENTS':
            current = 'components'; continue
        if line.startswith('TEAMS PER DEPOT'):
            current = 'depots'; continue
        if current is None:
            if line.startswith('NAME:'):
                name = line.partition(':')[2].strip()
            if line.startswith('ARTIFICIAL_SINK_ID:'):
                declared_sink = int(line.partition(':')[2].strip())
            if line.startswith('SPEED:'):
                speed = Decimal(line.partition(':')[2].strip())
            continue
        parts = line.split()
        if current == 'nodes':
            if len(parts)!=3: raise ValueError(f'Bad coordinates on line {lineno}: {line}')
            coords[int(parts[0])] = (Decimal(parts[1]),Decimal(parts[2]))
        elif current == 'roads':
            if len(parts) != (3 if mode == 'explicit' else 2):
                raise ValueError(f'Bad road on line {lineno}: {line}')
            u,v = map(int,parts[:2]); key = tuple(sorted((u,v)))
            roads.add(key)
            if mode == 'explicit':
                duration = Decimal(parts[2])
                if not duration.is_finite() or duration < 0:
                    raise ValueError(f'Invalid travel time {key}')
                if key in explicit_travel and explicit_travel[key] != duration:
                    raise ValueError(f'Conflicting travel times {key}')
                explicit_travel[key] = duration
        elif current == 'damaged':
            if len(parts)!=3: raise ValueError(f'Bad damaged edge on line {lineno}: {line}')
            u,v = map(int,parts[:2]); r=Decimal(parts[2]); key=tuple(sorted((u,v)))
            if key in repairs and repairs[key]!=r:
                raise ValueError(f'Conflicting repair times {key}')
            repairs[key]=r
        elif current == 'depots':
            if len(parts)!=2: raise ValueError(f'Bad team allocation on line {lineno}: {line}')
            depot_teams.append(tuple(map(int,parts)))
    if not name or not coords or not roads or not depot_teams:
        raise ValueError('Incomplete MPC TXT data')
    if len(depot_teams)!=1:
        raise ValueError('Only single-depot instance is currently supported')
    depot, nteams = depot_teams[0]
    if speed<=0: raise ValueError('SPEED must be positive')
    if not set(repairs).issubset(roads):
        raise ValueError('Damaged edges include non-existent roads')
    edges=[]
    with localcontext() as ctx:
        ctx.prec = 36
        for u,v in sorted(roads):
            if mode == 'explicit':
                travel = explicit_travel[(u,v)]
            else:
                x1,y1=coords[u]; x2,y2=coords[v]
                euclidean = ((x1-x2)**2+(y1-y2)**2).sqrt()/speed
                travel = (euclidean.quantize(Decimal('0.01'),rounding=ROUND_HALF_EVEN)
                          if mode=='rounded_2' else euclidean.quantize(Decimal('0.0000000000000000000000001')))
            edges.append(dict(u=u,v=v,travel=str(travel),
                              damaged=(u,v) in repairs,
                              repair=str(repairs.get((u,v),Decimal('0')))))
    sink = expected_sink if expected_sink is not None else (declared_sink if declared_sink is not None else max(coords)+1)
    return dict(instance_id=name,nodes=sorted(coords),depot=depot,sink=sink,
                edges=edges, edge_weight_type='EUC_2D',
                travel_time_convention=mode, team_count=nteams)



def parse_original_txt(path: str | Path) -> dict:
    """Read explicit original road travel times and repair durations.

    Node coordinates are descriptive; no distances are reconstructed or
    rounded when evaluating the original numerical precision.
    """
    data = parse_mpc_file(Path(path).read_text(encoding='utf-8-sig'), 'explicit')
    return {key: data[key] for key in
            ('instance_id', 'nodes', 'depot', 'sink', 'team_count', 'edges')}


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--instance',required=True)
    ap.add_argument('--solution',required=True)
    ap.add_argument('--out-dir',required=True)
    args=ap.parse_args()
    instance_text=Path(args.instance).read_text(encoding='utf-8-sig')
    solution_text=Path(args.solution).read_text(encoding='utf-8-sig')
    out=Path(args.out_dir)
    out.mkdir(parents=True,exist_ok=True)
    summary=[]
    for mode in (('explicit',) if 'EDGE_WEIGHT_TYPE: EXPLICIT_TRAVEL_TIME' in instance_text else ('rounded_2','full_precision')):
        ins=parse_mpc_file(instance_text,mode)
        solution=extract_gurobi_log(solution_text, ins['depot'], ins['sink'])
        if ins['team_count'] != len(solution['routes']):
            raise ValueError('Number of teams does not match input file')
        validation=verify_instance_solution(ins,solution)
        save_json(str(out/f'instance_{mode}.json'),ins)
        save_json(str(out/'gurobi_solution.json'),solution)
        save_json(str(out/f'verification_{mode}.json'),validation)
        result=dict(mode=mode,status=validation['status'],
                    reported_tc=str(validation.get('reported_tc','')),
                    verified_tc=str(validation.get('verified_tc','')),
                    difference=str(validation.get('difference_verified_minus_reported','')),
                    total_travel=str(validation.get('relaxed_cost','')),
                    waiting=str(validation.get('waiting_cost','')),
                    team_completions=[str(t['completion']) for t in validation.get('teams',[])])
        if validation.get('errors'):
            result['errors']=validation['errors']
        summary.append(result)
        print('\nMODE:',mode,'STATUS:',validation['status'])
        print('  reported TC:',result['reported_tc'])
        print('  verified TC:',result['verified_tc'])
        print('  difference :',result['difference'])
        print('  teams      :',result['team_completions'])
        print('  waiting    :',result['waiting'])
        if result.get('errors'): print('  ERRORS     :',result['errors'])
    save_json(str(out/'comparison.json'),dict(instance=ins['instance_id'],comparisons=summary))

if __name__=='__main__':
    main()
