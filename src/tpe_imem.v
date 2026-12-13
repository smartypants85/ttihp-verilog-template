/*
 * TPE-1 instruction memory: 128 x 32, synchronous read, one write port.
 *
 * Copyright (c) 2026
 * SPDX-License-Identifier: Apache-2.0
 *
 * Written behaviourally so the RTL simulates and synthesises before the IHP
 * SRAM macro goes in.  128 x 32 is 4 kbit, which synthesises to 4,096
 * flip-flops and does fit in 8x4 tiles as logic -- 512 x 32 did not, and
 * cost the first GDS run.  The largest program here is 74 instructions, so
 * 128 is roomy; an SRAM macro is how this grows past that without spending
 * flip-flops, and docs/sram-integration.md covers the swap.  The interface is already
 * the one a single-port macro gives: address registered, data out one cycle
 * later, no combinational read path.
 */

`default_nettype none

module tpe_imem #(
    parameter ADDR_W = 7,
    parameter DEPTH  = 128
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
