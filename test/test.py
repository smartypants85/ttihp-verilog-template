"""cocotb tests for Kairos.

These run in CI on open-source tools (icarus + cocotb), which the competition
FAQ notes helps if the judges want to run them themselves.

Each test assembles a program from `programs/` using the same assembler the
golden model uses, clocks it in through the real SPI loader rather than
back-dooring the memory, then decodes the resulting pin waveforms with the
protocol decoders from `tools/verify.py`.  Agreement between a decoded byte
and the byte the program meant to send is evidence the timing is
protocol-correct, not merely that the design ran.

Run `make` in this directory, or `make GATES=yes` once a gate-level netlist
has been produced by the GDS workflow.
"""

import os
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "..", "tools"))

from tpe_isa import assemble          # noqa: E402
import verify as V                    # noqa: E402

PROGRAMS = os.path.join(ROOT, "..", "programs")

# ISA pin numbering -> the top-level buses
#   0..7   ui_in     8..15  uo_out    16..23  uio
LOAD_SCK, LOAD_MOSI, LOAD_CS = 0, 1, 2


class Capture:
    """Records pin transitions in the golden model's trace format."""

    def __init__(self, pullups=()):
        self.pullups = set(pullups)
        self.trace = []
        self.last = {}
        self.now = 0

    def sample(self, uo, uio_out, uio_oe, ui):
        cur = {}
        for i in range(8):
            cur[i] = (ui >> i) & 1
        for i in range(8):
            cur[8 + i] = (uo >> i) & 1
        for i in range(8):
            if (uio_oe >> i) & 1:
                cur[16 + i] = (uio_out >> i) & 1
            elif (16 + i) in self.pullups:
                cur[16 + i] = 1
            else:
                cur[16 + i] = "Z"
        for pin, val in cur.items():
            if self.last.get(pin, "?") != val:
                self.trace.append((self.now, pin, val))
                self.last[pin] = val
        self.now += 1

    def waveform(self):
        """Adapt to tools/verify.py's Waveform interface."""
        class _W:
            pass
        w = _W()
        w.changes = {}
        for cyc, pin, val in self.trace:
            w.changes.setdefault(pin, ([], []))
            w.changes[pin][0].append(cyc)
            w.changes[pin][1].append(val)
        w.initial = {p: (1 if p in self.pullups else "Z") for p in range(24)}
        w.end = self.now
        w.at = V.Waveform.at.__get__(w)
        w.atv = V.Waveform.atv.__get__(w)
        w.edges = V.Waveform.edges.__get__(w)
        return w


def int_val(sig):
    """Read a signal, treating x/z as 0 so a decoder sees a definite level."""
    try:
        return int(sig.value)
    except Exception:
        return int(sig.value.binstr.replace("x", "0").replace("z", "0"), 2)


async def start_dut(dut):
    cocotb.start_soon(Clock(dut.clk, 10, units="ns").start())
    dut.ena.value = 1
    dut.ui_in.value = 1 << LOAD_CS        # loader idle, CS high
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 8)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 4)


async def load_program(dut, words):
    """Clock 32-bit words in MSB first through the real loader."""
    def ui(sck, mosi, cs):
        return (sck << LOAD_SCK) | (mosi << LOAD_MOSI) | (cs << LOAD_CS)

    dut.ui_in.value = ui(0, 0, 0)                   # CS low
    await ClockCycles(dut.clk, 4)
    for word in words:
        for b in range(31, -1, -1):
            bit = (word >> b) & 1
            dut.ui_in.value = ui(0, bit, 0)
            await ClockCycles(dut.clk, 2)
            dut.ui_in.value = ui(1, bit, 0)         # rising edge
            await ClockCycles(dut.clk, 2)
    dut.ui_in.value = ui(0, 0, 0)
    await ClockCycles(dut.clk, 4)
    dut.ui_in.value = ui(0, 0, 1)                   # CS high -> run
    await ClockCycles(dut.clk, 2)


