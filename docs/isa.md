# Kairos: Timed Protocol Engine, instruction set

This is the full list of commands Kairos understands, and how each one works. The chip is
a protocol emulator core for the IHP 130nm CMOS5L Tiny Tapeout shuttle, and it uses 8x4
tiles. If you hit a word you don't know, look in the [glossary](glossary.md).

## How this is different from a PIO

A protocol only works if pins change at exactly the right time. PIO state machines and PRU
cores both get there by *counting instructions*. If you need to wait, you add delay slots,
instructions that do nothing (NOPs), or a loop that spins. That's like timing an egg by
counting out loud:

- Changing the code can change the timing.
- Waiting uses up instructions.
- Two protocols at once are painful, because one's waiting steals time from the other.

Kairos looks at a clock instead. A counter called `NOW` goes up by one every cycle. Every
thread has a 16-bit **deadline register** called `D`, and pin instructions happen *at* `D`
instead of right away:

```
    AT  #2          ; D = NOW + 2
    DRIVEI P0, 0    ; pin 0 goes low at cycle D, not when this issues
    IN  87          ; D = D + 87
    DRIVE  P0, r1   ; next edge exactly 87 cycles after the last one
```

In words: pull the pin low 2 cycles from now, then change it again exactly 87 cycles after
that.

`IN` adds to `D`, never to `NOW`. If a thread gets paused for fifty cycles, its next edge
(the moment a pin changes) still lands on the cycle it was supposed to. Bit lengths can't
drift, and errors can't add up. The exact claim is:

> A timed event scheduled for cycle T is applied to its pad at exactly cycle T,
> for every program and every thread interleaving.

The one condition is that the thread has to schedule the event before cycle T arrives. The
part of the chip that handles deadlines is proved with math, as described in
[`verification.md`](verification.md).

You also get two things without any extra hardware. The competition FAQ lists both as a
plus, not a requirement:

* **Two protocols at once.** Threads park (stop and wait) instead of spinning. A UART at
  115200 baud and an I2C bus at 100 kHz can share the pipeline, even though their bit
  lengths have nothing to do with each other. `programs/concurrent.tpe` does this, and the
  tests read both messages back from the pins.
* **Starting a conversation and answering one work the same way.** A controller changes
  pins at cycles it picks (`DRIVE` at `D`). A target waits for the other chip to change a
  pin (`EDGE`). `EDGE` sets `D` to the cycle that happened, so the reply can be timed from
  there.

## What the chip keeps track of

| Name | Bits | What it's for |
| --- | --- | --- |
| `NOW` | 16 | Counts every cycle; starts at 0 when reset (`rst_n`) ends |
| Threads `T0`–`T3` | — | Four of them; `T0` runs after reset, and `SPAWN` starts the others |
| `r0`–`r7` | 16 | General storage for numbers; each thread has its own set |
| `pc` | 7 | Program counter, the address of the next instruction; one per thread. 7 bits could reach 128 addresses, but 80 exist |
| `D` | 16 | Deadline register, one per thread; see the wrap limit below |
| `lr` | 7 | Link register, one per thread; remembers where `CALL` came from. It holds one address, so calls are **one deep** in v1 |
| `Z`, `C` | 1 | Flags, one pair per thread; they remember the result of the last comparison |
| Pending pin action | — | One slot per thread; holds a pin change that's waiting for `D` |
| Ports `P0`–`P7` | — | Names a program uses for pins; each one is connected to one of 24 pins with `BIND` |
| Shift engine | — | One, shared by all threads; remembers how many bits to send, which end goes first, the speed, and which port is the clock |

The threads take turns, and the whole chip carries out one instruction per cycle. A thread
gets skipped if it's halted, or if it's parked waiting for its deadline, a pin edge or the
shift engine.

### Reset

Reset puts everything in a known state. The chip needs this because its flip-flops (the
cells that remember bits) don't start at zero on this process. While `rst_n` is held low:

- `NOW` is 0.
- `T0` is ready to run at address 0, and `T1`–`T3` are halted.
- No port is connected to a pin, and the chip is **not driving** any pin. Pins are high-Z
  (let go) until a `BIND` sets a direction and a starting level.

The last one matters. If the pins started out driving, anything connected to the chip would
think it was seeing real messages while the program was still setting up. The simulator
copies this behaviour, and it caught exactly that bug early on.

A Tiny Tapeout design also forgets everything when it's deselected, so the program has to be
reloaded after it's selected again.

