/*
 * TPE-1 core: four hardware threads sharing one two-stage pipeline.
 *
 * Copyright (c) 2026
 * SPDX-License-Identifier: Apache-2.0
 *
 * Timing lives in each thread's deadline register D, not in instruction
 * counts.  A timed instruction parks its thread until NOW reaches D and then
 * acts in that cycle, so an edge lands at D however long the thread waited to
 * be issued.  That is what lets two protocols with unrelated bit periods
 * share one pipeline without either drifting.
 *
 * Pipeline: F drives the instruction-memory address, X decodes and executes
 * one cycle later.  Instruction memory is a synchronous read, so a thread
 * already in X is masked out of F's selection -- its PC is not updated yet.
 * With two or more runnable threads round-robin fills every slot; a lone
 * runnable thread issues every other cycle, which costs nothing because
 * protocol timing comes from D rather than from how many cycles the
 * arithmetic between two edges happened to take.
 *
 * Blocking instructions (WAITD, DRIVE, SAMPLE, EDGE, SHOUT, SHIN) park the
 * thread WITHOUT advancing its PC and re-execute on wake.  That keeps the
 * register file at a single write port: only the instruction in X ever writes
 * a register, never the wake logic.  An earlier draft wrote results from the
 * wake path and would have needed six write ports.
 */