async def run_and_capture(dut, cycles, pullups=(), stim=None):
    """Clock the design, feeding uio_in back and recording every pin."""
    cap = Capture(pullups)
    stim = dict(stim or {})
    ui_base = 1 << LOAD_CS
    for _ in range(cycles):
        uio_out = int_val(dut.uio_out)
        uio_oe = int_val(dut.uio_oe)
        uo = int_val(dut.uo_out)

        # bidirectional pins: read back what we drive, else pull-up or stimulus
        uio_in = 0
        for i in range(8):
            if (uio_oe >> i) & 1:
                v = (uio_out >> i) & 1
            elif (16 + i) in pullups:
                v = 1
            else:
                v = stim.get(16 + i, 0)
            uio_in |= v << i
        dut.uio_in.value = uio_in

        ui = ui_base
        for pin, val in stim.items():
            if pin < 8:
                ui = (ui & ~(1 << pin)) | (val << pin)
        dut.ui_in.value = ui

        cap.sample(uo, uio_out, uio_oe, ui)
        await ClockCycles(dut.clk, 1)
    return cap


def load_words(name):
    with open(os.path.join(PROGRAMS, name)) as fh:
        words, _syms, _listing = assemble(fh.read())
    return words


@cocotb.test()
async def test_uart_loopback(dut):
    """UART 8N1 at 115200 baud, transmit and receive as concurrent threads."""
    dut._log.info("assembling uart_loopback.tpe")
    words = load_words("uart_loopback.tpe")
    await start_dut(dut)
    await load_program(dut, words)
    cap = await run_and_capture(dut, 20000)
    wf = cap.waveform()
    frames = V.decode_uart(wf, 16, 87)
    got = [b for _s, b, _ok in frames]
    dut._log.info("decoded %s" % " ".join("0x%02X" % b for b in got))
    assert got[:1] == [0x41], "expected 0x41 first, decoded %r" % (got,)
    assert all(ok for _s, _b, ok in frames), "a stop bit was not high"
    # every edge inside a frame must sit on an exact bit boundary
    for start, _b, _ok in frames:
        for cyc in wf.changes.get(16, ([], []))[0]:
            if start < cyc <= start + 9 * 87:
                assert (cyc - start) % 87 == 0, (
                    "edge at %d is %d cycles off the bit grid"
                    % (cyc, (cyc - start) % 87))


@cocotb.test()
async def test_i2c(dut):
    """I2C at 100 kHz, open drain, with external pull-ups."""
    words = load_words("i2c_master.tpe")
    await start_dut(dut)
    await load_program(dut, words)
    cap = await run_and_capture(dut, 15000, pullups=(17, 18))
    wf = cap.waveform()
    ev = V.decode_i2c(wf, 17, 18)
    vals = [v for _e, v, _a in [x for x in ev if x[0] == "byte"]]
    dut._log.info("i2c bytes %s" % " ".join("0x%02X" % v for v in vals))
    assert ev and ev[0][0] == "start", "no START condition seen"
    assert vals[:2] == [0x50, 0xA3], "expected 0x50 0xA3, got %r" % (vals,)
    rises = wf.edges(17, 1)
    gaps = {rises[i + 1] - rises[i] for i in range(len(rises) - 1)}
    assert gaps == {100}, "SCL period should be exactly 100 cycles, got %r" % (
        sorted(gaps),)


@cocotb.test()
async def test_spi(dut):
    """SPI mode 0 through the shift engine."""
    words = load_words("spi_master.tpe")
    await start_dut(dut)
    await load_program(dut, words)
    cap = await run_and_capture(dut, 3000, stim={3: 1})
    wf = cap.waveform()
    out, _inp = V.decode_spi(wf, 8, 9, 3, 10)
    dut._log.info("spi MOSI %s" % " ".join("0x%02X" % b for b in out))
    assert out[:1] == [0x9F], "expected command 0x9F, got %r" % (out,)
    rises = wf.edges(8, 1)
    gaps = {rises[i + 1] - rises[i] for i in range(len(rises) - 1)}
    assert 10 in gaps, "expected a 10-cycle SCK period, got %r" % (sorted(gaps),)


