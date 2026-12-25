# Kairos — Timed Protocol Engine

A reprogrammable protocol emulator for the [Jane Street / Tiny Tapeout protocol
emulator ASIC competition](https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/).
IHP 130nm CMOS5L, 8x4 tiles, four hardware threads, 10 MHz.

UART, SPI and I2C are **programs, not blocks**. So is JTAG — which was written
after the RTL was frozen, on a chip that contains no TAP controller.

GDS and precheck pass. Gate-level simulation of every demo program matches an
independent golden model. The central timing property is proved with formal,
not sampled with tests.

---

## The idea: timing is program data, not hardware structure

PIO state machines and PRU cores hit protocol timing by *counting
instructions* — delay slots, NOP padding, busy-wait loops. That couples timing
to code layout, spends instruction slots on waiting, and makes two concurrent
protocols fight each other for cycles.

Kairos gives each thread a **deadline register** `D`. Timed instructions act at
`D` rather than now:

```asm
    AT  #2          ; D = NOW + 2
    DRIVEI P0, 0    ; pin 0 goes low at cycle D, not when this issues
    IN  87          ; D = D + 87
    DRIVE  P0, r1   ; next edge exactly 87 cycles after the last one
```

`IN` accumulates on `D`, never on `NOW`. A thread descheduled for fifty cycles
still places its next edge at the originally intended absolute cycle, so bit
periods cannot drift and error cannot accumulate. Stated precisely:

> A timed event scheduled for cycle T is applied to its pad at exactly cycle T,
> for every program and every thread interleaving.

Three things follow at no extra hardware cost:

- **Concurrency.** Threads park instead of spinning, so a 115200-baud UART and
  a 100 kHz I2C bus share one pipeline with unrelated bit periods and neither
  drifts.
- **Controller and target from one primitive.** A controller drives edges at
  chosen cycles (`DRIVE` at `D`); a target waits on an external edge and
  timestamps it (`EDGE` sets `D` to the edge's own cycle, so the reply is
  scheduled relative to it). Same mechanism, opposite direction.
- **A provable property rather than a test case.** The claim above is a formal
  statement, and `formal/timing.sby` proves it with `imem_data` left
  unconstrained — so it holds for *every possible instruction stream*, not the
  five programs that ship here.

Full instruction set: [`docs/isa.md`](docs/isa.md).

## Architecture

![Kairos block diagram: an SPI loader feeding 80x32 instruction memory, four thread contexts through a two-stage fetch/execute pipeline, and deadline comparators arming pending action slots that drive the pin fabric](docs/architecture.svg)

The deadline unit is the part worth looking at. `X` only *arms* a pending
action slot; the hardware fires it when `NOW == D`, so the edge lands at `D`
whatever the pipeline was doing in between. That separation is what
`formal/timing.sby` proves, and it is why a descheduled thread cannot drift.

## What it demonstrates

| Program | Protocol | Evidence |
| --- | --- | --- |
| `uart_loopback.tpe` | UART 8N1, 115200 baud | TX and RX as concurrent threads over one wire; 17 in-frame edges on exact bit boundaries |
| `spi_master.tpe` | SPI mode 0, 1 MHz | Through the shift engine; MOSI `0x9F`, reply byte `0xCF`, 10-cycle clock |
| `i2c_master.tpe` | I2C, 100 kHz | Bit-banged open drain; START, `0x50 0xA3`, STOP, exact 100-cycle SCL |
| `concurrent.tpe` | UART + I2C together | Both decode from one pipeline, neither drifts |
| `jtag_idcode.tpe` | JTAG TAP + DR scan | **Written after the RTL froze** — see below |

Every one of these also passes gate-level co-simulation against the golden
model, byte for byte.

### The flexibility evidence

The competition's primary question is whether the chip can be reprogrammed for
protocols it was not designed for. `programs/jtag_idcode.tpe` is the answer.

It was written **after the architecture and RTL were frozen**. Nothing in the
chip implements JTAG: no TAP block, no state machine, no shift counter for it.
The entire 16-state TAP traversal is firmware, and it reuses the same physical
pins as the SPI program — same silicon, same wires, different protocol.

The decoder in `tools/verify.py` replays the IEEE 1149.1 state machine from the
TCK and TMS waveforms, so it is the only thing in the system that knows what a
TAP is. It immediately caught a real firmware bug: a DR scan of N bits takes
N-1 clocks with TMS low, because the Nth bit shifts on the clock that raises
TMS and leaves Shift-DR.

## Verification

Five layers, described in full in [`docs/verification.md`](docs/verification.md).

| Layer | What it is | What it catches |
| --- | --- | --- |
| Golden model | `tools/tpe_sim.py`, cycle-accurate Python simulator of the ISA | The specification itself; everything else is checked against it |
| Waveform decoders | `tools/verify.py` — UART, SPI, I2C, JTAG decoders reading only pin traces | Timing wrong in a way a real device would notice |
| Gate-level co-simulation | `tools/netsim/` — yosys netlist compiled to C, run against the model | Synthesis bugs, and anything that only appears under thread contention |
| cocotb in CI | `test/test.py` on icarus | Regressions, and tests judges can run themselves |
| Formal (SymbiYosys + z3) | `formal/timing.sby`, `imem_data` unconstrained | The timing property across *arbitrary* instruction streams |

