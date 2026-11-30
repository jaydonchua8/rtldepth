import io
import contextlib
import itertools
import os
import random
import unittest

import gen
from rtldepth import (Design, Elab, Netlist, RtlError, analyze, evaluate_design, main, ADDERS, MODES)

HERE = os.path.dirname(os.path.abspath(__file__))


def read(name):
    with open(os.path.join(HERE, name)) as f:
        return f.read()


def mod(body, ports):
    return "module t (%s);\n%s\nendmodule\n" % (ports, body)


def run(src, env, mode="asis", adder="prefix"):
    return Elab(Design(src), mode, adder).eval_bits(env)


class Adders(unittest.TestCase):
    def test_exhaustive_5_bit_add_with_carry(self):
        for arch in ADDERS:
            nl = Netlist()
            a = [nl.inp("a%d" % i) for i in range(5)]
            b = [nl.inp("b%d" % i) for i in range(5)]
            c = nl.inp("c")
            s, cout = nl.add(a, b, c, arch)
            for x, y, ci in itertools.product(range(32), range(32), range(2)):
                vals = {c: ci}
                for i in range(5):
                    vals[a[i]] = (x >> i) & 1
                    vals[b[i]] = (y >> i) & 1
                v = nl.simulate(vals)
                got = sum(v[n] << i for i, n in enumerate(s)) + (v[cout] << 5)
                self.assertEqual(got, x + y + ci, arch)

    def test_prefix_adder_is_logarithmic_and_ripple_is_linear(self):
        depth = {}
        for arch in ADDERS:
            for w in (8, 32):
                nl = Netlist()
                a = [nl.inp("a") for _ in range(w)]
                b = [nl.inp("b") for _ in range(w)]
                depth[arch, w] = max(nl.arr[n] for n in nl.add(a, b, 0, arch)[0])
        self.assertEqual(depth["ripple", 32] - depth["ripple", 8], 48)
        self.assertLessEqual(depth["prefix", 32] - depth["prefix", 8], 4)


class Semantics(unittest.TestCase):
    def test_width_rules_match_verilog_for_known_cases(self):
        src = mod("assign wide = a + b;\nassign narrow = a + b;\nassign cmp = (a + b) > 8'd250;\n"
                  "assign cat = {a[3:0], b[7:4]} >> 2;\nassign neg = -a;\nassign red = {&a, |a, ^a};",
                  "input [7:0] a, input [7:0] b, output [8:0] wide, output [7:0] narrow, output cmp, "
                  "output [7:0] cat, output [7:0] neg, output [2:0] red")
        got = run(src, {"a": 200, "b": 100})
        self.assertEqual(got["wide"], 300)
        self.assertEqual(got["narrow"], 44)
        self.assertEqual(got["cmp"], 0)       # 8-bit compare context: 44 > 250 is false
        self.assertEqual(got["cat"], ((200 & 15) << 4 | 100 >> 4) >> 2)
        self.assertEqual(got["neg"], 56)
        self.assertEqual(got["red"], 0b011)   # 200 has three bits set

    def test_comparators_exhaustive_4_bit(self):
        src = mod("assign y = {a < b, a <= b, a > b, a >= b, a == b, a != b};",
                  "input [3:0] a, input [3:0] b, output [5:0] y")
        for adder in ADDERS:
            e = Elab(Design(src), "asis", adder)
            for a, b in itertools.product(range(16), repeat=2):
                want = (a < b) << 5 | (a <= b) << 4 | (a > b) << 3 | (a >= b) << 2 | (a == b) << 1 | (a != b)
                self.assertEqual(e.eval_bits({"a": a, "b": b})["y"], want)

    def test_gates_match_reference_evaluator_on_random_modules(self):
        rng = random.Random(7)
        checked = 0
        for i in range(60):
            design = Design(gen.module(rng))
            for mode in MODES:
                e = Elab(design, mode, ADDERS[i % 2])
                for _ in range(8):
                    env = gen.vector(rng, design)
                    vals, nxt = evaluate_design(design, env)
                    got = e.eval_bits(env)
                    for name in design.regs:
                        self.assertEqual(got[name + ".d"], nxt[name], (i, mode, name))
                        checked += 1
        self.assertGreater(checked, 4000)