@cocotb.test()
async def test_concurrent(dut):
    """UART and I2C at once on one pipeline, neither drifting.

    This is the architectural claim: two protocols with unrelated bit periods
    sharing a single pipeline, with every UART edge still on an exact bit
    boundary while the I2C thread competes for issue slots.
    """
    words = load_words("concurrent.tpe")
    await start_dut(dut)
    await load_program(dut, words)
    cap = await run_and_capture(dut, 30000, pullups=(17, 18))
    wf = cap.waveform()
    uart = [b for _s, b, _ok in V.decode_uart(wf, 16, 87)]
    i2c = [v for _e, v, _a in [x for x in V.decode_i2c(wf, 17, 18)
                               if x[0] == "byte"]]
    dut._log.info("uart %s while i2c %s"
                  % (" ".join("0x%02X" % b for b in uart),
                     " ".join("0x%02X" % v for v in i2c)))
    assert uart[:2] == [0x55, 0xAA], "uart decoded %r" % (uart,)
    assert i2c[:2] == [0x50, 0xA3], "i2c decoded %r" % (i2c,)
    checked = 0
    for start, _b, _ok in V.decode_uart(wf, 16, 87):
        for cyc in wf.changes.get(16, ([], []))[0]:
            if start < cyc <= start + 9 * 87:
                checked += 1
                assert (cyc - start) % 87 == 0, (
                    "uart edge at %d drifted by %d cycles while i2c ran"
                    % (cyc, (cyc - start) % 87))
    assert checked > 0, "no in-frame edges were checked"


@cocotb.test()
async def test_jtag(dut):
    """A protocol the chip has no hardware for, decoded from TCK and TMS."""
    words = load_words("jtag_idcode.tpe")
    await start_dut(dut)
    await load_program(dut, words)
    cap = await run_and_capture(dut, 4_000, stim={4: 1})     # TDO held high

    wf = cap.waveform()
    visited, shift_clocks, bits = V.decode_jtag(wf, 8, 9, 4)
    dut._log.info("jtag visited %s, %d Shift-DR clocks", visited, shift_clocks)

    assert visited == ["TLR", "RTI", "SelDR", "CapDR", "ShiftDR", "Exit1DR",
                       "UpdDR", "RTI"], "wrong TAP path: %r" % (visited,)
    assert shift_clocks == 16, "expected 16 Shift-DR clocks, got %d" % shift_clocks
    assert bits == [1] * 16, "TDO was not high on every clock: %r" % (bits,)

    rises = wf.edges(8, 1)
    periods = [b - a for a, b in zip(rises, rises[1:])]
    # a stretched TCK between groups is legal JTAG, a short one is not
    assert min(periods) >= 40, "TCK period too short: %r" % (periods,)
    assert periods.count(40) > len(periods) // 2, "TCK drifted: %r" % (periods,)


@cocotb.test()
async def test_reset_is_clean(dut):
    """Out of reset nothing is driven until a program binds a pin.

    Flip-flops on this process do not come up at zero, so a design that came
    up driving would look like bus traffic to whatever is already attached.
    """
    cocotb.start_soon(Clock(dut.clk, 10, units="ns").start())
    dut.ena.value = 1
    dut.ui_in.value = 1 << LOAD_CS
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    assert int_val(dut.uio_oe) == 0, (
        "uio_oe is 0x%02X in reset; nothing should be driven"
        % int_val(dut.uio_oe))
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 20)
    assert int_val(dut.uio_oe) == 0, (
        "uio_oe is 0x%02X after reset with no program loaded"
        % int_val(dut.uio_oe))
