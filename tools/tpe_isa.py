"""Kairos instruction set: encoding tables, assembler, decoder.

Shared by the assembler and the golden-model simulator so the two can never
disagree about what a word means.

Encoding
--------
One instruction per 32-bit slot:

    31..16  imm / address  (the "ext" field)
    15..10  opcode
     9..7   rd / port / tid
     6..4   rs / rd for port-format instructions
     3..0   sub-field (bit, edge, dir, shift amount)

Fixing the slot at 32 bits wastes some instruction-memory bits, which are
cheap inside an SRAM macro, and buys a single-cycle fetch with no
variable-length state machine, which is expensive in standard cells.  It also
means every immediate is a full 16 bits, so there is exactly one immediate
source for the hardware decoder to mux.

Pin map, fixed by the Tiny Tapeout top-level interface:

    0..7    ui_in[0..7]    input only
    8..15   uo_out[0..7]   output only
    16..23  uio[0..7]      bidirectional

ui_in[0..2] are reserved for the host program loader and are not bindable.
"""

# name: (opcode, format)
#
# formats
#   N    no operands
#   R    rd, rs
#   RS   rd
#   RI   rd, imm16            immediate in ext
#   RSH  rd, #shift           shift amount in the 4-bit sub-field
#   T    imm16                immediate in ext
#   TR   rs
#   P    port, rs
#   PB   port, #bit
#   PR   port, rd             destination register in 6..4
#   PE   port, rd, edge
#   PN   port
#   BND  port, #pin, dir
#   A    address              in ext
#   SP   #tid, address        in ext
#   SH   #nbits, order, #div  nbits/order in base, div in ext

OPS = {
    # control
    "NOP":    (0x00, "N"),
    "HALT":   (0x01, "N"),
    "YIELD":  (0x02, "N"),
    "RET":    (0x03, "N"),
    "WAITD":  (0x04, "N"),

    # deadline control -- the core of the architecture
    "AT":     (0x08, "T"),      # D = NOW + imm
    "IN":     (0x0A, "T"),      # D = D + imm
    "ATR":    (0x0C, "TR"),     # D = NOW + rs
    "INR":    (0x0D, "TR"),     # D = D + rs

    # data movement / ALU
    "MOV":    (0x10, "R"),
    "MOVI":   (0x11, "RI"),
    "ADD":    (0x13, "R"),
    "ADDI":   (0x14, "RI"),
    "SUB":    (0x15, "R"),
    "SUBI":   (0x16, "RI"),
    "AND":    (0x17, "R"),
    "OR":     (0x18, "R"),
    "XOR":    (0x19, "R"),
    "SHL":    (0x1A, "RSH"),
    "SHR":    (0x1B, "RSH"),
    "CMP":    (0x1C, "R"),
    "CMPI":   (0x1D, "RI"),
    "NOT":    (0x1E, "RS"),
    "TST":    (0x1F, "RI"),

    # timed port I/O
    "BIND":   (0x20, "BND"),
    "DRIVE":  (0x21, "P"),
    "DRIVEI": (0x22, "PB"),
    "SAMPLE": (0x23, "PR"),
    "EDGE":   (0x24, "PE"),
    "TMOUT":  (0x25, "T"),
    "HIZ":    (0x26, "PN"),
    "NOWR":   (0x27, "RS"),

    # shift engine
    "SHCFG":  (0x30, "SH"),
    "SHCLK":  (0x31, "PN"),
    "SHOUT":  (0x32, "P"),
    "SHIN":   (0x33, "PR"),

    # branches
    "JMP":    (0x38, "A"),
    "BEQ":    (0x39, "A"),
    "BNE":    (0x3A, "A"),
    "BCS":    (0x3B, "A"),
    "BCC":    (0x3C, "A"),
    "CALL":   (0x3D, "A"),
    "SPAWN":  (0x3E, "SP"),
}

BY_OPCODE = {v[0]: (k, v[1]) for k, v in OPS.items()}

