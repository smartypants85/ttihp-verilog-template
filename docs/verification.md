# Verification: how I know the chip works

You can't fix a chip after it's made, so you have to find the bugs first. This page explains
how Kairos was checked, what the checks found, and what still hasn't been proved. If you hit a
word you don't know, look in the [glossary](glossary.md).

The short version:

- Kairos is checked in five different ways, and each one can catch bugs the others miss.
- All five demo programs work on a simulation of the chip's real logic gates.
- The checks found eight bugs in the hardware design, and all eight are fixed.
- The part that handles deadlines is proved correct with math. The whole chip isn't.
- Nothing has run on a real chip yet.

## The problem

Chip code (RTL) is normally tested with a program called a Verilog simulator. The computer this
design was built on didn't have one. There was no iverilog, no verilator, no way to install
either, and no admin access. The version of yosys it did have (the tool that turns code into
logic gates) had no `sim` command.

Turning the code into gates and hoping it worked wasn't good enough. So the list of gates (the
netlist) gets turned into a C program, and that program acts like the chip.

This turned out to have an advantage. The thing being simulated is the **actual gates after
synthesis**, not the code they came from, so it can catch mistakes made while turning code into
gates. A normal code simulation can't. The competition FAQ recommends this kind of test, which is
called gate-level simulation. The icarus Verilog simulator is used too, in the tests that run on
GitHub.

## What is being verified

![Kairos block diagram: an SPI loader feeding 80x32 instruction memory, four thread contexts through a two-stage fetch/execute pipeline, and deadline comparators arming pending action slots that drive the pin fabric](architecture.svg)

The main claim is that a pin changes at exactly the cycle the program asked for. In the diagram,
stage `X` arms a slot, which means it writes down which pin to change and what to change it to.
Then the hardware makes the change when the clock counter `NOW` reaches the deadline `D`. The
program isn't involved in that last step.

Every check on this page looks at that path from a different side:

- The golden model says what should happen.
- The decoders check what another device would see on the pins.
- Co-simulation checks that it still works when several threads compete for turns.
- The formal proof covers cases nobody thought to test.

## The five layers

| Layer | What it is | What it catches |
| --- | --- | --- |
| Golden model | `tools/tpe_sim.py`, a Python version of the chip that tracks every cycle | This is the right answer, and everything else is compared to it |
| Waveform decoders | `tools/verify.py`, with UART, SPI, I2C and JTAG readers that only look at a recording of the pins | Timing that's wrong in a way a real device would notice |
| Gate-level co-simulation | `tools/netsim/`, the chip's gates turned into C and compared with the golden model | Mistakes from turning code into gates, and anything that only shows up when threads compete |
| cocotb in CI | `test/test.py`, run on GitHub with icarus | Something that used to work breaking; the judges can run these too |
| Formal (SymbiYosys + z3) | `formal/timing.sby`, a proof about the deadline unit where its inputs can be anything after reset | Deadline bugs that the demo programs never trigger |

The decoders are small, but they matter a lot. They know nothing about the program that made a
recording. They work out the bytes from the pins, the way a logic analyser would. If a decoder
reads the byte the program meant to send, the timing is right for that protocol. It proves more
than the program simply running to the end.

Here's an example. Early on, the UART receiver counted the right number of start bits but read
every byte as zero. A test that only checked "did it receive something" would have passed.

### What gets compared, and what doesn't

The golden model and the real gates don't run at the same speed. The golden model finishes one
instruction per cycle. The hardware has a two-stage pipeline (fetch, then carry out), and a thread
can't be in both stages at once, so a thread running alone only gets every other cycle. The two
disagree about *when* each instruction finishes. That's how the design is supposed to work, so it
isn't counted as a bug.

What has to match is what happens on the wires:

- Every byte read from the gates has to match the golden model.
- Every edge inside a message has to land on an exact multiple of the bit length.

The start of a message is allowed to move, because `AT` sets the deadline from the current time,
and the two versions may get there at different times. After that, `IN` only adds to the last
deadline, so every later edge is exact in both. A change to the pipeline can make a message start
earlier or later, but it can't stretch a bit. That's the reason for having the deadline register,
and it's what the co-simulation checks.

