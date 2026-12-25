# Kairos — Timed Protocol Engine, instruction set

A protocol emulator core for the IHP 130nm CMOS5L Tiny Tapeout shuttle, 8x4 tiles.

## Why this is not another PIO

PIO state machines and PRU cores both hit protocol timing by *counting
instructions*: delay slots, NOP padding, busy-wait loops. That couples timing
to code layout, spends instruction slots on waiting, and makes two concurrent
protocols painful because each one's waiting steals from the other.

Kairos makes timing a property of the data instead. Every thread carries a
16-bit **deadline register** `D`, and I/O instructions act *at* `D` rather than
*now*:

```
    AT  #2          ; D = NOW + 2
    DRIVEI P0, 0    ; pin 0 goes low at cycle D, not when this issues
    IN  87          ; D = D + 87
    DRIVE  P0, r1   ; next edge exactly 87 cycles after the last one
```

`IN` accumulates on `D`, never on `NOW`. A thread descheduled for fifty cycles
still places its next edge at the originally intended absolute cycle, so bit
periods cannot drift and cannot accumulate error. This is the property that
makes the architecture worth building, and it is stated precisely enough to
prove formally:

> A timed event scheduled for cycle T is applied to its pad at exactly cycle T,
> for every program and every thread interleaving.

Two consequences fall out at no extra hardware cost, both of which the
competition FAQ lists as a plus rather than a requirement:

* **Concurrent protocols.** Threads park instead of spinning, so a UART at
  115200 baud and an I2C bus at 100 kHz share one pipeline with unrelated bit
  periods and neither disturbs the other. `programs/concurrent.tpe`
  demonstrates this and the test suite decodes both streams from the waveform.
* **Controller and target roles from one primitive.** A controller drives edges
  at chosen cycles (`DRIVE` at `D`); a target waits on an external edge and
  timestamps it (`EDGE`, which sets `D` to the edge's own cycle so the reply can
  be scheduled relative to it). Same mechanism, opposite direction.

## Machine state

| State | Width | Notes |
| --- | --- | --- |
| `NOW` | 16 | Free-running cycle counter, starts at 0 when `rst_n` releases |
| Threads | 4 | `T0`–`T3`; `T0` runs at reset, the rest are started by `SPAWN` |
| `r0`–`r7` | 16 | Per thread, not shared |
| `pc` | 7 | Per thread; 128 addressable, 80 words implemented |
| `D` | 16 | Per thread deadline register; see the wrap limit below |
| `lr` | 7 | Per thread link register — calls are **one deep** in v1 |
| `Z`, `C` | 1 | Per thread flags |
| Ports `P0`–`P7` | — | Each binds to one of 24 pins, with a one-deep event slot |
| Shift engine | — | One, shared; `nbits`, bit order, half-bit divisor, clock port |

Issue is round-robin over runnable threads, one instruction per cycle across
the whole machine. A thread is runnable unless it is parked on a deadline, an
edge, a full port slot, or halted.

### Reset

Flip-flops on this process do not come up at zero, so `rst_n` must drive the
machine to a known state: `NOW = 0`, `T0` runnable at address 0, `T1`–`T3`
halted, all ports unbound and **not driving**. Pins are high-Z until a `BIND`
gives them a direction and an idle level. That last point matters — if ports
came up driving, the configuration window would look like bus traffic to
anything already attached. The simulator models this faithfully, and it caught
exactly that bug during bring-up.

A deselected design on the Tiny Tapeout mux loses all state, so the host must
reload the program after reselect.

## Encoding

One instruction per 32-bit slot:

```
 31              16 15        10 9      7 6      4 3      0
+------------------+------------+--------+--------+--------+
|   imm / address  |   opcode   | rd/port|   rs   |  sub   |
+------------------+------------+--------+--------+--------+
```

Fixing the slot at 32 bits wastes some instruction-memory bits, which are
cheap inside an SRAM macro, and buys a single-cycle fetch with no
variable-length state machine, which is expensive in standard cells. It also
means every immediate is a full 16 bits, so there is exactly one immediate
source for the hardware decoder to mux and no short/long opcode pairs.

`SHL` and `SHR` are the exception: their shift amount is 1-15 in the 4-bit
sub-field, because a 16-bit shift distance on a 16-bit register is pointless.

Port-format instructions (`SAMPLE`, `EDGE`, `SHIN`) carry the port in 9..7 and
their **destination register in 6..4**. Getting this wrong in one place and
right in another is how `SAMPLE P1, r4` silently wrote to `r1` during bring-up;
the assembler and the golden model now share one decode table so they cannot
disagree again.

Short immediate forms (`MOVI`, `AT`, `IN`) promote to their long form
automatically when a value does not fit, so source code never has to choose.

## Instruction reference

### Deadline control

| Instruction | Effect |
| --- | --- |
| `AT #imm` | `D = NOW + imm` — absolute resync, use once per frame |
| `IN #imm` | `D = D + imm` — next event relative to the last, drift-free |
| `ATR rs` / `INR rs` | Same, with the interval in a register |
| `WAITD` | Park until `NOW >= D` |

### Timed port I/O

| Instruction | Effect |
| --- | --- |
| `BIND Pn, #pin, dir` | Bind port to pin. `dir` is `IN`, `OUT` (idle high), `OUTLOW` (idle low), `BIDIR` (released) |
| `DRIVE Pn, rs` | Queue `pin <- rs[0]` at `D` |
| `DRIVEI Pn, #b` | Queue `pin <- b` at `D` |
| `HIZ Pn` | Queue release at `D` — open drain, the pull-up takes the line |
| `SAMPLE Pn, rd` | Park until `D`, then `rd <- pin` |
| `EDGE Pn, rd, edge` | Park until `RISE`/`FALL`/`BOTH`; `rd <- NOW`, `D <- NOW`. `C` set if the armed timeout fired instead |
| `TMOUT #n` | Arm an `n`-cycle timeout for the next `EDGE` |
| `NOWR rd` | `rd <- NOW[15:0]` |

