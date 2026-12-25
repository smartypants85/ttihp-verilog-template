# Verification

## The problem

No Verilog simulator could be installed in the environment this design was
built in: no iverilog, no verilator, no package for either, no root on the
machine, and the available yosys build has no `sim` command. Shipping RTL that
had only ever been *synthesised* was not acceptable, so the netlist is compiled
to C and simulated directly.

That turned out to be a better position than it sounds. The thing being
simulated is the **post-synthesis gate netlist**, not the RTL, so every result
below is a gate-level simulation — which the competition FAQ recommends, and
which catches synthesis and tool errors that RTL simulation cannot.

## What is being verified

![Kairos block diagram: an SPI loader feeding 80x32 instruction memory, four thread contexts through a two-stage fetch/execute pipeline, and deadline comparators arming pending action slots that drive the pin fabric](architecture.svg)

One path in that diagram carries the architecture's central claim: a timed
instruction in `X` arms a pending action slot, and hardware — not the
pipeline — fires it when `NOW == D`. Every layer below exists to check that
path. The golden model defines what it should do, the decoders check the
waveform a real device would see, co-simulation checks it under thread
contention, and formal checks it for instruction streams nobody wrote.

## The four layers

| Layer | What it is | What it catches |
| --- | --- | --- |
| Golden model | `tools/tpe_sim.py`, a cycle-accurate Python simulator of the ISA | The specification itself. Everything else is checked against it |
| Waveform decoders | `tools/verify.py` — UART, SPI and I2C decoders that read only pin traces | Timing that is wrong in a way a real device would notice |
| Gate-level co-simulation | `tools/netsim/` — yosys netlist compiled to C, run against the model | Synthesis bugs, and anything that only appears under thread contention |
| cocotb in CI | `test/test.py`, runs on icarus | Regressions, and tests the judges can run themselves |
| Formal (SymbiYosys + z3) | `formal/timing.sby`, with `imem_data` unconstrained | The timing property across *arbitrary* instruction streams, not just the shipped programs |

The decoders matter more than their size suggests. They know nothing about the
programs that produced a waveform; they recover bytes the way a logic analyser
would. A byte that decodes to what the program meant to send is evidence the
timing is protocol-correct, not merely that the program ran. Early on, the UART
receiver thread was counting start bits correctly and decoding every byte as
zero — a test that only checked "did it receive something" would have passed.

### What is compared, and what deliberately is not

The golden model issues one instruction per cycle. The hardware has a
two-stage pipeline and masks a thread still in execute, so a lone runnable
thread issues every other cycle. The two therefore disagree about *when* a
given instruction retires, and that is the architecture working as designed,
not a defect.

What must agree is the protocol on the wire:

- every byte decoded from the gate netlist matches the model's
- every edge inside a frame sits on an exact multiple of the bit period

`AT` resyncs relative to NOW, so a frame may *start* at a different absolute
cycle under the two models. `IN` accumulates on `D`, so every edge after that
start is exact under both. A pipeline change can move a frame start. It can
never stretch a bit. That asymmetry is the whole point of the deadline
register, and it is what the co-simulation checks.

## Current state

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

Post-synthesis: **14,184 cells, 3,769 flip-flops**, with instruction memory as
80 x 32 behavioural flip-flops, not an SRAM macro.

After place and route the hardened design is **27,448 cells excluding fill and
tap, of which 3,729 are flip-flops**, at **34.5% utilisation** of the 8x4 tile
area and 1,853,812 um of wire. Most of the gap between the two counts is hold
repair: 7,150 of the placed cells are `dlygate4sd3` delay cells, which is what
fixing fast-corner hold costs once setup has this much slack. DRC, LVS,
antenna and the full Tiny Tapeout precheck all pass.

## The flexibility evidence

`programs/jtag_idcode.tpe` is the answer to the FAQ's primary question, "can
the chip be reprogrammed to support protocols it wasn't designed for?" It was
written **after the architecture and RTL were frozen**. Nothing in the chip
implements JTAG: there is no TAP block, no state machine, no shift counter for
it. The entire 16-state TAP traversal is firmware, and it reuses the same
physical pins as the SPI program — same silicon, same wires, different
protocol.

The decoder in `tools/verify.py` replays the IEEE 1149.1 state machine from
the TCK and TMS waveforms, so it is the only thing in the system that knows
what a TAP is. It immediately caught a real firmware bug: a DR scan of N bits
takes N-1 clocks with TMS low, because the Nth bit shifts on the clock that
raises TMS and leaves Shift-DR. The first version clocked N times and shifted
N+1 bits.

