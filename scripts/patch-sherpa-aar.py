#!/usr/bin/env python3
"""Make the vendored sherpa-onnx AAR compatible with the public ONNX Runtime AAR.

sherpa-onnx v1.13.5 bundles its own ``libonnxruntime.so`` (symbol version
``VERS_1.27.1``) and the public Maven artifact publishes 1.27.0
(``VERS_1.27.0``). Packaging both copies makes the ORT Java JNI fail to resolve
``OrtGetApiBase`` (or makes sherpa crash at recognizer creation).

This script:
  1. removes ``jni/<abi>/libonnxruntime.so`` from the sherpa AAR so only the
     Maven ONNX Runtime copy is packaged (16 KB aligned, pickFirst no longer
     picks an incompatible copy);
  2. rewrites the version requirement ``VERS_1.27.1`` to ``VERS_1.27.0`` in
     sherpa's native libraries, including the ELF GNU hash, so they bind to
     the public 1.27.0 runtime.

Usage: python3 scripts/patch-sherpa-aar.py path/to/sherpa-onnx-v1.13.5.aar
Idempotent: a patched AAR can be passed again without further changes.
"""

import os
import struct
import sys
import zipfile

OLD_VERSION = b"VERS_1.27.1"
NEW_VERSION = b"VERS_1.27.0"
RUNTIME_LIB = "libonnxruntime.so"


def elf_hash(data):
    h = 0
    for byte in data:
        h = (h << 4) + byte
        high = h & 0xF0000000
        if high:
            h ^= high >> 24
        h &= ~high & 0xFFFFFFFF
    return h & 0xFFFFFFFF


def sections(data):
    """Return {section_name: (offset, size, link)} for a little-endian ELF file."""
    is64 = data[4] == 2
    if is64:
        e_shoff = struct.unpack_from("<Q", data, 0x28)[0]
        e_shentsize = struct.unpack_from("<H", data, 0x3A)[0]
        e_shnum = struct.unpack_from("<H", data, 0x3C)[0]
        e_shstrndx = struct.unpack_from("<H", data, 0x3E)[0]
        fmt = "<IIQQQQIIQQ"
    else:
        e_shoff = struct.unpack_from("<I", data, 0x20)[0]
        e_shentsize = struct.unpack_from("<H", data, 0x2E)[0]
        e_shnum = struct.unpack_from("<H", data, 0x30)[0]
        e_shstrndx = struct.unpack_from("<H", data, 0x32)[0]
        fmt = "<IIIIIIIIII"

    def header(index):
        off = e_shoff + index * e_shentsize
        name, _typ, _flags, _addr, offset, size, link, _info, _align, _entsize = (
            struct.unpack_from(fmt, data, off)
        )
        return name, offset, size, link

    _, str_off, str_size, _ = header(e_shstrndx)
    strtab = data[str_off : str_off + str_size]

    def cstr(offset):
        end = strtab.find(b"\0", offset)
        return strtab[offset:end].decode("utf-8", "replace")

    return {cstr(header(i)[0]): header(i)[1:] for i in range(e_shnum)}, cstr, strtab


def patch_elf(data):
    info, _cstr, _strtab = sections(data)
    if ".dynstr" not in info:
        return data, 0
    dsoff = info[".dynstr"][0]
    mutable = bytearray(data)
    patches = 0

    def name_at(offset):
        end = data.find(b"\0", dsoff + offset)
        return data[dsoff + offset : end]

    if ".gnu.version_r" in info:
        off, size, _link = info[".gnu.version_r"]
        end = off + size
        while off + 16 <= end:
            _ver, cnt, _file, aux_off, next_off = struct.unpack_from("<HHIII", data, off)
            aux = off + aux_off
            for _ in range(cnt):
                _hash, _flags, _other, name_off, aux_next = struct.unpack_from(
                    "<IHHII", data, aux
                )
                if name_at(name_off) == OLD_VERSION:
                    struct.pack_into("<I", mutable, aux, elf_hash(NEW_VERSION))
                    mutable[dsoff + name_off : dsoff + name_off + len(OLD_VERSION)] = NEW_VERSION
                    patches += 1
                if aux_next == 0:
                    break
                aux += aux_next
            if next_off == 0:
                break
            off += next_off

    if ".gnu.version_d" in info:
        off, size, _link = info[".gnu.version_d"]
        end = off + size
        while off + 20 <= end:
            _ver, _flags, _ndx, cnt, _hash, aux_off, next_off = struct.unpack_from(
                "<HHHHIII", data, off
            )
            aux = off + aux_off
            for _ in range(cnt):
                name_off, aux_next = struct.unpack_from("<II", data, aux)
                if name_at(name_off) == OLD_VERSION:
                    struct.pack_into("<I", mutable, off + 12, elf_hash(NEW_VERSION))
                    mutable[dsoff + name_off : dsoff + name_off + len(OLD_VERSION)] = NEW_VERSION
                    patches += 1
                if aux_next == 0:
                    break
                aux += aux_next
            if next_off == 0:
                break
            off += next_off

    return bytes(mutable).replace(OLD_VERSION, NEW_VERSION), patches


def main(aar):
    tmp = aar + ".patched"
    removed = 0
    patched = 0
    with zipfile.ZipFile(aar, "r") as zin, zipfile.ZipFile(
        tmp, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            name = item.filename
            if name.startswith("jni/") and name.endswith("/" + RUNTIME_LIB):
                removed += 1
                continue
            data = zin.read(name)
            if name.startswith("jni/") and name.endswith(".so") and OLD_VERSION in data:
                data, count = patch_elf(data)
                patched += count
            zout.writestr(item, data)
    os.replace(tmp, aar)
    print(
        "patched %s: removed %d bundled ORT libs, rewrote %d version requirements to %s"
        % (aar, removed, patched, NEW_VERSION.decode())
    )
    if patched == 0 and removed == 0:
        print("warning: AAR appears to be unmodified already")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
