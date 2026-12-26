from typing import Never

from app.ai.interfaces import ProviderFailure
from app.ai.service import RATE_LIMIT_COOLDOWN
from app.worker import JobRejected, TransientJobError


def raise_provider_failure(error: ProviderFailure) -> Never:
    if error.retryable and (error.retry_after is None or error.retry_after <= 86_400):
        if error.code == "provider_rate_limit":
            raise TransientJobError(
                retry_after=max(RATE_LIMIT_COOLDOWN, error.retry_after or 0),
                public_message="Gemini вернул HTTP 429: превышен лимит запросов.",
            ) from None
        raise TransientJobError(retry_after=error.retry_after) from None
    raise JobRejected(f"Операция AI отклонена: {error.code}.") from None
