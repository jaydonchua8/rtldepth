# rtldepth

Logic depth feedback on RTL while it is being written, without running synthesis.

Timing problems in a chip design usually show up after synthesis, which is long after the line of RTL that caused them was written. I wanted to see how much of that feedback can be given straight from the source. `rtldepth` reads a module in a small subset of Verilog, turns every expression into 2-input gates, and reports how many gate levels sit between registers. It attributes each critical path to the source lines it passes through. When a long chain of `+`, `&`, `|` or `^` is on the path, it regroups the chain by operand arrival time, prints the rewritten line, and reports the depth it measured for the rewritten version.

The idea came from reading about tools that predict power, performance and area issues during RTL development. I do not have a VLSI background, so I built this to learn what "logic depth" actually means at the gate level.

It is one file of Python with no dependencies.

## Example

`python rtldepth.py checksum.v --budget=20` prints, for the worst endpoint:

```
ok.d            63 levels  from seed[1]  OVER BUDGET 20
    line 17    10 levels  assign scaled = (seed << 2) + seed + total;
    line 18    50 levels  assign sum = scaled + b0 + b1 + b2 + b3 + b4 + b5 + b6 + b7;
    line 23     3 levels  ok <= (sum == expected) && (b0 != 8'h00);
    regrouping brings this to 34 levels:
      line 17: total + ((seed << 2) + seed)
      line 18: scaled + (((b0 + b1) + (b2 + b3)) + ((b4 + b5) + (b6 + b7)))
```

The exit code is 1 when any endpoint is over the budget, so it can run as a check. `--json` prints the same report as JSON.

## Results

All numbers below are from `python bench.py` (saved in `bench_results.json`). Depth is counted in gate levels under a unit delay model, described in the next section.

Two hand-written fixtures:

| file | adder model | depth as written | balanced by position | grouped by arrival | gates before | gates after |
|---|---|---|---|---|---|---|
| checksum.v | prefix | 63 | 43 | 34 | 1408 | 1079 |
| checksum.v | ripple | 42 | 37 | 35 | 656 | 580 |
| alu.v | prefix | 21 | 19 | 17 | 619 | 603 |
| alu.v | ripple | 39 | 38 | 38 | 416 | 400 |

Chains of 32-bit operands in one statement. "Late" means the first operand comes out of other logic instead of straight from an input:

| chain | operands | first operand | as written | balanced by position | grouped by arrival |
|---|---|---|---|---|---|
| xor | 16 | on time | 15 | 4 | 4 |
| xor | 16 | late | 27 | 16 | 13 |
| add, prefix adders | 8 | on time | 63 | 31 | 31 |
| add, prefix adders | 16 | on time | 123 | 39 | 39 |
| add, prefix adders | 16 | late | 132 | 48 | 47 |
| add, ripple adders | 16 | on time | 90 | 68 | 68 |

200 randomly generated modules (2400 statements, 281,926 gates):

| grouping | worst depth better | same | worse | mean depth ratio |
|---|---|---|---|---|
| balanced by position | 139 | 27 | 34 | 0.923 |
| grouped by arrival | 181 | 16 | 3 | 0.775 |

Balancing a chain without looking at arrival times made the worst path deeper on 34 of the 200 modules, because it can move a late operand from the last position to the bottom of a tree. Grouping by arrival made it worse on 3. That is why the tool prints a rewrite only for an endpoint whose measured depth went down.

The regrouped netlists were simulated against the as-written ones on 2000 random input vectors with 0 mismatches.

Speed: `analyze()` took 67.84 ms per random module on average, about 177 statements per second. One generated module with 460 statements (50,616 gates) took 2.022 s. This is pure Python and the random statements are much larger than typical RTL lines, but it is not fast enough yet to run on every keystroke for a large module.

## How it works

1. A recursive descent parser reads one module: ANSI ports, `wire` and `reg` declarations, `assign`, and `always @(posedge clk)` blocks with nonblocking assignments.
2. Each expression is bit-blasted to AND, OR, XOR, MUX and NOT. Widths follow the Verilog rule that the context width is the larger of the left side and the operands. Gates are constant-folded and structurally hashed as they are created.
3. Every AND, OR, XOR and MUX costs one level and inverters cost nothing. Arrival time is stored on a gate when it is created, together with its latest input and the source line that created it. Reading a critical path is a walk back along those pointers.
4. Adders are either Kogge-Stone prefix adders or ripple carry adders (`--adder=ripple`). Comparisons reuse the adder's carry out.
5. Register outputs and module inputs start at level 0. Register inputs and module outputs are the endpoints.
6. For a chain of three or more operands of one associative operator, `timing` mode keeps a heap of operands keyed by arrival and repeatedly combines the two earliest. `analyze()` elaborates the design twice, as written and regrouped, and compares each endpoint.

A second evaluator works on Python integers straight from the syntax tree. The tests compare it with the gate netlist on random modules, and check the adders and comparators exhaustively at small widths.

## Things I found out along the way

- With ripple carry adders, a chain of adds is much less deep than I expected (90 levels for 16 operands, against 123 with prefix adders), because the carry chains of consecutive adders overlap. A fast adder is not automatically faster when adders are chained. So the adder model changes which rewrite matters, and the tool lets you choose.
- My first version of the suggestion step balanced every chain by position. The random benchmark showed it making 34 of 200 designs worse, which is how the arrival-based grouping came about.
- The arrival-based grouping is greedy and looks at one number per operand (its latest bit). It still loses on 3 of 200 random designs, where the as-written order happened to line up the bit arrival profiles of the adders better.

## Limits

- Levels are not nanoseconds. There is no cell library, no wire delay, no fanout and no technology mapping. A synthesis tool would restructure much of this logic on its own, for example with carry-save adders for multi-operand sums, which I did not implement. Treat the numbers as a relative signal about the RTL as written.
- I have not compared the depths against a real synthesis tool. There was no simulator or synthesis tool in the environment I built this in, so the Verilog semantics are checked against my own reference evaluator and a set of hand-computed cases, not against a third-party simulator.
- The subset is small: one module, unsigned values, `[N:0]` ranges, constant shift amounts, no `*`, no `if` or `case` (use `?:`), no instances, no parameters, no memories, one clock.
- The benchmark designs are synthetic. The two fixtures are ones I wrote myself.
- It is not connected to any editor or commercial tool.

## Run it

```
python test_rtldepth.py
python bench.py
python rtldepth.py alu.v
python rtldepth.py checksum.v --budget=20 --adder=ripple --json
```

Python 3.9 or newer. Nothing to install. `gen.py` is the random module generator shared by the tests and the benchmark.
