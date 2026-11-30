"""rtldepth: logic depth feedback for a small subset of Verilog, without running synthesis.

Parses one module, bit-blasts every expression into 2-input gates, and reports
the number of gate levels between registers, attributed to RTL source lines.
It can also regroup chains of + & | ^ by operand arrival time and print the
rewritten expression together with the depth it measured for it.

Standard library only. See README.md for the supported subset and the limits.
"""
import heapq
import json
import re
import sys

ASSOC = {"+", "&", "|", "^"}
MODES = ("asis", "balanced", "timing")
ADDERS = ("prefix", "ripple")


class RtlError(Exception):
    pass


# ----------------------------------------------------------------- parsing

TOKEN = re.compile(r"""
    (?P<ws>\s+|//[^\n]*|/\*.*?\*/)
  | (?P<num>\d+\s*'\s*[bBdDhHoO]\s*[0-9a-fA-F_]+|\d+)
  | (?P<id>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<op><=|>=|==|!=|&&|\|\||<<|>>|[-+&|^~!<>?:;,=@()\[\]{}])
""", re.S | re.X)

BINARY = [["||"], ["&&"], ["|"], ["^"], ["&"], ["==", "!="],
          ["<", "<=", ">", ">="], ["<<", ">>"], ["+", "-"]]


def tokenize(src):
    out, pos, line = [], 0, 1
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise RtlError("line %d: unexpected character %r" % (line, src[pos]))
        kind = m.lastgroup
        if kind != "ws":
            out.append((kind, m.group(), line))
        line += m.group().count("\n")
        pos = m.end()
    out.append(("eof", "", line))
    return out


def parse_number(text):
    text = text.replace(" ", "").replace("_", "")
    if "'" not in text:
        return ("num", int(text), 32)
    width, rest = text.split("'")
    base = {"b": 2, "d": 10, "h": 16, "o": 8}[rest[0].lower()]
    width = int(width)
    return ("num", int(rest[1:], base) & ((1 << width) - 1), width)


class Parser:
    def __init__(self, src):
        self.t = tokenize(src)
        self.i = 0

    def peek(self):
        return self.t[self.i][1]

    def line(self):
        return self.t[self.i][2]

    def take(self, want=None):
        kind, val, line = self.t[self.i]
        if want is not None and val != want:
            raise RtlError("line %d: expected %r, got %r" % (line, want, val))
        self.i += 1
        return val

    def ident(self):
        kind, val, line = self.t[self.i]
        if kind != "id":
            raise RtlError("line %d: expected a name, got %r" % (line, val))
        self.i += 1
        return val

    def const(self):
        kind, val, line = self.t[self.i]
        if kind != "num":
            raise RtlError("line %d: expected a constant, got %r" % (line, val))
        self.i += 1
        return parse_number(val)[1]

    def rng(self):
        if self.peek() != "[":
            return 1
        self.take("[")
        msb = self.const()
        self.take(":")
        lsb = self.const()
        self.take("]")
        if lsb != 0 or msb < 0:
            raise RtlError("line %d: only [N:0] ranges are supported" % self.line())
        return msb + 1

    # expressions, lowest precedence first
    def expr(self):
        c = self.binary(0)
        if self.peek() == "?":
            self.take()
            t = self.expr()
            self.take(":")
            f = self.expr()
            return ("tern", c, t, f)
        return c

    def binary(self, level):
        if level == len(BINARY):
            return self.unary()
        left = self.binary(level + 1)
        while self.peek() in BINARY[level]:
            op = self.take()
            left = ("bin", op, left, self.binary(level + 1))
        return left

    def unary(self):
        p = self.peek()
        if p in ("~", "!", "-"):
            self.take()
            return ("un", p, self.unary())
        if p in ("&", "|", "^"):
            self.take()
            return ("red", p, self.unary())
        return self.primary()

    def primary(self):
        kind, val, line = self.t[self.i]
        if val == "(":
            self.take()
            e = self.expr()
            self.take(")")
            return e
        if val == "{":
            self.take()
            parts = [self.expr()]
            while self.peek() == ",":
                self.take()
                parts.append(self.expr())
            self.take("}")
            return ("cat", tuple(parts))
        if kind == "num":
            self.i += 1
            return parse_number(val)
        if kind == "id":
            self.i += 1
            if self.peek() == "[":
                self.take()
                msb = self.const()
                lsb = msb
                if self.peek() == ":":
                    self.take()
                    lsb = self.const()
                self.take("]")
                if lsb > msb:
                    raise RtlError("line %d: bad select on %s" % (line, val))
                return ("idx", val, msb, lsb)
            return ("id", val)
        raise RtlError("line %d: unexpected %r in expression" % (line, val))


