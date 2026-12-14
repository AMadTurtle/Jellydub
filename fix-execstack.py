#!/usr/bin/env python3
"""Clear the 'executable stack' flag on shared libraries under a folder.

Some pip wheels (ctranslate2 4.5) are marked as needing an executable stack, which current
Linux/glibc refuse to load ("cannot enable executable stack as shared object requires").
Usage: fix-execstack.py DIR [DIR...]
"""
import os, struct, sys

PT_GNU_STACK, PF_X = 0x6474E551, 1

def fix(path):
    with open(path, "r+b") as f:
        h = f.read(64)
        if h[:4] != b"\x7fELF" or h[4] != 2 or h[5] != 1:   # 64-bit little-endian only
            return False
        phoff, = struct.unpack_from("<Q", h, 0x20)
        phentsize, phnum = struct.unpack_from("<HH", h, 0x36)
        for i in range(phnum):
            off = phoff + i * phentsize
            f.seek(off); ent = f.read(8)
            ptype, flags = struct.unpack("<II", ent)
            if ptype == PT_GNU_STACK and flags & PF_X:
                f.seek(off + 4); f.write(struct.pack("<I", flags & ~PF_X))
                return True
    return False

n = 0
for root in sys.argv[1:]:
    for d, _, files in os.walk(root):
        for name in files:
            if ".so" in name:
                p = os.path.join(d, name)
                if os.path.isfile(p) and not os.path.islink(p) and fix(p):
                    print("  fixed", p); n += 1
print(f"  cleared the executable-stack flag on {n} librar{'y' if n == 1 else 'ies'}")
