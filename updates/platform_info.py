"""
Sistema e arquitetura DO PROGRAMA QUE ESTÁ RODANDO (sem Qt), usados para escolher o arquivo certo da Release.

Vale a arquitetura do processo, não a do computador: um executável de 32 bits num Windows de 64 bits continua
recebendo atualizações de 32 bits.
"""

import os
import struct
import sys
import sysconfig

ARCHES = ("x64", "x86", "arm64", "arm")


def os_tag():
    if os.name == "nt":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def arch_tag(platform_name=None, bits=None):
    name = (platform_name or sysconfig.get_platform()).lower()
    bits = bits or struct.calcsize("P") * 8
    if "arm" in name or "aarch64" in name:
        return "arm64" if bits == 64 else "arm"
    return "x64" if bits == 64 else "x86"


_NAME_MARKS = (
    ("arm64", ("arm64", "aarch64")),
    ("x64", ("x64", "x86_64", "x86-64", "amd64", "win64")),
    ("x86", ("x86", "i386", "i686", "win32")),
    ("arm", ("armhf", "armv7")),
)


def arch_of_name(name):
    """Arquitetura indicada no nome de um arquivo da Release, ou None se o nome não disser."""
    padded = str(name).lower()
    for ch in "-_. ":
        padded = padded.replace(ch, "|")
    padded = "|" + padded.replace("x86|64", "x86_64") + "|"
    for arch, marks in _NAME_MARKS:
        if any(f"|{mark}|" in padded for mark in marks):
            return arch
    return None


def arch_of_binary(data):
    """Arquitetura de um executável ELF ou PE (pelo cabeçalho), ou None se não der para saber."""
    if data[:4] == b"\x7fELF" and len(data) >= 20:
        order = "big" if data[5] == 2 else "little"
        return {3: "x86", 62: "x64", 40: "arm", 183: "arm64"}.get(int.from_bytes(data[18:20], order))
    if data[:2] == b"MZ" and len(data) >= 64:
        offset = int.from_bytes(data[60:64], "little")
        if data[offset:offset + 4] == b"PE\0\0":
            machine = int.from_bytes(data[offset + 4:offset + 6], "little")
            return {0x14C: "x86", 0x8664: "x64", 0x1C4: "arm", 0xAA64: "arm64"}.get(machine)
    return None
