"""Kairos golden-model simulator.

Cycle-accurate reference for the architecture.  Every later layer -- the RTL,
the cocotb tests, the gate-level netlist -- is checked against this, so this
file is the definition of correct behaviour.

Pin model
---------
24 pins.  A pin's value is resolved each cycle:

  * a port bound OUT or BIDIR that is actively driving  -> that value
  * otherwise, external stimulus if any is scheduled    -> that value
  * otherwise, the pull-up state of the pin             -> 1 if pulled, else 0

That ordering gives open-drain behaviour for free, which is what I2C needs:
HIZ releases the pin and the pull-up takes it high, while a target can pull it
low through the stimulus channel.
"""

import os
import sys

# python3 -I leaves this folder off the import path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tpe_isa import decode              # noqa: E402

RUN, PARK_D, PARK_EDGE, HALT = range(4)
NPINS = 24
NPORTS = 8


class Thread:
    __slots__ = ("tid", "regs", "pc", "D", "lr", "z", "c", "state", "wait_port",
                 "wait_edge", "wait_rd", "deadline_at", "tmout", "issued")

    def __init__(self, tid):
        self.tid = tid
        self.regs = [0] * 8
        self.pc = 0
        self.D = 0
        self.lr = 0
        self.z = False
        self.c = False
        self.state = HALT
        self.wait_port = 0
        self.wait_edge = 0
        self.wait_rd = 0
        self.deadline_at = 0
        self.tmout = 0
        self.issued = 0


class Port:
    """A port unit holds only direction and drive state.

    Deadlines live in the issuing thread's D register, not here: a DRIVE
    parks its thread until D and then applies the pin change in that cycle.
    Storing a 24-bit target per port instead would cost eight registers and
    eight comparators for no functional gain, since a thread waiting on its
    own edge has nothing else to do and other threads run meanwhile.
    """

    __slots__ = ("pin", "dir", "driving", "value", "is_clk")

    def __init__(self):
        self.pin = -1
        self.dir = 0          # 0 in, 1 out, 2 bidir, 3 out-low
        self.driving = False
        self.value = 0
        self.is_clk = False


