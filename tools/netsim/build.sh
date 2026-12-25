#!/bin/sh
# Build the gate-level simulator: synthesise, flatten, compile the netlist to C.
#
# Needs only yosys (pip install yowasp-yosys) and a C compiler. No Verilog
# simulator is required, which is the point -- see docs/verification.md.
#
# Intermediates go in build/ rather than /tmp: the WASM yosys build can only
# see the working directory and below.
set -e
cd "$(dirname "$0")/../.."
mkdir -p build
PROBES="${PROBES:-u_core.now,u_core.dlr[0],u_core.pend[0],u_core.tst[0],u_core.pcr[0],u_shift.busy,u_shift.out_latch}"

cat > build/tpe_imem_bb.v <<'BB'
(* blackbox *)
module tpe_imem #(parameter ADDR_W = 7, parameter DEPTH = 80) (
    input  wire clk, input wire [ADDR_W-1:0] raddr, output reg [31:0] rdata,
    input  wire we, input wire [ADDR_W-1:0] waddr, input wire [31:0] wdata);
endmodule
BB

cat > build/net.ys <<YS
read_verilog build/tpe_imem_bb.v
read_verilog src/tpe_deadline.v
read_verilog src/tpe_shift.v
read_verilog src/tpe_core.v
read_verilog src/tt_um_smartypants85_kairos.v
hierarchy -check -top tt_um_smartypants85_kairos
synth -top tt_um_smartypants85_kairos -flatten
dfflegalize -cell \$_DFF_P_ 01 -cell \$_DFFE_PP_ 01
opt_clean
write_json build/net.json
stat
YS

echo "== synthesising =="
if command -v yosys >/dev/null 2>&1; then
  yosys -q -s build/net.ys -l build/net.log
else
  python3 -c "from yowasp_yosys import run_yosys; import sys; sys.exit(run_yosys(['-q','-s','build/net.ys','-l','build/net.log']))"
fi
if grep -qE '^ERROR' build/net.log; then grep -E '^ERROR' build/net.log; exit 1; fi
grep -E '^ +[0-9]+ cells' build/net.log | tail -1

echo "== generating C =="
python3 -I tools/netsim/gen_csim.py build/net.json tools/netsim/csim_net.c "$PROBES"

echo "== compiling =="
${CC:-cc} -O2 -w -o tools/netsim/csim tools/netsim/csim_net.c tools/netsim/csim_main.c
echo "built tools/netsim/csim"
