"""GENOME v0.3 — bounded, offline capability composition experiment."""
from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import random
from pathlib import Path
from dataclasses import dataclass

Point = tuple[int, int]
HERE = Path(__file__).resolve().parent
VERSION = "0.3.0"
BASELINE = "heap+zero"
# Only these locally authored, reviewed-at-source primitives are executable.
HEURISTICS = {
    "zero": lambda p, g: 0,
    "manhattan": lambda p, g: abs(p[0] - g[0]) + abs(p[1] - g[1]),
}


@dataclass(frozen=True)
class Case:
    name: str
    grid: tuple[tuple[int, ...], ...]  # 0 = obstacle; positive = entry cost
    start: Point
    goal: Point

    def neighbors(self, p: Point):
        for dr, dc in ((-1, 0), (0, -1), (0, 1), (1, 0)):
            r, c = p[0] + dr, p[1] + dc
            if 0 <= r < len(self.grid) and 0 <= c < len(self.grid[0]) and self.grid[r][c] > 0:
                yield (r, c), self.grid[r][c]


@dataclass(frozen=True)
class Result:
    path: tuple[Point, ...] | None
    cost: int | None
    expanded: int


def solve(case: Case, heuristic: str) -> Result:
    """Compose a min-heap frontier with one approved heuristic."""
    h = HEURISTICS[heuristic]
    best = {case.start: 0}
    prev = {}
    queue = [(h(case.start, case.goal), 0, case.start)]
    expanded = 0
    while queue:
        _, cost, p = heapq.heappop(queue)
        if cost != best[p]:
            continue
        expanded += 1
        if p == case.goal:
            path = [p]
            while p != case.start:
                p = prev[p]
                path.append(p)
            return Result(tuple(reversed(path)), cost, expanded)
        for q, weight in case.neighbors(p):
            new = cost + weight
            if q not in best or new < best[q]:
                best[q] = new
                prev[q] = p
                heapq.heappush(queue, (new + h(q, case.goal), new, q))
    return Result(None, None, expanded)


def oracle(case: Case) -> int | None:
    """Independent Bellman-Ford relaxation; never uses solve or neighbors."""
    cells = [(r, c) for r, row in enumerate(case.grid) for c, v in enumerate(row) if v]
    edges = [(p, q, case.grid[q[0]][q[1]]) for p in cells for q in cells
             if abs(p[0]-q[0]) + abs(p[1]-q[1]) == 1]
    d = {case.start: 0}
    for _ in range(max(0, len(cells)-1)):
        changed = False
        for p, q, w in edges:
            if p in d and (q not in d or d[p]+w < d[q]):
                d[q] = d[p]+w
                changed = True
        if not changed:
            break
    return d.get(case.goal)


def verify(case: Case, result: Result, expected: int | None) -> bool:
    if result.cost != expected or not isinstance(result.expanded, int) or result.expanded < 1:
        return False
    if expected is None:
        return result.path is None
    p = result.path
    if not p or p[0] != case.start or p[-1] != case.goal or len(set(p)) != len(p):
        return False
    for r, c in p:
        if not (0 <= r < len(case.grid) and 0 <= c < len(case.grid[0])) or case.grid[r][c] <= 0:
            return False
    if any(abs(a[0]-b[0])+abs(a[1]-b[1]) != 1 for a, b in zip(p, p[1:])):
        return False
    return sum(case.grid[r][c] for r, c in p[1:]) == expected


def cases(seed: int, n: int = 18) -> list[Case]:
    rng = random.Random(seed)
    out = [
        Case("unreachable", ((1,0,1),(1,0,1),(1,0,1)), (0,0), (2,2)),
        Case("same", ((1,),), (0,0), (0,0)),
        Case("weighted-detour", ((1,9,1),(1,1,1)), (0,0), (0,2)),
    ]
    for i in range(n):
        size = rng.randint(8, 12)
        grid = [[0 if rng.random() < 0.19 else (1 if i % 2 == 0 else rng.randint(1,7))
                 for _ in range(size)] for _ in range(size)]
        grid[0][0] = grid[-1][-1] = 1
        out.append(Case(f"{seed}-{i}", tuple(map(tuple, grid)), (0,0), (size-1,size-1)))
    return out