The decoders matter more than their size suggests: they know nothing about the
programs that produced a waveform and recover bytes the way a logic analyser
would. Early on, the UART receiver counted start bits correctly and decoded
every byte as zero — a test that only asked "did it receive something" would
have passed.

Eight RTL bugs are written up with the method that caught each one, along with
the two flow failures that stopped the first layout attempts: lint treated as a
hard error, and an unachievable clock constraint set in a different file from
the one that advertises it. Three of the last four RTL bugs were invisible to
every single-threaded test;
one of them — an edge landing at `D` plus a contention-dependent latency —
broke the architecture's central claim and was caught only by gate-level
co-simulation of the concurrent program.

## Silicon status

| | |
| --- | --- |
| Process | IHP SG13 CMOS5L, 130nm |
| Area | 8x4 tiles (~1.0 mm²) |
| Clock | 10 MHz (`CLOCK_PERIOD` 100 ns — the constraint the flow signs off against) |
| Utilisation | 34.5% |
| Cells after layout | 27,448 excluding fill and tap, of which 3,729 flip-flops |
| Cells after synthesis | 14,184 |
| Wire length | 1,853,812 µm |
| Precheck | DRC, LVS, antenna, pin, boundary, layer, cell-name, analog-pin, Verilog syntax — all pass |
| Gate-level tests | All five programs pass against the golden model |

There is real headroom above 10 MHz: at a 20 ns constraint the design missed
setup only in the slow corner and hold only in the fast corner, which is the
signature of a design sitting just the wrong side of its constraint rather than
one far from it. `src/config.json`'s `CLOCK_PERIOD` is a one-line experiment for
anyone who wants to find where it actually lands.

## Repository layout

```
src/        RTL — top level, core, deadline unit, shift engine, instruction memory
programs/   Demo programs, one per protocol
tools/      Assembler (tpe_isa.py), golden model (tpe_sim.py),
            protocol decoders (verify.py), gate-level co-simulator (netsim/)
test/       cocotb test bench, runs in CI
formal/     SymbiYosys proof of the deadline mechanism
docs/       ISA reference, architecture, verification write-up, SRAM integration
```

## Running it

```sh
cd tools && python3 -I verify.py                       # golden model + waveform decoders
cd tools/netsim && ./build.sh && python3 -I cosim.py   # gate-level co-simulation
cd test && make                                        # cocotb, needs icarus
cd formal && ./run.sh                                  # SymbiYosys + z3
```

Programs are loaded over a simple SPI target on the dedicated inputs: hold
`LOAD_CS` (`ui[2]`) low, clock 32-bit instruction words in MSB first on the
rising edge of `LOAD_SCK` (`ui[0]`) with data on `LOAD_MOSI` (`ui[1]`), then
release `LOAD_CS` and the core starts at address 0. Tiny Tapeout powers a
deselected design down, so the host reloads after every reselect; the RP2350 on
the demo board is the intended host.

I2C needs external pull-ups on `uio[1]` (SCL) and `uio[2]` (SDA) — the pins are
digital only. 4.7k to 3.3V is the usual choice at 100 kHz. Nothing else is
required.

## Limits of v1

Stated plainly, because a limit that is owned is cheaper than one discovered:

- **80 instructions of program memory.** `tpe_imem` is 80 x 32 and still
  behavioural flip-flops, not an SRAM macro. The largest program here is 64
  instructions. [`docs/sram-integration.md`](docs/sram-integration.md) covers
  growing past it; the interface is already the one a single-port macro gives.
- **16-bit timebase.** `NOW` and `D` are 16 bits and the comparator uses a
  wrapping difference, so a deadline may be scheduled at most 32,767 cycles
  ahead — 3.3 ms at 10 MHz. Immediates are a full 16 bits, so firmware *can*
  write an `IN` beyond that horizon; it will appear to be in the past and fire
  immediately.
- **One shared shift latch.** Two threads cannot have shift operations in
  flight simultaneously. The golden model enforces the same restriction, so
  they agree, but it is a real limitation.
- **A thread must arm a pin action before its deadline.** If it is late, the
  edge is late, and a lone runnable thread issues only every other cycle — so a
  loop of N instructions needs roughly 2N cycles per half period. The deadline
  chain self-corrects rather than drifting (errors appear as 42/38 pairs, not
  accumulating skew), but a sticky missed-deadline flag would make this a
  diagnosable error instead of a silent one, and is the first thing worth
  adding.
- **Formal is bounded, not unbounded.** BMC from reset at shallow depth;
  k-induction does not converge on the whole core. The deadline unit was
  factored into its own module precisely so its properties close.

## AI assistance

The competition asks entrants to describe how they used AI tools. This design
was developed in collaboration with Claude (Anthropic), which wrote the ISA
specification, the golden model, the assembler, the demo programs, the Verilog
RTL, the netlist-to-C gate simulator, and the documentation, and which
diagnosed and fixed the bugs recorded in `docs/verification.md`. The work was
directed and reviewed by the author throughout. Nothing here has run on silicon
or on an FPGA; the evidence is gate-level simulation against an independent
reference model, plus formal proof of the timing mechanism.

## License

Apache 2.0 — see [`LICENSE`](LICENSE).
