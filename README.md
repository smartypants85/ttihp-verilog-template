# Kairos: Timed Protocol Engine

Kairos is my entry for the [Jane Street / Tiny Tapeout protocol emulator ASIC
competition](https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/).
It's a small chip you can reprogram to speak different protocols. It has four
hardware threads, runs at 10 MHz, and takes up 8x4 tiles on IHP 130nm CMOS5L.

UART, SPI and I2C are all programs you load, and none of them are built into the
hardware. JTAG is a program too. It was written after the RTL was frozen, and the
chip has no TAP controller.

GDS and precheck pass. In gate-level simulation, every demo program matches a
separate golden model. The timing of the deadline unit is formally proved, on top
of being tested.

## The idea: put the timing in the program

PIO state machines and PRU cores hit protocol timing by counting instructions,
with delay slots, NOP padding and busy-wait loops. That ties the timing to how the
code is laid out and wastes instructions on waiting. It also makes two protocols
running at once fight each other for cycles.

Kairos gives each thread a **deadline register** called `D`. Timed instructions
happen at `D` instead of right now:

```asm
    AT  #2          ; D = NOW + 2
    DRIVEI P0, 0    ; pin 0 goes low at cycle D, not when this issues
    IN  87          ; D = D + 87
    DRIVE  P0, r1   ; next edge exactly 87 cycles after the last one
```

`IN` adds to `D`, never to `NOW`. If a thread gets paused for fifty cycles, its
next edge still lands on the cycle it was supposed to, so bit periods can't drift
and errors can't add up. The exact claim is:

> A timed event scheduled for cycle T is applied to its pad at exactly cycle T,
> for every program and every thread interleaving.

