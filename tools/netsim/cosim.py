#!/usr/bin/env python3
"""Co-simulate the gate-level netlist against the golden model.

What is compared, and why
-------------------------
Not cycle-by-cycle instruction issue.  The golden model issues one instruction
per cycle; the hardware has a two-stage pipeline and masks a thread that is
still in execute, so a lone runnable thread issues every other cycle.  The two
therefore disagree about WHEN a given instruction retires -- and that is the
architecture working as intended, not a bug.

What must agree is the protocol on the wire:

  * every byte decoded from the gate netlist's pins matches the model's
  * every edge inside a frame sits on an exact multiple of the bit period

That second property is the formal claim the deadline register exists to
support.  `AT` resyncs relative to NOW, so a frame may *start* at a different
absolute cycle under the two models; `IN` accumulates on D, so every edge
after that start is exact under both.  A pipeline change can move a frame
start.  It can never stretch a bit.
"""

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

from tpe_isa import assemble                                    # noqa: E402
from tpe_sim import Sim                                         # noqa: E402
import verify as V                                              # noqa: E402

CSIM = os.path.join(HERE, "csim")


class GateWave:
    """verify.Waveform-compatible view over the C simulator's trace."""

    def __init__(self, lines, pullups):
        self.changes = {}
        self.initial = {p: (1 if p in pullups else "Z") for p in range(24)}
        run_start = 0
        for ln in lines:
            if ln.startswith("#"):
                if "run starts" in ln:
                    run_start = int(ln.split()[-1])
                continue
            parts = ln.split()
            if len(parts) != 3:
                continue
            cyc, pin, val = int(parts[0]), int(parts[1]), parts[2]
            if cyc < run_start:
                continue
            v = "Z" if val == "z" else int(val)
            self.changes.setdefault(pin, ([], []))
            cs, vs = self.changes[pin]
            cs.append(cyc - run_start)
            vs.append(v)
        self.end = max((c[-1] for c, _ in self.changes.values() if c),
                       default=0)

    at = V.Waveform.at
    atv = V.Waveform.atv
    edges = V.Waveform.edges


def run_gate(prog_path, cycles, pullups=(), stim=()):
    words, _syms, _ = assemble(open(prog_path).read())
    hexpath = "/tmp/_cosim.hex"
    with open(hexpath, "w") as fh:
        fh.write("\n".join("%08X" % w for w in words) + "\n")
    args = [CSIM, hexpath, str(cycles)] + [str(p) for p in pullups]
    if stim:
        args.append("--stim")
        args += ["%d:%d:%d" % s for s in stim]
    out = subprocess.run(args, capture_output=True, text=True, timeout=900)
    if out.returncode != 0:
        raise RuntimeError("csim failed: %s" % out.stderr[-400:])
    return GateWave(out.stdout.splitlines(), set(pullups)), out.stderr.strip()


def run_model(prog_path, cycles, pullups=(), stim=None):
    words, _syms, _ = assemble(open(prog_path).read())
    sim = Sim(words, max_cycles=cycles, pullups=pullups, stimulus=stim)
    sim.run()
    return V.Waveform(sim), sim


def spacing_exact(wf, pin, div, nbits=8):
    """Every edge inside a frame on an exact multiple of the bit period."""
    bad, checked = [], 0
    for start, _b, _s in V.decode_uart(wf, pin, div, nbits):
        for pn, (cs, _vs) in wf.changes.items():
            if pn != pin:
                continue
            for c in cs:
                if start < c <= start + (nbits + 1) * div:
                    checked += 1
                    if (c - start) % div:
                        bad.append((start, c, (c - start) % div))
    return bad, checked


# ------------------------------------------------------------------ the cases
def case_uart():
    div = 217
    g, info = run_gate("../../programs/uart_loopback.tpe", 90000)
    m, _ = run_model("../../programs/uart_loopback.tpe", 200000)
    gb = [b for _s, b, _ok in V.decode_uart(g, 16, div)]
    mb = [b for _s, b, _ok in V.decode_uart(m, 16, div)]
    gstop = all(ok for _s, _b, ok in V.decode_uart(g, 16, div))
    bad, checked = spacing_exact(g, 16, div)
    ok = gb == mb and gb == [0x41, 0x5A, 0x0D] and gstop and not bad and checked
    return ok, ("gate %s == model %s; stop bits %s; %d in-frame edges exact"
                % (" ".join("%02X" % b for b in gb),
                   " ".join("%02X" % b for b in mb),
                   "ok" if gstop else "BAD", checked)
                + ("" if not bad else "; OFF-GRID %s" % bad[:3]))


