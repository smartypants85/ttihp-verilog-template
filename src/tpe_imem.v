/*
 * TPE-1 instruction memory: 512 x 32, synchronous read, one write port.
 *
 * Copyright (c) 2026
 * SPDX-License-Identifier: Apache-2.0
 *
 * Written behaviourally so the RTL simulates and synthesises before the IHP
 * SRAM macro goes in.  At 512 x 32 this is 16 kbit, which is far too large to
 * leave as flip-flops in the final design -- replacing this module with an
 * SRAM macro (plus the ExtendPowerStripes step in the power grid) is a
 * scheduled integration step, not an afterthought.  The interface is already
 * the one a single-port macro gives: address registered, data out one cycle
 * later, no combinational read path.
 */

`default_nettype none

module tpe_imem #(
    parameter ADDR_W = 9,
    parameter DEPTH  = 512
) (
    input  wire               clk,
    input  wire [ADDR_W-1:0]  raddr,
    output reg  [31:0]        rdata,

    input  wire               we,
    input  wire [ADDR_W-1:0]  waddr,
    input  wire [31:0]        wdata
);

  reg [31:0] mem [0:DEPTH-1];

  always @(posedge clk) begin
    if (we) mem[waddr] <= wdata;
    rdata <= mem[raddr];
  end

endmodule

`default_nettype wire
