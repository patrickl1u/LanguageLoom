"""Provider-neutral failures from application output validation."""

from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind


def invalid_chat_response(operation: str, reason: str) -> ExternalCallError:
    return ExternalCallError(
        provider_id="llm", operation=operation,
        kind=ExternalCallFailureKind.INVALID_RESPONSE,
        message=f"LLM {operation} {reason}", retryable=False,
    )
