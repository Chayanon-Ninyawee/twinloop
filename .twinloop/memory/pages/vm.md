# The VM tool

- Built 2026-12-25 (`vm.py` outside, `box_vm.py` in the box, `vmdoor.py` for `:vm`); design in `docs/box-design.md`, "The virtual machine". Not tried with the real Claude, and it needs the user's reinstall. <!-- src: src/twinloop/vm.py, src/twinloop/box_vm.py, src/twinloop/vmdoor.py · seen: 2026-12-25 -->
- KVM was never run: `/dev/kvm` isn't in the agent's box. The test uses `/dev/zero` in its place, so only the mount and QEMU's attempt to use it are proven. <!-- src: tool, tests/test_vm.py · seen: 2026-12-25 -->
- Tried by hand with the host's Fedora kernel (UEFI, both kinds of hardware): serial, keys, clicks, USB stick, snapshot, restart work, about 7 s to start without KVM. Windows and a real cloud image weren't tried. <!-- src: tool · seen: 2026-12-25 -->
- `tests/tiny_vm` is the tests' own system (`boot.S`, `kernel.c`, `build.py`), built with gcc at test time. Commands on its console: set, get, color, net, reboot, off, flood. <!-- src: tests/tiny_vm/kernel.c, tests/tiny_vm/build.py · seen: 2026-12-25 -->
- After `device_del`, QEMU keeps the disk node busy for a moment: `blockdev-del` is tried again (`Machine._let_go`). <!-- src: src/twinloop/box_vm.py · seen: 2026-12-25 -->
- `tests/test_vm.py` must fail, not skip, without QEMU (the user's rule); it takes about 65 seconds. <!-- src: user, tests/test_vm.py · seen: 2026-12-25 -->
- Decided by the agent, not confirmed by the user: images are per project, one VM at a time, files go over a FAT USB stick, extra inputs `uefi`, `hardware`, `ports`, `cloud_init`, defaults 2048 MB / 2 processors / 10 GB, the goal check and `:run` get images and KVM too. <!-- src: src/twinloop/vm.py, src/twinloop/workshop.py · seen: 2026-12-25 -->