class Design:
    """One parsed module: declarations plus one driver expression per signal."""

    def __init__(self, src):
        self.width = {}      # name -> bits
        self.inputs = []
        self.outputs = []
        self.regs = set()
        self.assign = {}     # wire name -> (expr, line)
        self.next = {}       # reg name  -> (expr, line)
        self.lines = src.split("\n")
        self.name = "?"
        self._parse(Parser(src))

    def _declare(self, name, width, line):
        if name in self.width:
            raise RtlError("line %d: %s declared twice" % (line, name))
        self.width[name] = width

    def _parse(self, p):
        p.take("module")
        self.name = p.ident()
        if p.peek() == "(":
            p.take()
            direction, width, is_reg = None, 1, False
            while p.peek() != ")":
                if p.peek() in ("input", "output"):
                    direction, is_reg = p.take(), False
                    if p.peek() in ("wire", "reg"):
                        is_reg = p.take() == "reg"
                    width = p.rng()
                if direction is None:
                    raise RtlError("line %d: only ANSI port lists are supported" % p.line())
                line = p.line()
                name = p.ident()
                self._declare(name, width, line)
                (self.inputs if direction == "input" else self.outputs).append(name)
                if is_reg:
                    self.regs.add(name)
                if p.peek() == ",":
                    p.take()
            p.take(")")
        p.take(";")
        while p.peek() != "endmodule":
            line = p.line()
            word = p.take()
            if word in ("wire", "reg"):
                width = p.rng()
                while True:
                    name = p.ident()
                    self._declare(name, width, line)
                    if word == "reg":
                        self.regs.add(name)
                    if p.peek() != ",":
                        break
                    p.take()
                p.take(";")
            elif word == "assign":
                name = p.ident()
                p.take("=")
                self._drive(self.assign, name, p.expr(), line, False)
                p.take(";")
            elif word == "always":
                for tok in ("@", "(", "posedge"):
                    p.take(tok)
                p.ident()
                p.take(")")
                block = p.peek() == "begin"
                if block:
                    p.take()
                while True:
                    line = p.line()
                    name = p.ident()
                    p.take("<=")
                    self._drive(self.next, name, p.expr(), line, True)
                    p.take(";")
                    if not block:
                        break
                    if p.peek() == "end":
                        p.take()
                        break
            else:
                raise RtlError("line %d: unsupported statement starting with %r" % (line, word))

    def _drive(self, table, name, expr, line, want_reg):
        if name not in self.width:
            raise RtlError("line %d: %s is not declared" % (line, name))
        if name in self.inputs or name in self.assign or name in self.next:
            raise RtlError("line %d: %s has more than one driver" % (line, name))
        if (name in self.regs) != want_reg:
            raise RtlError("line %d: %s is driven by the wrong kind of statement" % (line, name))
        table[name] = (expr, line)

    # self-determined width, following the Verilog sizing rules for this subset
    def sw(self, e):
        k = e[0]
        if k == "num":
            return e[2]
        if k == "id":
            if e[1] not in self.width:
                raise RtlError("%s is not declared" % e[1])
            return self.width[e[1]]
        if k == "idx":
            if e[1] not in self.width or e[2] >= self.width[e[1]]:
                raise RtlError("bad select on %s" % e[1])
            return e[2] - e[3] + 1
        if k == "cat":
            return sum(self.sw(x) for x in e[1])
        if k == "red":
            return 1
        if k == "un":
            return 1 if e[1] == "!" else self.sw(e[2])
        if k == "tern":
            return max(self.sw(e[2]), self.sw(e[3]))
        op = e[1]
        if op in ("==", "!=", "<", "<=", ">", ">=", "&&", "||"):
            return 1
        if op in ("<<", ">>"):
            return self.sw(e[2])
        return max(self.sw(e[2]), self.sw(e[3]))