## Formal verification

`formal/timing.sby` checks the deadline mechanism with SymbiYosys and z3.
`imem_data` is left **unconstrained**, so results hold for every possible
instruction stream rather than the five programs that ship here — that is the
quantifier the architecture's central claim needs.

Four properties, in `tpe_core.v` under `ifdef FORMAL`:

1. **No early fire.** A pin action whose deadline has not arrived is still
   pending next cycle.
2. **No late fire.** Once the deadline arrives, the action is consumed in that
   cycle, however many threads are competing for issue slots.
3. **Deadline stability.** While an action is pending, its deadline cannot
   move. Without this, 1 and 2 would be vacuous.
4. **Target stability.** Nor can the pin it targets.

This found a bug that no simulation did: **`SPAWN` wrote `pcr`, `dlr` and
`tst` unconditionally**, so spawning a thread that already had a pin action
armed retargeted that thread's deadline and moved an edge that was supposed to
be exact. No shipped program does this — every `SPAWN` here targets a halted
thread — which is exactly why only a check over arbitrary instruction streams
found it. `SPAWN` now takes effect only on a halted thread, in both the RTL
and the golden model.

It also taught a lesson about formal setup worth recording. The first runs
assumed `rst_n` high forever, which means reset never happens, which let the
solver start from arbitrary unreachable states — a pending pin action on a
thread simultaneously parked on an edge, which no program can produce. Those
counterexamples were artefacts of the harness, not bugs in the design.
Modelling one cycle of reset fixed it.

**Honest status, precisely.** k-induction does not converge on the full core
(1,195 flip-flops plus a free 32-bit input every cycle): a `mode prove` run was
still working after ten minutes with no result. Bounded model checking from
reset clears steps 0, 1 and 2; step 3 was still unresolved in z3 after 25
minutes and was abandoned.

So the formal layer today is: **a harness that explores arbitrary instruction
streams and found a real bug** (the `SPAWN` defect above), plus a shallow
bounded check that the four properties hold for the first three cycles out of
reset. That is genuinely useful and genuinely limited, and it should not be
described as a proof of the timing property.

The fix is structural rather than more compute. The properties concern the
pending-action mechanism — `pend`, `dlr`, `ppin` and one comparator per thread
— which is a few dozen flip-flops. Factoring that into its own module, with the
core instantiating it, would shrink the state space enough for unbounded
k-induction to close in seconds. That is the right next step and the reason the
mechanism is already written as a self-contained set of registers rather than
being scattered through the execute stage.

## What the layers actually caught

Listed because the bugs are the argument for the method. Three of the last
four were invisible to every single-threaded test.

**1. Port-format destination register decoded from the wrong bits.** The
assembler placed the destination register of `SAMPLE`, `EDGE` and `SHIN` in
bits 6:4; the decoder read bits 9:7, which hold the port. `SAMPLE P1, r4` wrote
to `r1`. The receiver thread still counted the right number of start bits and
decoded every byte as zero. *Caught by:* decoding the waveform independently
rather than trusting the receiver's own byte count. *Fixed by:* giving the
assembler and the model one shared decode table so they cannot diverge again.

**2. `SHOUT` and `SHIN` never advanced the program counter.** They parked the
thread and re-executed on wake, shifting forever. *Caught by:* the SPI decoder
reporting 200-odd bytes on an 8-bit transfer.

**3. Ports came out of reset driving.** Flip-flops on this process do not come
up at zero, and the design asserted outputs before any `BIND` configured them,
so the configuration window looked like bus traffic. *Caught by:* the SPI
decoder qualifying on chip-select, which read low before `BIND` ran. *Fixed by:*
modelling undriven pins as high-Z and giving `BIND` an explicit idle level.
There is now a cocotb test asserting nothing is driven out of reset.

**4. `BIND` of an input port released a pin another port was driving.** Output
enable is per pin, so binding a second port `IN` to the same wire cleared the
first port's drive. The UART loopback does exactly this. *Caught by:*
gate-level co-simulation flagging off-grid edges.

**5. The edge landed at D plus a variable latency.** An instruction that waited
for its deadline and *then* drove the pin placed the edge at D plus however
long the thread took to be re-selected — which depends on contention from other
threads. Measured as a 522-cycle bit period against a 521-cycle one, but only
with a second thread running. This broke the central architectural claim.
*Caught by:* gate-level co-simulation on the concurrent program. *Fixed by:*
arming a per-thread pending slot that the existing deadline comparator fires,
so hardware applies the edge at exactly D. An earlier decision to remove
per-port deadline storage as an area saving was simply wrong, and this is what
revealed it.