class Sim:
    def __init__(self, words, entry=0, pullups=(), stimulus=None, max_cycles=2_000_000):
        self.words = list(words)
        self.now = 0
        self.max_cycles = max_cycles
        self.threads = [Thread(i) for i in range(4)]
        self.threads[0].state = RUN
        self.threads[0].pc = entry
        self.ports = [Port() for _ in range(NPORTS)]
        self.pullups = set(pullups)
        self.pin_val = [1 if p in self.pullups else 0 for p in range(NPINS)]
        self.pin_z = [p not in self.pullups for p in range(NPINS)]
        self.prev_pin = list(self.pin_val)
        # stimulus: {pin: [(cycle, value), ...]}  value 0, 1 or None to release
        self.stim = {int(k): sorted(v) for k, v in (stimulus or {}).items()}
        self.stim_val = {}
        self.trace = []        # (cycle, pin, value)
        self.rr = 0
        self.sh_nbits = 8
        self.sh_order = 0
        self.sh_div = 1
        self.sh_clk = -1
        self.shin_jobs = []
        self.sh_events = []
        self.halted_reason = None

    # ------------------------------------------------------------ pin plumbing
    def _apply_shift_events(self):
        """The shift engine is a real sequencer in hardware, so it owns a
        schedule of its own rather than borrowing a thread's deadline."""
        keep = []
        for cyc, port_i, val in self.sh_events:
            if cyc <= self.now:
                p = self.ports[port_i]
                if val == "Z":
                    p.driving = False
                else:
                    p.driving = True
                    p.value = val
            else:
                keep.append((cyc, port_i, val))
        self.sh_events = keep

    def _apply_stim(self):
        for pin, evs in self.stim.items():
            while evs and evs[0][0] <= self.now:
                _, v = evs.pop(0)
                if v is None:
                    self.stim_val.pop(pin, None)
                else:
                    self.stim_val[pin] = v

    def _resolve_pins(self):
        self.prev_pin = list(self.pin_val)
        new = [None] * NPINS
        for p in self.ports:
            if p.pin < 0 or p.dir == 0:
                continue  # pure inputs never drive
            if p.driving:
                new[p.pin] = p.value
        z = [False] * NPINS
        for pin in range(NPINS):
            if new[pin] is None:
                if pin in self.stim_val:
                    new[pin] = self.stim_val[pin]
                elif pin in self.pullups:
                    new[pin] = 1
                else:
                    # undriven with no pull-up: high-Z. Sampling it reads 0,
                    # but the trace says Z so a decoder can tell an
                    # unconfigured bus from one that is actively held low.
                    new[pin] = 0
                    z[pin] = True
        for pin in range(NPINS):
            if new[pin] != self.pin_val[pin] or z[pin] != self.pin_z[pin]:
                self.trace.append((self.now, pin, "Z" if z[pin] else new[pin]))
            self.pin_val[pin] = new[pin]
            self.pin_z[pin] = z[pin]

    def _any_bound(self, pin):
        return any(p.pin == pin for p in self.ports)

    def _edge_on(self, pin):
        a, b = self.prev_pin[pin], self.pin_val[pin]
        if a == b:
            return None
        return 1 if b == 1 else 0

    # ------------------------------------------------------------- wake/unpark
    def _wake(self):
        for t in self.threads:
            if t.state == PARK_D:
                if self.now >= t.D:
                    t.state = RUN
            elif t.state == PARK_EDGE:
                p = self.ports[t.wait_port]
                e = self._edge_on(p.pin) if p.pin >= 0 else None
                hit = e is not None and (t.wait_edge == 2 or e == t.wait_edge)
                if hit:
                    t.regs[t.wait_rd] = self.now & 0xFFFF
                    t.D = self.now
                    t.c = False
                    t.state = RUN
                elif t.tmout and self.now >= t.D:
                    t.regs[t.wait_rd] = self.now & 0xFFFF
                    t.D = self.now
                    t.c = True          # carry set means "timed out"
                    t.tmout = 0
                    t.state = RUN

    # ------------------------------------------------------------------ issue
    def _next_runnable(self):
        for k in range(4):
            idx = (self.rr + k) % 4
            if self.threads[idx].state == RUN:
                self.rr = (idx + 1) % 4
                return self.threads[idx]
        return None

    def step(self):
        self._apply_shift_events()
        self._apply_stim()
        self._resolve_pins()
        self._service_shin()
        self._wake()
        t = self._next_runnable()
        if t is not None:
            self._exec(t)
        self.now += 1

    def run(self):
        while self.now < self.max_cycles:
            if all(t.state == HALT for t in self.threads):
                self.halted_reason = "all threads halted"
                return
            self.step()
        self.halted_reason = "cycle limit"

    # -------------------------------------------------------------- execution
    def _exec(self, t):
        name, f = decode(self.words, t.pc)
        npc = t.pc + 1
        r = t.regs
        t.issued += 1

        def setflags(a, b):
            t.z = (a & 0xFFFF) == (b & 0xFFFF)
            t.c = (a & 0xFFFF) >= (b & 0xFFFF)

        def apply_pin(port_i, val):
            """Apply a pin change at this thread's deadline.

            Parks until NOW reaches D, then drives in that same cycle, so the
            edge lands exactly at D however long the instruction waited.
            """
            if self.now < t.D:
                t.state = PARK_D
                return False            # retry this instruction after the wake
            p = self.ports[port_i]
            if val == "Z":
                p.driving = False
            else:
                p.driving = True
                p.value = val
            return True

        if name == "NOP":
            pass
        elif name == "HALT":
            t.state = HALT
            return
        elif name == "YIELD":
            pass
        elif name == "RET":
            npc = t.lr
        elif name == "WAITD":
            if self.now < t.D:
                t.state = PARK_D
                return
        elif name == "AT":
            t.D = self.now + f["ext"]
        elif name == "IN":
            t.D = t.D + f["ext"]
        elif name == "ATR":
            t.D = self.now + r[f["rs"]]
        elif name == "INR":
            t.D = t.D + r[f["rs"]]
        elif name == "MOV":
            r[f["rd"]] = r[f["rs"]]
        elif name == "MOVI":
            r[f["rd"]] = f["ext"]
        elif name == "ADD":
            r[f["rd"]] = (r[f["rd"]] + r[f["rs"]]) & 0xFFFF
        elif name == "ADDI":
            r[f["rd"]] = (r[f["rd"]] + f["ext"]) & 0xFFFF
        elif name == "SUB":
            r[f["rd"]] = (r[f["rd"]] - r[f["rs"]]) & 0xFFFF
        elif name == "SUBI":
            r[f["rd"]] = (r[f["rd"]] - f["ext"]) & 0xFFFF
        elif name == "AND":
            r[f["rd"]] &= r[f["rs"]]
        elif name == "OR":
            r[f["rd"]] |= r[f["rs"]]
        elif name == "XOR":
            r[f["rd"]] ^= r[f["rs"]]
        elif name == "SHL":
            r[f["rd"]] = (r[f["rd"]] << f["sh"]) & 0xFFFF
        elif name == "SHR":
            r[f["rd"]] = (r[f["rd"]] & 0xFFFF) >> f["sh"]
        elif name == "CMP":
            setflags(r[f["rd"]], r[f["rs"]])
        elif name == "CMPI":
            setflags(r[f["rd"]], f["ext"])
        elif name == "NOT":
            r[f["rd"]] = (~r[f["rd"]]) & 0xFFFF
        elif name == "TST":
            t.z = (r[f["rd"]] & f["ext"]) == 0
        elif name == "NOWR":
            r[f["rd"]] = self.now & 0xFFFF
        elif name == "BIND":
            p = self.ports[f["port"]]
            p.pin = f["pin"]
            p.dir = f["dir"]
            p.driving = False
            if f["dir"] == 1:        # OUT: idle high (UART, chip selects)
                p.driving = True
                p.value = 1
            elif f["dir"] == 3:      # OUTLOW: idle low (SPI clock in mode 0)
                p.driving = True
                p.value = 0
        elif name == "DRIVE":
            if not apply_pin(f["port"], r[f["rs"]] & 1):
                return
        elif name == "DRIVEI":
            if not apply_pin(f["port"], f["bit"]):
                return
        elif name == "HIZ":
            if not apply_pin(f["port"], "Z"):
                return
        elif name == "SAMPLE":
            if self.now < t.D:
                t.state = PARK_D
                return
            r[f["rdp"]] = self.pin_val[self.ports[f["port"]].pin]
        elif name == "EDGE":
            t.state = PARK_EDGE
            t.wait_port = f["port"]
            t.wait_edge = f["edge"]
            t.wait_rd = f["rdp"]
            t.pc = npc
            return
        elif name == "TMOUT":
            t.D = self.now + f["ext"]
            t.tmout = 1
        elif name == "SHCFG":
            self.sh_nbits = f["nbits"]
            self.sh_order = f["order"]
            self.sh_div = f["ext"]
        elif name == "SHCLK":
            self.sh_clk = f["port"]
            self.ports[f["port"]].is_clk = True
        elif name == "SHOUT":
            t.pc = npc
            self._shout(t, f["port"], r[f["rs"]])
            return
        elif name == "SHIN":
            t.pc = npc
            self._shin(t, f["port"], f["rdp"])
            return
        elif name == "JMP":
            npc = f["ext"]
        elif name == "BEQ":
            npc = f["ext"] if t.z else npc
        elif name == "BNE":
            npc = f["ext"] if not t.z else npc
        elif name == "BCS":
            npc = f["ext"] if t.c else npc
        elif name == "BCC":
            npc = f["ext"] if not t.c else npc
        elif name == "CALL":
            t.lr = npc
            npc = f["ext"]
        elif name == "SPAWN":
            # Only a halted thread can be spawned.  Starting a running thread
            # would retarget its deadline, moving a pin action it had already
            # armed -- the RTL enforces the same rule, proved by the formal
            # deadline-stability property.
            o = self.threads[f["tid"]]
            if o.state == HALT:
                o.pc = f["ext"]
                o.D = self.now
                o.state = RUN
        else:
            raise ValueError("unimplemented instruction %s" % name)

        t.pc = npc

    # --------------------------------------------------------- shift sequencer
    def _shout(self, t, port_i, value):
        """Serialise sh_nbits of value out of port_i, clocking sh_clk if bound.

        The shift unit owns the sequencing, so it writes port events directly
        rather than going through the thread's one-deep DRIVE slot.
        """
        p = self.ports[port_i]
        half = self.sh_div
        cyc = t.D
        for i in range(self.sh_nbits):
            bit_i = (self.sh_nbits - 1 - i) if self.sh_order == 1 else i
            bit = (value >> bit_i) & 1
            self.sh_events.append((cyc, port_i, bit))
            if self.sh_clk >= 0:
                self.sh_events.append((cyc + half, self.sh_clk, 1))
                self.sh_events.append((cyc + 2 * half, self.sh_clk, 0))
            cyc += 2 * half
        t.D = cyc
        t.state = PARK_D

    def _shin(self, t, port_i, rd):
        """Deserialise sh_nbits from port_i, sampling on the clock's rising edge.

        Sample points are registered as a job and collected live by step(), so
        the model samples the same pin values the RTL would rather than looking
        ahead at a waveform it has not reached yet.
        """
        p = self.ports[port_i]
        half = self.sh_div
        cyc = t.D
        samples = []
        for _ in range(self.sh_nbits):
            samples.append(cyc + half)
            if self.sh_clk >= 0:
                self.sh_events.append((cyc + half, self.sh_clk, 1))
                self.sh_events.append((cyc + 2 * half, self.sh_clk, 0))
            cyc += 2 * half
        t.regs[rd] = 0
        t.D = cyc
        t.state = PARK_D
        self.shin_jobs.append({
            "thread": t, "rd": rd, "pin": p.pin, "samples": samples,
            "order": self.sh_order, "nbits": self.sh_nbits, "got": 0,
        })

    def _service_shin(self):
        done = []
        for job in self.shin_jobs:
            while job["samples"] and job["samples"][0] <= self.now:
                job["samples"].pop(0)
                bit = self.pin_val[job["pin"]]
                i = job["got"]
                job["got"] += 1
                if job["order"] == 1:                       # MSB first
                    shift = job["nbits"] - 1 - i
                else:                                       # LSB first
                    shift = i
                if bit:
                    job["thread"].regs[job["rd"]] |= (1 << shift)
            if not job["samples"]:
                done.append(job)
        for job in done:
            self.shin_jobs.remove(job)

    # ------------------------------------------------------------------- utils
    def pin_at(self, pin, cycle):
        """Value of a pin at a given cycle, from the trace."""
        v = 1 if pin in self.pullups else 0
        for cyc, p, val in self.trace:
            if p != pin:
                continue
            if cyc > cycle:
                break
            v = val
        return v

    def write_vcd(self, path, names):
        """names: {pin: signal name}"""
        with open(path, "w") as fh:
            fh.write("$version Kairos golden model $end\n")
            fh.write("$timescale 1ns $end\n$scope module tpe $end\n")
            ids = {}
            for i, (pin, nm) in enumerate(sorted(names.items())):
                sym = chr(33 + i)
                ids[pin] = sym
                fh.write("$var wire 1 %s %s $end\n" % (sym, nm))
            fh.write("$upscope $end\n$enddefinitions $end\n")
            fh.write("#0\n")
            for pin, sym in ids.items():
                fh.write("%d%s\n" % (1 if pin in self.pullups else 0, sym))
            last = 0
            for cyc, pin, val in self.trace:
                if pin not in ids:
                    continue
                if cyc != last:
                    fh.write("#%d\n" % cyc)
                    last = cyc
                fh.write("%s%s\n" % (val if val != "Z" else "z", ids[pin]))


def load(path, consts=None):
    from tpe_isa import assemble
    with open(path) as fh:
        src = fh.read()
    return assemble(src, consts)


if __name__ == "__main__":
    words, syms, _ = load(sys.argv[1])
    sim = Sim(words)
    sim.run()
    print("halted: %s after %d cycles" % (sim.halted_reason, sim.now))
    print("%d pin transitions" % len(sim.trace))
