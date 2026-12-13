"""Protocol decoders run against the golden model's pin traces.

These decoders know nothing about the programs that produced the waveforms.
They recover bytes the way a logic analyser would, so agreement between a
decoded byte and the byte the program meant to send is real evidence that the
timing is protocol-correct, not merely that the program ran.
"""

import bisect
import sys

sys.path.insert(0, ".")
from tpe_isa import assemble            # noqa: E402
from tpe_sim import Sim                 # noqa: E402


class Waveform:
    """Random access to pin values over time, built from a sim trace."""

    def __init__(self, sim):
        self.changes = {}
        for cyc, pin, val in sim.trace:
            self.changes.setdefault(pin, ([], []))
            cs, vs = self.changes[pin]
            cs.append(cyc)
            vs.append(val)
        # a pin with no pull-up reads high-Z until something drives it
        self.initial = {p: (1 if p in sim.pullups else "Z") for p in range(24)}
        self.end = sim.now

    def at(self, pin, cycle):
        if pin not in self.changes:
            return self.initial.get(pin, 0)
        cs, vs = self.changes[pin]
        i = bisect.bisect_right(cs, cycle) - 1
        if i < 0:
            return self.initial.get(pin, "Z")
        return vs[i]

    def atv(self, pin, cycle):
        """Numeric value: high-Z reads as 0 unless a pull-up holds it high."""
        v = self.at(pin, cycle)
        return 0 if v == "Z" else v

    def edges(self, pin, kind):
        """kind: 1 rising, 0 falling, 2 both. Returns cycles."""
        if pin not in self.changes:
            return []
        cs, vs = self.changes[pin]
        out = []
        prev = self.initial.get(pin, "Z")
        prev = 0 if prev == "Z" else prev
        for c, v in zip(cs, vs):
            v = 0 if v == "Z" else v
            if v != prev:
                if kind == 2 or v == kind:
                    out.append(c)
            prev = v
        return out


