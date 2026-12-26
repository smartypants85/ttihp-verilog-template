## How it works

Chips talk to each other over wires, and each kind of conversation has its own rules
called a protocol. Kairos is a chip that can learn different protocols. You load a small
program that tells it when to read its pins and when to change them. UART, SPI and I2C
are all programs, and none of them are built into the hardware, so the chip can also run
protocols it was never designed for.

Protocols only work if each pin changes at exactly the right moment. PIO state machines
and PRU cores (two well-known designs for this job) get there by counting instructions,
which means adding delays and instructions that do nothing. That's like timing an egg by
counting out loud. Kairos looks at a clock instead. A counter called `NOW` goes up by one
every clock cycle, and each of the four hardware threads (programs running side by side)
has a 16-bit *deadline register* called `D`. A timed instruction happens when `NOW`
reaches `D`:

```
    AT  #2          ; D = NOW + 2
    DRIVEI P0, 0    ; pin goes low at cycle D
    IN  87          ; D = D + 87
    DRIVE  P0, r1   ; next edge exactly 87 cycles after the last one
```

`IN` adds to the last deadline, not to the current time, so small delays can't add up. If
a thread gets paused for fifty cycles, its next edge (the moment a pin changes) still
lands on the cycle it was supposed to.

This gives you three things without any extra hardware:

- **Two protocols at once.** A waiting thread parks, so it doesn't use up any instruction
  slots. A 115200-baud UART and a 100 kHz I2C bus can share the chip, and neither one
  drifts.
- **It can start a conversation or answer one.** A controller picks the cycles when its
  pins change. A target waits for the other chip to change a pin, and `D` is set to the
  exact cycle that happened, so the reply is timed from there.
- **The timing can be proved with math.** The claim is: "A timed event scheduled for cycle
  T reaches its pad at exactly T, for every program and every thread interleaving." The
  thread has to schedule the event before cycle T arrives. The part of the chip that
  handles deadlines has a formal proof.

The four threads share a two-stage pipeline, which works like a small assembly line. One
stage fetches an instruction and the other carries it out. Threads take turns, and a
thread can't be in both stages at once. With two or more threads running, every slot gets
used. A thread running alone gets every other cycle. That doesn't change when its pins
move, because the timing comes from `D`, as long as it sets up each change before the
deadline.

There's also a shift engine, a helper that sends or receives up to 16 bits by itself and
makes the clock signal that goes with them. With it, sending an SPI byte takes two
instructions. A program can also make the same signal by changing the pins one at a time,
and the tests cover both ways.

`docs/isa.md` lists every instruction, `docs/try-your-own.md` shows how to write and load your own
program, and `docs/glossary.md` explains the chip words.

## How to test

You load a program over three input pins, using SPI:

1. Hold `LOAD_CS` (`ui[2]`) low. This tells the chip a program is coming.
2. Send each 32-bit instruction on `LOAD_MOSI` (`ui[1]`), biggest bit first. The chip reads
   one bit each time `LOAD_SCK` (`ui[0]`) goes from low to high. The first instruction goes
   to address 0, the next one to address 1, and so on.
3. Let `LOAD_CS` go high. The program starts from address 0.

Many designs share one Tiny Tapeout chip, and a design is powered off when it isn't
selected. It forgets its program, so you have to reload it every time you select it again.
The RP2350 on the demo board is meant to do this.

To see what a program should do without a chip, run it on the simulator:

```
cd tools
python3 tpe_sim.py ../programs/uart_loopback.tpe
python3 verify.py
```

`verify.py` runs a Python version of the chip and records what the pins do. Then it reads
the bytes back from that recording without knowing anything about the program, the way a
logic analyser would. Five demo programs come in `programs/`:

| Program | What it does |
| --- | --- |
| `uart_loopback.tpe` | UART 8N1 at 115200 baud; one thread sends and another receives over one wire on `uio[0]` |
| `spi_master.tpe` | SPI mode 0 at 1 MHz through the shift engine, on `uo[0..2]` with MISO on `ui[3]` |
| `i2c_master.tpe` | I2C at 100 kHz on `uio[1]` and `uio[2]`; the program makes every edge itself, on open-drain pins |
| `concurrent.tpe` | UART and I2C running at the same time |
| `jtag_idcode.tpe` | Steps through JTAG's states and reads a data register; written after the hardware was frozen, on the same pins as the SPI program |

## External hardware

- **I2C needs two pull-up resistors**, on `uio[1]` (SCL) and `uio[2]` (SDA). I2C chips only
  pull a wire low or let go of it, and the resistor is what brings it back up. The chip's
  pins are digital only, so the resistors go on a Pmod (a small add-on board). The usual
  choice for 100 kHz is 4.7k connected to 3.3V.
- **UART and SPI don't need any extra parts** besides whatever they're talking to.
- **If you need a very accurate clock**, connect a dedicated oscillator to the clock pin
  instead of using the demo board's clock. The board is only as accurate as its crystal. One
  measured board ran 92 parts per million fast, which matters for protocols with a strict
  limit.
