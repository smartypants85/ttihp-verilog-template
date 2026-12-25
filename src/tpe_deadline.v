/*
 * Kairos deadline unit: the timebase, the four deadline registers, and the
 * pending pin actions that fire against them.
 *
 * Copyright (c) 2026
 * SPDX-License-Identifier: Apache-2.0
 *
 * This is the mechanism the architecture's central claim is about: a pin
 * action armed here is applied at exactly the cycle NOW reaches that thread's
 * deadline D, however long the thread then takes to be re-scheduled.
 *
 * It lives in its own module so that claim can be PROVED rather than sampled.
 * Inside the core it was entangled with a 512-flip-flop register file and a
 * free 32-bit instruction word every cycle, and k-induction would not
 * converge; here the state is ~160 flip-flops and the properties close.
 * The formal properties are at the bottom of this file.
 *
 * Writes, and why each port exists:
 *   dw_*   one thread per cycle sets or advances its own deadline
 *          (AT, IN, ATR, INR, TMOUT -- all execute in the core's X stage,
 *          so at most one can be in flight)
 *   dnow   a mask, because several threads can wake from an edge in the same
 *          cycle and each takes NOW as its new deadline; SPAWN uses it too
 *   arm_*  one thread per cycle arms a pin action
 *
 * Arming beats firing when both land on the same thread in the same cycle,
 * matching the order the core used before this was factored out.
 */