## Current state

The first group is the golden model read by the decoders. The second group is the real gates
compared with the golden model.

```
PASS  uart 8N1 loopback, tx and rx threads     0x41 0x5A 0x0D, stop bits ok
PASS  uart edges on exact bit boundaries       17 in-frame edges across 3 frames
PASS  spi mode 0 via the shift engine          MOSI 0x9F, reply 0xCF, 10-cycle clock
PASS  i2c 100 kHz open drain                   START, 0x50 0xA3, STOP, exact 100-cycle SCL
PASS  uart and i2c concurrently                both decode, neither drifts
PASS  jtag: a protocol the chip never knew     legal TAP traversal, 16 Shift-DR clocks, 40-cycle TCK

PASS  uart: gate netlist vs golden model       gate 41 5A 0D == model 41 5A 0D
PASS  spi:  gate netlist vs golden model       gate MOSI 9F FF == model 9F FF
PASS  i2c:  gate netlist vs golden model       gate 50 A3 == model 50 A3
PASS  both: concurrent, gate vs model          16 in-frame edges exact while I2C ran
PASS  jtag: gate netlist vs golden model       gate TAP == model TAP, 16 Shift-DR clocks
```

A chip is built from tiny building blocks called cells. Some of them are flip-flops, which
remember one bit each. After synthesis, Kairos is **14,184 cells, including 3,769 flip-flops**.
The instruction memory (80 x 32 bits) is built from flip-flops too, not from a ready-made SRAM
macro.

The finished layout has **27,448 cells, not counting fill and tap, and 3,729 of them are
flip-flops**. It fills **34.5%** of the 8x4 tile area and uses 1,853,812 µm of wire. That's a lot
more cells than after synthesis, and most of the extra ones are there on purpose to slow signals
down. If a signal changes too soon after a clock tick, the chip can read the wrong value. This is
called a hold problem, and it's worst when the chip is running at its fastest. The fix is to add
delay cells, and 7,150 of the cells are that type (`dlygate4sd3`). The layout passes DRC, LVS,
antenna and the full Tiny Tapeout precheck.

## Can it run a protocol it wasn't designed for?

The FAQ's main question is "can the chip be reprogrammed to support protocols it wasn't designed
for?" `programs/jtag_idcode.tpe` is my answer. It was written **after the architecture and RTL were
frozen**.

JTAG is a protocol for testing and debugging chips. It works by moving through 16 states, and a
chip that supports it normally has a block called a TAP to keep track of them. Kairos has no TAP,
no state machine and no shift counter for JTAG. The program handles all of it, and it uses the same
physical pins as the SPI program.

The JTAG decoder in `tools/verify.py` follows the official IEEE 1149.1 state machine by watching
two wires, TCK and TMS. It's the only thing in the project that knows what a TAP is. It caught a
real bug in the program right away. To read N bits, you send N-1 clocks with TMS low, because the
last bit moves on the same clock that raises TMS and leaves Shift-DR. The first version sent N
clocks and then left, so it moved N+1 bits.

## Formal verification

Testing tries examples. Formal verification uses math to show that something is true for every
possible case, or finds a case where it isn't.

`formal/timing.sby` does this for the deadline unit, using two tools called SymbiYosys and z3. The
deadline unit is `tpe_deadline.v`. It holds the clock counter, the deadline registers and the
pending pin actions. After one cycle of reset, its inputs are **unconstrained**, which means they
can be anything at all. So the result doesn't depend on which program is running.

It proves five things, which are written in `tpe_deadline.v` under `ifdef FORMAL`:

1. **It never fires early.** If the deadline hasn't arrived, the action is still waiting on the
   next cycle.
2. **It never fires late.** When the deadline arrives, the action happens in that cycle, no matter
   how many threads are competing for turns.
3. **The deadline doesn't move.** While an action is waiting, its deadline can't change. Without
   this, the first two wouldn't mean much.
4. **The pin doesn't change.** The action can't switch to a different pin while it's waiting.
5. **It fires exactly when it's waiting and due.** This rules out a broken design that passes the
   first two by never firing at all.

### The bug it found

