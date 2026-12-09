"""The router, the invocation queue and the fallback (task-12).

See ``app/README.md`` (section "How to invoke an agent") and design
sections 9.1, 9.4, 9.6, 9.7 and 18.
"""

from hagent_app.providers.retry import RetryingModel, RetryPolicy, retryable
from hagent_app.router.component import (
    InvocationHandle,
    RetryingChatModels,
    RouterComponent,
    RouterNotRunningError,
    TestOutcome,
    fallback_result,
)
from hagent_app.router.config import RouterConfig
from hagent_app.router.models import InvocationRequest, InvocationResult

__all__ = [
    "InvocationHandle",
    "InvocationRequest",
    "InvocationResult",
    "RetryPolicy",
    "RetryingChatModels",
    "RetryingModel",
    "RouterComponent",
    "RouterConfig",
    "RouterNotRunningError",
    "TestOutcome",
    "fallback_result",
    "retryable",
]
