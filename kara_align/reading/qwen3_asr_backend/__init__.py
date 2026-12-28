"""Apache-2.0 transformers backend for Qwen/Qwen3-ASR models.

Allows offline loading of ``qwen3_asr`` checkpoints inside MiliKara's bundled
``transformers 4.57.x`` runtime without installing extra pip packages.
"""

from __future__ import annotations

from .configuration_qwen3_asr import (
    Qwen3ASRAudioEncoderConfig,
    Qwen3ASRConfig,
    Qwen3ASRThinkerConfig,
)
from .modeling_qwen3_asr import Qwen3ASRForConditionalGeneration
from .processing_qwen3_asr import Qwen3ASRProcessor


def ensure_registered() -> None:
    """Register ``qwen3_asr`` into Hugging Face ``Auto*`` mappings once."""
    from transformers import AutoConfig, AutoModel, AutoProcessor
    from transformers.models.auto.configuration_auto import CONFIG_MAPPING

    if "qwen3_asr" in CONFIG_MAPPING:
        return
    AutoConfig.register("qwen3_asr", Qwen3ASRConfig)
    AutoModel.register(Qwen3ASRConfig, Qwen3ASRForConditionalGeneration)
    AutoProcessor.register(Qwen3ASRConfig, Qwen3ASRProcessor)


__all__ = [
    "Qwen3ASRAudioEncoderConfig",
    "Qwen3ASRConfig",
    "Qwen3ASRThinkerConfig",
    "Qwen3ASRForConditionalGeneration",
    "Qwen3ASRProcessor",
    "ensure_registered",
]