EDGES = {"FALL": 0, "RISE": 1, "BOTH": 2}
DIRS = {"IN": 0, "OUT": 1, "BIDIR": 2, "OUTLOW": 3}
ORDERS = {"LSB": 0, "MSB": 1}

PIN_IN = range(0, 8)
PIN_OUT = range(8, 16)
PIN_BIDIR = range(16, 24)
LOAD_PINS = (0, 1, 2)

IMEM_WORDS = 80


class AsmError(Exception):
    pass


def _reg(tok):
    t = tok.strip().lower()
    if not t.startswith("r") or not t[1:].isdigit():
        raise AsmError("expected a register like r3, got %r" % tok)
    n = int(t[1:])
    if not 0 <= n <= 7:
        raise AsmError("register out of range: %r" % tok)
    return n


def _port(tok):
    t = tok.strip().lower()
    if not t.startswith("p") or not t[1:].isdigit():
        raise AsmError("expected a port like P2, got %r" % tok)
    n = int(t[1:])
    if not 0 <= n <= 7:
        raise AsmError("port out of range: %r" % tok)
    return n


def _split(line):
    line = line.split(";")[0].strip()
    if not line:
        return None, []
    if ":" in line:
        head, _, rest = line.partition(":")
        if not rest.strip():
            return "label", [head.strip()]
        return "label+", [head.strip(), rest.strip()]
    parts = line.replace(",", " ").split()
    return parts[0].upper(), parts[1:]


def assemble(source, consts=None):
    """Two-pass assemble. Returns (words, symbols, listing).

    words are 32-bit instruction slots.
    """
    consts = dict(consts or {})
    flat, pending = [], []
    for ln, raw in enumerate(source.splitlines(), 1):
        mnem, ops = _split(raw)
        while mnem == "label+":
            pending.append(ops[0])
            mnem, ops = _split(ops[1])
        if mnem is None:
            continue
        if mnem == "label":
            pending.append(ops[0])
            continue
        if mnem == ".EQU":
            if len(ops) != 2:
                raise AsmError("line %d: .equ needs a name and a value" % ln)
            consts[ops[0].upper()] = _value(ops[1], consts, ln)
            continue
        flat.append((ln, mnem, ops, pending))
        pending = []

    symbols = {}
    for addr, (ln, mnem, ops, labels) in enumerate(flat):
        if mnem not in OPS:
            raise AsmError("line %d: unknown instruction %r" % (ln, mnem))
        for lab in labels:
            symbols[lab.upper()] = addr
    for lab in pending:
        symbols[lab.upper()] = len(flat)

    if len(flat) > IMEM_WORDS:
        raise AsmError("program is %d instructions; instruction memory holds %d"
                       % (len(flat), IMEM_WORDS))

    words, listing = [], []
    for addr, (ln, mnem, ops, _labels) in enumerate(flat):
        w = _encode(mnem, ops, consts, symbols, ln)
        listing.append((addr, w, ln, mnem, ops))
        words.append(w)
    return words, symbols, listing


def _value(tok, consts, ln):
    t = tok.strip().lstrip("#")
    neg = t.startswith("-")
    if neg:
        t = t[1:]
    try:
        if t.lower().startswith("0x"):
            v = int(t, 16)
        elif t.lower().startswith("0b"):
            v = int(t, 2)
        elif t.isdigit():
            v = int(t)
        else:
            key = t.upper()
            if key not in consts:
                raise AsmError("line %d: unknown constant %r" % (ln, tok))
            v = consts[key]
    except ValueError:
        raise AsmError("line %d: cannot parse number %r" % (ln, tok))
    return -v if neg else v


def _resolve(tok, consts, symbols, ln):
    key = tok.strip().lstrip("#").upper()
    if symbols is not None and key in symbols:
        return symbols[key]
    return _value(tok, consts, ln)


