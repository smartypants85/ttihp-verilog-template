# Tests

These tests load real programs into a simulated Kairos and check what its pins do. They use
[cocotb](https://docs.cocotb.org/en/stable/), which lets you write chip tests in Python.
GitHub runs them automatically after every push.

There are six tests in `test.py`:

| Test | What it checks |
| --- | --- |
| `test_uart_loopback` | UART sends the right bytes, and every edge lands exactly on time |
| `test_i2c` | I2C sends the right bytes with an exact 100-cycle clock |
| `test_spi` | SPI works through the shift engine |
| `test_concurrent` | UART and I2C run at the same time and the UART edges stay on time |
| `test_jtag` | JTAG goes through the right states, with 16 Shift-DR clocks and no clock period shorter than 40 cycles |
| `test_reset_is_clean` | The chip isn't driving any of its two-way pins (`uio`) after reset |

`tb.v` is the small Verilog file that connects the tests to the chip. `Makefile` lists the
chip's source files.

## How to run them

You need the Icarus Verilog simulator (`iverilog`) and the Python packages in
`requirements.txt`:

```sh
pip install -r requirements.txt
make -B
```

That tests the RTL, which is the chip written as code. You can also test the finished gates (the
actual cells that go in the layout). Build the layout first, then copy
`../runs/wokwi/results/final/verilog/gl/{your_module_name}.v` to `gate_level_netlist.v`. The module
name is `tt_um_smartypants85_kairos`. Then run:

```sh
make -B GATES=yes
```

## How to look at the signals

Each run saves a recording of every signal in `tb.fst`. To open it in GTKWave:

```sh
gtkwave tb.fst tb.gtkw
```

Or in Surfer:

```sh
surfer tb.fst
```

If you want the recording in VCD format instead, change `tb.v` to use `$dumpfile("tb.vcd");` and
run:

```sh
make -B FST=
```

That makes `tb.vcd` instead of `tb.fst`.

For more background, see Tiny Tapeout's [testing guide](https://tinytapeout.com/hdl/testing/).
