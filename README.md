# Kairos: Timed Protocol Engine

Kairos is my entry for the [Jane Street / Tiny Tapeout protocol emulator ASIC
competition](https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/).

Chips talk to each other over wires, and each kind of conversation has its own rules
called a **protocol**. Usually a chip has separate hardware built in for every
protocol it knows. Kairos doesn't. You load a small program, and that program tells
it how to talk. If you want a different protocol, you load a different program.

It currently runs UART, SPI, I2C and JTAG, and all four are programs. JTAG is the
best test of the idea, because its program was written after the hardware design was
frozen. There's nothing in the chip that knows what JTAG is.

The quick facts:

- It has four hardware threads, which means it can run four small programs side by
  side.
- It runs at 10 MHz, so its clock ticks 10 million times a second. One tick is
  called a cycle.
- It takes up 8x4 tiles of chip area on IHP's 130nm CMOS5L process.
- The finished layout (GDS) builds, and it passes Tiny Tapeout's checks (precheck).
- Every demo program was run on a simulation of the chip's actual logic gates, and
  the results match a separate reference version.
- The part that controls timing is also proved correct with math.

If you hit a word you don't know, look in the [glossary](docs/glossary.md).

## The idea: put the timing in the program

Protocols depend on timing. If a wire is supposed to change every 87 cycles and it
changes after 90, the other chip can read the wrong thing.

The usual way to get this right is to count instructions. PIO state machines and PRU
cores (two well-known designs for this job) work that way. If you need to wait, you
add instructions that do nothing. That's like timing an egg by counting out loud.
You can't do anything else while you count, and if someone interrupts you, the count
is wrong. Changing the code can also change the timing, and two protocols running at
once have to fight over cycles.

Kairos looks at a clock instead. The chip has a counter called `NOW` that goes up
every cycle. Each thread has a **deadline register** called `D`, which holds the
cycle when its next action should happen. The program sets `D`, and the hardware
changes the pin when `NOW` gets there:

```asm
    AT  #2          ; D = NOW + 2
    DRIVEI P0, 0    ; pin 0 goes low at cycle D, not when this issues
    IN  87          ; D = D + 87
    DRIVE  P0, r1   ; next edge exactly 87 cycles after the last one
```

In words: pull the pin low 2 cycles from now, then change it again exactly 87 cycles
after that. 87 cycles is one bit of UART at 115200 baud.

`IN` adds to the last deadline, not to the current time. If a thread gets paused for
fifty cycles, its next edge (the moment a pin changes) still lands on the cycle it was
supposed to. Small delays can't add up. The exact claim is:

> A timed event scheduled for cycle T is applied to its pad at exactly cycle T,
> for every program and every thread interleaving.

