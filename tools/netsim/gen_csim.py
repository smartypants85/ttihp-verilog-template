#!/usr/bin/env python3
"""Compile a flattened yosys netlist into a C gate-level simulator.

Why this exists
---------------
No Verilog simulator could be installed in the environment this design was
developed in -- no iverilog, no verilator, no root to install one, and the
yosys build available has no `sim` command.  Rather than ship RTL that had
only ever been synthesised, the netlist is compiled to C and simulated
directly.  That makes the verification a GATE-LEVEL simulation of the
post-synthesis netlist, which the competition FAQ recommends anyway and which
catches synthesis and tool errors that RTL simulation cannot.

The netlist is reduced by `dfflegalize` to two flip-flop types and eleven
combinational primitives, so the semantics surface is small enough to
implement without guessing.

Usage:  gen_csim.py net.json out.c [probe1,probe2,...]

Probes are netlist signal names (e.g. u_core.dlr[0]) exposed through
probe_count/probe_name/probe_value so the harness can dump internal state.
Flattening preserves hierarchical names, which is what makes this possible.
"""

import json
import sys
from collections import defaultdict

# Y = f(inputs).  Each entry maps a yosys primitive to a C expression.
COMB = {
    "$_AND_":    "({A} & {B})",
    "$_NAND_":   "(!({A} & {B}))",
    "$_OR_":     "({A} | {B})",
    "$_NOR_":    "(!({A} | {B}))",
    "$_XOR_":    "({A} ^ {B})",
    "$_XNOR_":   "(!({A} ^ {B}))",
    "$_NOT_":    "(!{A})",
    "$_ANDNOT_": "({A} & !{B})",
    "$_ORNOT_":  "({A} | !{B})",
    "$_MUX_":    "({S} ? {B} : {A})",
}
DFFS = {"$_DFF_P_": None, "$_DFFE_PP_": "E"}
MEM_TYPE = "tpe_imem"


def bitname(b):
    """Net reference -> C expression.  Constants fold to literals."""
    if isinstance(b, str):
        return "0" if b in ("0", "x", "z") else "1"
    return "n[%d]" % b