def _encode(mnem, ops, consts, symbols, ln):
    op, fmt = OPS[mnem]

    def need(n):
        if len(ops) != n:
            raise AsmError("line %d: %s takes %d operand(s), got %d"
                           % (ln, mnem, n, len(ops)))

    def slot(base, ext=0):
        return (base & 0xFFFF) | ((ext & 0xFFFF) << 16)

    base = op << 10

    if fmt == "N":
        need(0)
        return slot(base)

    if fmt == "R":
        need(2)
        return slot(base | (_reg(ops[0]) << 7) | (_reg(ops[1]) << 4))

    if fmt == "RS":
        need(1)
        return slot(base | (_reg(ops[0]) << 7))

    if fmt == "RI":
        need(2)
        return slot(base | (_reg(ops[0]) << 7),
                    _resolve(ops[1], consts, symbols, ln))

    if fmt == "RSH":
        need(2)
        n = _value(ops[1], consts, ln)
        if not 1 <= n <= 15:
            raise AsmError("line %d: %s amount must be 1..15" % (ln, mnem))
        return slot(base | (_reg(ops[0]) << 7) | n)

    if fmt == "T":
        need(1)
        return slot(base, _resolve(ops[0], consts, symbols, ln))

    if fmt == "TR":
        need(1)
        return slot(base | (_reg(ops[0]) << 4))

    if fmt == "P":
        need(2)
        return slot(base | (_port(ops[0]) << 7) | (_reg(ops[1]) << 4))

    if fmt == "PB":
        need(2)
        bit = _value(ops[1], consts, ln)
        if bit not in (0, 1):
            raise AsmError("line %d: DRIVEI takes 0 or 1" % ln)
        return slot(base | (_port(ops[0]) << 7) | bit)

    if fmt == "PR":
        need(2)
        return slot(base | (_port(ops[0]) << 7) | (_reg(ops[1]) << 4))

    if fmt == "PE":
        need(3)
        e = ops[2].strip().upper()
        if e not in EDGES:
            raise AsmError("line %d: edge must be RISE, FALL or BOTH" % ln)
        return slot(base | (_port(ops[0]) << 7) | (_reg(ops[1]) << 4)
                    | (EDGES[e] << 2))

    if fmt == "PN":
        need(1)
        return slot(base | (_port(ops[0]) << 7))

    if fmt == "BND":
        need(3)
        pin = _value(ops[1], consts, ln)
        if not 0 <= pin < 24:
            raise AsmError("line %d: pin %d out of range 0..23" % (ln, pin))
        d = ops[2].strip().upper()
        if d not in DIRS:
            raise AsmError("line %d: direction must be IN, OUT, OUTLOW or "
                           "BIDIR" % ln)
        if pin in LOAD_PINS:
            raise AsmError("line %d: pin %d is reserved for the program loader "
                           "(ui_in[0..2]); bind pins 3..23" % (ln, pin))
        if DIRS[d] == 0 and pin in PIN_OUT:
            raise AsmError("line %d: pin %d is uo_out[%d], output only -- "
                           "cannot BIND it IN" % (ln, pin, pin - 8))
        if DIRS[d] in (1, 3) and pin in PIN_IN:
            raise AsmError("line %d: pin %d is ui_in[%d], input only -- "
                           "cannot BIND it OUT" % (ln, pin, pin))
        if DIRS[d] == 2 and pin not in PIN_BIDIR:
            raise AsmError("line %d: pin %d cannot be BIDIR; only uio pins "
                           "16..23 are bidirectional" % (ln, pin))
        return slot(base | (_port(ops[0]) << 7) | (pin << 2) | DIRS[d])

    if fmt == "A":
        need(1)
        return slot(base, _resolve(ops[0], consts, symbols, ln))

    if fmt == "SP":
        need(2)
        tid = _value(ops[0], consts, ln)
        if not 0 <= tid <= 3:
            raise AsmError("line %d: thread id must be 0..3" % ln)
        return slot(base | (tid << 7), _resolve(ops[1], consts, symbols, ln))

    if fmt == "SH":
        need(3)
        nbits = _value(ops[0], consts, ln)
        order = ops[1].strip().upper()
        div = _value(ops[2], consts, ln)
        if not 1 <= nbits <= 16:
            raise AsmError("line %d: SHCFG nbits must be 1..16" % ln)
        if order not in ORDERS:
            raise AsmError("line %d: SHCFG order must be LSB or MSB" % ln)
        if not 1 <= div <= 0xFFFF:
            raise AsmError("line %d: SHCFG div must be 1..65535" % ln)
        return slot(base | ((nbits - 1) << 4) | ORDERS[order], div)

    raise AsmError("line %d: internal: unhandled format %r" % (ln, fmt))


