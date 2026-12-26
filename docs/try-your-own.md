# Try your own protocol

You can teach Kairos a new protocol without changing the chip. You write a program, check it in
the simulator, and load it. All you need for the first three steps is Python 3 and a copy of this
repo. If you hit a word you don't know, look in the [glossary](glossary.md).

## 1. Copy a program

Run this from the main folder of the repo:

```sh
cp programs/uart_loopback.tpe programs/my_protocol.tpe
```

`uart_loopback.tpe` is a good first one. It sends the letters A and Z and a carriage return over UART,
and a second thread receives them. If your protocol has its own clock wire, `spi_master.tpe` or
`jtag_idcode.tpe` is a closer starting point.

## 2. Change it

Open `programs/my_protocol.tpe` in any text editor. For a small first change, find this line:

```
        MOVI  r1, 0x41                ; 'A'
```

Change `0x41` to `0x48`, which is the letter H.

For a new protocol, these are the parts to change:

- **Pins:** `BIND` connects a port to a pin. Pins 3–7 are inputs, 8–15 are outputs, and 16–23 can be
  either. Pins 0–2 are used for loading programs.
- **Timing:** `.equ DIV 87` is how many cycles one bit lasts. At 10 MHz, divide 10,000,000 by the bits per
  second you want.
- **Steps:** `AT` starts the timing for a message, `IN` moves to the next edge, and `DRIVE` or `DRIVEI`
  changes the pin.

Every instruction is explained in [`isa.md`](isa.md). A program can be up to 80 instructions long, and it
has to set up each pin change before its deadline.

## 3. Run it in the simulator

```sh
cd tools
python3 tpe_sim.py ../programs/my_protocol.tpe
```

This tells you whether the program finished and how many times a pin changed. If there's a mistake in the
program, the error message gives the line number.

To see the bytes that were sent, use the UART decoder from the tests. Stay in `tools` and run:

```sh
python3 - <<'PY'
from tpe_sim import Sim, load
from verify import Waveform, decode_uart

words, _, _ = load("../programs/my_protocol.tpe")
sim = Sim(words)
sim.run()
for start, byte, stop_ok in decode_uart(Waveform(sim), pin=16, div=87):
    print(start, hex(byte), "ok" if stop_ok else "bad stop bit")
PY
```

With the change from step 2, the bytes are `0x48 0x5a 0x0d`. `verify.py` also has decoders for SPI, I2C and
JTAG. For any other protocol, you'd write a decoder that reads the pins, and those four are good examples.

The simulator finishes one instruction per cycle, but on the chip, a thread running alone only gets every
other cycle. A program with very tight timing can pass here and still be late on the chip. The tests in
[`test/`](../test/README.md) run programs on the real chip design, so they catch that.

## 4. Save it as a file the chip can load

Still in `tools`:

```sh
python3 tpe_isa.py ../programs/my_protocol.tpe -o kairos.hex
```

Each line of `kairos.hex` is one instruction. Add `-l` if you want to see each instruction next to its number.

## 5. Load it onto a demo board

**This step hasn't been tested on real hardware, because no Kairos chip exists yet.** The loading signals from
`load_board.py` were played into a simulation of the chip design, and the program loaded and ran. The parts that
control the demo board follow Tiny Tapeout's documentation and have never run on a board.

You need the Tiny Tapeout demo board with a chip that has Kairos on it, and a tool called `mpremote` that copies files
to the board:

1. Turn off all the input DIP switches on the board. If one is on, it fights with the loader.
2. Plug the board into your computer with USB.
3. Run these from `tools`:

```sh
pip install mpremote
mpremote fs cp kairos.hex :kairos.hex
mpremote run load_board.py
```

The script picks Kairos on the chip, starts the 10 MHz clock, sends the program and starts it. After that, the
board only supplies the clock. All of the protocol's timing happens on Kairos. You have to load the program again
whenever the board loses power or you pick a different design.

If your protocol shares wires the way I2C does, add pull-up resistors to them. [`info.md`](info.md) has the
values for I2C.
