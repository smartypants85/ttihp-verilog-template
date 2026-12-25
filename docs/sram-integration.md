# Giving Kairos more program memory

Right now a program can be at most 80 instructions long. This page explains why, and what it
would take to raise the limit. Nothing here is needed for the current chip to work. If you hit
a word you don't know, look in the [glossary](glossary.md).

## Why it's 80

The program is stored in `src/tpe_imem.v`, which holds 80 instructions of 32 bits each. It's
built from flip-flops, and one flip-flop stores one bit. 80 x 32 is **2,560 flip-flops**.

It used to hold 512 instructions. That took 16,384 flip-flops, plus roughly 12,000 more cells
(muxes) just to pick which one to read. The design went past 30,000 cells, and the memory
alone was over the 8x4 tile budget. Shrinking it to 80 is what let the layout tools finish. The
finished layout now fills 34.5% of its area.

The largest program here is 64 instructions (`programs/concurrent.tpe`), so there are 16 to
spare. Anything longer than 80 needs a different kind of memory.

That would be an **SRAM macro**, a ready-made memory block from the factory. It fits far more
bits in the same space than flip-flops do. The swap hasn't been done, because it can't be
tested without the factory's design kit (the PDK) and the layout tools (LibreLane).

## Why the rest of the chip is ready for it

`tpe_imem` already behaves the way a single-port SRAM macro does:

- You give it an address, and the data comes out one cycle later.
- There's no way to get the data in the same cycle.
- Only the program loader writes to it, through one write port.

The chip has a two-stage pipeline *because* of this. Stage F sends the address and stage X uses
the data one cycle later. The logic in `tpe_core.v` doesn't have to change. The work is in
`tpe_imem.v` and the LibreLane settings, plus the size numbers in step 2 below.

## How to do the swap

These steps are for someone doing the layout work, so they're more technical.

1. **Pick the macro.** The IHP CMOS5L SRAM macros come with the PDK. Tiny Tapeout has a CMOS5L
   SRAM example, and Ken Pettit wrote a walkthrough that covers the RTL, the LibreLane settings,
   Metal4 power and the final checks. Get the macro's real port names from there. This page
   leaves them out on purpose, because they would be guesses.

2. **Match the size.** Use whatever standard depth the macro comes in, instead of trying to get
   exactly 80. Two narrower macros side by side are fine. The FAQ says the only limit on the
   number of macros is area. Then update three numbers to match the new depth:
   - `IMEM_WORDS` in `tools/tpe_isa.py` (the assembler already enforces this limit)
   - `DEPTH` on the `tpe_imem` instance in `tt_um_smartypants85_kairos.v`
   - `PC_W`, the number of bits in an address, which is 7 now

3. **Keep the `ExtendPowerStripes` step.** This is the known trap. The tool that draws the power
   wires cuts them around macros. That can leave the macro with no power, or fail precheck on the
   power pins. Tiny Tapeout's CMOS5L SRAM example has an `ExtendPowerStripes` step that fixes it.
   A custom `pdn_cfg.tcl` is fine, but it still needs that step.

4. **Don't change only the LEF.** The LEF is a short summary of the macro that says where its
   power pins are. The GDS is the real drawing. The top level of the chip connects power wherever
   the LEF says, so if the two disagree, the design can have no power and still pass precheck. The
   FAQ specifically asks people not to do this.

5. **Check it afterwards.** LVS (the check that the layout matches the netlist) has to pass. The
   IR-drop report, which shows how power spreads through the chip, has to show every VPWR and VGND
   shape connected. The Magic tool will report drawing-rule (DRC) errors *inside* the macro, and
   that's expected. The final check uses KLayout. It's fine to let the build continue past Magic's
   DRC errors as long as every one of them is inside the macro.

## Keeping the tests working

The gate-level simulator in `tools/netsim/` treats `tpe_imem` as a black box and does the memory
part in C. It never used the flip-flop version, so it keeps working after the swap.
`tools/netsim/build.sh` makes the black box by itself.

The cocotb tests can also run on the finished gates. The `GATES=yes` option in `test/Makefile`
loads the simulation models that come with the PDK, and it already handles the macro.

The one thing to check again is **reset**. An SRAM macro holds random values when it powers up, so
a program has to be loaded before the chip starts running. The `running` signal takes care of this
by staying low until `LOAD_CS` goes high. The test `test_reset_is_clean` in `test/test.py` checks
that none of the two-way pins (`uio`) are driven after reset.