## How an instruction is stored

Each instruction is one 32-bit number. Different groups of bits mean different things:

```
 31              16 15        10 9      7 6      4 3      0
+------------------+------------+--------+--------+--------+
|   imm / address  |   opcode   | rd/port|   rs   |  sub   |
+------------------+------------+--------+--------+--------+
```

The `opcode` says which instruction it is. `rd` is the register that gets the result, `rs`
is a register to read from, and `sub` holds small extras. The top 16 bits hold a number
written into the instruction (an immediate) or an address to jump to.

Every instruction is the same size, even the ones that don't need all 32 bits. That wastes
some memory, which is cheap in an SRAM macro. In return, the chip can fetch any instruction
in one step, without the extra logic that mixed sizes need. It also means every immediate is
a full 16 bits, so there aren't separate short and long versions of an instruction.

`SHL` and `SHR` are the exception. They keep their shift amount (1–15) in the 4-bit `sub`
field, because shifting a 16-bit register by 16 or more would just give you zero.

`SAMPLE`, `EDGE` and `SHIN` are laid out differently. They keep the port in bits 9..7 and
**the register that gets the result in bits 6..4**. Early on, one part of the project had this
right and another had it wrong, so `SAMPLE P1, r4` silently wrote to `r1`. The assembler and
the golden model now share one table, so they can't disagree again.

## Instruction reference

`#n` means a number, `rd` and `rs` are registers, and `Pn` is a port. `x <- y` means x gets
the value of y.

### Setting the deadline

| Instruction | Effect |
| --- | --- |
| `AT #imm` | `D = NOW + imm`. Starts fresh from the current time; use it once at the start of a message (a frame) |
| `IN #imm` | `D = D + imm`. Times the next event from the last one, so nothing drifts |
| `ATR rs` / `INR rs` | Same as `AT` and `IN`, but the number comes from a register |
| `WAITD` | Wait until `NOW >= D` |

### Reading and changing pins

| Instruction | Effect |
| --- | --- |
| `BIND Pn, #pin, dir` | Connect a port to a pin. `dir` is `IN`, `OUT` (starts high), `OUTLOW` (starts low) or `BIDIR` (starts let go) |
| `DRIVE Pn, rs` | At `D`, set the pin to the lowest bit of `rs` |
| `DRIVEI Pn, #b` | At `D`, set the pin to `b` (0 or 1) |
| `HIZ Pn` | At `D`, let go of the pin. On an open-drain wire, the pull-up resistor then brings it high |
| `SAMPLE Pn, rd` | At `D`, read the pin into `rd` |
| `EDGE Pn, rd, edge` | Wait for the pin to `RISE`, `FALL`, or do either (`BOTH`). Then `rd <- NOW` and `D <- NOW`. `C` is set if the timeout ran out first |
| `TMOUT #n` | Give the next `EDGE` a time limit of `n` cycles, so it can't wait forever |
| `NOWR rd` | `rd <- NOW` |

`DRIVE`, `DRIVEI`, `HIZ` and `SAMPLE` don't do anything to the pin right when they run. They
*arm* the thread's pending slot, which means they write down what should happen. Then the
thread parks, and the deadline hardware carries it out at exactly `D`.

It works this way because threads take turns. If an instruction waited for `D` and then
changed the pin itself, it would first have to wait for its thread's next turn. The edge
would be late by a different amount each time, depending on what the other threads were
doing.

This means **a thread has to arm before its deadline**. If it arms late, the edge is late.
After an `AT`, leave enough time for the next instruction to get its turn. `AT #2` isn't
enough once a second thread is running, and `AT #40` is comfortable.

Here's a loop that sends 8 bits. It never has to wait on purpose, because `DRIVE` does the
waiting:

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

This is a helper that sends or receives a group of bits.

| Instruction | Effect |
| --- | --- |
| `SHCFG #nbits, order, #div` | Set it up: 1–16 bits, `LSB` or `MSB` first, and `div` cycles for each half of a bit |
| `SHCLK Pn` | Use this port as the clock wire |
| `SHOUT Pn, rs` | Send `rs` out of `Pn` one bit at a time starting at `D`, ticking the clock wire. The thread parks until it's done, and `D` ends up after the last bit |
| `SHIN Pn, rd` | Receive bits into `rd`, reading one on each clock edge |