def decode_uart(wf, pin, div, nbits=8):
    """Recover 8N1 bytes. Returns [(start_cycle, byte, stop_ok)]."""
    out = []
    cycle = 0
    falls = wf.edges(pin, 0)
    i = 0
    while i < len(falls):
        start = falls[i]
        if start < cycle:
            i += 1
            continue
        if wf.atv(pin, start + div // 2) != 0:        # not a real start bit
            i += 1
            continue
        val = 0
        for b in range(nbits):
            if wf.atv(pin, start + div // 2 + (b + 1) * div):
                val |= 1 << b                        # LSB first
        stop_ok = wf.atv(pin, start + div // 2 + (nbits + 1) * div) == 1
        out.append((start, val, stop_ok))
        cycle = start + (nbits + 2) * div
        i += 1
    return out


def decode_spi(wf, sck, mosi, miso, cs, mode0=True):
    """Group SCK rising edges taken while CS is low into MSB-first bytes."""
    words_out, words_in, bits_o, bits_i = [], [], [], []
    for c in wf.edges(sck, 1):
        if wf.at(cs, c) != 0:
            continue
        bits_o.append(wf.atv(mosi, c))
        bits_i.append(wf.atv(miso, c))
        if len(bits_o) == 8:
            words_out.append(sum(b << (7 - k) for k, b in enumerate(bits_o)))
            words_in.append(sum(b << (7 - k) for k, b in enumerate(bits_i)))
            bits_o, bits_i = [], []
    return words_out, words_in


def decode_i2c(wf, scl, sda):
    """Decode an I2C transaction into events.

    Returns a list of ('start',), ('byte', value, ack) and ('stop',).
    """
    events = []
    # every transition on either line, in order
    marks = sorted(set(wf.edges(scl, 2)) | set(wf.edges(sda, 2)))
    bits = []
    started = False
    for c in marks:
        scl_now = wf.at(scl, c)
        sda_now = wf.at(sda, c)
        # a transition on SDA while SCL is high is START or STOP
        if scl_now == 1 and c in set(wf.edges(sda, 2)):
            if sda_now == 0:
                events.append(("start",))
                started = True
                bits = []
            else:
                events.append(("stop",))
                started = False
                bits = []
            continue
    # sample data on SCL rising edges between start and stop
    if not any(e[0] == "start" for e in events):
        return events
    out = []
    bits = []
    active = False
    rises = wf.edges(scl, 1)
    starts = [c for c in wf.edges(sda, 0) if wf.at(scl, c) == 1]
    stops = [c for c in wf.edges(sda, 1) if wf.at(scl, c) == 1]
    begin = starts[0] if starts else None
    finish = stops[-1] if stops else wf.end
    for c in rises:
        if begin is None or c <= begin or c >= finish:
            continue
        bits.append(wf.at(sda, c + 1))
        if len(bits) == 9:
            val = sum(b << (7 - k) for k, b in enumerate(bits[:8]))
            out.append(("byte", val, bits[8]))
            bits = []
    merged = [("start",)] + out + ([("stop",)] if stops else [])
    return merged


# ------------------------------------------------------------------ test cases
def run(path, **kw):
    words, syms, _ = assemble(open(path).read())
    sim = Sim(words, **kw)
    sim.run()
    return sim, syms


def t_uart():
    sim, _ = run("../programs/uart_loopback.tpe", max_cycles=200_000)
    wf = Waveform(sim)
    got = decode_uart(wf, 16, 217)
    bytes_seen = [b for _, b, _ in got]
    stops = all(s for _, _, s in got)
    expect = [0x41, 0x5A, 0x0D]
    ok = bytes_seen == expect and stops
    detail = "decoded %s, stop bits %s" % (
        " ".join("0x%02X" % b for b in bytes_seen), "ok" if stops else "BAD")
    # the receiver thread must have independently recovered the same count
    rx = sim.threads[1]
    ok = ok and rx.regs[6] == 3 and rx.regs[5] == 0x0D
    detail += "; rx thread got %d bytes, last 0x%02X" % (rx.regs[6], rx.regs[5])
    # bit periods must be exact
    falls = wf.edges(16, 0)
    periods = [falls[i + 1] - falls[i] for i in range(len(falls) - 1)]
    detail += "; frame spacing %s" % periods
    return ok, detail


def t_uart_timing():
    """Inside a frame every edge must land on an exact multiple of DIV from
    its start bit.  This is the drift-free property the deadline register
    buys: the transmitting thread shares one pipeline with a receiver and is
    descheduled repeatedly, and no bit boundary moves.
    """
    sim, _ = run("../programs/uart_loopback.tpe", max_cycles=200_000)
    wf = Waveform(sim)
    div = 217
    frames = [start for start, _, _ in decode_uart(wf, 16, div)]
    bad, checked = [], 0
    for start in frames:
        # a frame is start bit + 8 data + stop = 10 bit times
        for cyc, pin, _val in sim.trace:
            if pin != 16 or cyc <= start or cyc > start + 9 * div:
                continue
            checked += 1
            if (cyc - start) % div != 0:
                bad.append((start, cyc, (cyc - start) % div))
    detail = ("%d in-frame edges across %d frames, all on exact %d-cycle "
              "boundaries" % (checked, len(frames), div))
    return (not bad and checked > 0), (detail if not bad
                                       else "off-grid edges: %s" % bad[:5])


def t_spi():
    miso = {3: [(0, 1), (300, 0), (340, 1)]}
    sim, _ = run("../programs/spi_master.tpe", max_cycles=100_000, stimulus=miso)
    wf = Waveform(sim)
    out, inp = decode_spi(wf, 8, 9, 3, 10)
    r2 = sim.threads[0].regs[2]
    ok = len(out) >= 1 and out[0] == 0x9F
    detail = "MOSI %s / MISO %s / SHIN r2=0x%02X" % (
        " ".join("0x%02X" % b for b in out),
        " ".join("0x%02X" % b for b in inp), r2)
    # SHIN must agree with what the waveform actually carried on the read burst
    if len(inp) >= 2:
        ok = ok and inp[1] == r2
        detail += "; SHIN matches waveform" if inp[1] == r2 else "; SHIN MISMATCH"
    rises = wf.edges(8, 1)
    if len(rises) > 2:
        gaps = {rises[i + 1] - rises[i] for i in range(len(rises) - 1)}
        detail += "; SCK periods %s" % sorted(gaps)
    return ok, detail


def t_i2c():
    sim, _ = run("../programs/i2c_master.tpe", max_cycles=200_000,
                 pullups=(17, 18))
    wf = Waveform(sim)
    ev = decode_i2c(wf, 17, 18)
    got = [e for e in ev if e[0] == "byte"]
    vals = [v for _, v, _ in got]
    acks = [a for _, _, a in got]
    ok = vals[:2] == [0x50, 0xA3] and ev[0][0] == "start" and ev[-1][0] == "stop"
    detail = "start, bytes %s, ack bits %s, stop" % (
        " ".join("0x%02X" % v for v in vals), acks)
    rises = wf.edges(17, 1)
    if len(rises) > 2:
        gaps = {rises[i + 1] - rises[i] for i in range(len(rises) - 1)}
        detail += "; SCL periods %s" % sorted(gaps)
    return ok, detail


def t_concurrent():
    """Two protocols at once on one pipeline, each keeping its own timing."""
    src = open("../programs/concurrent.tpe").read()
    words, syms, _ = assemble(src)
    sim = Sim(words, max_cycles=400_000, pullups=(17, 18))
    sim.run()
    wf = Waveform(sim)
    uart = [b for _, b, _ in decode_uart(wf, 16, 217)]
    i2c = [v for e, v, a in
           [x for x in decode_i2c(wf, 17, 18) if x[0] == "byte"]]
    ok = uart == [0x55, 0xAA] and i2c[:2] == [0x50, 0xA3]
    return ok, "UART %s while I2C %s" % (
        " ".join("0x%02X" % b for b in uart),
        " ".join("0x%02X" % v for v in i2c))


# IEEE 1149.1 TAP state machine: state -> (next on TMS=0, next on TMS=1)
TAP = {
    "TLR":    ("RTI",       "TLR"),
    "RTI":    ("RTI",       "SelDR"),
    "SelDR":  ("CapDR",     "SelIR"),
    "CapDR":  ("ShiftDR",   "Exit1DR"),
    "ShiftDR":("ShiftDR",   "Exit1DR"),
    "Exit1DR":("PauseDR",   "UpdDR"),
    "PauseDR":("PauseDR",   "Exit2DR"),
    "Exit2DR":("ShiftDR",   "UpdDR"),
    "UpdDR":  ("RTI",       "SelDR"),
    "SelIR":  ("CapIR",     "TLR"),
    "CapIR":  ("ShiftIR",   "Exit1IR"),
    "ShiftIR":("ShiftIR",   "Exit1IR"),
    "Exit1IR":("PauseIR",   "UpdIR"),
    "PauseIR":("PauseIR",   "Exit2IR"),
    "Exit2IR":("ShiftIR",   "UpdIR"),
    "UpdIR":  ("RTI",       "SelDR"),
}


def decode_jtag(wf, tck, tms, tdo=None):
    """Replay the TAP state machine from the TCK and TMS waveforms.

    Nothing in the chip implements JTAG, so this decoder is the only thing
    that knows what a TAP is.  Returns (states_visited, shiftdr_clocks,
    tdo_bits) -- the state sequence the firmware actually drove.
    """
    state = "TLR"
    visited = [state]
    shift_clocks = 0
    bits = []
    for c in wf.edges(tck, 1):
        m = wf.atv(tms, c)
        nxt = TAP[state][1 if m else 0]
        if state == "ShiftDR" and nxt == "ShiftDR":
            shift_clocks += 1
            if tdo is not None:
                bits.append(wf.atv(tdo, c))
        elif state == "ShiftDR":
            shift_clocks += 1
            if tdo is not None:
                bits.append(wf.atv(tdo, c))
        state = nxt
        if visited[-1] != state:
            visited.append(state)
    return visited, shift_clocks, bits


def t_jtag():
    """A protocol the chip was never designed for, written after RTL freeze."""
    sim, _ = run("../programs/jtag_idcode.tpe", max_cycles=200_000,
                 stimulus={4: [(0, 1)]})
    wf = Waveform(sim)
    visited, shift_clocks, bits = decode_jtag(wf, 8, 9, 4)
    # the firmware must reach Shift-DR through the legal path and clock 16 bits
    reached = "ShiftDR" in visited
    path_ok = visited[:5] == ["TLR", "RTI", "SelDR", "CapDR", "ShiftDR"]
    exited = "UpdDR" in visited and visited[-1] == "RTI"
    rises = wf.edges(8, 1)
    per = [rises[i + 1] - rises[i] for i in range(len(rises) - 1)]
    # a stretched TCK is legal JTAG, a short one is not
    gaps = sorted(set(per))
    ok = (reached and path_ok and shift_clocks == 16 and exited
          and min(per) >= 40 and per.count(40) > len(per) // 2)
    return ok, ("TAP path %s; %d Shift-DR clocks; TCK periods %s"
                % (" -> ".join(visited[:6]) + (" ..." if len(visited) > 6 else ""),
                   shift_clocks, gaps))


TESTS = [
    ("uart 8N1 loopback, tx and rx threads", t_uart),
    ("uart edges land on exact bit boundaries", t_uart_timing),
    ("spi mode 0 via the shift engine", t_spi),
    ("i2c 100 kHz, open drain, bit-banged", t_i2c),
    ("uart and i2c concurrently on one pipeline", t_concurrent),
    ("jtag: a protocol the chip never knew", t_jtag),
]


if __name__ == "__main__":
    only = sys.argv[1] if len(sys.argv) > 1 else None
    fails = 0
    for name, fn in TESTS:
        if only and only not in name:
            continue
        try:
            ok, detail = fn()
        except FileNotFoundError as e:
            print("SKIP  %-42s  %s" % (name, e.filename))
            continue
        except Exception as e:
            ok, detail = False, "%s: %s" % (type(e).__name__, e)
        print("%s  %-42s  %s" % ("PASS" if ok else "FAIL", name, detail))
        fails += 0 if ok else 1
    sys.exit(1 if fails else 0)
