# Instruction memory: replacing the behavioural model with an SRAM macro

`src/tpe_imem.v` is 80 x 32 behavioural memory, which synthesises to **2,560
flip-flops**. It used to be 512 x 32: that was 16,384 flip-flops plus roughly
12,000 mux cells, which took the design past 30,000 cells and past the 8x4
budget on its own. Shrinking it to 80 words is what made place and route
converge; the hardened design now sits at 34.5% utilisation.

So the SRAM macro is no longer mandatory — it is how program capacity grows.
80 words is a hard ceiling, and the largest program here is 64 instructions
(`programs/concurrent.tpe`), so the headroom is 16 words. Anything bigger needs
this swap. It has not been done, because it cannot be validated without the PDK
and the LibreLane flow.

## Why the interface is already right

`tpe_imem` presents exactly what a single-port macro gives:

- address registered, data valid one cycle later
- no combinational read path
- one write port, used only by the loader

The core's two-stage pipeline exists *because* of this, not the other way
round: stage F drives the address, stage X consumes the data. Nothing in
`tpe_core.v` has to change when the macro goes in. The swap is confined to
`tpe_imem.v` and the LibreLane configuration.

## What the swap needs

1. **Pick the macro.** The IHP CMOS5L SRAM macros ship with the PDK; Tiny
   Tapeout has a CMOS5L SRAM example, and Ken Pettit has written a walkthrough
   covering the RTL, LibreLane config, Metal4 power and sign-off. Follow that
   rather than this file for the macro's actual port names — they are not
   guessed here on purpose.

2. **Match the geometry.** Take whatever depth is stock rather than sizing to
   the current 80 words. Two narrower macros side by side are fine; the FAQ
   confirms there is no limit on the number of macros beyond area. Whatever
   depth lands, raise `IMEM_WORDS` in `tools/tpe_isa.py` and `DEPTH` on the
   `tpe_imem` instance in `tt_um_smartypants85_kairos.v` to match, and widen
   `PC_W` (currently 7) with it — the assembler already enforces the limit.

3. **Keep `ExtendPowerStripes`.** This is the documented landmine. The power
   grid generator cuts its stripes around macros, which can leave the macro
   unpowered or fail precheck on power pins. Tiny Tapeout's CMOS5L SRAM example
   has an `ExtendPowerStripes` step that fixes it. A custom `pdn_cfg.tcl` is
   fine but still needs that step.

4. **Do not patch only the LEF.** The chip's top level places vias wherever the
   LEF says the power pins are, so a LEF that disagrees with the GDS can leave
   the design unpowered while passing precheck. The FAQ asks specifically that
   you don't.

5. **Check afterwards.** LVS must match, and the IR-drop report must show every
   VPWR and VGND shape connected. Magic DRC errors *inside* the macro are
   expected and fine — sign-off uses KLayout, and making Magic DRC non-fatal is
   acceptable while every marker sits inside the macro.

## Keeping verification working across the swap

The gate-level simulator blackboxes `tpe_imem` and models the memory in C, so
`tools/netsim/` keeps working with a macro in place — it never depended on the
behavioural Verilog. `tools/netsim/build.sh` writes the blackbox stub itself.

For cocotb, gate-level runs pull in the PDK cell models through
`test/Makefile`'s `GATES=yes` path, which already handles the macro.

The one thing to re-check after the swap is **reset**: the macro's contents are
undefined at power-up, and the loader must have written a program before the
core runs. `running` is held low until `LOAD_CS` rises, which covers it, and
`test_reset_is_clean` in `test/test.py` asserts nothing is driven before then.
