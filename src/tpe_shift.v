/*
 * TPE-1 shift engine: serialises or deserialises up to 16 bits with an
 * optional generated clock.
 *
 * Copyright (c) 2026
 * SPDX-License-Identifier: Apache-2.0
 *
 * Timing per bit, matching the golden model exactly:
 *
 *   data changes at the start of the bit
 *   clock rises  div cycles later   (input is sampled on this edge)
 *   clock falls  div cycles after that, which starts the next bit
 *
 * That is SPI mode 0 when the clock idles low.  The engine drives its own
 * pins through drv/oe masks that the top level merges over the core's, so a
 * whole byte costs the issuing thread two instructions.
 */

`default_nettype none

module tpe_shift (
    input  wire        clk,
    input  wire        rst_n,

    input  wire        start,
    input  wire        is_out,
    input  wire [15:0] data,
    input  wire [4:0]  pin,
    input  wire [4:0]  clkpin,
    input  wire        clken,
    input  wire [3:0]  nbits,     // encoded as n-1
    input  wire        order,     // 0 = LSB first, 1 = MSB first
    input  wire [15:0] div,
    input  wire        pin_sample,  // resolved value of the data pin, for SHIN

    output reg         busy,
    output reg         done,      // one cycle pulse as the last bit retires
    output reg  [15:0] result,
    output wire [23:0] drv,
    output wire [23:0] oe
);

  reg [15:0] sr;
  reg [15:0] cnt;
  reg [3:0]  bit_i;
  reg [3:0]  n_latch;
  reg        ord_latch;
  reg        out_latch;
  reg [4:0]  pin_latch;
  reg [4:0]  clk_latch;
  reg        clken_latch;
  reg [15:0] div_latch;
  reg        phase;              // 0 = clock low half, 1 = clock high half
  reg        d_val;
  reg        c_val;

  // which bit of the source word this position takes
  wire [3:0] src_i = ord_latch ? (n_latch - bit_i) : bit_i;
  wire       cur_bit = sr[src_i];

  // pin masks: only driven while the engine is running
  wire [23:0] data_mask = (busy & out_latch) ? (24'd1 << pin_latch) : 24'd0;
  wire [23:0] clk_mask  = (busy & clken_latch) ? (24'd1 << clk_latch) : 24'd0;
  assign oe  = data_mask | clk_mask;
  assign drv = (d_val ? data_mask : 24'd0) | (c_val ? clk_mask : 24'd0);

  always @(posedge clk) begin
    if (!rst_n) begin
      busy        <= 1'b0;
      done        <= 1'b0;
      result      <= 16'd0;
      sr          <= 16'd0;
      cnt         <= 16'd0;
      bit_i       <= 4'd0;
      n_latch     <= 4'd0;
      ord_latch   <= 1'b0;
      out_latch   <= 1'b0;
      pin_latch   <= 5'd0;
      clk_latch   <= 5'd0;
      clken_latch <= 1'b0;
      div_latch   <= 16'd1;
      phase       <= 1'b0;
      d_val       <= 1'b0;
      c_val       <= 1'b0;
    end else begin
      done <= 1'b0;

      if (start && !busy) begin
        busy        <= 1'b1;
        sr          <= data;
        n_latch     <= nbits;
        ord_latch   <= order;
        out_latch   <= is_out;
        pin_latch   <= pin;
        clk_latch   <= clkpin;
        clken_latch <= clken;
        div_latch   <= div;
        bit_i       <= 4'd0;
        cnt         <= div;
        phase       <= 1'b0;
        c_val       <= 1'b0;
        result      <= 16'd0;
        // first data bit goes out immediately
        d_val       <= order ? data[nbits] : data[0];
      end else if (busy) begin
        if (cnt > 16'd1) begin
          cnt <= cnt - 1'b1;
        end else begin
          cnt <= div_latch;
          if (!phase) begin
            // rising clock edge: sample on the way in
            phase <= 1'b1;
            c_val <= 1'b1;
            if (!out_latch) result[src_i] <= pin_sample;
          end else begin
            phase <= 1'b0;
            c_val <= 1'b0;
            if (bit_i == n_latch) begin
              busy  <= 1'b0;
              done  <= 1'b1;
              d_val <= 1'b0;
            end else begin
              bit_i <= bit_i + 1'b1;
              d_val <= ord_latch ? sr[n_latch - (bit_i + 1'b1)]
                                 : sr[bit_i + 1'b1];
            end
          end
        end
      end
    end
  end

endmodule

`default_nettype wire