`DRIVE`, `DRIVEI`, `HIZ` and `SAMPLE` do not act when they issue. They arm a
per-thread pending slot which the deadline comparator fires at exactly `D`,
then park the thread until it has fired. This matters: an instruction that
waited for `D` and then drove the pin would place the edge at `D` plus however
long the thread took to be re-selected, and that latency varies with
contention from other threads. Hardware applies the edge; the instruction only
schedules it.

The consequence for firmware is that **a thread must arm before its
deadline**. If it arms late, the edge is late. After a resync, leave enough
slack for the arming instruction to issue -- `AT #2` is not enough once a
second thread is competing for slots, `AT #40` is comfortable.

This is what paces a bit-bang loop with no explicit waits:

```
tb_loop:
        IN     87
        DRIVE  P0, r1     ; parks here until the previous edge has fired
        SHR    r1, 1
        SUBI   r2, 1
        CMPI   r2, 0
        BNE    tb_loop
```

### Shift engine

| Instruction | Effect |
| --- | --- |
| `SHCFG #nbits, order, #div` | 1–16 bits, `LSB`/`MSB` first, `div` cycles per half-bit |
| `SHCLK Pn` | Bind a port as the shift clock |
| `SHOUT Pn, rs` | Serialise `rs` out of `Pn` from `D`, clocking `SHCLK`; park until done, `D` lands past the last bit |
| `SHIN Pn, rd` | Deserialise into `rd`, sampling on each clock edge |

The engine owns its own sequencing, so a whole SPI byte is two instructions
while the same waveform can also be bit-banged from timed port events. Both
paths are exercised in the test suite.

### ALU, control, threads

`MOV` `MOVI` `ADD` `ADDI` `SUB` `SUBI` `AND` `OR` `XOR` `SHL` `SHR` `CMP`
`CMPI` `NOT` `TST` — `CMP` sets `Z` on equality and `C` when `rd >= rs`.

`JMP` `BEQ` `BNE` `BCS` `BCC` `CALL` `RET` — `CALL` is one deep.

`SPAWN #tid, label` starts a **halted** thread and is ignored otherwise.
Spawning a running thread would retarget its deadline and move a pin action it
had already armed; the formal check found this. `YIELD` gives up the slot. `HALT` stops
the thread; the machine idles when all four have halted.

## Verified behaviour

`tools/verify.py` runs the golden model and decodes its pin traces with
protocol decoders that know nothing about the programs, the way a logic
analyser would. Current state:

| Check | Result |
| --- | --- |
| UART 8N1 loopback, TX and RX as concurrent threads | `0x41 0x5A 0x0D` recovered, stop bits valid, RX thread independently agrees |
| UART edges on exact bit boundaries | 17 in-frame edges across 3 frames, all exact multiples of 87 |
| SPI mode 0 via the shift engine | MOSI `0x9F`, reply byte `0xCF`, `SHIN` matches the waveform, 10-cycle clock |
| I2C 100 kHz open drain, bit-banged | START, `0x50` `0xA3`, STOP, exact 100-cycle SCL |
| UART and I2C concurrently on one pipeline | Both streams decode correctly, neither drifts |

## Known limitations of v1

Worth stating plainly rather than discovering at review:

* **Calls are one deep.** A single link register per thread means no nested
  subroutines; `i2c_master.tpe` inlines its bit loop as a result. A 4-deep
  return stack is roughly 200 cells and should probably go in.
* **One shift engine, shared.** Two threads cannot shift simultaneously. Two
  engines would cost about 2.5K cells, which the area budget may not allow.
* **No variable shift.** `SHL`/`SHR` take an immediate only, so bit-assembly
  loops use a mask register. Cheap to keep, mildly awkward to write.
* **`TST` takes a 7-bit immediate**, so testing bit 7 needs a register holding
  `0x80`. An 8-bit immediate form would remove that wart.
* **No interrupt or wait-any.** A thread waits on one edge source at a time, so
  a protocol needing to react to whichever of two lines moves first must
  dedicate a thread to each.
* **No missed-deadline flag.** If a thread arms a pin action after its
  deadline has passed, the edge fires late and nothing reports it. A sticky
  per-thread flag would turn silent drift into a diagnosable error and is the
  cheapest worthwhile addition to the ISA.
* **The timebase wraps at 16 bits.** `NOW` and `D` are 16 bits and the
  deadline comparator is a wrapping difference, so an event may be scheduled at
  most **32,767 cycles ahead** — 3.3 ms at 10 MHz. Immediates are a full 16
  bits, so `IN #40000` assembles cleanly, reads as already elapsed and fires
  immediately. Long waits must be built from several shorter `IN` steps. A
  wider timebase is cheap in flip-flops; the comparator is what makes 16 bits
  work at all.
* **One shift result latch.** Two threads cannot have shift operations in
  flight at once; the second blocks.

## Implementation notes

Thread states are `HALT`, `RUN`, `PARK_D` (deadline or pending pin action),
`PARK_E` (edge or timeout) and `PARK_S` (shift engine). Keeping `PARK_S`
distinct matters -- sharing one park state between "waiting for my deadline"
and "waiting for the shift engine" let a thread wake on its deadline and
re-issue `SHOUT`, shifting the same byte twice.

Retiring an instruction returns the thread to `RUN`. Leaving it parked makes
`runnable` depend on a stale park reason, so an `IN` that pushes `D` forward
freezes the thread for that whole interval.

Both of those were real bugs, found by gate-level co-simulation; see
`verification.md`.
