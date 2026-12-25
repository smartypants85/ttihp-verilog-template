/*
 * Kairos -- Timed Protocol Engine, a reprogrammable protocol emulator.
 *
 * Copyright (c) 2026
 * SPDX-License-Identifier: Apache-2.0
 *
 * Top level for Tiny Tapeout, 8x4 tiles on IHP CMOS5L.
 *
 * Pin map
 * -------
 *   ui_in[0]    LOAD_SCK    host program-load clock
 *   ui_in[1]    LOAD_MOSI   host program-load data
 *   ui_in[2]    LOAD_CS     low while loading; the core runs when it is high
 *   ui_in[3..7] general-purpose inputs           (Kairos pins 3..7)
 *   uo_out[0..7] general-purpose outputs         (Kairos pins 8..15)
 *   uio[0..7]   general-purpose bidirectional    (Kairos pins 16..23)
 *
 * A program binds ports to Kairos pins 3..23.  ui_in[0..2] are reserved for the
 * loader so a running program cannot fight the host for them; the assembler
 * refuses to bind them.
 *
 * Program loading: hold LOAD_CS low, then clock 32-bit instruction words in
 * MSB first on the rising edge of LOAD_SCK.  Words land at consecutive
 * addresses from 0.  Releasing LOAD_CS starts the core at address 0.
 * Tiny Tapeout powers a deselected design down and it loses all state, so the
 * host reloads after every reselect -- which is why the loader is a first
 * class part of the design rather than a debug afterthought.
 */

`default_nettype none

module tt_um_smartypants85_kairos (
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);

  localparam PC_W = 7;   // 128 instruction slots

  // ------------------------------------------------------- host program load
  reg [1:0] sck_sync, cs_sync;
  always @(posedge clk) begin
    if (!rst_n) begin
      sck_sync <= 2'b00;
      cs_sync  <= 2'b11;
    end else begin
      sck_sync <= {sck_sync[0], ui_in[0]};
      cs_sync  <= {cs_sync[0],  ui_in[2]};
    end
  end

  wire sck_rise = (sck_sync == 2'b01);
  wire cs_low   =  ~cs_sync[1];
  wire cs_fall  = (cs_sync == 2'b10);
  wire cs_rise  = (cs_sync == 2'b01);

  reg [31:0]     ld_sr;
  reg [4:0]      ld_cnt;
  reg [PC_W-1:0] ld_addr;
  reg            ld_we;
  reg            running;

  always @(posedge clk) begin
    if (!rst_n) begin
      ld_sr   <= 32'd0;
      ld_cnt  <= 5'd0;
      ld_addr <= {PC_W{1'b0}};
      ld_we   <= 1'b0;
      running <= 1'b0;
    end else begin
      ld_we <= 1'b0;
      if (cs_fall) begin
        ld_cnt  <= 5'd0;
        ld_addr <= {PC_W{1'b0}};
        running <= 1'b0;
      end else if (cs_rise) begin
        running <= 1'b1;
      end else if (cs_low && sck_rise) begin
        ld_sr <= {ld_sr[30:0], ui_in[1]};
        if (ld_cnt == 5'd31) begin
          ld_cnt <= 5'd0;
          ld_we  <= 1'b1;
        end else begin
          ld_cnt <= ld_cnt + 1'b1;
        end
      end
      if (ld_we) ld_addr <= ld_addr + 1'b1;
    end
  end

  // the 32nd bit is still in ld_sr's LSB position when ld_we fires
  wire [31:0] ld_word = ld_sr;

  // ------------------------------------------------------------------ memory
  wire [PC_W-1:0] imem_addr;
  wire [31:0]     imem_data;

  tpe_imem #(.ADDR_W(PC_W), .DEPTH(80)) u_imem (
      .clk   (clk),
      .raddr (imem_addr),
      .rdata (imem_data),
      .we    (ld_we),
      .waddr (ld_addr),
      .wdata (ld_word)
  );

  // -------------------------------------------------------------- pin fabric
  wire [23:0] core_drv, core_oe;
  wire [23:0] sh_drv,   sh_oe;

  // the shift engine's pins win over the core's while it is running
  wire [23:0] pin_oe  = core_oe | sh_oe;
  wire [23:0] pin_drv = (sh_drv & sh_oe) | (core_drv & ~sh_oe);

  // resolved pin values the design can sample.  Inputs come from the pads;
  // outputs read back what we drive, so SAMPLE works on any bound pin.
  wire [23:0] pin_in = {uio_in, pin_drv[15:8], ui_in};
  // 5-bit pin index into 24 pins: zero-extend so an out-of-range dynamic
  // select reads 0 rather than X.
  wire [31:0] pin_in32 = {8'd0, pin_in};

  assign uo_out  = pin_drv[15:8];
  assign uio_out = pin_drv[23:16];
  assign uio_oe  = pin_oe[23:16];

  // ------------------------------------------------------------------- core
  wire        sh_start, sh_is_out, sh_clken, sh_order, sh_busy, sh_done;
  wire [15:0] sh_data, sh_div, sh_result;
  wire [4:0]  sh_pin, sh_clkpin;
  wire [3:0]  sh_nbits;

  tpe_core #(.PC_W(PC_W), .TIME_W(16)) u_core (
      .clk       (clk),
      .rst_n     (rst_n),
      .run       (running),
      .imem_addr (imem_addr),
      .imem_data (imem_data),
      .pin_in    (pin_in),
      .pin_drv   (core_drv),
      .pin_oe    (core_oe),
      .sh_start  (sh_start),
      .sh_is_out (sh_is_out),
      .sh_data   (sh_data),
      .sh_pin    (sh_pin),
      .sh_clkpin (sh_clkpin),
      .sh_clken  (sh_clken),
      .sh_nbits  (sh_nbits),
      .sh_order  (sh_order),
      .sh_div    (sh_div),
      .sh_busy   (sh_busy),
      .sh_done   (sh_done),
      .sh_result (sh_result)
  );

  tpe_shift u_shift (
      .clk        (clk),
      .rst_n      (rst_n),
      .start      (sh_start),
      .is_out     (sh_is_out),
      .data       (sh_data),
      .pin        (sh_pin),
      .clkpin     (sh_clkpin),
      .clken      (sh_clken),
      .nbits      (sh_nbits),
      .order      (sh_order),
      .div        (sh_div),
      .pin_sample (pin_in32[sh_pin]),
      .busy       (sh_busy),
      .done       (sh_done),
      .result     (sh_result),
      .drv        (sh_drv),
      .oe         (sh_oe)
  );

  // uo_out pins are always driven so they have no enable bits, and ui_in
  // pins are inputs we never drive -- those slices are unread by design.
  // Collected here because the flow lints with warnings as errors.
  wire _unused = &{ena, pin_oe[7:0], pin_oe[15:8], pin_drv[7:0], 1'b0};

endmodule

`default_nettype wire
