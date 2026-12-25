## How it works

Kairos is a protocol emulator: a small machine whose instruction set is built
for reading pins, writing pins and hitting timing precisely enough to
implement a real protocol in firmware rather than in fixed logic. UART, SPI
and I2C are programs, not blocks, so the chip can run protocols it was never
designed for.

The idea it is built around is that **timing is program data, not hardware
structure**. PIO state machines and PRU cores hit protocol timing by counting
instructions — delay slots, NOP padding, busy-wait loops. Kairos instead gives
each of its four hardware threads a 16-bit *deadline register* `D`, and timed
instructions act at `D` rather than now:

```
    AT  #2          ; D = NOW + 2
    DRIVEI P0, 0    ; pin goes low at cycle D
    IN  521         ; D = D + 521
    DRIVE  P0, r1   ; next edge exactly 521 cycles after the last one
```

`IN` accumulates on `D`, never on the current cycle, so scheduling delay never
accumulates into timing error. A thread descheduled for fifty cycles still
places its next edge at the originally intended absolute cycle.

Three things follow at no extra hardware cost:

- **Concurrency.** Threads park instead of spinning, so a 115200-baud UART and
  a 100 kHz I2C bus share one pipeline with unrelated bit periods and neither
  drifts.
- **Controller and target roles from one primitive.** A controller drives edges
  at chosen cycles; a target waits on an external edge and timestamps it, with
  `D` set to the edge's own cycle so the reply can be scheduled relative to it.
- **A provable timing property.** "A timed event scheduled for cycle T reaches
  its pad at exactly T, for every program and every thread interleaving" is a
  formal statement rather than a test case.

Four threads share a two-stage pipeline. Instruction memory is a synchronous
read, so a thread already in the execute stage is masked out of fetch
selection; with two or more runnable threads round-robin fills every slot. A
lone runnable thread issues every other cycle, which costs nothing, because
protocol timing comes from `D` and not from how many cycles the arithmetic
between two edges happened to take.

A shared shift engine serialises or deserialises up to 16 bits with a
generated clock, which makes an SPI byte two instructions. The same waveform
can also be bit-banged from timed port events — both paths are exercised in
the test suite.

`docs/isa.md` is the full instruction-set reference.

## How to test

Programs are loaded over a simple SPI target on the dedicated inputs:

1. Hold `LOAD_CS` (`ui[2]`) low.
2. Clock 32-bit instruction words in MSB first on the rising edge of
   `LOAD_SCK` (`ui[0]`), data on `LOAD_MOSI` (`ui[1]`). Words land at
   consecutive addresses from zero.
3. Release `LOAD_CS`. The core starts at address 0.

Tiny Tapeout powers a deselected design down and it loses all state, so the
host reloads after every reselect. The RP2350 on the demo board is the
intended host.

Assemble a program and inspect what it should produce:

```
cd tools
python3 -I ../tools/tpe_sim.py ../programs/uart_loopback.tpe
python3 -I verify.py
```

`verify.py` runs the golden-model simulator and decodes its pin waveforms with
protocol decoders that know nothing about the programs, the way a logic
analyser would. Four demo programs ship in `programs/`:

| Program | What it exercises |
| --- | --- |
| `uart_loopback.tpe` | UART 8N1 at 115200 baud, transmit and receive as concurrent threads over one wire on `uio[0]` |
| `spi_master.tpe` | SPI mode 0 at 1 MHz through the shift engine, on `uo[0..2]` with MISO on `ui[3]` |
| `i2c_master.tpe` | I2C at 100 kHz, bit-banged open drain on `uio[1]` and `uio[2]` |
| `concurrent.tpe` | UART and I2C running simultaneously on one pipeline |
| `jtag_idcode.tpe` | JTAG TAP traversal and a DR scan — written after the RTL froze, on the same pins as the SPI program |

## External hardware

- **I2C needs pull-up resistors** on `uio[1]` (SCL) and `uio[2]` (SDA). The
  chip's pins are digital only, so open-drain pull-ups go on a Pmod. 4.7k to
  3.3V is the usual choice for 100 kHz.
- **Nothing else is required.** UART and SPI drive push-pull and need no
  external parts beyond whatever they talk to.
- **If you need tight clock accuracy**, drive the clock pin from a dedicated
  oscillator rather than the demo board. The board's frequency is only as good
  as its crystal — one measured board ran +92 ppm — which matters for
  protocols with a stated tolerance.