def decode(words, pc):
    """Decode the instruction at pc. Returns (name, fields)."""
    w = words[pc]
    base = w & 0xFFFF
    ext = (w >> 16) & 0xFFFF
    op = (base >> 10) & 0x3F
    if op not in BY_OPCODE:
        raise ValueError("bad opcode 0x%02X at %d" % (op, pc))
    name, fmt = BY_OPCODE[op]
    return name, {
        "rd": (base >> 7) & 7,
        "rs": (base >> 4) & 7,
        # port-format instructions carry the port in 9..7 and their
        # destination register in 6..4
        "rdp": (base >> 4) & 7,
        "port": (base >> 7) & 7,
        "tid": (base >> 7) & 3,
        "bit": base & 1,
        "edge": (base >> 2) & 3,
        "pin": (base >> 2) & 0x1F,
        "dir": base & 3,
        "sh": base & 0xF,
        "nbits": ((base >> 4) & 0xF) + 1,
        "order": base & 1,
        "ext": ext,
        "fmt": fmt,
    }


def disasm(words, pc):
    name, f = decode(words, pc)
    fmt = f["fmt"]
    if fmt in ("RI",):
        return "%-7s r%d, #%d" % (name, f["rd"], f["ext"])
    if fmt == "T":
        return "%-7s #%d" % (name, f["ext"])
    if fmt == "A":
        return "%-7s %d" % (name, f["ext"])
    if fmt == "R":
        return "%-7s r%d, r%d" % (name, f["rd"], f["rs"])
    if fmt == "RSH":
        return "%-7s r%d, #%d" % (name, f["rd"], f["sh"])
    if fmt == "BND":
        rev = {v: k for k, v in DIRS.items()}
        return "%-7s P%d, #%d, %s" % (name, f["port"], f["pin"],
                                      rev[f["dir"]])
    if fmt in ("P", "PR"):
        return "%-7s P%d, r%d" % (name, f["port"], f["rs"])
    if fmt == "PB":
        return "%-7s P%d, #%d" % (name, f["port"], f["bit"])
    if fmt == "PN":
        return "%-7s P%d" % (name, f["port"])
    return name


def main(argv=None):
    """Assemble a .tpe file and save it as hex, one instruction per line."""
    import argparse
    import os
    import sys

    ap = argparse.ArgumentParser(
        prog="tpe_isa.py",
        description="Assemble a Kairos program into a hex file.")
    ap.add_argument("source", help="the .tpe program")
    ap.add_argument("-o", "--output",
                    help="where to save it (default: the source name with "
                         ".hex, in the current folder)")
    ap.add_argument("-l", "--listing", action="store_true",
                    help="also print each instruction next to its hex")
    args = ap.parse_args(argv)

    stem = os.path.splitext(os.path.basename(args.source))[0]
    out = args.output or stem + ".hex"
    try:
        with open(args.source) as fh:
            words, _symbols, listing = assemble(fh.read())
        if not words:
            raise AsmError("no instructions in %s" % args.source)
        if os.path.exists(out) and os.path.samefile(out, args.source):
            raise AsmError("the output would overwrite the source")
        with open(out, "w") as fh:
            fh.write("".join("%08x\n" % w for w in words))
    except (AsmError, OSError) as e:
        sys.exit("error: %s" % e)

    if args.listing:
        for addr, w, _ln, mnem, ops in listing:
            print("%2d  %08x  %s" % (addr, w, (mnem + " " + ", ".join(ops)).strip()))
    print("saved %s: %d of %d instructions" % (out, len(words), IMEM_WORDS))


if __name__ == "__main__":
    main()