**6. Retiring an instruction never cleared the park state.** `runnable` was
derived from the park reason, so a thread left in `PARK_D` re-parked against
whatever its deadline currently held. An `IN` that pushed `D` forward by a bit
period froze the thread for that entire bit period. With one thread the freeze
was uniform, so spacing still measured exactly 521 and every single-threaded
test passed. Only contention made the latency vary and the drift visible.
*Caught by:* probing the deadline register directly in the gate simulator after
the waveform diff narrowed the fault to one interval.

**7. One park state served two different wait reasons.** A thread waiting on
the shift engine shared `PARK_D` with a thread waiting on a deadline, so it
woke on `dpass` and re-issued `SHOUT` before `busy` rose. The same byte shifted
twice. *Caught by:* probing the shift engine's start pulses — three where there
should have been two. *Fixed by:* a distinct `PARK_S` state.

**8. `SPAWN` retargeted a live thread's deadline.** Found by formal, described
above.

Two of the decoders also had off-by-one bit shifts of their own, found because
a byte came back as exactly twice its expected value. Test code is code.


## What the GDS flow caught

The first two attempts to build a layout failed, and both causes were
invisible to every simulation above.

**Lint, treated as a hard error.** Tiny Tapeout runs verilator with warnings
as errors before synthesis starts. Five signals were unread -- two dead wires
left by refactoring, two opcode parameters handled only by a `default:` case,
and two slices of the merged pin vectors that are unread by design (`uo_out`
has no output enable, `ui_in` is never driven). None affected behaviour; all
of them stopped the build at the first step. Chasing them also turned up a
real latent defect: a port's pin index is five bits but there are only 24
pins, so `pin_in[ppin]` could select past the end and read X rather than 0.
All three modules now index a zero-extended copy.

**An unachievable clock constraint, and the file that actually sets it.** The
second attempt ran for over six hours and was killed by GitHub's job limit.
The design has 79 levels of logic on its longest path, which at 130nm is
somewhere between 42 and 84 MHz depending on loading, so the build was being
asked for a frequency it could not reach. A router thrashing against a
constraint it cannot meet is what burns hours.

The obvious move was to lower `clock_hz` in `info.yaml`. That did not help,
and the reason is worth recording because the failure mode is silent:

* `info.yaml`'s `clock_hz` is **datasheet metadata**. It tells the Tiny
  Tapeout site what to show and what to program the demo board's clock
  generator to. It is read by nothing in the hardening flow.
* `src/config.json`'s `CLOCK_PERIOD` is **the actual STA constraint**, in
  nanoseconds. It defaults to `20`, which is 50 MHz.

Nothing in the repository connects the two -- `grep -rn 'clock_hz\|CLOCK_PERIOD'`
returns one hit in each file and no code joining them. So while `info.yaml`
said 60 MHz and then 25 MHz, every single build was signing off against
20 ns. Lowering the advertised clock changed the datasheet and left the
constraint untouched.

The third attempt made that visible by failing cleanly instead of timing out.
It finished in 93 minutes and reported:

```
Setup violations found in the following corners:
  * nom_slow_1p08V_125C
Hold violations found in the following corners:
  * nom_fast_1p32V_m40C
```

DRC, LVS and antenna all passed, and so did max-slew and max-cap: the layout
is manufacturable. Setup failed only in the slow corner and hold only in the
fast corner, which is the signature of a design sitting just the wrong side
of its constraint rather than one that is wildly off. At 1.08 V and 125 C the
longest path does not land inside 20 ns; at typical and fast corners it does.
That is a useful measurement -- it says the design is close to 50 MHz, not
far from it.

`CLOCK_PERIOD` is now `100` and `clock_hz` is `10000000`, so the constraint
and the datasheet agree. Against the corner that actually failed this is a 5x
relaxation, and the divisors come out exact: 10e6/115200 = 86.81 so `DIV 87`
holds 115200 baud to +0.2%, a bit is 100 cycles at 100 kHz I2C so a quarter
bit is exactly 25, and SPI `HALF 5` gives exactly 1 MHz. Every protocol still
runs at its standard rate. The hold margins
(`PL_RESIZER_HOLD_SLACK_MARGIN`, `GRT_RESIZER_HOLD_SLACK_MARGIN`) were
doubled at the same time, which is what `src/config.json`'s own comments
prescribe for fast-corner hold violations and which is nearly free when setup
has this much slack.

