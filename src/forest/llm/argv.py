"""llama-server command line: built by one function, checked against a whitelist.

Spec section 4.3 and design notes section 3.  Anything not in ``ALLOWED``
raises; the forbidden options listed in the spec (and the extra ones from the
design notes) can never be produced.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..i18n import tr
from .presets import BACKENDS, CPU_BACKEND


class ArgvError(ValueError):
    pass


# flag -> validator for its value (None = flag takes no value)
def _ctx(v: str) -> bool:
    return v.isdigit() and 512 <= int(v) <= 262144


def _voice(v: str) -> bool:
    return v.startswith("/") and v.endswith((".gguf", ".mmproj")) and "\0" not in v


ALLOWED = {
    "-m": lambda v: bool(v) and not v.startswith("-"),
    "--no-mmproj": None,
    # The model's own audio projector, a pinned file in the sandbox, only when
    # you downloaded its voice part (presets.VoicePart).  Never a URL.
    "--mmproj": _voice,
    # No saved copies of the context in RAM: with --mmproj they would hold
    # what the model heard.
    "--ctx-checkpoints": lambda v: v == "0",
    "-c": _ctx,
    "--host": lambda v: v.endswith(".sock") and v.startswith("/"),
    "--api-key-file": lambda v: v.startswith("/"),
    "--device": lambda v: v in BACKENDS or v == CPU_BACKEND,
    "--no-webui": None,
    "-rea": lambda v: v == "off",          # thinking off by default (spec 5.3)
    "-np": lambda v: v == "1",             # one request at a time (decision 3)
    "--no-slots": None,                    # no slot monitoring endpoint (decision 3)
    "--cache-ram": lambda v: v == "0",     # no prompt cache kept in RAM (decision 3)
    "-ctk": lambda v: v == "q8_0",         # 省显存 button only
    "-ctv": lambda v: v == "q8_0",
}

# Never allowed, whatever the configuration says.  Kept for the tests and as
# documentation; the whitelist alone already rejects them.  (--mmproj itself is
# allowed only with a path, through ServerConfig.voice; its short form and
# every way to fetch a projector from the network stay forbidden.)
FORBIDDEN = (
    "--sleep-idle-seconds", "--slot-save-path", "--rpc", "-hf", "-hfr", "--hf-repo",
    "-hff", "--hf-file", "-hfd", "--hf-repo-draft", "-hft", "--hf-token", "--spec-draft-hf",
    "-ngl", "--n-gpu-layers", "--gpu-layers", "--connect", "--connect-code", "--tools",
    "--tools-runtime", "--ui-mcp-proxy", "--webui-mcp-proxy", "-mm", "-mmu",
    "--mmproj-url", "--ui-config-file", "--webui-config-file", "--api-key", "--log-file",
    "--props", "--metrics", "--media-path", "--models-dir", "--port", "--slots",
)

LIST_DEVICES = ["--list-devices"]


@dataclass(frozen=True)
class ServerConfig:
    model: str            # path as llama-server sees it
    ctx: int
    socket: str
    key_file: str
    device: str
    kv_q8: bool = False
    voice: str | None = None   # path of the voice part as llama-server sees it


def build(cfg: ServerConfig) -> list[str]:
    media = ["--mmproj", cfg.voice, "--ctx-checkpoints", "0"] if cfg.voice else ["--no-mmproj"]
    args = [
        "-m", cfg.model, *media, "-c", str(cfg.ctx),
        "--host", cfg.socket, "--api-key-file", cfg.key_file,
        "--device", cfg.device, "--no-webui", "-rea", "off",
        "-np", "1", "--no-slots", "--cache-ram", "0",
    ]
    if cfg.kv_q8:
        args += ["-ctk", "q8_0", "-ctv", "q8_0"]
    check(args)
    return args


def check(args: list[str]) -> None:
    """Raise ArgvError unless every flag and value is whitelisted."""
    if args == LIST_DEVICES:
        return
    seen: set[str] = set()
    i = 0
    while i < len(args):
        flag = args[i]
        if flag not in ALLOWED:
            raise ArgvError(tr("参数不在白名单里：{flag}", flag=flag))
        if flag in seen:
            raise ArgvError(tr("参数重复：{flag}", flag=flag))
        seen.add(flag)
        validator = ALLOWED[flag]
        if validator is None:
            i += 1
            continue
        if i + 1 >= len(args):
            raise ArgvError(tr("参数缺少取值：{flag}", flag=flag))
        value = args[i + 1]
        if not validator(value):
            raise ArgvError(tr("参数取值不允许：{flag}", flag=flag))
        i += 2
    for required in ("-m", "--host", "--api-key-file", "--device", "--no-webui"):
        if required not in seen:
            raise ArgvError(tr("缺少必需的参数：{required}", required=required))
    # Exactly one of the two: no projector, or the voice part with no saved
    # context copies.
    if ("--mmproj" in seen) == ("--no-mmproj" in seen):
        raise ArgvError(tr("缺少必需的参数：{required}", required="--no-mmproj"))
    if "--mmproj" in seen and "--ctx-checkpoints" not in seen:
        raise ArgvError(tr("缺少必需的参数：{required}", required="--ctx-checkpoints"))
