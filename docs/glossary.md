# Words you need to know

Every chip word used in these docs, in plain English. You don't have to read this
top to bottom. Come back when you hit a word you don't know.

## The basics

| Word | What it means |
| --- | --- |
| **Pin** | A metal contact where a wire connects to the chip. At any moment a pin is either high (1) or low (0). |
| **Edge** | The moment a pin changes. Low to high is a rising edge, and high to low is a falling edge. |
| **Protocol** | The rules two chips agree on so they can talk over wires, including what each edge means and when it has to happen. |
| **Clock** | A signal that ticks on and off at a steady rate. Everything in the chip moves one step per tick. |
| **Cycle** | One tick of the clock. At 10 MHz there are 10 million a second, so one cycle is 100 ns. |
| **ns, µs, ms** | A billionth, a millionth and a thousandth of a second. |
| **Bit, byte** | A bit is one 0 or 1. A byte is 8 bits. |
| **`0x41`** | A number written in hexadecimal (base 16). `0x41` is 65, which is the letter A in text. |
| **LSB / MSB first** | Which end of a number gets sent first: the smallest bit (LSB) or the biggest bit (MSB). |

## The protocols

| Word | What it means |
| --- | --- |
| **UART** | One wire each way and no shared clock. Both sides agree on a speed ahead of time. |
| **8N1** | The usual UART format: 8 data bits, no parity (error-check) bit, 1 stop bit. |
| **Baud** | Bits per second on a UART. 115200 baud is a very common speed. |
| **SPI** | A clock wire, a data wire each way, and a chip-select wire that says "I'm talking to you". |
| **SCK, MOSI, MISO, CS** | The SPI wires: clock, data out from the controller, data back to it, and chip select. |
| **I2C** | Two shared wires, a clock (SCL) and data (SDA). Many chips can sit on the same pair. |
| **JTAG** | A protocol for testing and debugging chips. |
| **TCK, TMS, TDI, TDO** | The JTAG wires: clock, mode select, data in and data out. |
| **TAP** | The part of a chip that understands JTAG. It moves between 16 states depending on TMS. |
| **DR scan** | The JTAG steps for reading or writing a data register one bit at a time. |
| **Controller / target** | The controller starts the conversation and the target answers. |
| **Open drain** | A way to share a wire. A chip can only pull it low or let go of it. |
| **Pull-up** | A resistor that brings the wire back to high when everyone lets go. |
| **High-Z** | "Let go". The chip isn't driving the pin high or low. |

## Inside Kairos

| Word | What it means |
| --- | --- |
| **Instruction** | One small command for the chip, like "add these" or "set this pin low". |
| **Firmware** | The program loaded into the chip, made of instructions. |
| **Instruction set (ISA)** | The full list of commands the chip understands. |
| **Assembler** | A tool that turns the text version of a program into the numbers the chip reads. |
| **Register** | A tiny storage slot inside the chip that holds one number. |
| **`NOW`** | A counter that goes up by one every cycle. It's the chip's clock on the wall. |
| **`D`, the deadline register** | The cycle when a thread's next timed action should happen. Each thread has its own. |
| **Thread** | One of four programs the chip can run side by side. |
| **Park** | A thread stops and waits without using up any instruction slots. |
| **Arm** | Get a pin action ready so the hardware does it at the deadline. |
| **Pipeline** | An assembly line for instructions. While one is being carried out, the next is being fetched. |
| **Bit-banging** | Making a protocol by changing pins one at a time from a program. |
| **Shift engine** | A helper that sends or receives a whole group of bits by itself. |
| **Immediate** | A number written directly inside an instruction. |
| **Drift** | Small timing errors adding up until the signal is wrong. |

## Making the chip

| Word | What it means |
| --- | --- |
| **RTL** | The chip design written as code. Here it's in a language called Verilog. |
| **Cell** | A tiny ready-made building block, such as one logic gate. Chips are built from thousands of them. |
| **Flip-flop** | A cell that remembers one bit. |
| **SRAM macro** | A ready-made block of memory. It's much smaller than building the same memory from flip-flops. |
| **Synthesis** | Turning the RTL into a list of cells and the wires between them. |
| **Netlist** | That list of cells and wires. |
| **Place and route** | Deciding where every cell goes and drawing the wires. |
| **Hardening** | The whole trip from RTL to a finished layout. |
| **GDS** | The finished layout file, which is the drawing the factory uses. |
| **PDK** | The factory's kit of rules and building blocks. Kairos uses IHP's 130nm CMOS5L process. |
| **Tile** | Tiny Tapeout's unit of chip area. Kairos uses 8x4 tiles. |
| **Precheck** | Tiny Tapeout's automatic checks that a layout can be accepted. |
| **DRC** | A check that the layout follows the factory's drawing rules. |
| **LVS** | A check that the layout matches the netlist. |
| **Antenna check** | A check that no wire will collect enough charge during manufacturing to damage the chip. |
| **Setup / hold** | Two timing rules. A signal has to arrive early enough before a tick (setup) and stay still long enough after it (hold). |
| **Corner** | A set of conditions to test, such as hot with low voltage (slow) or cold with high voltage (fast). |
| **Slack** | How much time is left over after a signal arrives. |
| **Timing closure** | Every signal meets setup and hold in every corner. |

## Checking the chip

| Word | What it means |
| --- | --- |
| **Simulation** | Running the design on a computer to see what it would do. |
| **Golden model** | A separate, simpler version of the chip that is treated as the right answer. |
| **Waveform / pin trace** | A recording of when each pin went high or low. |
| **RTL simulation** | Simulating the code before it's turned into cells. |
| **Gate-level simulation** | Simulating the actual cells, after synthesis. |
| **Co-simulation** | Running the gate-level version and the golden model on the same program and comparing them. |
| **Formal verification** | Using math to prove something about the design instead of trying examples. |
| **Bounded model checking** | Formal checking for only the first few cycles. |
| **k-induction** | A way to prove something for every cycle: show it's true at the start, then show it stays true from one step to the next. |
| **Unconstrained** | The input can be anything at all. |
| **Counterexample** | A specific case the formal tool found where the claim is false. |
| **CI** | Tests that run automatically on GitHub after every push. |
