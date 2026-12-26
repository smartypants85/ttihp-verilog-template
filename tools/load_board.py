"""Load a program into Kairos on the Tiny Tapeout demo board.

NOT TESTED ON HARDWARE.  No Kairos chip exists yet.  The pin sequence has been
replayed into a simulation of the RTL, but the demo board parts are written
from the Tiny Tapeout SDK's documentation and have never run on a board.

This runs on the demo board (RP2350, MicroPython), not on your computer:

    python3 tpe_isa.py ../programs/uart_loopback.tpe -o kairos.hex
    mpremote fs cp kairos.hex :kairos.hex
    mpremote run load_board.py

Turn all the input DIP switches off first, or they fight the RP2350 for the
loader pins.  See docs/try-your-own.md.
"""

HEX_FILE = "kairos.hex"
PROJECT = "tt_um_smartypants85_kairos"
CLOCK_HZ = 10_000_000
IMEM_WORDS = 80

# ui_in bits used by the loader
LOAD_SCK, LOAD_MOSI, LOAD_CS = 0, 1, 2


def read_hex(path):
    """Read one 32-bit instruction per line, as written by tpe_isa.py -o."""
    words = []
    with open(path) as fh:
        for line in fh:
            line = line.split("//")[0].strip()
            if line:
                words.append(int(line, 16))
    if not words:
        raise ValueError("%s has no instructions in it" % path)
    if len(words) > IMEM_WORDS:
        raise ValueError("%s has %d instructions; the chip holds %d"
                         % (path, len(words), IMEM_WORDS))
    return words


def send_program(ui_in, words):
    """Clock the words in, most significant bit first.

    The chip samples LOAD_MOSI just after LOAD_SCK rises, so the data bit is
    set first and held until the clock is low again.  Each level has to last
    at least 2 chip cycles (200 ns at 10 MHz).  MicroPython is far slower than
    that, so no delays are needed.
    """
    ui_in[LOAD_SCK] = 0
    ui_in[LOAD_CS] = 0                  # stops the chip, address back to 0
    for word in words:
        for b in range(31, -1, -1):
            ui_in[LOAD_MOSI] = (word >> b) & 1
            ui_in[LOAD_SCK] = 1
            ui_in[LOAD_SCK] = 0
    ui_in[LOAD_CS] = 1                  # the program starts here


def main():
    from machine import Pin
    from ttboard.demoboard import DemoBoard
    from ttboard.mode import RPMode

    words = read_hex(HEX_FILE)

    tt = DemoBoard.get()
    tt.reset_project(True)
    getattr(tt.shuttle, PROJECT).enable()
    tt.mode = RPMode.ASIC_RP_CONTROL    # the RP2350 drives ui_in
    tt.uio_oe_pico.value = 0            # and leaves uio to Kairos
    tt.ui_in.value = 1 << LOAD_CS       # loader idle
    tt.reset_project(True)
    tt.clock_project_PWM(CLOCK_HZ)
    tt.reset_project(False)

    # Let go of the inputs a program can use, so that whatever is wired to
    # them can drive them.  The loader pins stay driven: LOAD_CS going low
    # would stop the program.
    for i in range(3, 8):
        getattr(tt.pins, "ui_in%d" % i).mode = Pin.IN

    send_program(tt.ui_in, words)
    print("loaded %d instructions, Kairos is running" % len(words))


if __name__ == "__main__":
    main()