def evaluate(design, e, W, env):
    """Reference semantics on Python ints. env maps signal name -> value."""
    d, mask = design, (1 << W) - 1
    k = e[0]
    if k == "num":
        return e[1] & mask
    if k == "id":
        return env[e[1]] & mask
    if k == "idx":
        return (env[e[1]] >> e[3]) & ((1 << (e[2] - e[3] + 1)) - 1) & mask
    if k == "cat":
        v = 0
        for part in e[1]:
            w = d.sw(part)
            v = (v << w) | evaluate(d, part, w, env)
        return v & mask
    if k == "red":
        w = d.sw(e[2])
        v = evaluate(d, e[2], w, env)
        if e[1] == "&":
            return int(v == (1 << w) - 1)
        if e[1] == "|":
            return int(v != 0)
        return bin(v).count("1") & 1
    if k == "un":
        if e[1] == "!":
            return int(evaluate(d, e[2], d.sw(e[2]), env) == 0)
        v = evaluate(d, e[2], W, env)
        return (~v if e[1] == "~" else -v) & mask
    if k == "tern":
        c = evaluate(d, e[1], d.sw(e[1]), env)
        return evaluate(d, e[2] if c else e[3], W, env)
    op, l, r = e[1], e[2], e[3]
    if op in ("&&", "||"):
        a = evaluate(d, l, d.sw(l), env) != 0
        b = evaluate(d, r, d.sw(r), env) != 0
        return int(a and b) if op == "&&" else int(a or b)
    if op in ("==", "!=", "<", "<=", ">", ">="):
        w = max(d.sw(l), d.sw(r))
        a, b = evaluate(d, l, w, env), evaluate(d, r, w, env)
        return int({"==": a == b, "!=": a != b, "<": a < b,
                    "<=": a <= b, ">": a > b, ">=": a >= b}[op])
    if op in ("<<", ">>"):
        if r[0] != "num":
            raise RtlError("shift amounts must be constants")
        a = evaluate(d, l, W, env)
        return ((a << r[1]) if op == "<<" else (a >> r[1])) & mask
    a, b = evaluate(d, l, W, env), evaluate(d, r, W, env)
    return {"+": a + b, "-": a - b, "&": a & b, "|": a | b, "^": a ^ b}[op] & mask


def evaluate_design(design, env):
    """Value of every wire, output and register next-state for one input vector.
    env must give a value for every input and every register."""
    vals = dict(env)

    def wire(name):
        if name not in vals:
            expr, _ = design.assign[name]
            lookup = _Lazy(vals, wire)
            w = max(design.width[name], design.sw(expr))
            vals[name] = evaluate(design, expr, w, lookup) & ((1 << design.width[name]) - 1)
        return vals[name]

    for name in design.assign:
        wire(name)
    nxt = {}
    for name, (expr, _) in design.next.items():
        w = max(design.width[name], design.sw(expr))
        nxt[name] = evaluate(design, expr, w, vals) & ((1 << design.width[name]) - 1)
    return vals, nxt


class _Lazy(dict):
    def __init__(self, vals, fn):
        self.vals, self.fn = vals, fn

    def __getitem__(self, name):
        return self.vals[name] if name in self.vals else self.fn(name)


def show(e, rw=None, top=True):
    """Expression back to text. rw maps id(node) -> regrouped replacement node."""
    if rw and id(e) in rw:
        e = rw[id(e)]
    k = e[0]
    if k == "num":
        return str(e[1]) if e[2] == 32 else "%d'd%d" % (e[2], e[1])
    if k == "id":
        return e[1]
    if k == "idx":
        return "%s[%d]" % (e[1], e[2]) if e[2] == e[3] else "%s[%d:%d]" % (e[1], e[2], e[3])
    if k == "cat":
        return "{" + ", ".join(show(x, rw) for x in e[1]) + "}"
    if k in ("red", "un"):
        return e[1] + show(e[2], rw, False)
    if k == "tern":
        s = "%s ? %s : %s" % (show(e[1], rw, False), show(e[2], rw, False), show(e[3], rw, False))
    else:
        s = "%s %s %s" % (show(e[2], rw, False), e[1], show(e[3], rw, False))
    return s if top else "(" + s + ")"