The shift engine runs by itself once it starts, so a whole SPI byte takes two instructions.
You can also make the same signal by changing the pins one at a time from a program, which is
called bit-banging. The tests cover both ways.

### Math, jumps and threads

**Math and logic:** `MOV` `MOVI` `ADD` `ADDI` `SUB` `SUBI` `AND` `OR` `XOR` `SHL` `SHR` `CMP`
`CMPI` `NOT` `TST`. The ones ending in `I` use a number written in the instruction instead of
a second register. `CMP` compares two values: it sets `Z` if they're equal and `C` when
`rd >= rs`. `TST` sets `Z` if none of the bits you ask about are 1.

**Jumps:** `JMP` always jumps. `BEQ` jumps if `Z` is set and `BNE` if it isn't. `BCS` jumps if
`C` is set and `BCC` if it isn't. `CALL` jumps and remembers where to come back to, and `RET`
goes back. `CALL` is one deep, so a routine you called can't call another one.

**Threads:** `SPAWN #tid, label` starts a **halted** thread, and does nothing if the thread is
already running. Starting a running thread again would change its deadline and move a pin
change it had already armed. The formal check found that bug. `YIELD` gives up the thread's
turn. `HALT` stops the thread, and the chip goes idle when all four have halted.

## What's been tested

`tools/verify.py` runs a Python version of the chip (the golden model), records what the pins
do, and reads the bytes back from that recording. The readers don't know anything about the
programs, just like a logic analyser wouldn't. Current results:

| Check | Result |
| --- | --- |
| UART 8N1, one thread sending to another | `0x41 0x5A 0x0D` read back, stop bits correct, and the receiving thread got the same number of bytes and the same last byte |
| UART edges land exactly on time | 17 edges inside 3 frames, all exact multiples of 87 cycles |
| SPI mode 0 using the shift engine | Sent `0x9F`, read back `0xCF`, `SHIN` matches what was on the pin, 10-cycle clock |
| I2C at 100 kHz, open drain, bit-banged | START, `0x50` `0xA3`, STOP, exact 100-cycle clock (SCL) |
| UART and I2C at the same time | Both are read back correctly, neither drifts |
| JTAG | Goes through the right states, 16 Shift-DR clocks, 40-cycle clock (TCK) within each group |

## Known limitations of v1

* **Calls are one deep.** Each thread can only remember one return address, so a routine
  can't call another routine. `i2c_master.tpe` has its bit loop written out inside its byte
  routine because of this. Remembering 4 addresses would take roughly 200 cells and should
  probably go in.
* **There's one shift engine, and the threads share it.** Two threads can't shift at the same
  time. The second one waits. A second engine would cost about 2.5K cells, which may not fit
  the area budget.
* **You can't shift by an amount stored in a register.** `SHL` and `SHR` only take a fixed
  number, so programs that build a byte bit by bit use a mask register instead. It's a bit
  awkward to write, but it keeps the hardware small.
* **A thread can only wait for one pin at a time.** If a protocol needs to react to whichever
  of two wires moves first, it needs a thread for each.
* **Nothing tells you when a deadline was missed.** If a thread arms a pin change after its
  deadline, the edge is late and nothing reports it. A flag for each thread that stays on after
  a miss would make this easy to find. It's the cheapest thing worth adding.
* **You can only schedule 32,767 cycles ahead.** That's 3.3 ms at 10 MHz. `NOW` and `D` are 16
  bits and wrap around like a clock face, and the chip decides whether `D` has passed by
  subtracting them. An instruction can hold any 16-bit number, so `IN #40000` is accepted, looks
  like it's already in the past, and happens immediately. For a long wait, use several shorter
  `IN` steps.

## Implementation notes

This part is for people reading the Verilog. A thread is always in one of these states:

| State | Meaning |
| --- | --- |
| `HALT` | Stopped |
| `RUN` | Ready for its next turn |
| `PARK_D` | Waiting for its deadline or for its pin action to happen |
| `PARK_E` | Waiting for a pin edge or a timeout |
| `PARK_S` | Waiting for the shift engine |

`PARK_S` has to be separate from `PARK_D`. When they were the same state, a thread waiting for
the shift engine could wake up because its deadline passed. Then it ran `SHOUT` again and sent
the same byte twice.

A thread also has to go back to `RUN` after every instruction it finishes. If it stays parked, an
`IN` that moves `D` forward freezes the thread until the new deadline.

Both of those were real bugs, found by gate-level co-simulation. See
[`verification.md`](verification.md).