The one condition is that the thread has to schedule the event before cycle T
arrives (see [Limits of v1](#limits-of-v1)).

This gives you three things without any extra hardware:

- **Two protocols at once.** A waiting thread parks, so it doesn't use up any
  instruction slots. A 115200-baud UART and a 100 kHz I2C bus can share the chip
  even though their timings have nothing to do with each other, and neither one
  drifts.
- **It can start a conversation or answer one.** To start one (as the controller), a
  thread picks the cycles when its pins change, using `DRIVE` at `D`. To answer (as
  the target), it waits for the other chip to change a pin, using `EDGE`. That sets
  `D` to the exact cycle the change happened, so the reply is timed from there.
- **The timing can be proved.** Testing only tries the cases you think of. A formal
  proof uses math to cover all of them. `formal/timing.sby` proves the deadline unit
  fires a scheduled action exactly when its deadline arrives. The unit's inputs can
  be anything after reset, so the proof isn't limited to the five programs in this
  repo.

The full list of instructions is in [`docs/isa.md`](docs/isa.md).

## Architecture

![Kairos block diagram: an SPI loader feeding 80x32 instruction memory, four thread contexts through a two-stage fetch/execute pipeline, and deadline comparators arming pending action slots that drive the pin fabric](docs/architecture.svg)

Follow it from the top. A program comes in through the SPI loader and gets stored in
instruction memory. Stage `F` picks a thread and fetches its next instruction. Stage
`X` carries it out.

The deadline unit is the most important part. When a program wants to change a pin,
`X` doesn't change it right away. It *arms* a slot, which means it writes down which
pin to change and what to change it to. The hardware does it when `NOW == D`, so the
edge lands at `D` no matter what the rest of the chip was doing in between. That's
what `formal/timing.sby` proves, and it's why a paused thread can't drift.

## What it runs

| Program | Protocol | What the tests show |
| --- | --- | --- |
| `uart_loopback.tpe` | UART 8N1, 115200 baud | One thread sends and another receives over the same wire; all 17 edges inside the frames land on exact bit boundaries |
| `spi_master.tpe` | SPI mode 0, 1 MHz | Uses the shift engine, a helper that moves whole bytes; sends `0x9F` on MOSI, reads back `0xCF`, 10-cycle clock |
| `i2c_master.tpe` | I2C, 100 kHz | Bit-banged, so the program makes every edge itself; START, `0x50 0xA3`, STOP, exact 100-cycle clock (SCL) on open-drain pins |
| `concurrent.tpe` | UART + I2C together | Both are read back correctly while sharing one pipeline, and neither drifts |
| `jtag_idcode.tpe` | JTAG TAP + DR scan | **Written after the hardware was frozen**, see below |

All five also match the reference version (the golden model) byte for byte when they
run on the simulated gates.

### Can it run a protocol it wasn't designed for?

This is the main question in the competition, and `programs/jtag_idcode.tpe` is my
answer.

JTAG is a protocol for testing and debugging chips. A chip that supports it normally
has a block called a TAP controller, which moves through 16 states. Kairos has no TAP
block, no state machine and no shift counter for JTAG. The program does all of it. It
was written **after the architecture and RTL (the hardware code) were frozen**, and it
uses the same physical pins as the SPI program.

To check it, the decoder in `tools/verify.py` watches the two JTAG wires that matter
(TCK and TMS) and follows the official IEEE 1149.1 state machine. It's the only thing
here that knows what a TAP is. It caught a real bug in the program right away. Reading
N bits takes N-1 clocks with TMS low, because the last bit moves on the same clock that
raises TMS and leaves the Shift-DR state. The first version sent one clock too many.

## Verification

You can't fix a chip after it's made, so it has to be checked first. Kairos is checked
in five different ways. The full write-up is in
[`docs/verification.md`](docs/verification.md).

| Layer | What it is | What it catches |
| --- | --- | --- |
| Golden model | `tools/tpe_sim.py`, a Python version of the chip that tracks every cycle | This is the right answer; everything else is compared to it |
| Waveform decoders | `tools/verify.py`, which reads UART, SPI, I2C and JTAG using only a recording of the pins | Timing a real device would notice is wrong |
| Gate-level co-simulation | `tools/netsim/`, which turns the chip's real gates into a C program and compares it with the golden model | Mistakes made when the code became gates, and bugs that only show up when threads compete |
| cocotb in CI | `test/test.py`, all five demo programs, run automatically on GitHub with the icarus simulator | Something that used to work breaking; you can run these yourself |
| Formal (SymbiYosys + z3) | `formal/timing.sby`, a math proof about the deadline unit where its inputs can be anything after reset | Timing bugs that the demo programs never trigger |

The decoders don't know anything about the programs. They work out the bytes from the
pins, the way a logic analyser would. Early on, the UART receiver counted the right
number of start bits but read every byte as zero. A test that only asked "did it receive
something" would have passed.

The write-up covers eight hardware bugs and what caught each one. Three of the last
four never showed up when only one thread was running. The worst one made a pin change
at `D` plus a delay that depended on what the other threads were doing, which broke the
main claim of the whole design. Only the gate-level check caught it, while running two
protocols at once.

It also covers the two problems that stopped the first layout attempts. The build
treats small code warnings (lint) as errors, and the clock speed it was aiming for was
too fast and was set in a different file from the one that advertises the clock.

## Silicon status

These numbers come from the finished layout. Nothing has been manufactured yet.

| | |
| --- | --- |
| Process | IHP SG13 CMOS5L, 130nm |
| Area | 8x4 tiles (~1.0 mm²) |
| Clock | 10 MHz (`CLOCK_PERIOD` is 100 ns, which is the time limit the build checks every signal against) |
| Utilisation (how much of the area is filled) | 34.5% |
| Cells (tiny building blocks) after layout | 27,448 excluding fill and tap, of which 3,729 are flip-flops (each stores one bit) |
| Cells after synthesis | 14,184 |
| Total wire length | 1,853,812 µm |
| Precheck (Tiny Tapeout's checks) | DRC, LVS, antenna, pin, boundary, layer, cell-name, analog-pin and Verilog syntax all pass |
| Gate-level tests | All five programs pass against the golden model |

The chip should be able to run faster than 10 MHz. An earlier build aimed for 20 ns per
cycle (50 MHz). It only missed in the two worst cases: some signals arrived too late
when the chip was simulated hot with low voltage, and some changed too soon when it was
cold with high voltage. That means it was close. I haven't found the real limit yet. If
you want to look for it, `CLOCK_PERIOD` in `src/config.json` is a one-line change.

## What's in each folder

```
src/        RTL — top level, core, deadline unit, shift engine, instruction memory
programs/   Demo programs, one per protocol
tools/      Assembler (tpe_isa.py), golden model (tpe_sim.py),
            demo board loader (load_board.py, not tested on hardware),
            protocol decoders (verify.py), gate-level co-simulator (netsim/)
test/       cocotb test bench, runs in CI
formal/     SymbiYosys proof of the deadline mechanism
docs/       ISA reference, architecture, verification write-up, SRAM integration,
            guide to writing your own program, glossary
```

## Running it

```sh
cd tools && python3 -I verify.py                       # golden model + waveform decoders
cd tools/netsim && ./build.sh && python3 -I cosim.py   # gate-level co-simulation
cd test && make                                        # cocotb, needs icarus
cd formal && ./run.sh                                  # SymbiYosys + z3
```

These four commands run the checks. The first one only needs Python, so start there.

To write a program of your own, follow [`docs/try-your-own.md`](docs/try-your-own.md). It goes from
copying a demo program to loading it onto a demo board.

To load a program into the chip itself, you send it over SPI on three input pins:

1. Hold `LOAD_CS` (`ui[2]`) low. This tells the chip a program is coming.
2. Send each 32-bit instruction on `LOAD_MOSI` (`ui[1]`), biggest bit first. The chip
   reads one bit each time `LOAD_SCK` (`ui[0]`) goes from low to high.
3. Let `LOAD_CS` go high. The program starts from its first instruction, at address 0.

Many designs share one Tiny Tapeout chip, and yours is powered off when it isn't
selected. It forgets its program, so you have to reload it every time you select it
again. The RP2350 on the demo board (a small computer next to the chip) is meant to do
this.

I2C needs two extra resistors called pull-ups, on `uio[1]` (SCL) and `uio[2]` (SDA).
I2C chips only ever pull a wire low or let go of it, and the resistor is what brings it
back up. The usual choice at 100 kHz is 4.7k connected to 3.3V. You don't need anything
else.

## Limits of v1

- **A program can only be 80 instructions long.** The largest one here is 64. The
  memory (`tpe_imem`, 80 x 32 bits) is built from flip-flops, which take up a lot of
  space. Using a ready-made memory block (an SRAM macro) would allow much longer
  programs. The connections already match what a single-port one needs.
  [`docs/sram-integration.md`](docs/sram-integration.md) explains the swap.
- **You can only schedule 32,767 cycles ahead.** That's 3.3 ms at 10 MHz. `NOW` and `D`
  are 16-bit numbers that wrap around like a clock face, so a deadline further away than
  that looks like it's in the past. A program *can* still ask for one, because an
  instruction holds any 16-bit number. The action will just happen immediately.
- **Only one thread can use the shift engine at a time.** There's one shared result
  slot. The golden model has the same rule, so the two agree, but it's still a real
  limit.
- **A thread has to set up a pin change before its deadline.** If it's late, the edge is
  late. A thread running alone only gets every other cycle, so a loop of N instructions
  needs roughly 2N cycles per half period. One late edge doesn't push the later ones
  back (you see a 42-cycle gap and then a 38-cycle gap where both should be 40), but
  right now nothing tells you it happened. A flag that stays on after a missed deadline
  would fix that, and it's the first thing I'd add.
- **The proof covers the deadline unit, not the whole chip.** On the whole core, the
  method that proves things for all time (k-induction) never finished, and checking
  cycle by cycle from reset only got a few cycles deep. The deadline unit was split into
  its own module so it could be proved by itself.

## Please Read
- To the workers at Jane Street Hardware, please give me a shirt. I would really appreciate it 🙏🙏

## AI assistance

The competition asks how you used AI tools. I developed this design with Claude
(Anthropic). Claude wrote the instruction set (ISA) specification, the golden model, the
assembler, the demo board loader, the demo programs, the Verilog RTL, the tool that turns the gates into a C
simulator, and the documentation, including this README. It also diagnosed and fixed the
bugs listed in `docs/verification.md`. I directed and reviewed the work throughout.

Nothing here has run on silicon (a real chip) or on an FPGA (a chip you can rewire to
try out a design). The evidence is gate-level simulation against an independent
reference model, plus the formal proof of the timing mechanism.

## License

Apache 2.0, see [`LICENSE`](LICENSE).