# ----------------------------------------------------------------- netlist

class Netlist:
    """2-input gates with constant folding and structural hashing.
    Net 0 is constant 0 and net 1 is constant 1. Every AND, OR, XOR and MUX
    costs one level. Inverters cost nothing. Arrival times are kept up to date
    as gates are created, so depth is known as soon as a net exists."""

    def __init__(self):
        self.op = ["c0", "c1"]
        self.ins = [(), ()]
        self.arr = [0, 0]
        self.crit = [-1, -1]
        self.line = [0, 0]
        self.label = {}
        self.cache = {}
        self.cur_line = 0

    def _new(self, op, ins):
        key = (op,) + ins
        if key in self.cache:
            return self.cache[key]
        n = len(self.op)
        worst = max(ins, key=lambda x: self.arr[x])
        self.op.append(op)
        self.ins.append(ins)
        self.arr.append(self.arr[worst] + (0 if op == "not" else 1))
        self.crit.append(worst)
        self.line.append(self.cur_line)
        self.cache[key] = n
        return n

    def inp(self, label):
        n = len(self.op)
        self.op.append("in")
        self.ins.append(())
        self.arr.append(0)
        self.crit.append(-1)
        self.line.append(0)
        self.label[n] = label
        return n

    def NOT(self, a):
        if a < 2:
            return 1 - a
        if self.op[a] == "not":
            return self.ins[a][0]
        return self._new("not", (a,))

    def AND(self, a, b):
        if a > b:
            a, b = b, a
        if a == 0:
            return 0
        if a == 1 or a == b:
            return b
        return self._new("and", (a, b))

    def OR(self, a, b):
        if a > b:
            a, b = b, a
        if a == 1:
            return 1
        if a == 0 or a == b:
            return b
        return self._new("or", (a, b))

    def XOR(self, a, b):
        if a > b:
            a, b = b, a
        if a == 0:
            return b
        if a == 1:
            return self.NOT(b)
        if a == b:
            return 0
        return self._new("xor", (a, b))

    def MUX(self, s, t, f):
        if s < 2:
            return t if s else f
        if t == f:
            return t
        if t < 2 and f < 2:
            return s if t else self.NOT(s)
        if t == 1:
            return self.OR(s, f)
        if t == 0:
            return self.AND(self.NOT(s), f)
        if f == 0:
            return self.AND(s, t)
        if f == 1:
            return self.OR(self.NOT(s), t)
        return self._new("mux", (s, t, f))

    def tree(self, fn, bits, empty):
        """Balanced reduction, earliest arrivals combined first."""
        if not bits:
            return empty
        heap = [(self.arr[b], i, b) for i, b in enumerate(bits)]
        heapq.heapify(heap)
        seq = len(bits)
        while len(heap) > 1:
            a = heapq.heappop(heap)[2]
            b = heapq.heappop(heap)[2]
            n = fn(a, b)
            heapq.heappush(heap, (self.arr[n], seq, n))
            seq += 1
        return heap[0][2]

    def add(self, a, b, cin, arch):
        """Returns (sum bits, carry out). a and b are LSB first, same length."""
        if arch == "ripple":
            out, c = [], cin
            for x, y in zip(a, b):
                p = self.XOR(x, y)
                out.append(self.XOR(p, c))
                c = self.OR(self.AND(x, y), self.AND(p, c))
            return out, c
        # Kogge-Stone prefix adder. Position 0 is the carry in.
        P = [0] + [self.XOR(x, y) for x, y in zip(a, b)]
        G = [cin] + [self.AND(x, y) for x, y in zip(a, b)]
        half = P[:]
        step = 1
        while step < len(G):
            nG, nP = G[:], P[:]
            for i in range(step, len(G)):
                nG[i] = self.OR(G[i], self.AND(P[i], G[i - step]))
                nP[i] = self.AND(P[i], P[i - step])
            G, P = nG, nP
            step *= 2
        return [self.XOR(half[i + 1], G[i]) for i in range(len(a))], G[-1]

    def simulate(self, values):
        """values maps input net -> 0/1. Returns the value of every net."""
        v = [0] * len(self.op)
        v[1] = 1
        for n in range(2, len(self.op)):
            op, ins = self.op[n], self.ins[n]
            if op == "in":
                v[n] = values[n]
            elif op == "not":
                v[n] = 1 - v[ins[0]]
            elif op == "and":
                v[n] = v[ins[0]] & v[ins[1]]
            elif op == "or":
                v[n] = v[ins[0]] | v[ins[1]]
            elif op == "xor":
                v[n] = v[ins[0]] ^ v[ins[1]]
            else:
                v[n] = v[ins[1]] if v[ins[0]] else v[ins[2]]
        return v

    def cone_size(self, roots):
        """Gates (inverters excluded) in the fan-in of the given nets."""
        seen, stack, count = set(), list(roots), 0
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            if self.op[n] in ("and", "or", "xor", "mux"):
                count += 1
            stack.extend(self.ins[n])
        return count

    def path(self, net):
        """Critical path into net as (start label, [(line, levels), ...]) from start to end."""
        segs = []
        while self.crit[net] >= 0:
            if self.op[net] != "not":
                if segs and segs[-1][0] == self.line[net]:
                    segs[-1][1] += 1
                else:
                    segs.append([self.line[net], 1])
            net = self.crit[net]
        segs.reverse()
        return self.label.get(net, "constant"), [tuple(s) for s in segs]


