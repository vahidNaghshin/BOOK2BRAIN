"""Embedding providers. The default is Amazon Titan Text Embeddings v2 on AWS Bedrock.

A provider turns one text into one vector. Credentials and region come from the same place as the Bedrock chat
models (AWS_PROFILE, AWS_REGION; see app.extraction.bedrock); nothing secret is read or stored here.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from app.extraction.bedrock import aws_region, create_session, map_aws_error
from app.extraction.errors import ExtractionError, ProviderRateLimitError

TITAN_V2 = "amazon.titan-embed-text-v2:0"
TITAN_V2_DIMENSIONS = (256, 512, 1024)
DEFAULT_DIMENSIONS = 1024
# Titan v2 accepts up to 8,192 tokens or 50,000 characters; knowledge units are far shorter. Clip defensively.
MAX_CHARACTERS = 30_000


@dataclass(frozen=True)
class EmbeddingModel:
    provider: str
    model: str
    dimensions: int

    @property
    def key(self) -> str:
        """What is stored with every vector: vectors with different keys are never compared."""
        return f"{self.provider}:{self.model}@{self.dimensions}"


DEFAULT_MODEL = EmbeddingModel("bedrock", TITAN_V2, DEFAULT_DIMENSIONS)


@dataclass(frozen=True)
class Embedding:
    vector: list[float]
    input_tokens: int | None


class EmbeddingProvider(Protocol):
    model: EmbeddingModel

    def embed(self, text: str) -> Embedding: ...


class EmbeddingError(Exception):
    """An embedding could not be produced. The message never contains credentials."""


class TitanEmbeddingProvider:
    """Titan Text Embeddings v2 through bedrock-runtime InvokeModel, one text per call (the model's API).

    Vectors are normalised by the model, so cosine distance and inner product agree. Throttling is retried
    with exponential back-off; any other failure is raised as EmbeddingError.
    """

    def __init__(
        self,
        dimensions: int = DEFAULT_DIMENSIONS,
        environ: Mapping[str, str] | None = None,
        client: Any | None = None,
        *,
        retries: int = 4,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if dimensions not in TITAN_V2_DIMENSIONS:
            raise ValueError(f"Titan v2 produces {', '.join(map(str, TITAN_V2_DIMENSIONS))} dimensions, not {dimensions}.")
        self.model = EmbeddingModel("bedrock", TITAN_V2, dimensions)
        self._environ = environ if environ is not None else os.environ
        self._client = client
        self._retries = retries
        self._sleep = sleep

    def _runtime(self) -> Any:
        if self._client is None:
            from botocore.config import Config

            self._client = create_session(self._environ).client(
                "bedrock-runtime",
                region_name=aws_region(self._environ),
                config=Config(read_timeout=60, retries={"max_attempts": 1}),
            )
        return self._client

    def embed(self, text: str) -> Embedding:
        text = " ".join(text.split())[:MAX_CHARACTERS]
        if not text:
            raise EmbeddingError("There is no text to embed.")
        body = json.dumps({"inputText": text, "dimensions": self.model.dimensions, "normalize": True})
        for attempt in range(self._retries + 1):
            try:
                response = self._runtime().invoke_model(
                    modelId=self.model.model, body=body, contentType="application/json", accept="application/json"
                )
                data = json.loads(response["body"].read())
                break
            except ExtractionError as exc:  # from create_session
                raise EmbeddingError(str(exc)) from exc
            except Exception as exc:  # noqa: BLE001 - botocore raises many types; all are mapped
                mapped = map_aws_error(exc) if type(exc).__module__.startswith("botocore") else exc
                if isinstance(mapped, ProviderRateLimitError) and attempt < self._retries:
                    self._sleep(2.0**attempt)
                    continue
                if isinstance(mapped, ExtractionError):
                    raise EmbeddingError(str(mapped)) from exc
                raise EmbeddingError(f"The embedding call failed ({type(exc).__name__}).") from exc
        vector = data.get("embedding")
        if not isinstance(vector, list) or len(vector) != self.model.dimensions:
            raise EmbeddingError(
                f"The model returned {len(vector) if isinstance(vector, list) else 'no'} values, "
                f"expected {self.model.dimensions}."
            )
        tokens = data.get("inputTextTokenCount")
        return Embedding([float(v) for v in vector], int(tokens) if isinstance(tokens, int) else None)


__all__ = [
    "DEFAULT_MODEL",
    "Embedding",
    "EmbeddingError",
    "EmbeddingModel",
    "EmbeddingProvider",
    "TitanEmbeddingProvider",
]
