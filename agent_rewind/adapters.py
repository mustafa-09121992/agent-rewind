"""Drop-in SDK and callable adapters for wrapping existing agent tools and OpenAI-compatible clients."""

from __future__ import annotations

from typing import Any, Callable

from .engine import RewindContext


def wrap_tool(ctx: RewindContext, name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap any Python callable as a recorded/replayable agent tool."""

    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        payload = {"args": list(args), "kwargs": kwargs}
        return ctx.tool_call(name, payload, lambda: fn(*args, **kwargs))

    _wrapped.__name__ = getattr(fn, "__name__", name)
    return _wrapped


def wrap_llm(ctx: RewindContext, name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap any LLM completion callable as a recorded/replayable LLM step."""

    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        prompt_payload = {"args": list(args), "kwargs": kwargs}
        return ctx.llm_call(name, prompt_payload, lambda: fn(*args, **kwargs))

    _wrapped.__name__ = getattr(fn, "__name__", name)
    return _wrapped


class _WrappedCompletions:
    def __init__(self, ctx: RewindContext, completions_obj: Any, name: str):
        self._ctx = ctx
        self._completions = completions_obj
        self._name = name

    def create(self, *args: Any, **kwargs: Any) -> Any:
        model = kwargs.get("model", "unknown-model")
        messages = kwargs.get("messages", [])
        prompt_payload = {"model": model, "messages": messages, "args": list(args)}

        def _invoke() -> Any:
            resp = self._completions.create(*args, **kwargs)
            if hasattr(resp, "model_dump"):
                return resp.model_dump()
            return resp

        return self._ctx.llm_call(f"{self._name}:{model}", prompt_payload, _invoke)


class _WrappedChat:
    def __init__(self, ctx: RewindContext, chat_obj: Any, name: str):
        self.completions = _WrappedCompletions(ctx, chat_obj.completions, name)


class WrappedOpenAIClient:
    """Duck-typed proxy around any OpenAI-compatible client (`client.chat.completions.create`)."""

    def __init__(self, ctx: RewindContext, client: Any, name: str = "openai"):
        self._client = client
        self.chat = _WrappedChat(ctx, client.chat, name)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._client, item)


def wrap_openai_client(ctx: RewindContext, client: Any, *, name: str = "openai") -> WrappedOpenAIClient:
    """Wrap an OpenAI-compatible SDK client so chat completions are recorded and replayed in O(1)."""
    return WrappedOpenAIClient(ctx, client, name=name)
