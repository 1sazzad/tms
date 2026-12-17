class LLMProviderError(Exception):
    """Base class for provider-independent inference errors."""


class LLMTimeoutError(LLMProviderError):
    """Inference exceeded its configured timeout."""


class LLMUnavailableError(LLMProviderError):
    """The provider could not serve the request."""


class LLMRateLimitError(LLMProviderError):
    """The provider rejected the request due to a rate or quota limit."""


class LLMAuthenticationError(LLMProviderError):
    """The provider rejected the configured credentials."""


class LLMInvalidResponseError(LLMProviderError):
    """The provider returned an unusable response."""


class LLMConfigurationError(LLMProviderError):
    """The inference provider is incorrectly configured."""


class LLMContextLimitError(LLMProviderError):
    """The request exceeds the estimated context budget."""


class LLMBusyError(LLMProviderError):
    """An inference is already active in this application process."""
