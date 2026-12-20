"""The three preset models (spec 5.3, design notes section 1), and the
optional voice parts of the two Gemma models.

File names, sizes and SHA-256 values are pinned here: a download is only
accepted if it matches exactly, and a file is only loaded if its hash still
matches (decision 7 and 8 in the design notes).

A voice part is the model's own audio projector (a llama.cpp "mmproj" file).
It is only ever downloaded when you ask for it, and only loaded next to the
model it belongs to.  Without it the model cannot hear, and llama-server is
started with --no-mmproj as before.
"""

from __future__ import annotations

from dataclasses import dataclass
from ..i18n import tr_noop


@dataclass(frozen=True)
class VoicePart:
    """The audio projector that lets one preset model transcribe speech."""
    key: str
    label: str
    repo: str
    remote: str             # file name in the Hugging Face repo
    filename: str           # file name in the models folder, unique per model
    size: int
    sha256: str

    @property
    def url(self) -> str:
        return f"https://huggingface.co/{self.repo}/resolve/main/{self.remote}"


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    note: str
    repo: str
    filename: str
    size: int
    sha256: str
    ctx: int
    voice: VoicePart | None = None

    @property
    def url(self) -> str:
        return f"https://huggingface.co/{self.repo}/resolve/main/{self.filename}"


PRESETS: tuple[Preset, ...] = (
    Preset("gemma-4-12b", "Gemma 4 12B QAT", tr_noop("默认。回答质量最好，8 GB 显存比较紧"),
           "unsloth/gemma-4-12B-it-qat-GGUF", "gemma-4-12B-it-qat-UD-Q4_K_XL.gguf",
           6716356800, "90fd44e29e0d7cffeb0fd00dc73cfdab9ed0b0e95306ecf7821ea634c940c370", 8192,
           VoicePart("gemma-4-12b-voice", "Gemma 4 12B QAT", "unsloth/gemma-4-12B-it-qat-GGUF",
                     "mmproj-F16.gguf", "gemma-4-12B-it-qat-voice-F16.mmproj", 175115840,
                     "ecc4e93128da8363b7dbf2193eab98cf1142353f52ceaa0c95c0872997aaadd3")),
    Preset("gemma-4-e4b", "Gemma 4 E4B QAT", tr_noop("快速模式，上下文更长"),
           "unsloth/gemma-4-E4B-it-qat-GGUF", "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf",
           4215695776, "df0fd4ee07072c607c29a0a1cb4f98918426cca12f45a2776bdd6ee6d09a4de3", 32768,
           VoicePart("gemma-4-e4b-voice", "Gemma 4 E4B QAT", "unsloth/gemma-4-E4B-it-qat-GGUF",
                     "mmproj-F16.gguf", "gemma-4-E4B-it-qat-voice-F16.mmproj", 990372672,
                     "6a255159ee4b01b304f633a57f017dd7d5a69d30fff52abb2614bf0813cef034")),
    Preset("qwen3.5-9b", "Qwen3.5-9B", tr_noop("中文备用"),
           "unsloth/Qwen3.5-9B-GGUF", "Qwen3.5-9B-Q4_K_M.gguf",
           5680522464, "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8", 8192),
)
DEFAULT_PRESET = PRESETS[0].key

# Only the discrete GPU is offered (decision 15); ROCm is the default.
BACKENDS: tuple[str, ...] = ("ROCm0", "Vulkan0")
DEFAULT_BACKEND = "ROCm0"
# llama-server's --device value for "no GPU".  Not a choice in the settings:
# forest falls back to it on its own when the GPU cannot start.
CPU_BACKEND = "none"


def by_key(key: str) -> Preset | None:
    return next((p for p in PRESETS if p.key == key), None)


def by_filename(name: str) -> Preset | None:
    return next((p for p in PRESETS if p.filename == name), None)


def voice_by_filename(name: str) -> VoicePart | None:
    return next((p.voice for p in PRESETS if p.voice and p.voice.filename == name), None)
