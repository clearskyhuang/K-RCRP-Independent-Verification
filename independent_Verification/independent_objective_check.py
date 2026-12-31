#!/usr/bin/env python3
"""Independently calculate TC for supplied fixed routes and repair assignments.

Both input data files are plain text. The calculation uses only Python's
standard library; it does not run an optimizer or compare historical costs.
"""
from __future__ import annotations

import ast
from decimal import Decimal
import hashlib
import re
from pathlib import Path
from typing import Any

from verify_mpc_txt_solution import parse_mpc_file, parse_original_txt
from k_rcrp_independent_validator import verify_instance_solution, edge_key

METHOD_FILES = {
    "GAT-DRL": ("GAT_DRL_Routes_RepairOwner.txt",),
    "GAT-DRL-GA": ("GAT-DRL-GA_Routes_RepairOwner.txt",),
    "GA": ("GA_Routes_RepairOwner.txt",),
}
METHOD_LABELS = {
    "GAT-DRL": "Dynamic GAT-DRL",
    "GAT-DRL-GA": "Dynamic GAT-DRL-GA",
    "GA": "Pure GA",
}

# Methods selected for each instance and number of teams.
# This is a selection list only; no target costs are stored here.
SELECTED_METHODS = {
    ('MPC-10-20-15-5', 2): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-15-5', 3): ('GAT-DRL-GA',),
    ('MPC-10-20-15-5', 4): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-16-6', 2): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-16-6', 3): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-16-6', 4): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-17-7', 2): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-17-7', 3): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-17-7', 4): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-18-8', 2): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-18-8', 3): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-18-8', 4): ('GAT-DRL', 'GAT-DRL-GA', 'GA'),
    ('MPC-10-20-19-9', 2): ('GAT-DRL-GA', 'GA'),
    ('MPC-10-20-19-9', 3): ('GAT-DRL-GA',),
    ('MPC-10-20-19-9', 4): ('GAT-DRL-GA', 'GA'),
    ('MPC-20-40-32-12', 2): ('GAT-DRL-GA', 'GA'),
    ('MPC-20-40-32-12', 3): ('GAT-DRL-GA',),
    ('MPC-20-40-32-12', 4): ('GAT-DRL-GA', 'GA'),
    ('MPC-30-60-42-12', 2): ('GAT-DRL-GA',),
    ('MPC-30-60-42-12', 3): ('GAT-DRL-GA',),
    ('MPC-30-60-42-12', 4): ('GAT-DRL-GA',),
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def locate_team_folder(instance_dir: Path, team_count: int) -> Path:
    """Match 2, K=2, K2, 2_teams, teams_2 and similar folder names."""
    accepted = {
        f"k{team_count}",
        f"{team_count}teams",
        f"teams{team_count}",
        f"{team_count}team",
        f"team{team_count}",
        str(team_count),
    }
    folders = [p for p in instance_dir.iterdir() if p.is_dir()]
    matches = [p for p in folders if _normalize_name(p.name) in accepted]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(
            f"More than one folder matches K={team_count}: "
            + ", ".join(p.name for p in matches)
        )
    raise FileNotFoundError(
        f"No K={team_count} folder under {instance_dir}. "
        f"Available folders: {[p.name for p in folders]}"
    )


def _solution_name_key(name: str) -> str:
    name = Path(name).name.lower()
    while name.endswith(".txt"):
        name = name[:-4]
    return _normalize_name(name)


def locate_method_file(team_dir: Path, method: str) -> Path:
    """Accept underscore/hyphen variants without confusing GA and GAT-DRL."""
    if method not in METHOD_FILES:
        raise ValueError(f"Unsupported method: {method}")

    aliases = METHOD_FILES[method]

    expected = {_solution_name_key(name) for name in aliases}
    matches = [
        p for p in team_dir.iterdir()
        if p.is_file() and p.name.lower().endswith(".txt")
        and _solution_name_key(p.name) in expected
    ]
    if len(matches) == 1:
        return matches[0].resolve()
    if len(matches) > 1:
        raise ValueError(
            f"Several {method} solution files in {team_dir}: "
            + ", ".join(p.name for p in matches)
        )
    raise FileNotFoundError(
        f"Cannot find {method} Routes_RepairOwner file in {team_dir}. "
        f"Accepted names: {aliases}"
    )