The one condition is that the thread has to schedule the event before cycle T
arrives (see [Limits of v1](#limits-of-v1)).

This gives you three things without any extra hardware:

- **Two protocols at once.** Threads park instead of spinning, so a 115200-baud
  UART and a 100 kHz I2C bus can share one pipeline. Their bit periods have
  nothing to do with each other, and neither one drifts.
- **Controller and target use the same mechanism.** A controller drives edges at
  cycles it picks (`DRIVE` at `D`). A target waits for an outside edge and
  timestamps it. `EDGE` sets `D` to the cycle the edge happened, so the reply is
  scheduled from there.
- **The timing can be proved.** `formal/timing.sby` proves the deadline unit fires
  a scheduled action exactly when its deadline arrives. The unit's inputs are left
  unconstrained after reset, so the proof isn't limited to the five programs in
  this repo.

The full instruction set is in [`docs/isa.md`](docs/isa.md).

## Architecture

![Kairos block diagram: an SPI loader feeding 80x32 instruction memory, four thread contexts through a two-stage fetch/execute pipeline, and deadline comparators arming pending action slots that drive the pin fabric](docs/architecture.svg)

Look at the deadline unit first. The execute stage (`X`) only *arms* a pending
action slot. The hardware fires it when `NOW == D`, so the edge lands at `D` no
matter what the pipeline was doing in between. That's what `formal/timing.sby`
proves, and it's why a paused thread can't drift.

## What it runs

| Program | Protocol | What the tests show |
| --- | --- | --- |
| `uart_loopback.tpe` | UART 8N1, 115200 baud | TX and RX run as two threads over one wire; 17 in-frame edges on exact bit boundaries |
| `spi_master.tpe` | SPI mode 0, 1 MHz | Uses the shift engine; MOSI `0x9F`, reply byte `0xCF`, 10-cycle clock |
| `i2c_master.tpe` | I2C, 100 kHz | Bit-banged open drain; START, `0x50 0xA3`, STOP, exact 100-cycle SCL |
| `concurrent.tpe` | UART + I2C together | Both decode from one pipeline, neither drifts |
| `jtag_idcode.tpe` | JTAG TAP + DR scan | **Written after the RTL froze**, see below |

All five also match the golden model byte for byte in gate-level co-simulation.

### Can it run a protocol it wasn't designed for?

This is the main question in the competition, and `programs/jtag_idcode.tpe` is my
answer.

It was written **after the architecture and RTL were frozen**. Nothing in the chip
implements JTAG. There's no TAP block, state machine or shift counter for it. The
program walks the TAP states itself, and it uses the same physical pins as the SPI
program.

The decoder in `tools/verify.py` replays the IEEE 1149.1 state machine from the TCK
and TMS waveforms, so it's the only thing here that knows what a TAP is. It caught
a real firmware bug right away. A DR scan of N bits takes N-1 clocks with TMS low,
because the Nth bit shifts on the clock that raises TMS and leaves Shift-DR.

## Verification

There are five layers. The full write-up is in
[`docs/verification.md`](docs/verification.md).

| Layer | What it is | What it catches |
| --- | --- | --- |
| Golden model | `tools/tpe_sim.py`, cycle-accurate Python simulator of the ISA | This is the spec; everything else is checked against it |
| Waveform decoders | `tools/verify.py`, with UART, SPI, I2C and JTAG decoders that only read pin traces | Timing a real device would notice is wrong |
| Gate-level co-simulation | `tools/netsim/`, the yosys netlist compiled to C and run against the model | Synthesis bugs, and anything that only shows up when threads compete |
| cocotb in CI | `test/test.py` on icarus | Regressions, and you can run these yourself |
| Formal (SymbiYosys + z3) | `formal/timing.sby`, run on the deadline unit with its inputs unconstrained after reset | Timing bugs that the demo programs never trigger |

The decoders don't know anything about the programs that made a waveform. They
recover bytes the way a logic analyser would. Early on, the UART receiver counted
start bits correctly but decoded every byte as zero. A test that only asked "did it
receive something" would have passed.

The write-up covers eight RTL bugs and what caught each one. Three of the last four
didn't show up in any single-threaded test. One of them made an edge land at `D`
plus a delay that depended on what the other threads were doing, which broke the
main claim of the whole design. Only gate-level co-simulation of the concurrent
program caught it.

It also covers the two problems that stopped the first layout attempts. Lint
warnings were treated as hard errors, and the clock constraint was impossible to
meet and was set in a different file from the one that advertises the clock.

## Silicon status

| | |
| --- | --- |
| Process | IHP SG13 CMOS5L, 130nm |
| Area | 8x4 tiles (~1.0 mm²) |
| Clock | 10 MHz (`CLOCK_PERIOD` is 100 ns, which is the constraint the flow signs off against) |
| Utilisation | 34.5% |
| Cells after layout | 27,448 excluding fill and tap, of which 3,729 flip-flops |
| Cells after synthesis | 14,184 |
| Wire length | 1,853,812 µm |
| Precheck | DRC, LVS, antenna, pin, boundary, layer, cell-name, analog-pin and Verilog syntax all pass |
| Gate-level tests | All five programs pass against the golden model |

The chip should be able to run faster than 10 MHz. With a 20 ns constraint it
missed setup only in the slow corner and hold only in the fast corner, which means
it was close to making it. I haven't found the real limit yet. If you want to look
for it, `CLOCK_PERIOD` in `src/config.json` is a one-line change.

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

To load a program, you send it over SPI on the dedicated inputs:

1. Hold `LOAD_CS` (`ui[2]`) low.
2. Clock in 32-bit instruction words, MSB first, on the rising edge of `LOAD_SCK`
   (`ui[0]`), with data on `LOAD_MOSI` (`ui[1]`).
3. Release `LOAD_CS`. The core starts at address 0.

Tiny Tapeout powers a design down when it's deselected, so you have to reload the
program every time you select it again. The RP2350 on the demo board is meant to do
this.

I2C needs external pull-ups on `uio[1]` (SCL) and `uio[2]` (SDA) because the pins
are digital only. 4.7k to 3.3V is the usual choice at 100 kHz. You don't need
anything else.

## Limits of v1

- **80 instructions of program memory.** `tpe_imem` is 80 x 32 and is still made of
  behavioural flip-flops, not an SRAM macro. The largest program here is 64
  instructions. [`docs/sram-integration.md`](docs/sram-integration.md) explains how
  to grow it. The interface already matches what a single-port macro gives you.
- **16-bit timebase.** `NOW` and `D` are 16 bits and the comparator uses a wrapping
  difference, so you can schedule a deadline at most 32,767 cycles ahead, which is
  3.3 ms at 10 MHz. Immediates are a full 16 bits, so firmware *can* write an `IN`
  that goes past that. It will look like it's in the past and fire immediately.
- **One shared shift latch.** Two threads can't have shift operations running at the
  same time. The golden model has the same restriction, so the two agree, but it's
  still a real limit.
- **A thread has to arm a pin action before its deadline.** If it's late, the edge is
  late. A thread running alone only issues every other cycle, so a loop of N
  instructions needs roughly 2N cycles per half period. The deadline chain corrects
  itself instead of drifting (errors show up as 42/38 pairs and don't build up), but
  right now nothing tells you it happened. A sticky missed-deadline flag would fix
  that, and it's the first thing I'd add.
- **The formal proof covers the deadline unit, not the whole core.** On the whole
  core, k-induction doesn't converge, and bounded checking from reset only got a few
  cycles deep. The deadline unit was split into its own module so its properties
  could be proved.

## Please Read
- To the workers at Jane Street Hardware, please give me a shirt. I would really appreciate it 🙏🙏

## AI assistance

The competition asks how you used AI tools. I developed this design with Claude
(Anthropic). Claude wrote the ISA specification, the golden model, the assembler,
the demo programs, the Verilog RTL, the netlist-to-C gate simulator and the
documentation, including this README. It also diagnosed and fixed the bugs listed in
`docs/verification.md`. I directed and reviewed the work throughout.

Nothing here has run on silicon or on an FPGA. The evidence is gate-level simulation
against an independent reference model, plus the formal proof of the timing
mechanism.

## License

Apache 2.0, see [`LICENSE`](LICENSE).
