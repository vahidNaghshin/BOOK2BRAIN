"""AWS Bedrock access: the AWS session, error mapping and discovery of the models a user can choose.

Credentials come from the AWS profile named by AWS_PROFILE (for example an SSO profile); nothing secret is
read or stored here. When SSO_ROLE is set, the session must be using a role with that prefix. boto3 is
imported only when Bedrock is used, so the rest of the application works without it.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Mapping
from typing import Any

from app.extraction.bedrock_ranking import approximate_output_price
from app.extraction.errors import (
    ExtractionError,
    ProviderAuthError,
    ProviderConnectionError,
    ProviderRateLimitError,
    ProviderRequestError,
    ProviderTimeoutError,
)
from app.extraction.model_config import DeploymentType, LlmModelConfig, ProviderKind

logger = logging.getLogger(__name__)

DEFAULT_REGION = "us-west-2"
CONFIG_ID_PREFIX = "bedrock-"
_CACHE_SECONDS = 600
# Text-output models that the Converse chat API cannot drive.
_NOT_CHAT = ("rerank", "sonic", "pegasus")
_cache: dict[tuple[str, str], tuple[float, list[LlmModelConfig]]] = {}
_cache_lock = threading.Lock()
# Why the last discovery returned nothing, so the screen can tell the user instead of showing an empty menu.
last_discovery_problem: str | None = None


def aws_region(environ: Mapping[str, str]) -> str:
    return (environ.get("AWS_REGION") or environ.get("AWS_DEFAULT_REGION") or DEFAULT_REGION).strip()


def create_session(environ: Mapping[str, str]) -> Any:
    """A boto3 session for the configured profile, checked against SSO_ROLE when that is set."""
    profile = (environ.get("AWS_PROFILE") or "").strip()
    if not profile:
        raise ProviderAuthError("No AWS profile is configured: set the environment variable AWS_PROFILE.")
    try:
        import boto3
    except ImportError as exc:
        raise ProviderConnectionError("The 'boto3' package is required for AWS Bedrock (pip install boto3).") from exc
    try:
        session = boto3.Session(profile_name=profile)
        sso_role = (environ.get("SSO_ROLE") or "").strip()
        if sso_role:
            arn = session.client("sts", region_name=aws_region(environ)).get_caller_identity()["Arn"]
            if sso_role not in arn:
                raise ProviderAuthError(f"The AWS session is not using the expected SSO role (it should be prefixed with {sso_role}).")
    except ExtractionError:
        raise
    except Exception as exc:  # noqa: BLE001 - botocore raises many types; all are mapped
        raise map_aws_error(exc) from exc
    return session


def map_aws_error(exc: Exception) -> ExtractionError:
    """Translate a boto3/botocore failure into the provider error types. Never includes credentials."""
    from botocore import exceptions as bce

    if isinstance(exc, bce.ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        message = " ".join(str(exc.response.get("Error", {}).get("Message", "")).split())[:300]
        if code in ("ThrottlingException", "TooManyRequestsException", "ServiceQuotaExceededException"):
            return ProviderRateLimitError(f"Rate limited by AWS Bedrock. {message}")
        if code in ("AccessDeniedException", "UnrecognizedClientException", "ExpiredTokenException", "ExpiredToken", "InvalidSignatureException"):
            return ProviderAuthError(f"AWS rejected the credentials or access to this model ({code}). {message}")
        if code in ("ModelTimeoutException", "RequestTimeout"):
            return ProviderTimeoutError(f"AWS Bedrock timed out ({code}).")
        if code in ("InternalServerException", "ServiceUnavailableException", "ModelNotReadyException", "ModelErrorException"):
            return ProviderConnectionError(f"AWS Bedrock failed ({code}). {message}")
        return ProviderRequestError(f"AWS Bedrock rejected the request ({code}). {message}")
    if isinstance(exc, (bce.ReadTimeoutError, bce.ConnectTimeoutError)):
        return ProviderTimeoutError("The request to AWS Bedrock timed out.")
    if isinstance(exc, (bce.EndpointConnectionError, bce.ConnectionClosedError)):
        return ProviderConnectionError("AWS Bedrock could not be reached.")
    if isinstance(exc, (bce.ProfileNotFound, bce.NoCredentialsError, bce.TokenRetrievalError, bce.SSOError, bce.UnauthorizedSSOTokenError)):
        return ProviderAuthError(f"AWS credentials are not available for the configured profile ({type(exc).__name__}). Sign in with 'aws sso login'.")
    return ProviderConnectionError(f"AWS Bedrock call failed ({type(exc).__name__}).")


# Request fields a model has refused, learned from Bedrock's own validation errors (the API does not publish
# which fields each model accepts). Remembered per model id for the life of the process.
SYSTEM_FIELD = "system"
_omitted: dict[str, set[str]] = {}
_omitted_lock = threading.Lock()
_FIELD_REJECTED = re.compile(r"support the [`'\"]?(\w+)[`'\"]? field", re.IGNORECASE)
# Newer models refuse sampling parameters with "`temperature` is deprecated for this model".
_FIELD_DEPRECATED = re.compile(r"[`'\"]?(\w+)[`'\"]? is deprecated for this model", re.IGNORECASE)
_SYSTEM_REJECTED = re.compile(r"(doesn't|does not|not) support.{0,40}system (message|prompt)", re.IGNORECASE)
_BOTH_REJECTED = re.compile(r"temperature.{0,20}top_?p.{0,60}(both|only one)", re.IGNORECASE)
_INFERENCE_FIELDS = {"temperature": "temperature", "topp": "topP", "top_p": "topP"}


def omitted_fields(model_id: str) -> frozenset[str]:
    """Request fields this model is known to reject (learned earlier in this process)."""
    with _omitted_lock:
        return frozenset(_omitted.get(model_id, ()))


def remember_omitted_field(model_id: str, field: str) -> None:
    with _omitted_lock:
        _omitted.setdefault(model_id, set()).add(field)


def rejected_field(exc: Exception) -> str | None:
    """The optional request field Bedrock says the model does not accept ("temperature", "topP" or "system"), else None."""
    from botocore.exceptions import ClientError

    if not isinstance(exc, ClientError) or exc.response.get("Error", {}).get("Code") != "ValidationException":
        return None
    message = str(exc.response.get("Error", {}).get("Message", ""))
    if _SYSTEM_REJECTED.search(message):
        return SYSTEM_FIELD
    if _BOTH_REJECTED.search(message):
        return "topP"
    found = _FIELD_REJECTED.search(message) or _FIELD_DEPRECATED.search(message)
    return _INFERENCE_FIELDS.get(found.group(1).lower()) if found else None


def _profile_ids_by_model(bedrock: Any) -> dict[str, str]:
    """Foundation model id -> inference profile id, for models that cannot be called directly.

    Empty when the account may not list inference profiles; the caller then falls back to the region prefix.
    """
    found: dict[str, list[str]] = {}
    token: str | None = None
    while True:
        kwargs: dict[str, Any] = {"typeEquals": "SYSTEM_DEFINED", "maxResults": 1000}
        if token:
            kwargs["nextToken"] = token
        try:
            page = bedrock.list_inference_profiles(**kwargs)
        except Exception as exc:  # noqa: BLE001 - e.g. AccessDenied: listing profiles is optional
            logger.info("Could not list inference profiles (%s); using the region prefix instead.", type(exc).__name__)
            return {}
        for profile in page.get("inferenceProfileSummaries", []):
            if profile.get("status", "ACTIVE") != "ACTIVE":
                continue
            for model in profile.get("models", []):
                model_id = str(model.get("modelArn", "")).rpartition("foundation-model/")[2]
                if model_id:
                    found.setdefault(model_id, []).append(profile["inferenceProfileId"])
        token = page.get("nextToken")
        if not token:
            break
    # Prefer a profile that stays in the US, then a global one.
    return {m: sorted(ids, key=lambda i: (not i.startswith("us."), i))[0] for m, ids in found.items()}


def _config_id(call_id: str) -> str:
    return CONFIG_ID_PREFIX + call_id.replace(":", "-")[: 100 - len(CONFIG_ID_PREFIX)]


def list_bedrock_models(bedrock: Any, region: str = DEFAULT_REGION) -> list[LlmModelConfig]:
    """Every text model Bedrock offers for this account and region, ready to call, most capable (most expensive) first."""
    summaries = bedrock.list_foundation_models(byOutputModality="TEXT")["modelSummaries"]
    profiles = _profile_ids_by_model(bedrock)
    # Without a profile listing, system-defined profile ids are the model id behind the geography prefix.
    prefix = "us." if region.startswith("us-") else None
    configs: dict[str, LlmModelConfig] = {}
    for summary in sorted(summaries, key=lambda s: (str(s.get("providerName", "")), str(s.get("modelName", "")))):
        if "TEXT" not in summary.get("inputModalities", ["TEXT"]):
            continue
        model_id = summary["modelId"]
        if any(word in model_id for word in _NOT_CHAT):
            continue
        types = summary.get("inferenceTypesSupported", ["ON_DEMAND"])
        if "ON_DEMAND" in types:
            call_id = model_id
        elif "INFERENCE_PROFILE" in types and model_id in profiles:
            call_id = profiles[model_id]
        elif "INFERENCE_PROFILE" in types and not profiles and prefix:
            call_id = prefix + model_id
        else:
            continue
        config_id = _config_id(call_id)
        if config_id in configs:
            continue
        configs[config_id] = LlmModelConfig(
            id=config_id,
            provider=ProviderKind.BEDROCK,
            model=call_id,
            deployment=DeploymentType.HOSTED,
            timeout_seconds=180,
            notes=f"{summary.get('providerName', 'AWS')} {summary.get('modelName', model_id)} on AWS Bedrock.",
        )
    # Most capable (most expensive) first; ties keep the provider/name order above.
    return sorted(configs.values(), key=lambda c: -approximate_output_price(c.model))


def discover_bedrock_models(environ: Mapping[str, str], *, force_refresh: bool = False) -> list[LlmModelConfig]:
    """The models to offer in the model menu. Empty (with a logged reason) when Bedrock is not configured or not reachable."""
    global last_discovery_problem
    profile = (environ.get("AWS_PROFILE") or "").strip()
    if not profile:
        last_discovery_problem = "AWS Bedrock models are not shown because AWS_PROFILE is not set (add it to .env)."
        return []
    region = aws_region(environ)
    key = (profile, region)
    with _cache_lock:
        cached = _cache.get(key)
        if cached and not force_refresh and time.monotonic() - cached[0] < _CACHE_SECONDS:
            return list(cached[1])
    try:
        bedrock = create_session(environ).client("bedrock", region_name=region)
        configs = list_bedrock_models(bedrock, region)
    except ExtractionError as exc:
        logger.warning("Could not list AWS Bedrock models: %s", exc)
        last_discovery_problem = f"Could not list AWS Bedrock models: {exc}"
        return []
    except Exception as exc:  # noqa: BLE001
        mapped = map_aws_error(exc)
        logger.warning("Could not list AWS Bedrock models: %s", mapped)
        last_discovery_problem = f"Could not list AWS Bedrock models: {mapped}"
        return []
    with _cache_lock:
        _cache[key] = (time.monotonic(), configs)
    last_discovery_problem = None
    return list(configs)
