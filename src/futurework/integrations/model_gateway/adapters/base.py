"""Define the provider adapter object shared by model gateway implementations."""

from abc import ABC, abstractmethod

from futurework.integrations.model_gateway.types import ModelRequest, ModelResult


class ModelResponseError(RuntimeError):
    """Retain a provider's malformed response body for the private model trace."""

    def __init__(self, message: str, response_text: str, status_code: int) -> None:
        super().__init__(message)
        self.response_text = response_text
        self.status_code = status_code


class ModelOutputTruncated(ModelResponseError):
    """The provider stopped generation at its token limit before dispatch."""


class ModelAdapter(ABC):
    """Hold one provider/model configuration and translate its request protocol."""

    def __init__(self, provider: dict, model: dict, options: dict) -> None:
        self.provider = provider
        self.model = model
        self.options = options

    @abstractmethod
    async def generate(self, request: ModelRequest) -> ModelResult:
        """Send one provider-specific request and return a normalized result."""
