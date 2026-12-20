"""Check the model's sub-sandbox inside the Flatpak package, without a model.

    flatpak run --command=forest-check-sandbox io.github.jasonl111.Forest

1. The real sub-sandbox: the guard must pass, and llama-server --list-devices
   runs inside it (it lists the Vulkan devices it can see).
2. A mismatched digest must fail. Two deliberately weakened sub-sandboxes, one with network and one that
   can also see the settings folder: the guard must refuse both, so that a
   Flatpak that ignores one of forest's options can never run the model.

A small placeholder file stands in for the model; it is deleted afterwards.
Exit status 0 when all four come out as expected.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys

from .. import flatpak, paths
from ..i18n import tr, use_saved_setting
from . import argv as argvmod
from . import flatpak_sandbox as fs
from . import landlock


def _run(argv: list[str]) -> tuple[int, str]:
    r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, env=fs.env(), timeout=90, close_fds=True)
    return r.returncode, r.stdout.decode("utf-8", "replace")


def main() -> int:
    use_saved_setting()
    if not flatpak.inside():
        print(tr("不在 Flatpak 里，这个检查只给 Flatpak 版用。"))
        return 2
    spawn = fs.spawn_path()
    if spawn is None:
        print(tr("✗ 没有 flatpak-spawn"))
        return 1
    from .server import prepare_socket_dir, runtime_dir
    run = prepare_socket_dir(runtime_dir())
    probe_dir = paths.data_dir() / "sandbox-check"
    probe_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    probe = probe_dir / "probe.gguf"
    probe.write_bytes(b"not a model\n")
    paths.config_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    ok = True
    try:
        base = fs.spawn_argv(spawn, flatpak.SERVER, probe, run, None, argvmod.LIST_DEVICES,
                             digest=hashlib.sha256(probe.read_bytes()).hexdigest())

        code, out = _run(base)
        why = fs.guard_failure(out)
        status = next((line for line in out.splitlines() if line.startswith(landlock.STATUS)), "")
        if why or code != 0 or not status:
            ok = False
            print(tr("✗ 正常的隔离环境没通过：{why}", why=why or tr("退出码 {code}，请核对 Landlock 状态", code=code)))
            print("\n".join("    " + ln for ln in out.splitlines()[-15:]))
        else:
            from .server import parse_devices
            devs = parse_devices(out)
            print(tr("✓ 正常的隔离环境通过检查，里面的 llama-server 看到的设备：{devices}", devices=", ".join(devs) or tr("无")))
            print(f"  {status}")

        changed = base.copy()
        changed[changed.index("--sha256") + 1] = "0" * 64
        code, out = _run(changed)
        if code != fs.FAIL_EXIT or not fs.guard_failure(out):
            ok = False
            print(tr("✗ 没有拒绝哈希不匹配的模型"))
        else:
            print(tr("✓ 拒绝了哈希不匹配的模型"))

        with_net = [a for a in base if a != "--no-network"]
        code, out = _run(with_net)
        why = fs.guard_failure(out)
        if why and code == fs.FAIL_EXIT:
            print(tr("✓ 故意给网络的隔离环境被拒绝：{why}", why=why))
        else:
            ok = False
            print(tr("✗ 故意给网络的隔离环境没有被拒绝（退出码 {code}）", code=code))

        i = base.index(flatpak.PYTHON)
        extra = base[:i] + [f"--sandbox-expose-path={paths.config_dir()}"] + base[i:]
        code, out = _run(extra)
        why = fs.guard_failure(out)
        if why and code == fs.FAIL_EXIT:
            print(tr("✓ 故意多给设置文件夹的隔离环境被拒绝：{why}", why=why))
        else:
            ok = False
            print(tr("✗ 故意多给设置文件夹的隔离环境没有被拒绝（退出码 {code}）", code=code))
    finally:
        try:
            probe.unlink()
            os.rmdir(probe_dir)
        except OSError:
            pass
    print(tr("结果：通过") if ok else tr("结果：没通过"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
