"""Keep the provider request ID when OpenRouter fails to open a stream."""

from __future__ import annotations

from openai import AsyncStream
from openai.types import chat
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.openai import OpenAIChatModelSettings, OpenAIStreamedResponse
from pydantic_ai.models.openrouter import OpenRouterModel

from hagent_app.providers.errors import attach_request_id, request_id_of


class OpenRouterChatModel(OpenRouterModel):
    """Attach the request ID to an error in the first chunk of a stream.

    Pydantic AI reads that chunk while it opens the stream, so
    ``MeteredModel`` gets no stream to read the ID from.
    """

    async def _process_streamed_response(
        self,
        response: AsyncStream[chat.ChatCompletionChunk],
        model_request_parameters: ModelRequestParameters,
        model_settings: OpenAIChatModelSettings | None = None,
    ) -> OpenAIStreamedResponse:
        try:
            return await super()._process_streamed_response(
                response, model_request_parameters, model_settings
            )
        except Exception as err:
            headers = getattr(getattr(response, "response", None), "headers", None)
            attach_request_id(err, request_id_of(headers))
            raise
