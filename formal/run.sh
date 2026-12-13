#!/bin/sh
# Prove the deadline-timing properties with SymbiYosys.
#
# Needs yosys and z3 on PATH. With the WASM yosys from pip:
#   pip install yowasp-yosys z3-solver
# then put a shim named `yosys` on PATH that execs
#   python3 -c 'import sys;from yowasp_yosys import run_yosys;sys.exit(run_yosys(sys.argv[1:]))' "$@"
set -e
cd "$(dirname "$0")"
command -v yosys >/dev/null || { echo "yosys not on PATH"; exit 1; }
command -v z3 >/dev/null || { echo "z3 not on PATH"; exit 1; }
exec ${SBY:-sby} -f timing.sby "$@"
