"""Random modules in the subset rtldepth.py accepts. Used by the tests and the benchmark."""

BIN = ["+", "+", "+", "-", "&", "&", "|", "|", "^", "^", "==", "!=", "<", ">=", "&&", "||"]


def expression(rng, names, widths, depth):
    if depth <= 0 or rng.random() < 0.15:
        roll = rng.random()
        name = rng.choice(names)
        if roll < 0.70:
            return name
        if roll < 0.85:
            w = rng.choice([1, 4, 8])
            return "%d'd%d" % (w, rng.randrange(1 << w))
        hi = rng.randrange(widths[name])
        lo = rng.randrange(hi + 1)
        return "%s[%d:%d]" % (name, hi, lo)
    roll = rng.random()
    sub = lambda: expression(rng, names, widths, depth - 1)
    if roll < 0.30:
        # a chain, which is the pattern the regrouping looks for
        op = rng.choice(["+", "&", "|", "^"])
        return "(" + (" %s " % op).join(sub() for _ in range(rng.randrange(3, 7))) + ")"
    if roll < 0.70:
        return "(%s %s %s)" % (sub(), rng.choice(BIN), sub())
    if roll < 0.80:
        return "(%s ? %s : %s)" % (sub(), sub(), sub())
    if roll < 0.87:
        return "(%s%s)" % (rng.choice(["~", "!", "-", "&", "|", "^"]), sub())
    if roll < 0.94:
        return "{%s, %s}" % (sub(), sub())
    return "(%s %s %d)" % (sub(), rng.choice(["<<", ">>"]), rng.randrange(4))


def module(rng, n_inputs=5, n_wires=5, n_regs=3, depth=3, name="rand"):
    """Returns Verilog text. Wires only read signals declared before them, so there are no loops."""
    widths, lines = {}, []
    ports = ["input clk"]
    for i in range(n_inputs):
        widths["i%d" % i] = rng.choice([1, 4, 8, 12, 16])
        ports.append("input [%d:0] i%d" % (widths["i%d" % i] - 1, i))
    for i in range(n_regs):
        widths["r%d" % i] = rng.choice([1, 8, 16])
        ports.append("output reg [%d:0] r%d" % (widths["r%d" % i] - 1, i))
    names = list(widths)
    body = []
    for i in range(n_wires):
        w = rng.choice([1, 8, 12, 16, 20])
        lines.append("  wire [%d:0] w%d;" % (w - 1, i))
        body.append("  assign w%d = %s;" % (i, expression(rng, names, widths, depth)))
        widths["w%d" % i] = w
        names.append("w%d" % i)
    for i in range(n_regs):
        body.append("  always @(posedge clk) r%d <= %s;" % (i, expression(rng, names, widths, depth)))
    return "module %s (\n  %s\n);\n%s\n%s\nendmodule\n" % (name, ",\n  ".join(ports), "\n".join(lines), "\n".join(body))


def vector(rng, design):
    return {n: rng.randrange(1 << design.width[n]) for n in design.inputs + sorted(design.regs)}