def main(netpath, outpath, probes=()):
    design = json.load(open(netpath))
    top = None
    for name, mod in design["modules"].items():
        if mod.get("attributes", {}).get("top") or name.startswith("tt_um_"):
            top, tmod = name, mod
            break
    if top is None:
        raise SystemExit("no top module found")

    cells = tmod["cells"]
    ports = tmod["ports"]

    # ---- collect every numeric net id
    maxnet = 0
    for p in ports.values():
        for b in p["bits"]:
            if isinstance(b, int):
                maxnet = max(maxnet, b)
    for c in cells.values():
        for bits in c["connections"].values():
            for b in bits:
                if isinstance(b, int):
                    maxnet = max(maxnet, b)
    nnets = maxnet + 1

    comb, ffs, mems = [], [], []
    for cname, c in cells.items():
        t = c["type"]
        if t == "$scopeinfo":
            continue
        if t in COMB:
            comb.append((cname, c))
        elif t in DFFS:
            ffs.append((cname, c))
        elif t == MEM_TYPE:
            mems.append((cname, c))
        else:
            raise SystemExit("unhandled cell type %r in %s" % (t, cname))

    # ---- nets that are sources: module inputs, FF outputs, memory outputs
    driven_by_reg = set()
    for _n, c in ffs:
        for b in c["connections"]["Q"]:
            if isinstance(b, int):
                driven_by_reg.add(b)
    for _n, c in mems:
        for b in c["connections"]["rdata"]:
            if isinstance(b, int):
                driven_by_reg.add(b)
    input_nets = set()
    for pname, p in ports.items():
        if p["direction"] == "input":
            for b in p["bits"]:
                if isinstance(b, int):
                    input_nets.add(b)

    # ---- topological order over combinational cells
    driver = {}
    for idx, (cname, c) in enumerate(comb):
        for b in c["connections"]["Y"]:
            if isinstance(b, int):
                driver[b] = idx

    deps = defaultdict(list)
    for idx, (cname, c) in enumerate(comb):
        for port, bits in c["connections"].items():
            if port == "Y":
                continue
            for b in bits:
                if isinstance(b, int) and b in driver:
                    deps[idx].append(driver[b])

    order, state = [], [0] * len(comb)   # 0 unseen, 1 in progress, 2 done
    for root in range(len(comb)):
        if state[root]:
            continue
        stack = [(root, False)]
        while stack:
            node, expanded = stack.pop()
            if expanded:
                state[node] = 2
                order.append(node)
                continue
            if state[node] == 2:
                continue
            if state[node] == 1:
                raise SystemExit("combinational loop at cell %s" % comb[node][0])
            state[node] = 1
            stack.append((node, True))
            for d in deps[node]:
                if state[d] != 2:
                    stack.append((d, False))
    assert len(order) == len(comb)

    # ---------------------------------------------------------------- emit C
    o = []
    w = o.append
    w("/* Generated by tools/netsim/gen_csim.py -- do not edit.")
    w(" * Gate-level simulator for the post-synthesis netlist of %s." % top)
    w(" */")
    w("#include <stdio.h>")
    w("#include <stdlib.h>")
    w("#include <string.h>")
    w("#include <stdint.h>")
    w("")
    w("#define NNETS %d" % nnets)
    w("static uint8_t n[NNETS];")
    w("static uint32_t mem[512];")
    w("static uint32_t mem_rdata;")
    w("")

    # port bit accessors
    def port_bits(name):
        return ports[name]["bits"]

    w("/* ---- module ports ---- */")
    for pname, p in ports.items():
        w("/* %-8s %-6s width %d */" % (pname, p["direction"], len(p["bits"])))
    w("")

    w("void set_input(const char *name, uint32_t val) {")
    for pname, p in ports.items():
        if p["direction"] != "input":
            continue
        w('  if (!strcmp(name, "%s")) {' % pname)
        for i, b in enumerate(p["bits"]):
            if isinstance(b, int):
                w("    n[%d] = (val >> %d) & 1;" % (b, i))
        w("    return;")
        w("  }")
    w("}")
    w("")

    w("uint32_t get_output(const char *name) {")
    w("  uint32_t v = 0;")
    for pname, p in ports.items():
        if p["direction"] != "output":
            continue
        w('  if (!strcmp(name, "%s")) {' % pname)
        for i, b in enumerate(p["bits"]):
            w("    v |= ((uint32_t)(%s & 1)) << %d;" % (bitname(b), i))
        w("    return v;")
        w("  }")
    w("}")
    w("")

    w("/* ---- combinational evaluation, in topological order ---- */")
    w("static void eval_comb(void) {")
    for idx in order:
        cname, c = comb[idx]
        t = c["type"]
        conn = c["connections"]
        args = {}
        for port in ("A", "B", "S"):
            if port in conn:
                args[port] = bitname(conn[port][0])
        y = conn["Y"][0]
        if isinstance(y, int):
            w("  n[%d] = %s;" % (y, COMB[t].format(**args)))
    w("}")
    w("")

    w("/* ---- registers: sample D, then commit ---- */")
    w("static uint8_t dtmp[%d];" % max(1, len(ffs)))
    w("static uint32_t mem_next_rdata;")
    w("static int mem_we_s; static uint32_t mem_wa_s, mem_wd_s;")
    w("")
    w("static void sample_regs(void) {")
    for i, (cname, c) in enumerate(ffs):
        conn = c["connections"]
        d = bitname(conn["D"][0])
        if DFFS[c["type"]] == "E":
            e = bitname(conn["E"][0])
            q = bitname(conn["Q"][0])
            w("  dtmp[%d] = (%s) ? (%s) : (%s);" % (i, e, d, q))
        else:
            w("  dtmp[%d] = %s;" % (i, d))
    if mems:
        cname, c = mems[0]
        conn = c["connections"]
        ra = " | ".join("((uint32_t)(%s & 1) << %d)" % (bitname(b), k)
                        for k, b in enumerate(conn["raddr"]))
        wa = " | ".join("((uint32_t)(%s & 1) << %d)" % (bitname(b), k)
                        for k, b in enumerate(conn["waddr"]))
        wd = " | ".join("((uint32_t)(%s & 1) << %d)" % (bitname(b), k)
                        for k, b in enumerate(conn["wdata"]))
        w("  mem_we_s = %s & 1;" % bitname(conn["we"][0]))
        w("  mem_wa_s = (%s) & 511u;" % wa)
        w("  mem_wd_s = %s;" % wd)
        w("  mem_next_rdata = mem[(%s) & 511u];" % ra)
    w("}")
    w("")
    w("static void commit_regs(void) {")
    for i, (cname, c) in enumerate(ffs):
        q = c["connections"]["Q"][0]
        if isinstance(q, int):
            w("  n[%d] = dtmp[%d];" % (q, i))
    if mems:
        cname, c = mems[0]
        conn = c["connections"]
        w("  if (mem_we_s) mem[mem_wa_s] = mem_wd_s;")
        w("  mem_rdata = mem_next_rdata;")
        for k, b in enumerate(conn["rdata"]):
            if isinstance(b, int):
                w("  n[%d] = (mem_rdata >> %d) & 1;" % (b, k))
    w("}")
    w("")
    w("void mem_preload(uint32_t addr, uint32_t val) { mem[addr & 511u] = val; }")
    w("")
    w("void sim_reset(void) {")
    w("  memset(n, 0, sizeof n);")
    w("  mem_rdata = 0;")
    w("}")
    w("")
    w("/* one full clock period: settle, sample, commit, settle */")
    w("void sim_cycle(void) {")
    w("  eval_comb();")
    w("  sample_regs();")
    w("  commit_regs();")
    w("  eval_comb();")
    w("}")
    w("")
    w("void sim_settle(void) { eval_comb(); }")
    w("")
    w("int sim_stats_cells(void) { return %d; }" % (len(comb) + len(ffs)))
    w("int sim_stats_ffs(void) { return %d; }" % len(ffs))
    w("")
    w("/* ---- internal probes ---- */")
    nets = tmod.get("netnames", {})
    good = [p for p in probes if p in nets]
    w("int probe_count(void) { return %d; }" % len(good))
    w("const char *probe_name(int i) {")
    w("  static const char *names[] = {%s};"
      % ", ".join('"%s"' % g for g in good) if good else "  return 0;")
    if good:
        w("  return (i >= 0 && i < %d) ? names[i] : 0;" % len(good))
    w("}")
    w("uint32_t probe_value(int i) {")
    w("  switch (i) {")
    for k, g in enumerate(good):
        bits = nets[g]["bits"]
        expr = " | ".join("((uint32_t)(%s & 1) << %d)" % (bitname(b), j)
                          for j, b in enumerate(bits))
        w("    case %d: return %s;" % (k, expr))
    w("    default: return 0;")
    w("  }")
    w("}")
    for g in probes:
        if g not in nets:
            print("  warning: probe %r not in netlist" % g)

    open(outpath, "w").write("\n".join(o) + "\n")
    print("wrote %s: %d nets, %d comb cells, %d flip-flops, %d memory"
          % (outpath, nnets, len(comb), len(ffs), len(mems)))


if __name__ == "__main__":
    pr = sys.argv[3].split(",") if len(sys.argv) > 3 else ()
    main(sys.argv[1], sys.argv[2], pr)