def case_spi():
    stim = [(3, 0, 1), (3, 300, 0), (3, 340, 1)]
    g, _ = run_gate("../../programs/spi_master.tpe", 4000, stim=stim)
    m, _ = run_model("../../programs/spi_master.tpe", 100000,
                     stim={3: [(0, 1), (300, 0), (340, 1)]})
    go, _gi = V.decode_spi(g, 8, 9, 3, 10)
    mo, _mi = V.decode_spi(m, 8, 9, 3, 10)
    rises = g.edges(8, 1)
    gaps = sorted({rises[i + 1] - rises[i] for i in range(len(rises) - 1)})
    ok = len(go) >= 1 and go[0] == 0x9F and mo[:1] == go[:1] and 24 in gaps
    return ok, ("gate MOSI %s == model %s; SCK periods %s"
                % (" ".join("%02X" % b for b in go[:2]),
                   " ".join("%02X" % b for b in mo[:2]), gaps))


def case_i2c():
    g, _ = run_gate("../../programs/i2c_master.tpe", 20000, pullups=(17, 18))
    m, _ = run_model("../../programs/i2c_master.tpe", 200000, pullups=(17, 18))
    gv = [v for _e, v, _a in [x for x in V.decode_i2c(g, 17, 18)
                              if x[0] == "byte"]]
    mv = [v for _e, v, _a in [x for x in V.decode_i2c(m, 17, 18)
                              if x[0] == "byte"]]
    rises = g.edges(17, 1)
    gaps = sorted({rises[i + 1] - rises[i] for i in range(len(rises) - 1)})
    ok = gv[:2] == [0x50, 0xA3] and gv[:2] == mv[:2] and gaps == [248]
    return ok, ("gate %s == model %s; SCL periods %s"
                % (" ".join("%02X" % v for v in gv[:2]),
                   " ".join("%02X" % v for v in mv[:2]), gaps))


def case_concurrent():
    g, _ = run_gate("../../programs/concurrent.tpe", 40000, pullups=(17, 18))
    m, _ = run_model("../../programs/concurrent.tpe", 400000,
                     pullups=(17, 18))
    gu = [b for _s, b, _o in V.decode_uart(g, 16, 217)]
    mu = [b for _s, b, _o in V.decode_uart(m, 16, 217)]
    gi = [v for _e, v, _a in [x for x in V.decode_i2c(g, 17, 18)
                              if x[0] == "byte"]]
    bad, checked = spacing_exact(g, 16, 217)
    ok = (gu == mu == [0x55, 0xAA] and gi[:2] == [0x50, 0xA3]
          and not bad and checked)
    return ok, ("gate UART %s I2C %s; %d in-frame edges exact while I2C ran"
                % (" ".join("%02X" % b for b in gu),
                   " ".join("%02X" % v for v in gi[:2]), checked)
                + ("" if not bad else "; OFF-GRID %s" % bad[:3]))


def case_jtag():
    """The flexibility proof, on real gates.

    JTAG was written after the RTL froze and nothing in the chip implements a
    TAP.  If the gate netlist drives a legal TAP traversal, the chip is
    genuinely reprogrammable rather than a bundle of protocol blocks.
    """
    g, _ = run_gate("../../programs/jtag_idcode.tpe", 8000,
                    stim=[(4, 0, 1)])
    m, _ = run_model("../../programs/jtag_idcode.tpe", 200000,
                     stim={4: [(0, 1)]})
    gv, gshift, _ = V.decode_jtag(g, 8, 9, 4)
    mv, mshift, _ = V.decode_jtag(m, 8, 9, 4)
    rises = g.edges(8, 1)
    per = [rises[i + 1] - rises[i] for i in range(len(rises) - 1)]
    gaps = sorted(set(per))
    ok = (gv == mv and gshift == mshift == 16
          and gv[:5] == ["TLR", "RTI", "SelDR", "CapDR", "ShiftDR"]
          and min(per) >= 40)
    return ok, ("gate TAP == model TAP (%d states, %d Shift-DR clocks); "
                "TCK periods %s" % (len(gv), gshift, gaps))


CASES = [
    ("uart: gate netlist vs golden model", case_uart),
    ("spi:  gate netlist vs golden model", case_spi),
    ("i2c:  gate netlist vs golden model", case_i2c),
    ("both: concurrent, gate vs model", case_concurrent),
    ("jtag: gate netlist vs golden model", case_jtag),
]

if __name__ == "__main__":
    if not os.path.exists(CSIM):
        print("csim not built -- run tools/netsim/build.sh first")
        sys.exit(2)
    fails = 0
    for name, fn in CASES:
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, "%s: %s" % (type(e).__name__, e)
        print("%s  %-36s  %s" % ("PASS" if ok else "FAIL", name, detail))
        fails += 0 if ok else 1
    sys.exit(1 if fails else 0)
