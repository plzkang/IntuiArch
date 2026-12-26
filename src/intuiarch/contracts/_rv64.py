"""RV64I immediate decoding, arithmetic and branch operations."""
_ECALL, _EBREAK = 0x73, 0x100073


def _imm(rd, rs, imm, load=None):
    op = 0x13 if load is None else (3 | load << 12)
    return op | rd << 7 | rs << 15 | (imm & 4095) << 20


def _alu(rd, rs, rt, xor=False):
    return 0x33 | rd << 7 | xor << 14 | rs << 15 | rt << 20


def _store(base, src, imm, byte=False):
    return (0x23 | (imm & 31) << 7 | (0 if byte else 3 << 12)
            | base << 15 | src << 20 | (imm & 0xfe0) << 20)


def _branch(rs, rt, distance, ne=False):
    return (0x63 | ((distance >> 11) & 1) << 7 | (distance & 30) << 7 | ne << 12
            | rs << 15 | rt << 20 | (distance & 0x7e0) << 20 | (distance & 4096) << 19)


def _signed(value, width):
    return value - (1 << width) if value >> (width - 1) else value