# ------------------------------------------------------------- elaboration

class Elab:
    """Bit-blasts a Design. mode controls how chains of + & | ^ are grouped:
    asis keeps the grouping written in the RTL, balanced builds a tree by
    position, timing combines the two earliest-arriving operands first."""

    def __init__(self, design, mode="asis", adder="prefix"):
        if mode not in MODES or adder not in ADDERS:
            raise RtlError("unknown mode or adder")
        self.d, self.mode, self.adder = design, mode, adder
        self.nl = Netlist()
        self.bits = {}
        self.busy = set()
        self.rw = {}
        self.regrouped = set()
        d = design
        for name in d.inputs + sorted(d.regs):
            self.bits[name] = [self.nl.inp("%s[%d]" % (name, i)) for i in range(d.width[name])]
        for name in d.width:
            if name not in self.bits and name not in d.assign:
                raise RtlError("%s has no driver" % name)
        self.endpoints = {}   # signal name -> (line, [nets])
        for name in d.outputs:
            if name not in d.regs:
                self.endpoints[name] = (d.assign[name][1], self.signal(name))
        for name in sorted(d.regs):
            if name not in d.next:
                raise RtlError("%s has no driver" % name)
            expr, line = d.next[name]
            self.endpoints[name + ".d"] = (line, self.statement(name, expr, line))

    def statement(self, name, expr, line):
        saved, self.nl.cur_line = self.nl.cur_line, line
        w = self.d.width[name]
        out = self.blast(expr, max(w, self.d.sw(expr)))[:w]
        self.nl.cur_line = saved
        return out

    def signal(self, name):
        if name in self.bits:
            return self.bits[name]
        if name not in self.d.assign:
            raise RtlError("%s is not declared or has no driver" % name)
        if name in self.busy:
            raise RtlError("combinational loop through %s" % name)
        self.busy.add(name)
        expr, line = self.d.assign[name]
        self.bits[name] = self.statement(name, expr, line)
        self.busy.discard(name)
        return self.bits[name]

    def fit(self, bits, W):
        return (bits + [0] * W)[:W]

    def nonzero(self, e):
        return self.nl.tree(self.nl.OR, self.blast(e, self.d.sw(e)), 0)

    def blast(self, e, W):
        nl, d, k = self.nl, self.d, e[0]
        if k == "num":
            return [(e[1] >> i) & 1 for i in range(W)]
        if k == "id":
            return self.fit(self.signal(e[1]), W)
        if k == "idx":
            d.sw(e)
            return self.fit(self.signal(e[1])[e[3]:e[2] + 1], W)
        if k == "cat":
            bits = []
            for part in reversed(e[1]):
                bits += self.blast(part, d.sw(part))
            return self.fit(bits, W)
        if k == "red":
            bits = self.blast(e[2], d.sw(e[2]))
            fn, empty = {"&": (nl.AND, 1), "|": (nl.OR, 0), "^": (nl.XOR, 0)}[e[1]]
            return self.fit([nl.tree(fn, bits, empty)], W)
        if k == "un":
            if e[1] == "!":
                return self.fit([nl.NOT(self.nonzero(e[2]))], W)
            bits = [nl.NOT(b) for b in self.blast(e[2], W)]
            if e[1] == "~":
                return bits
            return nl.add([0] * W, bits, 1, self.adder)[0]
        if k == "tern":
            c = self.nonzero(e[1])
            t, f = self.blast(e[2], W), self.blast(e[3], W)
            return [nl.MUX(c, x, y) for x, y in zip(t, f)]
        op, l, r = e[1], e[2], e[3]
        if op in ("&&", "||"):
            a, b = self.nonzero(l), self.nonzero(r)
            return self.fit([nl.AND(a, b) if op == "&&" else nl.OR(a, b)], W)
        if op in ("==", "!="):
            w = max(d.sw(l), d.sw(r))
            diff = [nl.XOR(x, y) for x, y in zip(self.blast(l, w), self.blast(r, w))]
            ne = nl.tree(nl.OR, diff, 0)
            return self.fit([ne if op == "!=" else nl.NOT(ne)], W)
        if op in ("<", "<=", ">", ">="):
            w = max(d.sw(l), d.sw(r))
            a, b = self.blast(l, w), self.blast(r, w)
            if op in (">", "<="):
                a, b = b, a
            # a < b exactly when a + ~b + 1 does not carry out
            lt = nl.NOT(nl.add(a, [nl.NOT(x) for x in b], 1, self.adder)[1])
            return self.fit([lt if op in ("<", ">") else nl.NOT(lt)], W)
        if op in ("<<", ">>"):
            if r[0] != "num":
                raise RtlError("line %d: shift amounts must be constants" % nl.cur_line)
            a, n = self.blast(l, W), min(r[1], W)
            return ([0] * n + a)[:W] if op == "<<" else a[n:] + [0] * n
        if op in ASSOC and self.mode != "asis":
            terms = []
            self.flatten(e, op, terms)
            if len(terms) >= 3:
                return self.chain(e, op, terms, W)
        return self.apply(op, self.blast(l, W), self.blast(r, W))

    def apply(self, op, a, b):
        nl = self.nl
        if op == "+":
            return nl.add(a, b, 0, self.adder)[0]
        if op == "-":
            return nl.add(a, [nl.NOT(x) for x in b], 1, self.adder)[0]
        fn = {"&": nl.AND, "|": nl.OR, "^": nl.XOR}[op]
        return [fn(x, y) for x, y in zip(a, b)]

    def flatten(self, e, op, out):
        if e[0] == "bin" and e[1] == op:
            self.flatten(e[2], op, out)
            self.flatten(e[3], op, out)
        else:
            out.append(e)

    def chain(self, e, op, terms, W):
        arr = self.nl.arr
        items = []
        for i, t in enumerate(terms):
            bits = self.blast(t, W)
            items.append((max(arr[b] for b in bits), i, bits, t))
        seq = len(items)
        if self.mode == "balanced":
            while len(items) > 1:
                nxt = []
                for j in range(0, len(items) - 1, 2):
                    a, b = items[j], items[j + 1]
                    nxt.append((0, seq, self.apply(op, a[2], b[2]), ("bin", op, a[3], b[3])))
                    seq += 1
                if len(items) % 2:
                    nxt.append(items[-1])
                items = nxt
        else:
            heapq.heapify(items)
            while len(items) > 1:
                a, b = heapq.heappop(items), heapq.heappop(items)
                if a[1] > b[1]:
                    a, b = b, a
                bits = self.apply(op, a[2], b[2])
                heapq.heappush(items, (max(arr[x] for x in bits), seq, bits, ("bin", op, a[3], b[3])))
                seq += 1
        self.rw[id(e)] = items[0][3]
        self.regrouped.add(self.nl.cur_line)
        return items[0][2]

    # results
    def depth(self, name):
        return max(self.nl.arr[b] for b in self.endpoints[name][1])

    def worst(self):
        return max([self.depth(n) for n in self.endpoints] or [0])

    def gates(self):
        return self.nl.cone_size([b for _, bits in self.endpoints.values() for b in bits])

    def critical(self, name):
        bits = self.endpoints[name][1]
        return self.nl.path(max(bits, key=lambda b: self.nl.arr[b]))

    def rewrite(self, line):
        """Regrouped text of the statement on this line, or None if unchanged."""
        if line not in self.regrouped:
            return None
        for table in (self.d.assign, self.d.next):
            for name, (expr, ln) in table.items():
                if ln == line:
                    return show(expr, self.rw)
        return None

    def eval_bits(self, env):
        """Simulate the netlist. env maps input and register names to ints.
        Returns endpoint name -> int."""
        values = {}
        for name in self.d.inputs + sorted(self.d.regs):
            for i, net in enumerate(self.bits[name]):
                values[net] = (env[name] >> i) & 1
        v = self.nl.simulate(values)
        return {name: sum(v[b] << i for i, b in enumerate(bits))
                for name, (_, bits) in self.endpoints.items()}


