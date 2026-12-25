"""Makes the tests' disk image from boot.S and kernel.c, with gcc and ld."""

import shutil
import subprocess
from pathlib import Path

from twinloop import box_vm

HERE = Path(__file__).parent
KERNEL_SECTORS = 64
LAYOUT = """SECTIONS {
  . = %s;
  .all : { *(.first) *(.text*) *(.rodata*) *(.data*) }
  .bss : { bss_start = .; *(.bss*) *(COMMON) bss_end = .; }
  /DISCARD/ : { *(.note*) *(.comment*) *(.eh_frame*) }
}"""
FLAGS = ["-m32", "-ffreestanding", "-fno-pic", "-fno-stack-protector", "-fcf-protection=none", "-fno-asynchronous-unwind-tables",
         "-mno-sse", "-mno-mmx", "-O1", "-nostdlib", "-Wall", f"-DKERNEL_SECTORS={KERNEL_SECTORS}",
         f"-DSTICK_ROOT={box_vm.ROOT}", f"-DSTICK_DATA={box_vm.DATA}"]


def build(work: Path) -> bytes:
    """1 MB: the boot sector, the kernel after it, and a counter in sector 100."""
    for tool in ("gcc", "ld"):
        assert shutil.which(tool), f"these tests make their own disk image: install {tool}"
    parts = []
    for name, start in (("boot.S", "0x7c00"), ("kernel.c", "0x10000")):
        obj, script, out = (work / f"{name}{end}" for end in (".o", ".ld", ".bin"))
        script.write_text(LAYOUT % start)
        for argv in (["gcc", *FLAGS, "-c", str(HERE / name), "-o", str(obj)],
                     ["ld", "-m", "elf_i386", "-T", str(script), "--oformat", "binary", "-o", str(out), str(obj)]):
            r = subprocess.run(argv, capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
        parts.append(out.read_bytes())
    boot, kernel = parts
    assert len(boot) == 512 and len(kernel) <= KERNEL_SECTORS * 512, (len(boot), len(kernel))
    return (boot + kernel).ljust(1 << 20, b"\0")
