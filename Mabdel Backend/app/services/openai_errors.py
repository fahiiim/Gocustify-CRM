"""Safe, actionable errors for the application's OpenAI-backed features."""
from app.core.exceptions import AppException


def openai_error(exc: Exception | None = None, *, error: dict | None = None) -> AppException:
    body = getattr(exc, "body", None)
    if error is None:
        error = body.get("error", body) if isinstance(body, dict) else {}
    error = error if isinstance(error, dict) else {}
    code = getattr(exc, "code", None) or error.get("code")
    error_type = getattr(exc, "type", None) or error.get("type")
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    # Realtime billing failures arrive as WebSocket close reasons, not HTTP bodies.
    reason = getattr(getattr(exc, "rcvd", None), "reason", "") or ""
    if "credit_balance_exhausted" in reason:
        code = "credit_balance_exhausted"
    elif "insufficient_quota" in reason:
        code = "insufficient_quota"
    if code == "credit_balance_exhausted":
        app_code = "AI_CREDITS_EXHAUSTED"
        message = "OpenAI API credits are exhausted. The account owner must add API credits to restore AI voice and chat."
    elif error_type == "insufficient_quota" or code in {
        "insufficient_quota", "organization_usage_limit_exceeded", "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded", "api_key_spend_limit_exceeded",
    }:
        app_code = "AI_QUOTA_EXCEEDED"
        message = "The OpenAI API quota or spending limit has been reached. Check the configured account's API billing and limits."
    elif status in {401, 403} or code in {"invalid_api_key", "model_not_found", "access_denied"}:
        app_code = "AI_ACCESS_DENIED"
        message = "OpenAI rejected the configured API key or model access. Check the server's OpenAI configuration."
    elif status == 429:
        app_code = "AI_RATE_LIMITED"
        message = "OpenAI is temporarily rate limited. Please try again shortly."
    else:
        app_code = "AI_PROVIDER_UNAVAILABLE"
        message = "The AI provider could not complete the request. Please try again or contact the account owner."
    # Never expose the SDK exception text: it may include credentials or request data.
    return AppException(503, app_code, message, details={
        "provider": "openai", "provider_code": code, "provider_status": status,
    })
