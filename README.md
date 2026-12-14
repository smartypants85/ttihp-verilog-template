# TPE-1 — Timed Protocol Engine

A reprogrammable protocol emulator ASIC for the Jane Street protocol emulator
competition. Tiny Tapeout, IHP 130nm CMOS5L, 8x4 tiles.

UART, SPI and I2C are **programs**, not blocks. The chip can run protocols it
was never designed for, which is the thing the competition actually asks for.

| | |
| --- | --- |
| Post-synthesis | 14,184 cells, 3,769 flip-flops — about 44% of the nominal 8x4 budget |
| Clock | 10 MHz (the constraint the slow corner closes at; see `docs/verification.md`) |
| Threads | 4, sharing one two-stage pipeline |
| Protocols demonstrated | UART 8N1 115200, SPI mode 0 1 MHz, I2C 100 kHz, UART+I2C concurrently, JTAG 250 kHz |
| Verification | Golden model, independent waveform decoders, gate-level co-simulation, cocotb in CI, bounded formal |

![architecture](docs/architecture.svg)

## The idea: timing is program data, not hardware structure

PIO state machines and PRU cores hit protocol timing by *counting
instructions* — delay slots, NOP padding, busy-wait loops. That couples timing
to code layout, spends instruction slots on waiting, and makes two concurrent
protocols fight each other.

TPE-1 gives every thread a 16-bit **deadline register** `D`. Timed
instructions act at `D` rather than now:

```asm
        AT  #40         ; D = NOW + 40
        DRIVEI P0, 0    ; pin goes low at cycle D
        IN  217         ; D = D + 217
        DRIVE  P0, r1   ; next edge exactly 217 cycles after the last one
```

`IN` accumulates on `D`, never on the current cycle. A thread descheduled for
fifty cycles still places its next edge at the originally intended absolute
cycle, so scheduling delay cannot accumulate into timing error.

A pin action does not happen when its instruction issues. The instruction arms
a per-thread slot and the deadline comparator fires it at exactly `D`. That
distinction is load-bearing: an earlier version waited for `D` and then drove,
which placed the edge at `D` plus however long the thread took to be
re-selected — a 522-cycle bit instead of 521, visible only once a second
thread competed for issue slots.

Three things follow at no extra hardware cost, two of which the FAQ lists as a
plus rather than a requirement:

- **Concurrency.** Threads park instead of spinning, so a 115200-baud UART and
  a 100 kHz I2C bus share one pipeline with unrelated bit periods and neither
  drifts. `programs/concurrent.tpe` does this and the gate-level
  co-simulation confirms every UART edge stays on its exact bit boundary while
  the I2C thread runs.
- **Controller and target roles from one primitive.** A controller drives
  edges at chosen cycles; a target waits on an external edge and timestamps
  it, with `D` set to the edge's own cycle so a reply can be scheduled
  relative to it. Same mechanism, opposite direction.
- **A checkable claim.** "A timed event scheduled for cycle T reaches its pad
  at exactly T, for every program and every thread interleaving" is a formal
  statement, not a test case. `formal/` checks it with SymbiYosys and z3 with
  the instruction stream left unconstrained, which found a bug no simulation
  did. The check is currently *bounded*, not an unbounded proof — see
  `docs/verification.md` for exactly how far it goes.

### The flexibility evidence

`programs/jtag_idcode.tpe` was written **after the RTL froze**. Nothing in the
chip implements JTAG — no TAP block, no state machine — and it reuses the same
pins as the SPI program. The whole 16-state TAP traversal is firmware, and the
decoder that validates it is the only thing in the system that knows what a
TAP is. That is what "reprogrammable to support protocols it wasn't designed
for" should mean.

## What is here

```
src/                 RTL
  tt_um_…_tpe1.v       top level: pin fabric, SPI program loader
  tpe_core.v           4 threads, scheduler, decode, ALU, timed port actions
  tpe_shift.v          shift engine, generates its own clock
  tpe_imem.v           instruction memory (SRAM-macro-ready interface)
tools/
  tpe_isa.py           encoding tables + assembler
  tpe_sim.py           cycle-accurate golden model
  verify.py            UART/SPI/I2C decoders and the model test suite
  netsim/              yosys netlist -> C gate-level simulator
programs/            demo firmware (.tpe)
docs/
  architecture.svg     block diagram
  isa.md               instruction set reference
  verification.md      verification report, and every bug it caught
  info.md              Tiny Tapeout datasheet page
test/                cocotb tests
```

## Running it

```sh
cd tools && python3 -I verify.py                        # model + decoders
cd tools/netsim && ./build.sh && python3 -I cosim.py    # gate-level co-sim
cd test && make                                         # cocotb (needs icarus)
cd formal && ./run.sh                                   # bounded formal (needs z3)
```

The gate-level simulator needs only yosys (`pip install yowasp-yosys`) and a C
compiler — no Verilog simulator. It was built that way out of necessity and
turned out to be where the three hardest bugs were found. See
`docs/verification.md`.

## Pin map

```
ui_in[0]     LOAD_SCK     host program-load clock
ui_in[1]     LOAD_MOSI    host program-load data
ui_in[2]     LOAD_CS      low while loading; the core runs when high
ui_in[3..7]  general-purpose inputs            (TPE pins 3..7)
uo_out[0..7] general-purpose outputs           (TPE pins 8..15)
uio[0..7]    general-purpose bidirectional     (TPE pins 16..23)
```

A program binds ports to TPE pins 3..23; the assembler refuses to bind the
loader pins, so a running program cannot fight the host for them.

**External hardware:** I2C needs pull-ups on `uio[1]` and `uio[2]` (4.7k to
3.3V), on a Pmod — the chip's pins are digital only. Nothing else is required.
If you need tight clock accuracy, drive the clock pin from a dedicated
oscillator; the demo board is only as good as its crystal.

## Loading a program

Hold `LOAD_CS` low, clock 32-bit instruction words in MSB first on the rising
edge of `LOAD_SCK`, release `LOAD_CS`. The core starts at address 0. Tiny
Tapeout powers a deselected design down and it loses all state, so the host
reloads after every reselect — which is why the loader is a first-class part of
the design and is exercised by every test rather than bypassed.

## Status

Synthesises clean and passes gate-level co-simulation against the golden model
on all four programs. **Not yet done:** place and route, timing closure,
precheck, and replacing the behavioural instruction memory with an IHP SRAM
macro. Nothing has run on an FPGA or in silicon.

## AI assistance

Developed in collaboration with Claude (Anthropic) — see the note at the end
of `docs/verification.md` for what that covered.

## Licence

Apache-2.0. See `LICENSE`.
