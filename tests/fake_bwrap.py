"""A stand-in for bwrap, for tests on machines where bwrap can't make a
sandbox (cloud containers).  forest never runs llama-server outside the
sandbox, so the tests that start the fake llama-server need something in
bwrap's place.  This only reads forest's bwrap command line, maps the paths
inside the sandbox back to the real ones, and runs the server with the
cleared environment.  It isolates nothing; the tests that check the real
sandbox (no network, no notes, no home) use the real bwrap and are skipped
where it can't run.
"""

import os
import sys

TAKES_TWO = {"--ro-bind", "--ro-bind-try", "--bind", "--bind-try", "--dev-bind", "--dev-bind-try",
             "--symlink", "--setenv", "--ro-bind-data", "--bind-data", "--file"}
TAKES_ONE = {"--hostname", "--proc", "--dev", "--tmpfs", "--dir", "--chdir", "--perms",
             "--seccomp", "--cap-drop", "--cap-add", "--unsetenv"}


def main(argv: list[str]) -> int:
    maps: list[tuple[str, str]] = []
    env: dict[str, str] = dict(os.environ)
    i = 0
    while argv[i] != "--":
        a = argv[i]
        if a == "--clearenv":
            env = {}
        elif a in TAKES_TWO:
            x, y = argv[i + 1], argv[i + 2]
            if a == "--setenv":
                env[x] = y
            elif a in ("--ro-bind-data", "--bind-data", "--file"):
                maps.append((y, f"/dev/fd/{x}"))
            elif a.startswith(("--ro-bind", "--bind")):
                maps.append((y, x))
            i += 2
        elif a in TAKES_ONE:
            i += 1
        i += 1
    inner = argv[i + 1:]
    maps.sort(key=lambda m: len(m[0]), reverse=True)

    def real(arg: str) -> str:
        for dst, src in maps:
            if arg == dst:
                return src
            if arg.startswith(dst + "/"):
                return src + arg[len(dst):]
        return arg

    inner = [real(a) for a in inner]
    os.execve(inner[0], inner, env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