An earlier version of these checks ran on the whole core, with any possible instruction allowed.
It found a bug that no simulation did: **`SPAWN` always overwrote `pcr`, `dlr` and `tst`** (the
thread's position in the program, its deadline and its state). If you used `SPAWN` on a thread that
was already waiting to change a pin, its deadline moved, and so did an edge that was supposed to be
exact.

None of the demo programs do this, because they only use `SPAWN` on a stopped thread. That's why
only a check that tries every possible program could find it. Now `SPAWN` only works on a stopped
thread, in both the RTL and the golden model.

### A mistake in the setup

The first formal runs assumed the reset signal (`rst_n`) was never active, so reset never happened.
That let the tool start from states the chip can never be in, such as a thread waiting to change a
pin and waiting for an edge at the same time. The failures it reported weren't real bugs. Adding one
cycle of reset fixed it.

### What is proved, and what isn't

The first plan was to prove the whole core. To prove something for all time, the tool uses
k-induction: show it's true at the start, then show it stays true from one step to the next. The core
was too big for that, with 1,195 flip-flops and a new 32-bit instruction that could be anything every
cycle. It was still running after ten minutes with no result. Checking one cycle at a time from reset
got through steps 0, 1 and 2, and step 3 was stopped after 25 minutes.

More computer time wasn't the answer. The deadline logic was moved into its own small module,
`tpe_deadline.v`, which the core uses. On that module, both halves of the proof finish in seconds, so
the five properties hold for any number of cycles.

The proof covers the deadline unit, not the whole core. Properties 3 and 4 count on the core not
changing a deadline or arming a new action while one is still waiting. The core makes sure of that by
parking the thread. That part is checked by simulation and co-simulation, not proved.

## Bugs the checks found

These are here because they show why five kinds of checks were worth it. Three of the last four
never showed up in any test that used only one thread.

**1. Results went to the wrong register.** `SAMPLE`, `EDGE` and `SHIN` store their result in a
register. The assembler wrote the register number in bits 6:4 of the instruction, but the decoder
read bits 9:7, which hold the port. So `SAMPLE P1, r4` wrote to `r1`. The receiver still counted the
right number of start bits, but every byte came out as zero.

- *Caught by:* reading the bytes from the pins instead of trusting the receiver's own count.
- *Fixed by:* making the assembler and the golden model share one table, so they can't disagree
  again.

**2. `SHOUT` and `SHIN` never moved on.** They paused the thread, and when it woke up it ran the same
instruction again, forever.

- *Caught by:* the SPI decoder, which reported 200-odd bytes when only 8 bits should have been sent.

**3. Pins were being driven right after reset.** Flip-flops on this process don't start at zero. The
chip turned its outputs on before any `BIND` had set them up, so it looked like it was sending
messages while the program was still getting ready.

- *Caught by:* the SPI decoder, which only listens when chip-select is low, and it was low before
  `BIND` ran.
- *Fixed by:* treating pins that aren't set up as let go (high-Z), and having `BIND` set a clear
  starting level. A cocotb test now checks that nothing is driven after reset.

**4. Setting up an input turned off an output.** Whether a pin is being driven is tracked per pin. If
two ports used the same wire, setting the second one up as an input stopped the first one from
driving it. The UART loopback program does exactly this.

- *Caught by:* gate-level co-simulation, which saw edges in the wrong places.

**5. Edges landed late by a different amount each time.** An instruction would wait for its deadline
and *then* change the pin. But after the deadline the thread still had to wait for its next turn, and
that depended on what the other threads were doing. One bit came out 522 cycles long instead of 521
(the clock was faster back then), but only when a second thread was running. This broke the main
claim of the whole design.

- *Caught by:* gate-level co-simulation of the program that runs two protocols at once.
- *Fixed by:* having the instruction arm a slot ahead of time, so the hardware changes the pin at
  exactly `D`. An earlier decision to remove the stored deadline from each port to save space was
  wrong, and this bug is what showed it.

**6. Threads stayed parked after finishing an instruction.** The chip decides whether a thread can run
by looking at why it was parked. A thread left in the `PARK_D` state (waiting for its deadline) would
park again as soon as `IN` moved its deadline forward, and it stayed frozen for a whole bit. With one
thread, the freeze was the same every time, so the spacing still measured exactly 521 and every
single-thread test passed. With more threads the delay varied, and the timing visibly drifted.

- *Caught by:* comparing recordings to find the bad stretch, then watching the deadline register
  directly in the gate simulator.

**7. Two kinds of waiting shared one state.** A thread waiting for the shift engine used the same
`PARK_D` state as a thread waiting for a deadline. When the deadline passed, it woke up too soon and
ran `SHOUT` again before the shift engine showed it was `busy`. The same byte was sent twice.

- *Caught by:* counting the shift engine's start signals. There were three, and there should have been
  two.
- *Fixed by:* adding a separate `PARK_S` state.

**8. `SPAWN` could move a running thread's deadline.** The formal check found this one. It's explained
above.

Two of the decoders had bugs too. They were off by one bit, which showed up when a byte came back as
exactly twice what it should have been. Test code can be wrong just like any other code.

## What went wrong when building the layout

The first two tries at a layout failed, and none of the simulations above could have predicted
either one.

### Warnings that count as errors

Before it does anything else, Tiny Tapeout's build runs a tool called verilator that looks for
suspicious code, and it treats every warning as an error. Several signals were never used:

- Two were leftover wires from earlier changes.
- Two were instruction codes that were only handled by a `default:` case.
- Two were parts of the combined pin signals that are unused on purpose, because `uo_out` pins are always outputs
  and `ui_in` pins are always inputs.

None of them changed what the chip did, but they stopped the build at the first step. Tracking them
down also turned up a real problem that hadn't caused trouble yet. A pin number is stored in five bits,
which can count to 31, but there are only 24 pins. `pin_in[ppin]` could look past the end and get an
unknown value instead of 0. All three modules that do this now use a longer copy filled out with
zeros.

### A clock that was too fast, set in a different file

The second try ran for over six hours, until GitHub stopped it. Between two clock ticks, a signal has to
get through a chain of logic. The longest chain in this design has 79 steps. At 130nm that limits the
clock to somewhere between 42 and 84 MHz, depending on how much each cell has to drive. The build was
aiming for a speed the design couldn't reach, and the layout tools kept trying.

The obvious fix was to lower `clock_hz` in `info.yaml`. That did nothing, and there was no error to
explain why. There are two separate settings:

* `clock_hz` in `info.yaml` is only **information**. Tiny Tapeout shows it on the website and uses it to
  set the demo board's clock. The layout tools never read it.
* `CLOCK_PERIOD` in `src/config.json` is **the real time limit**, in nanoseconds. It starts out as `20`,
  which is 50 MHz.

Nothing in the repo connects the two. So while `info.yaml` said 60 MHz and later 25 MHz, every build was
still aiming for 20 ns.

The third try failed too, but it finished in 93 minutes and said what was wrong:

```
Setup violations found in the following corners:
  * nom_slow_1p08V_125C
Hold violations found in the following corners:
  * nom_fast_1p32V_m40C
```

A corner is a set of conditions to test. The chip was too slow in only the slow one (1.08 V and 125 C, so
low voltage and hot). Signals changed too soon in only the fast one (1.32 V and -40 C, so high voltage and
cold). DRC, LVS and antenna all passed, and so did the slew and capacitance limits, so the layout could be
manufactured. It just couldn't run at 50 MHz in every condition. The result is still useful, because it
says the design is close to 50 MHz.

`CLOCK_PERIOD` is now `100` and `clock_hz` is `10000000`. Both mean 10 MHz, so they agree. Each cycle is 5
times longer than before, and the protocols still run at their normal speeds:

- **UART:** 10,000,000 / 115,200 is 86.81, so one bit is 87 cycles (`DIV 87`). That's about 0.2% away from
  115200 baud.
- **I2C:** one bit at 100 kHz is 100 cycles, so a quarter of a bit is exactly 25.
- **SPI:** `HALF 5` makes each bit 10 cycles, which is exactly 1 MHz.

The two safety margins for hold problems (`PL_RESIZER_HOLD_SLACK_MARGIN` and
`GRT_RESIZER_HOLD_SLACK_MARGIN`) were doubled at the same time. The comments in `src/config.json` say to do
that when the fast corner fails, and it costs almost nothing when there's this much spare time.

The competition FAQ says there's no target speed. The right clock is one that passes. This submission is
checked at 10 MHz. The result above says it could go faster, and lowering `CLOCK_PERIOD` is a one-line
change for anyone who wants to find the limit.

### Smaller memory

The instruction memory shrank from 512 instructions to 80 at the same time. 512 x 32 bits took 16,384
flip-flops, and 80 x 32 takes 2,560. The whole design went from over 30,000 cells to 14,184. It also made
the wiring easier, because the 32 wires that write to this kind of memory have to reach every word in it.
Every program here fits in 80 with room to spare. [`sram-integration.md`](sram-integration.md) explains how
to get more.

### A limit on how fast programs can go

Changing the clock also showed a limit that programs have to respect. A thread has to arm each edge before
its deadline, and a thread running alone gets every other cycle. So a loop of N instructions needs roughly
2N cycles for each half of a clock period.

JTAG was first set to 12 cycles per half period, and the program couldn't keep up. One clock period came
out as 19 cycles instead of 24. When edges are late like this, the gaps come out in pairs such as 42 and
then 38, where both should be 40. The timing doesn't keep getting worse, because arming late doesn't move
`D`, so the next edge is back on schedule. Protocols that need to go faster use the shift engine, like
`spi_master.tpe` does.

Fixing this added a new bug. An `AT` was put inside the JTAG clock loop, so every pass set the deadline from
the current time instead of adding to the last one. That's exactly the kind of drift Kairos is built to
avoid. The periods went from 40 to 68-76, and co-simulation caught it on the next run. The `AT` belongs
before the loop, so it only runs once.

## Run the checks yourself

```
cd tools && python3 -I verify.py           # golden model + waveform decoders
cd tools/netsim && ./build.sh && python3 -I cosim.py   # gate-level co-simulation
cd test && make                            # cocotb, needs icarus
cd formal && ./run.sh                      # formal proof, needs SymbiYosys + z3
```

You can also watch signals inside the simulated gates. Give `tools/netsim/gen_csim.py` a list of signal names
and it records them. That's how bugs 6 and 7 were tracked down. Signals keep their original names, such as
`u_shift.busy`, so you can find them.

## What's still missing

- **The chip is only checked at 10 MHz.** It passes the full build and precheck with 100 ns per cycle. The 20 ns
  try only failed in the slow and fast corners, so the real limit is somewhere above 10 MHz. Nobody has found
  it yet.
- **Programs can only be 80 instructions long.** The largest one here is 64. The memory is built from flip-flops,
  and shrinking it from 512 is what let the layout finish. An IHP SRAM macro would allow longer programs, and the
  connections already match what a single-port one needs. See [`sram-integration.md`](sram-integration.md).
- **You can only schedule 32,767 cycles ahead.** That's 3.3 ms at 10 MHz. `NOW` and `D` are 16 bits
  (`TIME_W = 16`) and wrap around like a clock face. A program can ask for a longer `IN`, but it looks like it's
  already in the past and happens immediately. Nothing warns you, so this is the second thing that should get a
  warning flag.
- **Only one thread can shift at a time.** Results from `SHIN` go through one shared slot. The golden model has the
  same rule, so the two agree, but it's a real limit.
- **A thread has to arm a pin change before its deadline.** If it's late, the edge is late. After an `AT`, the
  program has to leave enough time, and `AT #2` isn't enough when another thread is running. A flag that stays on
  after a missed deadline would make this easy to spot, and it's the first thing worth adding.
- **The formal proof covers the deadline unit, not the whole core.** The way the core uses the deadline unit is
  tested, not proved.

## AI assistance

The competition asks how you used AI tools. I developed this design with Claude (Anthropic). Claude wrote the
instruction set (ISA) specification, the golden model, the assembler, the five demo programs, the Verilog RTL, the
tool that turns the gates into a C simulator, and this document. It also diagnosed and fixed the bugs listed above. I
directed and reviewed the work throughout.

Nothing here has run on silicon (a real chip) or on an FPGA (a chip you can rewire to try out a design). The evidence
is gate-level simulation against an independent reference model, plus the formal proof of the deadline unit.