`default_nettype none

module tpe_core #(
    parameter PC_W   = 9,      // 512 instruction slots
    parameter TIME_W = 24      // cycle counter; wraps every 0.28s at 60 MHz
) (
    input  wire                 clk,
    input  wire                 rst_n,
    input  wire                 run,        // low while the host loads

    output wire [PC_W-1:0]      imem_addr,
    input  wire [31:0]          imem_data,

    input  wire [23:0]          pin_in,
    output reg  [23:0]          pin_drv,
    output reg  [23:0]          pin_oe,

    output reg                  sh_start,
    output reg                  sh_is_out,
    output reg  [15:0]          sh_data,
    output reg  [4:0]           sh_pin,
    output reg  [4:0]           sh_clkpin,
    output reg                  sh_clken,
    output reg  [3:0]           sh_nbits,
    output reg                  sh_order,
    output reg  [15:0]          sh_div,
    input  wire                 sh_busy,
    input  wire                 sh_done,
    input  wire [15:0]          sh_result
);

  // ---------------------------------------------------------------- opcodes
  localparam [5:0] OP_NOP=6'h00, OP_HALT=6'h01, OP_YIELD=6'h02, OP_RET=6'h03,
                   OP_WAITD=6'h04,
                   OP_AT=6'h08, OP_IN=6'h0A, OP_ATR=6'h0C, OP_INR=6'h0D,
                   OP_MOV=6'h10, OP_MOVI=6'h11, OP_ADD=6'h13, OP_ADDI=6'h14,
                   OP_SUB=6'h15, OP_SUBI=6'h16, OP_AND=6'h17, OP_OR=6'h18,
                   OP_XOR=6'h19, OP_SHL=6'h1A, OP_SHR=6'h1B, OP_CMP=6'h1C,
                   OP_CMPI=6'h1D, OP_NOT=6'h1E, OP_TST=6'h1F,
                   OP_BIND=6'h20, OP_DRIVE=6'h21, OP_DRIVEI=6'h22,
                   OP_SAMPLE=6'h23, OP_EDGE=6'h24, OP_TMOUT=6'h25,
                   OP_HIZ=6'h26, OP_NOWR=6'h27,
                   OP_SHCFG=6'h30, OP_SHCLK=6'h31, OP_SHOUT=6'h32,
                   OP_SHIN=6'h33,
                   OP_JMP=6'h38, OP_BEQ=6'h39, OP_BNE=6'h3A, OP_BCS=6'h3B,
                   OP_BCC=6'h3C, OP_CALL=6'h3D, OP_SPAWN=6'h3E;

  // Park reasons are distinct states, not one overloaded PARK.  Sharing a
  // state between "waiting for my deadline" and "waiting for the shift
  // engine" let a thread wake on dpass and re-issue SHOUT before busy rose,
  // running the same shift twice.
  localparam [2:0] ST_HALT=3'd0, ST_RUN=3'd1, ST_PARK_D=3'd2,
                   ST_PARK_E=3'd3, ST_PARK_S=3'd4;

  // ------------------------------------------------------------ thread state
  reg [15:0]       regs [0:31];       // {tid, rnum}, one write port
  reg [PC_W-1:0]   pcr  [0:3];
  reg [PC_W-1:0]   lrr  [0:3];
  reg [TIME_W-1:0] dlr  [0:3];        // deadline register D
  reg [2:0]        tst  [0:3];
  reg              fz   [0:3];
  reg              fc   [0:3];
  reg [4:0]        wpin [0:3];
  reg [1:0]        wedg [0:3];
  reg [15:0]       wts  [0:3];        // timestamp captured at wake
  reg              edone[0:3];        // a blocking event has completed
  reg              etmo [0:3];        // that completion was a timeout
  reg              tmo  [0:3];        // timeout armed for the next EDGE
  // Pending pin action, applied by hardware at exactly D.
  // An instruction that waited for D and then drove would land the edge at
  // D plus however long the thread took to be re-selected, which varies with
  // contention from other threads -- measured as a 522-cycle bit against a
  // 521-cycle one.  Arming a slot and letting the comparator fire it keeps
  // the edge exact.  The deadline is the thread's own D, so this costs nine
  // bits per thread and no new comparator.
  reg              pend [0:3];
  reg [1:0]        pmode[0:3];        // 0 drive, 1 release, 2 sample
  reg [4:0]        ppin [0:3];
  reg              pval [0:3];

  reg [TIME_W-1:0] now;
  reg [23:0]       pin_q;

  reg [4:0] port_pin [0:7];
  reg [1:0] port_dir [0:7];

  reg [4:0]  shclk_pin;
  reg        shclk_en;
  reg [3:0]  cfg_nbits;
  reg        cfg_order;
  reg [15:0] cfg_div;
  reg [1:0]  sh_owner;
  reg [15:0] sh_latch;

  // separate loop variables: sharing one integer between a combinational and
  // a clocked block makes the tool infer a flip-flop for the loop counter
  integer ci;   // combinational: round-robin select
  integer si;   // sequential: reset and wake loops

  reg  [1:0] x_tid;
  reg        x_valid;

  // ------------------------------------------------ deadline and wake per thread
  wire [3:0] runnable, wake, edge_hit, dpass;
  genvar g;
  generate
    for (g = 0; g < 4; g = g + 1) begin : g_thr
      wire [TIME_W-1:0] diff = dlr[g] - now;
      assign dpass[g] = diff[TIME_W-1] | (diff == {TIME_W{1'b0}});
      wire cur  = pin_in[wpin[g]];
      wire prv  = pin_q[wpin[g]];
      wire rose =  cur & ~prv;
      wire fell = ~cur &  prv;
      assign edge_hit[g] = (wedg[g] == 2'd1) ? rose :
                           (wedg[g] == 2'd0) ? fell : (rose | fell);
      assign wake[g] =
          (tst[g] == ST_PARK_D) ? (pend[g] ? 1'b0 : dpass[g])
        : (tst[g] == ST_PARK_E) ? (edge_hit[g] | (tmo[g] & dpass[g]))
        : (tst[g] == ST_PARK_S) ? edone[g] : 1'b0;
      assign runnable[g] = (tst[g] == ST_RUN) | wake[g];
    end
  endgenerate

  // round robin, skipping whichever thread is still in X
  reg [1:0] rr, sel_tid;
  reg       sel_valid;
  always @(*) begin
    sel_valid = 1'b0;
    sel_tid   = rr;
    for (ci = 0; ci < 4; ci = ci + 1) begin
      if (!sel_valid && runnable[rr + ci[1:0]] &&
          !(x_valid && ((rr + ci[1:0]) == x_tid))) begin
        sel_valid = 1'b1;
        sel_tid   = rr + ci[1:0];
      end
    end
  end

  assign imem_addr = pcr[sel_tid];

  // --------------------------------------------------------------- X: decode
  wire [15:0] ibase = imem_data[15:0];
  wire [15:0] iext  = imem_data[31:16];
  wire [5:0]  op    = ibase[15:10];
  wire [2:0]  f_rd  = ibase[9:7];
  wire [2:0]  f_rs  = ibase[6:4];
  wire [2:0]  f_prt = ibase[9:7];
  wire [1:0]  f_tid = ibase[8:7];
  wire        f_bit = ibase[0];
  wire [1:0]  f_edg = ibase[3:2];
  wire [4:0]  f_pin = ibase[6:2];
  wire [1:0]  f_dir = ibase[1:0];
  wire [3:0]  f_sh  = ibase[3:0];
  wire [3:0]  f_nb  = ibase[7:4];
  wire        f_ord = ibase[0];

  wire [15:0] rv_d = regs[{x_tid, f_rd}];
  wire [15:0] rv_s = regs[{x_tid, f_rs}];
  wire [4:0]  xpin = port_pin[f_prt];
  wire [TIME_W-1:0] xdiff = dlr[x_tid] - now;
  wire        xdpass = xdiff[TIME_W-1] | (xdiff == {TIME_W{1'b0}});

  // ALU: the only writer of the register file
  reg [15:0] wr_val;
  reg        wr_en;
  reg [2:0]  wr_rd;
  always @(*) begin
    wr_en  = 1'b0;
    wr_rd  = f_rd;
    wr_val = 16'd0;
    case (op)
      OP_MOV:  begin wr_val = rv_s;        wr_en = 1'b1; end
      OP_MOVI: begin wr_val = iext;        wr_en = 1'b1; end
      OP_ADD:  begin wr_val = rv_d + rv_s; wr_en = 1'b1; end
      OP_ADDI: begin wr_val = rv_d + iext; wr_en = 1'b1; end
      OP_SUB:  begin wr_val = rv_d - rv_s; wr_en = 1'b1; end
      OP_SUBI: begin wr_val = rv_d - iext; wr_en = 1'b1; end
      OP_AND:  begin wr_val = rv_d & rv_s; wr_en = 1'b1; end
      OP_OR:   begin wr_val = rv_d | rv_s; wr_en = 1'b1; end
      OP_XOR:  begin wr_val = rv_d ^ rv_s; wr_en = 1'b1; end
      OP_SHL:  begin wr_val = rv_d << f_sh; wr_en = 1'b1; end
      OP_SHR:  begin wr_val = rv_d >> f_sh; wr_en = 1'b1; end
      OP_NOT:  begin wr_val = ~rv_d;       wr_en = 1'b1; end
      OP_NOWR: begin wr_val = now[15:0];   wr_en = 1'b1; end
      OP_SAMPLE: if (edone[x_tid]) begin
                   wr_val = wts[x_tid]; wr_en = 1'b1; wr_rd = f_rs;
                 end
      OP_EDGE: if (edone[x_tid]) begin
                   wr_val = wts[x_tid];  wr_en = 1'b1; wr_rd = f_rs;
                 end
      OP_SHIN: if (edone[x_tid]) begin
                   wr_val = sh_latch;    wr_en = 1'b1; wr_rd = f_rs;
                 end
      default: ;
    endcase
  end

  wire cmp_z = (op == OP_TST)  ? ((rv_d & iext) == 16'd0)
             : (op == OP_CMPI) ? (rv_d == iext) : (rv_d == rv_s);
  wire cmp_c = (op == OP_CMPI) ? (rv_d >= iext) : (rv_d >= rv_s);

  // which instructions block, and are they ready to retire?
  // arming instructions hand the pin action to the comparator and park
  wire arm_pin  = (op == OP_DRIVE) | (op == OP_DRIVEI) | (op == OP_HIZ);
  wire is_timed = (op == OP_WAITD);
  wire is_event = (op == OP_EDGE)  | (op == OP_SHOUT) | (op == OP_SHIN)
                | (op == OP_SAMPLE);
  wire park_now = (is_timed & ~xdpass) | (is_event & ~edone[x_tid]);
  wire retire   = x_valid & ~park_now;

  wire taken = (op == OP_JMP) | (op == OP_CALL)
             | ((op == OP_BEQ) & fz[x_tid]) | ((op == OP_BNE) & ~fz[x_tid])
             | ((op == OP_BCS) & fc[x_tid]) | ((op == OP_BCC) & ~fc[x_tid]);

  // ------------------------------------------------------------- sequential
  always @(posedge clk) begin
    if (!rst_n) begin
      now       <= {TIME_W{1'b0}};
      pin_drv   <= 24'd0;
      pin_oe    <= 24'd0;
      pin_q     <= 24'd0;
      rr        <= 2'd0;
      x_valid   <= 1'b0;
      x_tid     <= 2'd0;
      sh_start  <= 1'b0;
      sh_is_out <= 1'b0;
      sh_data   <= 16'd0;
      sh_pin    <= 5'd0;
      sh_clkpin <= 5'd0;
      sh_clken  <= 1'b0;
      sh_nbits  <= 4'd7;
      sh_order  <= 1'b0;
      sh_div    <= 16'd1;
      sh_owner  <= 2'd0;
      sh_latch  <= 16'd0;
      shclk_pin <= 5'd0;
      shclk_en  <= 1'b0;
      cfg_nbits <= 4'd7;
      cfg_order <= 1'b0;
      cfg_div   <= 16'd1;
      for (si = 0; si < 32; si = si + 1) regs[si] <= 16'd0;
      for (si = 0; si < 4; si = si + 1) begin
        pcr[si]   <= {PC_W{1'b0}};
        lrr[si]   <= {PC_W{1'b0}};
        dlr[si]   <= {TIME_W{1'b0}};
        tst[si]   <= (si == 0) ? ST_RUN : ST_HALT;
        fz[si]    <= 1'b0;
        fc[si]    <= 1'b0;
        wpin[si]  <= 5'd0;
        wedg[si]  <= 2'd0;
        wts[si]   <= 16'd0;
        edone[si] <= 1'b0;
        etmo[si]  <= 1'b0;
        tmo[si]   <= 1'b0;
        pend[si]  <= 1'b0;
        pmode[si] <= 2'd0;
        ppin[si]  <= 5'd0;
        pval[si]  <= 1'b0;
      end
      for (si = 0; si < 8; si = si + 1) begin
        port_pin[si] <= 5'd0;
        port_dir[si] <= 2'd0;
      end
    end else if (!run) begin
      // held in load: thread 0 parked at address 0, the rest halted
      now     <= {TIME_W{1'b0}};
      x_valid <= 1'b0;
      for (si = 0; si < 4; si = si + 1) begin
        pcr[si] <= {PC_W{1'b0}};
        tst[si] <= (si == 0) ? ST_RUN : ST_HALT;
      end
    end else begin
      now      <= now + 1'b1;
      pin_q    <= pin_in;
      sh_start <= 1'b0;

      // ---- fire pending pin actions at exactly D
      for (si = 0; si < 4; si = si + 1) begin
        if (pend[si] && dpass[si]) begin
          pend[si] <= 1'b0;
          case (pmode[si])
            2'd0: begin                                   // drive
              pin_drv[ppin[si]] <= pval[si];
              pin_oe[ppin[si]]  <= 1'b1;
            end
            2'd1: pin_oe[ppin[si]] <= 1'b0;               // release
            default: begin                                // sample
              wts[si]   <= {15'd0, pin_in[ppin[si]]};
              edone[si] <= 1'b1;
            end
          endcase
        end
      end

      // ---- capture completion of blocking events (one writer per thread)
      for (si = 0; si < 4; si = si + 1) begin
        if ((tst[si] == ST_PARK_E) &&
            (edge_hit[si] | (tmo[si] & dpass[si]))) begin
          wts[si]   <= now[15:0];
          edone[si] <= 1'b1;
          etmo[si]  <= tmo[si] & ~edge_hit[si];
          dlr[si]   <= now;
          tmo[si]   <= 1'b0;
          tst[si]   <= ST_RUN;
        end
      end
      if (sh_done) begin
        sh_latch        <= sh_result;
        edone[sh_owner] <= 1'b1;
        tst[sh_owner]   <= ST_RUN;
      end

      // ---- F -> X handoff
      x_valid <= sel_valid;
      x_tid   <= sel_tid;
      if (sel_valid) rr <= sel_tid + 2'd1;

      // ---- X
      if (x_valid) begin
        if (park_now) begin
          tst[x_tid] <= (op == OP_EDGE) ? ST_PARK_E : ST_PARK_D;
          if (op == OP_SAMPLE) begin
            pend[x_tid]  <= 1'b1;
            pmode[x_tid] <= 2'd2;
            ppin[x_tid]  <= xpin;
          end
          if (op == OP_EDGE) begin
            wpin[x_tid] <= xpin;
            wedg[x_tid] <= f_edg;
          end
          if ((op == OP_SHOUT) || (op == OP_SHIN)) begin
            tst[x_tid] <= ST_PARK_S;
            if (!sh_busy) begin
              sh_start  <= 1'b1;
              sh_is_out <= (op == OP_SHOUT);
              sh_data   <= rv_s;
              sh_pin    <= xpin;
              sh_clkpin <= shclk_pin;
              sh_clken  <= shclk_en;
              sh_nbits  <= cfg_nbits;
              sh_order  <= cfg_order;
              sh_div    <= cfg_div;
              sh_owner  <= x_tid;
            end
          end
        end else begin
          // Retiring returns the thread to RUN.  `runnable` is derived from
          // the park reason, so a thread left in PARK_D re-parks against
          // whatever its deadline now holds -- an `IN` that pushes D forward
          // would freeze the thread for a whole bit period.  Later
          // assignments below override this for HALT and for instructions
          // that park on purpose.
          tst[x_tid] <= ST_RUN;
          if (wr_en) regs[{x_tid, wr_rd}] <= wr_val;
          if (is_event) edone[x_tid] <= 1'b0;      // consume the completion
          if ((op == OP_CMP) || (op == OP_CMPI)) begin
            fz[x_tid] <= cmp_z;
            fc[x_tid] <= cmp_c;
          end
          if (op == OP_TST)  fz[x_tid] <= cmp_z;
          if (op == OP_EDGE) fc[x_tid] <= etmo[x_tid];

          case (op)
            OP_HALT:  tst[x_tid] <= ST_HALT;
            OP_AT:    dlr[x_tid] <= now + {{(TIME_W-16){1'b0}}, iext};
            OP_IN:    dlr[x_tid] <= dlr[x_tid] + {{(TIME_W-16){1'b0}}, iext};
            OP_ATR:   dlr[x_tid] <= now + {{(TIME_W-16){1'b0}}, rv_s};
            OP_INR:   dlr[x_tid] <= dlr[x_tid] + {{(TIME_W-16){1'b0}}, rv_s};
            OP_TMOUT: begin
              dlr[x_tid] <= now + {{(TIME_W-16){1'b0}}, iext};
              tmo[x_tid] <= 1'b1;
            end
            OP_BIND: begin
              port_pin[f_prt] <= f_pin;
              port_dir[f_prt] <= f_dir;
              // Output enable is per pin, so binding a port IN must NOT
              // disturb a pin another port already drives -- the UART
              // loopback binds one OUT and one IN port to the same wire.
              //   dir 1 OUT    : drive, idle high
              //   dir 3 OUTLOW : drive, idle low
              //   dir 2 BIDIR  : release, the pull-up owns the line
              //   dir 0 IN     : record the mapping only, touch nothing
              if (f_dir == 2'd1) begin
                pin_oe[f_pin]  <= 1'b1;
                pin_drv[f_pin] <= 1'b1;
              end else if (f_dir == 2'd3) begin
                pin_oe[f_pin]  <= 1'b1;
                pin_drv[f_pin] <= 1'b0;
              end else if (f_dir == 2'd2) begin
                pin_oe[f_pin]  <= 1'b0;
              end
            end
            OP_DRIVE, OP_DRIVEI, OP_HIZ: begin
              pend[x_tid]  <= 1'b1;
              ppin[x_tid]  <= xpin;
              pval[x_tid]  <= (op == OP_DRIVE) ? rv_s[0] : f_bit;
              pmode[x_tid] <= (op == OP_HIZ) ? 2'd1 : 2'd0;
              tst[x_tid]   <= ST_PARK_D;
            end
            OP_SHCFG: begin
              cfg_nbits <= f_nb;
              cfg_order <= f_ord;
              cfg_div   <= iext;
            end
            OP_SHCLK: begin shclk_pin <= xpin; shclk_en <= 1'b1; end
            // SPAWN only starts a HALTED thread.  Writing pcr/dlr
            // unconditionally let a spawn retarget the deadline of a thread
            // that already had a pin action armed, moving an edge that was
            // supposed to be exact -- found by the formal deadline-stability
            // property, which explores arbitrary instruction streams.
            OP_SPAWN: if (tst[f_tid] == ST_HALT) begin
              pcr[f_tid] <= iext[PC_W-1:0];
              dlr[f_tid] <= now;
              tst[f_tid] <= ST_RUN;
            end
            default: ;
          endcase

          if (op == OP_RET)   pcr[x_tid] <= lrr[x_tid];
          else if (taken) begin
            if (op == OP_CALL) lrr[x_tid] <= pcr[x_tid] + 1'b1;
            pcr[x_tid] <= iext[PC_W-1:0];
          end else             pcr[x_tid] <= pcr[x_tid] + 1'b1;
        end
      end
    end
  end

  wire _unused = &{retire, port_dir[0], etmo[1], 1'b0};

// ---------------------------------------------------------------------------
// Formal properties.
//
// `imem_data` is left unconstrained, so a proof here holds for EVERY possible
// instruction stream, not just the programs in programs/.  That is the
// quantifier the architecture's central claim needs: "for every program and
// every thread interleaving".
//
// Run with:  cd formal && ./run.sh
// ---------------------------------------------------------------------------
`ifdef FORMAL
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;

  // Reset for exactly one cycle, then run.  Assuming rst_n high forever
  // would mean reset never happens, letting the solver start from an
  // arbitrary unreachable state -- e.g. a pending pin action on a thread
  // simultaneously parked on an edge, which no program can produce.  The
  // first counterexamples this setup produced were exactly that artefact.
  always @(posedge clk) begin
    if (!f_past_valid) assume(!rst_n);
    else               assume(rst_n);
  end
  // The host is not holding the core in program-load while we reason about
  // run-time timing.
  always @(posedge clk) assume(run);

  genvar fg;
  generate
    for (fg = 0; fg < 4; fg = fg + 1) begin : f_thr
      // (1) NO EARLY FIRE.  A pin action whose deadline has not arrived must
      //     still be pending next cycle.  This is what forbids an edge from
      //     landing before D.
      always @(posedge clk)
        if (f_past_valid && $past(f_past_valid)
            && $past(pend[fg]) && !$past(dpass[fg]))
          assert(pend[fg]);

      // (2) NO LATE FIRE.  Once the deadline has arrived, a pending action is
      //     consumed in that cycle -- it cannot slip to a later one, however
      //     many other threads are competing for issue slots.
      always @(posedge clk)
        if (f_past_valid && $past(f_past_valid)
            && $past(pend[fg]) && $past(dpass[fg]))
          assert(!pend[fg]);

      // (3) DEADLINE STABILITY.  While an action is pending, its deadline may
      //     not move.  Without this, (1) and (2) would be vacuous: something
      //     could retarget D under a pending action and the edge would land
      //     somewhere else entirely.
      always @(posedge clk)
        if (f_past_valid && $past(f_past_valid)
            && $past(pend[fg]) && !$past(dpass[fg]))
          assert(dlr[fg] == $past(dlr[fg]));

      // (4) The pin a pending action targets may not move either.
      always @(posedge clk)
        if (f_past_valid && $past(f_past_valid)
            && $past(pend[fg]) && !$past(dpass[fg]))
          assert(ppin[fg] == $past(ppin[fg]));
    end
  endgenerate
`endif

endmodule

`default_nettype wire
