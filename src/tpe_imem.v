/*
 * Kairos instruction memory: 80 x 32, synchronous read, one write port.
 *
 * Copyright (c) 2026
 * SPDX-License-Identifier: Apache-2.0
 *
 * Written behaviourally so the RTL simulates and synthesises before the IHP
 * SRAM macro goes in.  80 x 32 is 2.5 kbit, which synthesises to 2,560
 * flip-flops.  512 x 32 was 16,384 and 128 x 32 was 4,096; at 130nm a
 * flip-flop array this size also fans a 32-bit write bus out to every word,
 * and that congestion is what makes place-and-route grind.  The largest
 * program here is 64 instructions, so 80 leaves headroom; an SRAM macro is how this grows past that without spending
 * flip-flops, and docs/sram-integration.md covers the swap.  The interface is already
 * the one a single-port macro gives: address registered, data out one cycle
 * later, no combinational read path.
 */

`default_nettype none

module tpe_imem #(
    parameter ADDR_W = 7,
    parameter DEPTH  = 80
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