def evaluate(heuristic: str, dataset: list[Case]) -> dict:
    records = []
    for case in dataset:
        expected = oracle(case)
        result = solve(case, heuristic)
        records.append({"case": case.name, "expected": expected, "cost": result.cost,
                        "expanded": result.expanded, "verified": verify(case, result, expected)})
    return {"passed": sum(x["verified"] for x in records), "total": len(records),
            "expanded": sum(x["expanded"] for x in records), "cases": records}


def choose(training: dict) -> str:
    """Rank verified compositions, deterministic tie break prefers baseline."""
    eligible = [name for name, result in training.items()
                if result["passed"] == result["total"] and result["total"] > 0]
    if not eligible:
        raise ValueError("No verified candidate")
    return min(eligible, key=lambda x: (training[x]["expanded"], x != BASELINE, x))


def decision(selected: str, baseline: dict, candidate: dict) -> str:
    if (baseline["total"] <= 0 or baseline["total"] != candidate["total"]
            or baseline["passed"] != baseline["total"]
            or candidate["passed"] != candidate["total"]):
        return "REJECT"
    if selected == BASELINE or candidate["expanded"] >= baseline["expanded"]:
        return "NO_IMPROVEMENT"
    return "PROPOSE_FOR_HUMAN_REVIEW"


def catalog(path: Path = HERE / "catalog.json") -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or len(data) > 100:
        raise ValueError("Catalog must be a list of at most 100 records")
    safe = []
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("Invalid catalog record")
        repo, sha = item.get("repository"), item.get("commit")
        if (not isinstance(repo, str) or not repo or len(repo) > 200
                or not isinstance(sha, str) or len(sha) != 40
                or any(c not in "0123456789abcdef" for c in sha)):
            raise ValueError("Invalid repository or commit")
        # No code paths, commands or self-reported approval fields are consumed.
        safe.append({"repository": repo, "commit": sha,
                     "status": "UNREVIEWED_METADATA_ONLY"})
    return safe


def run(catalog_path: Path = HERE / "catalog.json") -> dict:
    registry = catalog(catalog_path)
    train, holdout = cases(31415), cases(27182)
    # Separate held-out edge cases; randomized cases also use a different seed.
    holdout[:3] = [Case("holdout-island", ((1,0,0),(0,0,0),(0,0,1)), (0,0),(2,2)),
                   Case("holdout-same", ((2,1),(1,3)), (1,1),(1,1)),
                   Case("holdout-detour", ((1,8,1),(1,0,1),(1,1,1)), (0,0),(0,2))]
    training = {f"heap+{h}": evaluate(h, train) for h in HEURISTICS}
    selected = choose(training)
    baseline = evaluate("zero", holdout)
    candidate = evaluate(selected.split("+")[1], holdout)
    verdict = decision(selected, baseline, candidate)
    payload = {
        "version": VERSION, "capability_gap": "efficient optimal weighted-grid planning",
        "catalog": registry, "external_code_executed": False,
        "composition": {"frontier": "heap", "heuristic": selected.split("+")[1]},
        "training_seed": 31415, "holdout_seed": 27182,
        "training": training, "holdout": {"baseline": baseline, "candidate": candidate},
        "expanded_reduction_pct": round(100*(baseline["expanded"]-candidate["expanded"])/baseline["expanded"], 2),
        "decision": verdict, "automatically_integrated": False,
        "limits": ["synthetic 2D grid only", "holdout not used in candidate selection",
                   "external repositories not benchmarked", "no external execution sandbox claimed"],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    payload["sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional new report file (refuses overwrite)")
    parser.add_argument("--catalog", type=Path, default=HERE / "catalog.json")
    args = parser.parse_args()
    report = run(args.catalog)
    body = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as f:
            f.write(body)
    print(body, end="")


if __name__ == "__main__":
    main()