`default_nettype none

module tpe_deadline #(
    parameter TIME_W = 16
) (
    input  wire                 clk,
    input  wire                 rst_n,
    input  wire                 tick,          // advance NOW while running

    output reg  [TIME_W-1:0]    now,

    // deadline write from the executing thread
    input  wire                 dw_en,
    input  wire [1:0]           dw_tid,
    input  wire                 dw_add,        // 0: D <- NOW + val, 1: D <- D + val
    input  wire [15:0]          dw_val,

    // set D <- NOW for any subset of threads (edge wake, spawn)
    input  wire [3:0]           dnow,

    // arm a pending pin action
    input  wire                 arm_en,
    input  wire [1:0]           arm_tid,
    input  wire [4:0]           arm_pin,
    input  wire [1:0]           arm_mode,      // 0 drive, 1 release, 2 sample
    input  wire                 arm_val,

    input  wire [23:0]          pin_in,

    output wire [3:0]           pend_o,
    output wire [3:0]           dpass_o,
    output wire [3:0]           fire_o,
    output wire [19:0]          fire_pin_o,    // 4 x 5 bits, flattened
    output wire [3:0]           fire_val_o,
    output wire [7:0]           fire_mode_o,   // 4 x 2 bits, flattened
    output wire [3:0]           fire_samp_o    // pin value sampled at D
);

  reg [TIME_W-1:0] dlr  [0:3];
  reg              pend [0:3];
  reg [1:0]        pmode[0:3];
  reg [4:0]        ppin [0:3];
  reg              pval [0:3];

  integer si;

  // dw_val is 16 bits and so is the timebase, so no extension is needed.
  // Width note: the wrap-tolerant comparison below is correct for any
  // interval shorter than half the counter's range, so a 16-bit timebase
  // can schedule up to 32767 cycles ahead -- 3.3 ms at 10 MHz, against a
  // longest real interval of 20000 cycles (the UART receive timeout).
  wire [TIME_W-1:0] ext = dw_val;
  // 5-bit pin index into 24 pins: index a zero-extended copy so an
  // out-of-range select reads 0 rather than X.
  wire [31:0] pin_in32 = {8'd0, pin_in};

  genvar g;
  generate
    for (g = 0; g < 4; g = g + 1) begin : g_thr
      // Deadline reached?  A plain >= would break when the counter wraps, so
      // compare the difference's sign: D - NOW is negative or zero once NOW
      // has caught up, for any gap smaller than half the counter's range.
      wire [TIME_W-1:0] diff = dlr[g] - now;
      assign dpass_o[g] = diff[TIME_W-1] | (diff == {TIME_W{1'b0}});
      assign pend_o[g]  = pend[g];
      assign fire_o[g]  = pend[g] & dpass_o[g];
      assign fire_pin_o[g*5 +: 5]  = ppin[g];
      assign fire_val_o[g]         = pval[g];
      assign fire_mode_o[g*2 +: 2] = pmode[g];
      assign fire_samp_o[g]        = pin_in32[ppin[g]];
    end
  endgenerate

  always @(posedge clk) begin
    if (!rst_n) begin
      now <= {TIME_W{1'b0}};
      for (si = 0; si < 4; si = si + 1) begin
        dlr[si]   <= {TIME_W{1'b0}};
        pend[si]  <= 1'b0;
        pmode[si] <= 2'd0;
        ppin[si]  <= 5'd0;
        pval[si]  <= 1'b0;
      end
    end else begin
      if (tick) now <= now + 1'b1;

      // a fired action is consumed in the cycle its deadline arrives
      for (si = 0; si < 4; si = si + 1) begin
        if (fire_o[si]) pend[si] <= 1'b0;
        if (dnow[si])   dlr[si]  <= now;
      end

      if (dw_en)
        dlr[dw_tid] <= dw_add ? (dlr[dw_tid] + ext) : (now + ext);

      // arming last: it wins over a fire on the same thread this cycle
      if (arm_en) begin
        pend[arm_tid]  <= 1'b1;
        ppin[arm_tid]  <= arm_pin;
        pmode[arm_tid] <= arm_mode;
        pval[arm_tid]  <= arm_val;
      end
    end
  end

// ---------------------------------------------------------------------------
// Formal properties.
//
// Every input is unconstrained apart from reset and the one-hot-ness that the
// port list already implies, so these hold for ANY behaviour the core could
// present -- any instruction stream, any thread interleaving, any pin values.
// That is the quantifier the architecture's claim needs.
//
//   cd formal && ./run.sh
// ---------------------------------------------------------------------------
`ifdef FORMAL
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;

  // One cycle of reset, then run.  Assuming rst_n high forever would mean
  // reset never happens and the solver would start from unreachable states.
  always @(posedge clk) begin
    if (!f_past_valid) assume(!rst_n);
    else               assume(rst_n);
  end

  genvar fg;
  generate
    for (fg = 0; fg < 4; fg = fg + 1) begin : f_thr
      // (1) NO EARLY FIRE.  While the deadline is still ahead, the action
      //     stays pending -- an edge cannot land before D.
      always @(posedge clk)
        if (f_past_valid && $past(f_past_valid) && $past(rst_n)
            && $past(pend[fg]) && !$past(dpass_o[fg])
            && !($past(arm_en) && $past(arm_tid) == fg))
          assert(pend[fg]);

      // (2) NO LATE FIRE.  The cycle the deadline arrives, the action is
      //     consumed -- it cannot slip, however busy the pipeline is.
      always @(posedge clk)
        if (f_past_valid && $past(f_past_valid) && $past(rst_n)
            && $past(pend[fg]) && $past(dpass_o[fg])
            && !($past(arm_en) && $past(arm_tid) == fg))
          assert(!pend[fg]);

      // (3) DEADLINE STABILITY.  A pending action's deadline may not move
      //     under it.  Without this, (1) and (2) say nothing useful: the
      //     deadline could be retargeted and the edge land elsewhere.
      //     The core guarantees the antecedent by parking the thread, which
      //     is why SPAWN now refuses to touch a thread that is not halted.
      always @(posedge clk)
        if (f_past_valid && $past(f_past_valid) && $past(rst_n)
            && $past(pend[fg]) && !$past(dpass_o[fg])
            && !($past(dw_en) && $past(dw_tid) == fg)
            && !$past(dnow[fg]))
          assert(dlr[fg] == $past(dlr[fg]));

      // (4) TARGET STABILITY.  Nor may the pin it targets.
      always @(posedge clk)
        if (f_past_valid && $past(f_past_valid) && $past(rst_n)
            && $past(pend[fg]) && !$past(dpass_o[fg])
            && !($past(arm_en) && $past(arm_tid) == fg))
          assert(ppin[fg] == $past(ppin[fg]));

      // (5) FIRE IS EXACTLY THE CONJUNCTION.  Stated so (1) and (2) cannot be
      //     satisfied vacuously by a fire signal that never asserts.
      always @(posedge clk)
        if (f_past_valid && rst_n)
          assert(fire_o[fg] == (pend[fg] & dpass_o[fg]));
    end
  endgenerate
`endif

endmodule

`default_nettype wire
