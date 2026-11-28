"""Orders Bedrock models from the most capable to the lightest, using price as the measure of capability.

Bedrock does not publish prices through the API this app can reach, so this is a hand-kept table of
approximate output prices (USD per million tokens, public list prices as last known). It is only used to
sort the model menu: first matching pattern wins, and a model that matches nothing is placed in the
middle (DEFAULT_PRICE) rather than hidden. Update the table when prices or models change.
"""

from __future__ import annotations

import re

DEFAULT_PRICE = 5.0

_PRICES: list[tuple[str, float]] = [
    (r"claude-opus-4-1|claude-opus-4-2025|claude-3-opus", 75.0),
    (r"claude-opus", 25.0),
    (r"claude-fable", 25.0),
    (r"grok-4", 15.0),
    (r"claude-sonnet|claude-3-5-sonnet|claude-3-7-sonnet", 15.0),
    (r"gpt-6[.\d]*-(sol|astra)", 15.0),
    (r"gpt-6[.\d]*-(terra)", 10.0),
    (r"gpt-6[.\d]*-luna|gpt-5\.6-sol", 8.0),
    (r"gpt-5\.[456]-terra|gpt-5\.[456]-luna", 6.0),
    (r"gpt-5\.[456]", 15.0),
    (r"palmyra-x4", 10.0),
    (r"mistral-large-2402", 24.0),
    (r"mistral-large-2407", 9.0),
    (r"pixtral-large", 6.0),
    (r"palmyra-x5", 6.0),
    (r"deepseek\.r1", 5.4),
    (r"claude-haiku", 5.0),
    (r"llama3-70b", 2.65),
    (r"nova-pro", 3.2),
    (r"zai\.glm-5", 3.2),
    (r"kimi-k3", 3.0),
    (r"kimi-k2", 2.5),
    (r"nova-2-lite", 2.5),
    (r"glm-4\.7-flash", 0.4),
    (r"glm-4\.7", 2.2),
    (r"devstral", 2.0),
    (r"qwen3-coder-480b", 1.8),
    (r"deepseek\.v3", 1.7),
    (r"mistral-large-3|magistral", 1.5),
    (r"qwen3-next", 1.4),
    (r"minimax", 1.2),
    (r"qwen3-vl", 1.0),
    (r"llama4-maverick", 0.97),
    (r"qwen3-235b", 0.88),
    (r"llama3-3-70b|llama3-1-70b", 0.72),
    (r"mixtral", 0.7),
    (r"llama4-scout", 0.66),
    (r"nemotron-super", 0.65),
    (r"llama3-8b", 0.6),
    (r"qwen3-32b|qwen3-coder-30b", 0.6),
    (r"gpt-oss-(120b|safeguard-120b)", 0.6),
    (r"gemma-3-27b", 0.38),
    (r"llama3-1-8b", 0.22),
    (r"gpt-oss-(20b|safeguard-20b)", 0.2),
    (r"gemma-3-12b|mistral-7b|ministral-3-14b|nemotron-nano", 0.2),
    (r"nova-lite", 0.24),
    (r"nova-micro", 0.14),
    (r"ministral-3-8b|palmyra-vision", 0.15),
    (r"voxtral-small", 0.3),
    (r"gemma-3-4b|ministral-3-3b|voxtral-mini", 0.08),
]
_COMPILED = [(re.compile(pattern), price) for pattern, price in _PRICES]


def approximate_output_price(model_id: str) -> float:
    """Approximate output price in USD per million tokens, or DEFAULT_PRICE when the model is not in the table."""
    for pattern, price in _COMPILED:
        if pattern.search(model_id):
            return price
    return DEFAULT_PRICE