Per the competition FAQ there is no target frequency -- the right clock is the
one that closes. 10 MHz is the constraint this submission signs off against;
the slow-corner result above says there is real headroom above it, and
lowering `CLOCK_PERIOD` is a one-line experiment for anyone who wants to find
where it actually lands.

Instruction memory went from 512 words to 80 in the same pass. At 512 x 32 it
was 16,384 flip-flops; at 80 x 32 it is 2,560, and the whole design dropped
from over 30,000 cells to 14,184. A flip-flop array also fans its 32-bit write
bus out to every word, and that congestion compounds with density. 80 words
holds every program here with headroom; `docs/sram-integration.md` covers
growing past it.

Retuning the clock then exposed a firmware constraint worth stating in the
ISA. A bit-banged protocol's thread must ARM each edge before its deadline, and
a lone runnable thread issues every other cycle on the two-stage pipeline, so a
loop of N instructions needs roughly 2N cycles per half period. JTAG at a
12-cycle half period fell behind and produced a 19-cycle clock period where 24
was intended. The telling detail is the shape of the error: periods came out as
42/38 pairs rather than drifting, because a late arm does not move D. The
deadline chain self-corrects. Protocols that need to outrun the instruction
budget use the shift engine, which is what `spi_master.tpe` does.

One self-inflicted bug in the same fix is worth recording. Adding an `AT`
resync to the JTAG clocking routine on the loop label meant every iteration
re-derived its deadline from the current cycle instead of accumulating on D --
precisely the drift the architecture exists to prevent. Periods went from 40 to
68-76 and the co-simulation caught it on the next run. The resync belongs
outside the loop.

## Reproducing

```
cd tools && python3 -I verify.py           # golden model + waveform decoders
cd tools/netsim && ./build.sh && python3 -I cosim.py   # gate-level co-simulation
cd test && make                            # cocotb, needs icarus
```

`tools/netsim/gen_csim.py` accepts a list of netlist signal names and exposes
them as probes, which is how bugs 6 and 7 were isolated. Flattening preserves
hierarchical names, so `u_core.dlr[0]` and `u_shift.busy` are directly
observable in the gate netlist.

## Known gaps

- **Timing closes at 10 MHz, and only there.** The design now passes the full
  flow and precheck against a 100 ns constraint. That is a conservative
  sign-off, not a measured maximum: the 20 ns run described above missed setup
  only in the slow corner and hold only in the fast corner, so the real ceiling
  is above 10 MHz and has not been located.
- **The instruction memory is still behavioural**, and is now 80 x 32. At
  512 x 32 it was 16,384 flip-flops; at 80 x 32 it is 2,560, which is what made
  place and route converge. The cost is a hard ceiling of 80 instructions per
  program — the largest here is 64. An IHP SRAM macro is how this grows; the
  interface is already the one a single-port macro presents, and
  `docs/sram-integration.md` covers the swap.
- **The timebase is 16 bits.** `NOW` and `D` are `TIME_W = 16`, and `dpass` is
  a wrapping difference, so a deadline may be scheduled at most 32,767 cycles
  ahead — 3.3 ms at 10 MHz. Immediates are a full 16 bits, so firmware can
  express an `IN` past that horizon; it reads as already elapsed and fires
  immediately. Nothing rejects it, which makes this the second candidate for a
  diagnostic flag.
- **`SHIN` results pass through one shared latch**, so two threads cannot have
  shift operations in flight simultaneously. The model enforces the same
  restriction, so they agree, but it is a real limitation.
- **A thread must arm a pin action before its deadline.** If it is late, the
  edge is late. Firmware needs enough slack after a resync; `AT #2` is not
  enough once another thread is competing for issue slots. A sticky
  missed-deadline flag would make this a diagnosable error rather than silent
  drift, and is the first thing worth adding.
- **Formal is bounded, not unbounded.** See the formal section above: BMC from
  reset, shallow depth, because k-induction does not converge on the whole
  core. Factoring out the deadline mechanism would fix this.

## AI assistance

The competition asks entrants to describe how they used AI tools. This design
was developed in collaboration with Claude (Anthropic), which wrote the ISA
specification, the golden model, the assembler, the four demo programs, the
Verilog RTL, the netlist-to-C gate simulator, and this document, and which
diagnosed and fixed the bugs listed above. The work was directed and reviewed
by the author throughout. Nothing here has run on silicon or on an FPGA; the
evidence is simulation at the gate level against an independent reference
model, as described above.