class Depth(unittest.TestCase):
    PORTS = "input [7:0] a, input [7:0] b, input [7:0] c, input [7:0] d, input [7:0] e, " \
            "input [7:0] f, input [7:0] g, input [7:0] h, output [7:0] y"

    def test_xor_chain_of_eight(self):
        d = Design(mod("assign y = a ^ b ^ c ^ d ^ e ^ f ^ g ^ h;", self.PORTS))
        self.assertEqual(Elab(d, "asis").worst(), 7)
        self.assertEqual(Elab(d, "balanced").worst(), 3)
        self.assertEqual(Elab(d, "timing").worst(), 3)

    def test_written_parentheses_are_respected_in_asis_mode(self):
        d = Design(mod("assign y = ((a ^ b) ^ (c ^ d)) ^ ((e ^ f) ^ (g ^ h));", self.PORTS))
        self.assertEqual(Elab(d, "asis").worst(), 3)

    def test_timing_mode_puts_the_late_operand_last(self):
        src = mod("wire [7:0] late;\nassign late = a + b;\nassign y = late & c & d & e & f & g & h;", self.PORTS)
        d = Design(src)
        base = Elab(d, "asis").worst()
        blind = Elab(d, "balanced").worst()
        timed = Elab(d, "timing")
        add_depth = base - 6
        self.assertEqual(blind, add_depth + 3)
        self.assertEqual(timed.worst(), add_depth + 1)
        self.assertEqual(timed.rewrite(4), "late & ((g & h) & ((c & d) & (e & f)))")

    def test_critical_path_is_attributed_to_source_lines(self):
        src = mod("wire [7:0] s;\nassign s = a ^ b ^ c;\nassign y = s & d;", self.PORTS)
        e = Elab(Design(src), "asis")
        start, segs = e.critical("y")
        self.assertEqual(segs, [(3, 2), (4, 1)])
        self.assertIn(start.split("[")[0], ("a", "b"))

    def test_registers_cut_paths(self):
        src = mod("always @(posedge clk) q <= q + a;\nassign y = q ^ b;",
                  "input clk, input [7:0] a, input [7:0] b, output reg [7:0] q, output [7:0] y")
        e = Elab(Design(src), "asis")
        self.assertEqual(e.depth("y"), 1)
        self.assertGreater(e.depth("q.d"), 1)

    def test_report_on_fixture(self):
        src = read("checksum.v")
        rep = analyze(src, budget=20)
        self.assertEqual(rep["endpoints"][0]["endpoint"], "ok.d")
        self.assertTrue(rep["endpoints"][0]["over_budget"])
        self.assertLess(rep["worst_depth_after"], rep["worst_depth"])
        self.assertEqual(sum(s["levels"] for s in rep["endpoints"][0]["path"]), rep["worst_depth"])
        self.assertFalse(rep["endpoints"][-1]["over_budget"])

    def test_suggested_rewrite_reparses_to_the_measured_depth(self):
        for name in ("checksum.v", "alu.v"):
            src = read(name)
            design = Design(src)
            tuned = Elab(design, "timing")
            lines = src.split("\n")
            for table, fmt in ((design.assign, "assign %s = %s;"), (design.next, "%s <= %s;")):
                for sig, (expr, line) in table.items():
                    text = tuned.rewrite(line)
                    if text:
                        self.assertEqual(lines[line - 1].count(";"), 1)
                        lines[line - 1] = fmt % (sig, text)
            again = Elab(Design("\n".join(lines)), "asis")
            self.assertEqual(again.worst(), tuned.worst(), name)


class Errors(unittest.TestCase):
    def check(self, body, ports="input [3:0] a, output [3:0] y"):
        with self.assertRaises(RtlError):
            Elab(Design(mod(body, ports)))

    def test_rejects_what_it_cannot_analyze(self):
        self.check("wire [3:0] p;\nwire [3:0] q;\nassign p = q & a;\nassign q = p | a;\nassign y = p;")
        self.check("assign y = a;\nassign y = ~a;")
        self.check("assign y = a << a;")
        self.check("assign y = a * a;")
        self.check("assign y = b;")
        self.check("wire [3:0] p;\nassign y = p;")
        self.check("assign y = a[7:0];")

    def test_cli_exit_codes(self):
        path = os.path.join(HERE, "checksum.v")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(main([path, "--budget=20"]), 1)
            self.assertEqual(main([path, "--budget=500", "--json"]), 0)
        self.assertIn("OVER BUDGET 20", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