def analyze(src, budget=None, adder="prefix"):
    """Full report as a dict: depth per endpoint, critical paths by source line,
    and regrouping suggestions with the depth measured after applying them."""
    design = Design(src)
    base = Elab(design, "asis", adder)
    tuned = Elab(design, "timing", adder)
    rows = []
    for name in sorted(base.endpoints, key=lambda n: (-base.depth(n), n)):
        start, segs = base.critical(name)
        row = {"endpoint": name, "line": base.endpoints[name][0], "depth": base.depth(name),
               "start": start, "path": [{"line": l, "levels": n} for l, n in segs],
               "over_budget": budget is not None and base.depth(name) > budget}
        after = tuned.depth(name)
        if after < row["depth"]:
            fixes = []
            for l, _ in segs:
                text = tuned.rewrite(l)
                if text and all(f["line"] != l for f in fixes):
                    fixes.append({"line": l, "rewrite": text})
            if fixes:
                row["depth_after"] = after
                row["fixes"] = fixes
        rows.append(row)
    return {"module": design.name, "adder": adder, "budget": budget,
            "worst_depth": base.worst(), "worst_depth_after": tuned.worst(),
            "gates": base.gates(), "gates_after": tuned.gates(), "endpoints": rows}


def render(report, lines):
    out = ["module %s: worst depth %d levels, %d gates (%s adders)"
           % (report["module"], report["worst_depth"], report["gates"], report["adder"])]
    for row in report["endpoints"]:
        flag = "  OVER BUDGET %d" % report["budget"] if row["over_budget"] else ""
        out.append("")
        out.append("%-14s %3d levels  from %s%s" % (row["endpoint"], row["depth"], row["start"], flag))
        for seg in row["path"]:
            text = lines[seg["line"] - 1].strip() if 0 < seg["line"] <= len(lines) else ""
            out.append("    line %-4d %3d levels  %s" % (seg["line"], seg["levels"], text[:70]))
        if "fixes" in row:
            out.append("    regrouping brings this to %d levels:" % row["depth_after"])
            for f in row["fixes"]:
                out.append("      line %d: %s" % (f["line"], f["rewrite"]))
    if report["worst_depth_after"] != report["worst_depth"]:
        out.append("")
        out.append("with every regrouping applied: worst depth %d levels, %d gates"
                   % (report["worst_depth_after"], report["gates_after"]))
    return "\n".join(out)


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    opts = dict(a[2:].split("=", 1) if "=" in a else (a[2:], "1") for a in argv if a.startswith("--"))
    if len(args) != 1:
        print("usage: python rtldepth.py design.v [--budget=N] [--adder=prefix|ripple] [--json]")
        return 2
    with open(args[0]) as f:
        src = f.read()
    budget = int(opts["budget"]) if "budget" in opts else None
    try:
        report = analyze(src, budget, opts.get("adder", "prefix"))
    except RtlError as err:
        print("error: %s" % err)
        return 2
    print(json.dumps(report, indent=1) if "json" in opts else render(report, src.split("\n")))
    return 1 if any(r["over_budget"] for r in report["endpoints"]) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