def parse_solution_txt(
    path: Path,
    instance_id: str,
    depot: int,
    team_count: int,
    method: str,
) -> dict[str, Any]:
    """Safely load only Python-literal `Routes` and `repair_owner` assignments."""
    source = path.read_text(encoding="utf-8-sig")
    tree = ast.parse(source, filename=str(path), mode="exec")
    allowed = {"Routes", "repair_owner"}
    values: dict[str, Any] = {}

    for statement in tree.body:
        if (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        ):
            continue

        if not (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
        ):
            raise ValueError(
                f"{path.name}: only literal assignments to Routes and repair_owner are allowed"
            )
        name = statement.targets[0].id
        if name not in allowed or name in values:
            raise ValueError(f"{path.name}: unexpected or duplicate variable {name!r}")
        values[name] = ast.literal_eval(statement.value)

    if set(values) != allowed:
        raise ValueError(
            f"{path.name}: expected variables {sorted(allowed)}, got {sorted(values)}"
        )

    routes = values["Routes"]
    owners = values["repair_owner"]
    if not isinstance(routes, list) or not isinstance(owners, list):
        raise ValueError("Routes and repair_owner must both be lists")
    if len(routes) != team_count or len(owners) != team_count:
        raise ValueError(
            f"{path.name}: selected K={team_count}, but "
            f"len(Routes)={len(routes)}, len(repair_owner)={len(owners)}"
        )

    clean_routes: list[list[int]] = []
    for k, row in enumerate(routes):
        if not isinstance(row, (list, tuple)):
            raise ValueError(f"{path.name}: Routes[{k}] is not a list")
        route = [int(v) for v in row]
        if not route:
            route = [depot]
        if route[0] != depot:
            raise ValueError(
                f"{path.name}: Routes[{k}] must begin at depot {depot}; "
                "an idle team should be [depot]"
            )
        clean_routes.append(route)

    clean_owners: list[list[tuple[int, int]]] = []
    repairs: list[dict[str, Any]] = []

    for k, row in enumerate(owners):
        if not isinstance(row, (list, tuple)):
            raise ValueError(f"{path.name}: repair_owner[{k}] must be a list")
        clean_row = []
        for j, edge in enumerate(row):
            if not isinstance(edge, (list, tuple)) or len(edge) != 2:
                raise ValueError(
                    f"{path.name}: repair_owner[{k}][{j}] must be a (u,v) pair"
                )
            u, v = int(edge[0]), int(edge[1])
            if u == v:
                raise ValueError(f"{path.name}: repair_owner[{k}][{j}] is a self-loop")
            clean_row.append((u, v))
            key = edge_key(u, v)
            matches = [
                (p, a, b)
                for p, (a, b) in enumerate(zip(clean_routes[k], clean_routes[k][1:]))
                if edge_key(a, b) == key
            ]
            if not matches:
                raise ValueError(
                    f"{path.name}: team {k} owns repair edge ({u},{v}), "
                    "but its route does not traverse the road"
                )
            # Same convention as the original checker: first occurrence of
            # this undirected edge in the owner team's route.
            p, a, b = matches[0]
            repairs.append({
                "u": a,
                "v": b,
                "team": k,
                "step": p,
                "origin": "read_from_repair_owner_txt",
            })
        clean_owners.append(clean_row)

    return {
        "instance_id": instance_id,
        "method": method,
        "route_format": "with_depot",
        "routes": clean_routes,
        "repairs": repairs,
        "input_solution_file": path.name,
        "input_solution_path": str(path.resolve()),
        "input_solution_sha256": sha256(path),
        "raw_Routes": routes,
        "raw_repair_owner": owners,
    }


def display_number(value):
    return "N/A" if value is None else f"{value:.2f}"


