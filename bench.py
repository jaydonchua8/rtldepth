"""Measures what regrouping does to logic depth, and how fast the analysis runs.
Writes bench_results.json and prints the tables quoted in the README."""
import json
import os
import random
import statistics
import time

import gen
from rtldepth import Design, Elab, analyze, MODES

HERE = os.path.dirname(os.path.abspath(__file__))


def chain_module(op, n, width, late=False):
    ports = ["input [%d:0] x%d" % (width - 1, i) for i in range(n)]
    ports += ["input [%d:0] p" % (width - 1), "input [%d:0] q" % (width - 1), "output [%d:0] y" % (width - 1)]
    terms = ["x%d" % i for i in range(n)]
    body = ""
    if late:
        body = "wire [%d:0] slow;\nassign slow = (p + q) ^ (p - q);\n" % (width - 1)
        terms[0] = "slow"
    return "module chain (%s);\n%sassign y = %s;\nendmodule\n" % (", ".join(ports), body, (" %s " % op).join(terms))


def measure(src, adder):
    d = Design(src)
    out = {}
    for mode in MODES:
        e = Elab(d, mode, adder)
        out[mode] = {"depth": e.worst(), "gates": e.gates()}
    return out


def chains():
    rows = []
    for op, adder, width in (("^", "prefix", 32), ("+", "prefix", 32), ("+", "ripple", 32)):
        for n in (4, 8, 16):
            for late in (False, True):
                m = measure(chain_module(op, n, width, late), adder)
                rows.append({"op": op, "adder": adder, "width": width, "operands": n, "late_first_operand": late,
                             "depth": {k: m[k]["depth"] for k in MODES}, "gates": {k: m[k]["gates"] for k in MODES}})
    return rows


def fixtures():
    rows = []
    for name in ("checksum.v", "alu.v"):
        with open(os.path.join(HERE, name)) as f:
            src = f.read()
        for adder in ("prefix", "ripple"):
            m = measure(src, adder)
            rows.append({"file": name, "adder": adder, "depth": {k: m[k]["depth"] for k in MODES},
                         "gates": {k: m[k]["gates"] for k in MODES}})
    return rows


def random_designs(count=200, seed=11):
    rng = random.Random(seed)
    stats = {m: {"better": 0, "same": 0, "worse": 0, "ratios": []} for m in ("balanced", "timing")}
    mismatches = vectors = statements = gates = 0
    seconds = 0.0
    for i in range(count):
        src = gen.module(rng, n_inputs=6, n_wires=8, n_regs=4, depth=3)
        design = Design(src)
        t0 = time.perf_counter()
        analyze(src)
        seconds += time.perf_counter() - t0
        elabs = {m: Elab(design, m) for m in MODES}
        base = elabs["asis"].worst()
        statements += len(design.assign) + len(design.next)
        gates += elabs["asis"].gates()
        for m in ("balanced", "timing"):
            after = elabs[m].worst()
            stats[m]["better" if after < base else "same" if after == base else "worse"] += 1
            if base:
                stats[m]["ratios"].append(after / base)
        for _ in range(10):
            env = gen.vector(rng, design)
            want = elabs["asis"].eval_bits(env)
            vectors += 1
            if any(elabs[m].eval_bits(env) != want for m in ("balanced", "timing")):
                mismatches += 1
    out = {"designs": count, "statements": statements, "gates_asis": gates,
           "equivalence_vectors": vectors, "equivalence_mismatches": mismatches,
           "analyze_ms_per_design": round(1000 * seconds / count, 2),
           "statements_per_second": round(statements / seconds)}
    for m in stats:
        r = stats[m].pop("ratios")
        stats[m]["mean_depth_ratio"] = round(statistics.mean(r), 3)
        stats[m]["median_depth_ratio"] = round(statistics.median(r), 3)
        out[m] = stats[m]
    return out


def big_design(seed=3):
    rng = random.Random(seed)
    src = gen.module(rng, n_inputs=24, n_wires=400, n_regs=60, depth=3, name="big")
    best = None
    for _ in range(3):
        t0 = time.perf_counter()
        rep = analyze(src)
        dt = time.perf_counter() - t0
        best = dt if best is None else min(best, dt)
    return {"statements": 460, "source_lines": len(src.split("\n")), "gates": rep["gates"],
            "worst_depth": rep["worst_depth"], "worst_depth_after": rep["worst_depth_after"],
            "analyze_seconds_best_of_3": round(best, 3)}


def main():
    results = {"chains": chains(), "fixtures": fixtures(), "random": random_designs(), "big": big_design()}
    with open(os.path.join(HERE, "bench_results.json"), "w") as f:
        json.dump(results, f, indent=1)
    print("chains: worst depth in gate levels (as written / balanced by position / grouped by arrival)")
    print("op adder  width operands late-first | depth asis balanced timing | gates asis timing")
    for r in results["chains"]:
        print("%-2s %-7s %5d %8d %-10s | %10d %8d %6d | %10d %6d" % (
            r["op"], r["adder"], r["width"], r["operands"], "yes" if r["late_first_operand"] else "no",
            r["depth"]["asis"], r["depth"]["balanced"], r["depth"]["timing"], r["gates"]["asis"], r["gates"]["timing"]))
    print()
    print("fixtures")
    for r in results["fixtures"]:
        print("%-11s %-7s depth %3d -> balanced %3d, timing %3d | gates %5d -> %5d" % (
            r["file"], r["adder"], r["depth"]["asis"], r["depth"]["balanced"], r["depth"]["timing"],
            r["gates"]["asis"], r["gates"]["timing"]))
    r = results["random"]
    print()
    print("random designs: %d modules, %d statements, %d gates" % (r["designs"], r["statements"], r["gates_asis"]))
    for m in ("balanced", "timing"):
        s = r[m]
        print("  %-8s worst depth better on %d, same on %d, worse on %d; mean ratio %.3f, median %.3f" % (
            m, s["better"], s["same"], s["worse"], s["mean_depth_ratio"], s["median_depth_ratio"]))
    print("  regrouped netlists vs as-written on %d random vectors: %d mismatches" % (
        r["equivalence_vectors"], r["equivalence_mismatches"]))
    print("  analyze(): %.2f ms per design, %d statements per second" % (
        r["analyze_ms_per_design"], r["statements_per_second"]))
    b = results["big"]
    print()
    print("one module with %d statements (%d gates): analyze() takes %.3f s, depth %d -> %d" % (
        b["statements"], b["gates"], b["analyze_seconds_best_of_3"], b["worst_depth"], b["worst_depth_after"]))


if __name__ == "__main__":
    main()