def read_benchmark(team_dir, tag):
    """Read the last reported objective and gap from the archived log."""
    path = team_dir / f"Gurobi_{tag}_K_RCRP.log"
    if not path.is_file():
        return None, None
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    matches = list(re.finditer(
        r"Best objective\s+([^,\r\n]+),\s*best bound\s+([^,\r\n]+),\s*gap\s+([^\r\n]+)", text))
    if not matches:
        return None, None
    def number(raw):
        try:
            value = Decimal(raw.strip().rstrip("%"))
            return value if value.is_finite() else None
        except Exception:
            return None
    return number(matches[-1].group(1)), number(matches[-1].group(3))


def calculate_tc(instance, solution):
    """Reconstruct the earliest feasible schedule for the fixed plan."""
    result = verify_instance_solution(instance, solution)
    if result.get("status") != "VERIFIED":
        raise ValueError(f"Fixed-plan calculation failed: {result.get('errors')}")
    return result["verified_tc"]


def main(instances, team_counts):
    """Select instance names and team counts through the two input lists."""
    root = Path(__file__).resolve().parent / "cases"
    instances = list(dict.fromkeys(instances))
    team_counts = list(dict.fromkeys(team_counts))
    if any(not isinstance(k, int) or isinstance(k, bool) or k < 1 for k in team_counts):
        raise ValueError("team_counts must contain positive integers")

    print("TC (original numerical precision):")
    print("Calculated using the instance data in <instance>-original.txt.")
    print("TC (present numerical precision):")
    print("Calculated using the instance data in <instance>.txt.")
    print("Both costs are calculated using the same routing and repair task assignments.")
    print("Benchmark TC and Gap are read from the archived Gurobi logs.")
    results = []

    for name in instances:
        if not (root / name).is_dir():
            raise FileNotFoundError(f"Instance folder not found: {name}")
        selected = [k for k in team_counts if (name, k) in SELECTED_METHODS]
        if not selected:
            continue
        folder = root / name
        standard = parse_mpc_file((folder / f"{name}.txt").read_text(encoding="utf-8-sig"), "rounded_2")
        original = parse_original_txt(folder / f"{name}-original.txt")
        # Ensure the two inputs describe the same physical network and depot.
        def topology(ins):
            return (ins['instance_id'], ins['depot'], ins['sink'], ins['team_count'],
                    tuple(sorted(ins['nodes'])),
                    {(e['u'], e['v'], e['damaged']) for e in ins['edges']})
        if topology(original) != topology(standard):
            raise ValueError(f"The two instance files describe different networks: {name}")
        for k in selected:
            if k > standard['team_count']:
                raise ValueError(f"Invalid team count: {name}, K={k}")
            team_dir = locate_team_folder(folder, k)
            original_k = dict(original, team_count=k)
            standard_k = dict(standard, team_count=k)
            print(f"\nInstance: {name}")
            print(f"K = {k}\n")
            print("Benchmark results:")
            print(f'{"Method":<16}{"TC":>10}{"Gap (%)":>12}')
            for tag in ("E", "R"):
                tc, gap = read_benchmark(team_dir, tag)
                print(f'{tag+"-K-RCRP":<16}{display_number(tc):>10}{display_number(gap):>12}')
            print("\nIndependent recalculation:")
            print(f'{"Method":<23}{"TC (original numerical precision)":>34}  {"TC (present numerical precision)":>33}')
            for method in SELECTED_METHODS[name, k]:
                path = locate_method_file(team_dir, method)
                solution = parse_solution_txt(path, standard['instance_id'], standard['depot'], k, method)
                a = calculate_tc(original_k, solution)
                b = calculate_tc(standard_k, solution)
                print(f'{METHOD_LABELS[method]:<23}{display_number(a):>34}  {display_number(b):>33}')
                results.append({"instance": name, "K": k, "method": METHOD_LABELS[method],
                                "original_TC": a, "gurobi_TC": b})
    if not results:
        print("No selected methods for the requested instances and team counts.")
    return results


if __name__ == "__main__":
    instances = [
        'MPC-10-20-15-5',
        'MPC-10-20-16-6',
        'MPC-10-20-17-7',
        'MPC-10-20-18-8',
        'MPC-10-20-19-9',
        'MPC-20-40-32-12',
        'MPC-30-60-42-12',
    ]
    team_counts = [2, 3, 4]
    main(instances, team_counts)
