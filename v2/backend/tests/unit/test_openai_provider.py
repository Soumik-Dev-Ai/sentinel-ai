"""Tests for OpenAI provider with mocked SDK."""

from __future__ import annotations

from copy import deepcopy
from unittest.mock import MagicMock, patch

import pytest

from backend.llm.groq_provider import GroqProvider
from backend.llm.openai_provider import OpenAIProvider
from backend.llm.pacing import PairedQuota
from backend.orchestrator.schemas import CriticVerdict, PathsResponse, SubtasksResponse


def test_paired_stream_reads_headers_and_final_usage_with_locked_sdk() -> None:
    import httpx2
    from openai import OpenAI

    def respond(request):
        assert request.url.path.endswith("/chat/completions")
        return httpx2.Response(
            200,
            headers={
                "content-type": "text/event-stream",
                "x-ratelimit-remaining-requests": "10",
                "x-ratelimit-remaining-tokens": "5600",
            },
            content=(
                b'data: {"choices":[{"delta":{"content":"hello"},"index":0}]}\n\n'
                b'data: {"choices":[],"usage":{"prompt_tokens":9,'
                b'"completion_tokens":1,"total_tokens":10}}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    provider = GroqProvider(api_key="test")
    provider.paired_quota = PairedQuota()
    with OpenAI(
        api_key="test", base_url="https://provider.invalid/v1", max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
    ) as client, patch("backend.config.shared_model", return_value="openai/gpt-oss-120b"):
        provider._client = client
        reply = provider.chat([], max_tokens=100, stream_callback=lambda *_: None)
        assert reply.thought == "hello"
        assert reply.usage["total_tokens"] == 10
        assert reply.usage["usage_provenance"] == "measured"
        assert provider.paired_quota.data == {"remaining_requests": 10, "remaining_tokens": 5600}


def test_paired_groq_reads_quota_from_real_completion_path_only() -> None:
    provider = GroqProvider(api_key="test")
    provider.paired_quota = PairedQuota()
    client = MagicMock()
    provider._client = client
    create = client.chat.completions.with_raw_response.create
    raw = create.return_value
    raw.headers = {"x-ratelimit-remaining-requests": "11"}
    response = raw.parse.return_value
    response.choices[0].message.content = "{}"
    response.choices[0].message.tool_calls = []
    response.choices[0].finish_reason = "stop"
    response.usage.prompt_tokens = 20
    response.usage.completion_tokens = 2
    response.usage.total_tokens = 22
    with patch("backend.config.shared_model", return_value="openai/gpt-oss-120b"):
        reply = provider.chat([], max_tokens=100)
        assert reply.usage["total_tokens"] == 22
        assert provider.paired_quota.data["remaining_requests"] == 11
        create.assert_called_once()
        failure = RuntimeError("429")
        failure.status_code = 429
        failure.response = MagicMock(headers={"retry-after": "120"})
        create.side_effect = failure
        with pytest.raises(RuntimeError, match="429"):
            provider.chat([], max_tokens=100)
        assert create.call_count == 2
        assert provider.paired_quota.data["stop"] == "groq_http_429"
        assert provider.paired_quota.data["retry_after_s"] == 120
    client.chat.completions.create.assert_not_called()


def test_groq_structured_requests_are_strict_and_non_streaming() -> None:
    provider = GroqProvider(api_key="test")
    client = MagicMock()
    provider._client = client
    response = client.chat.completions.create.return_value
    response.choices[0].message.content = "{}"
    response.choices[0].message.tool_calls = []
    response.choices[0].finish_reason = "stop"
    response.usage.prompt_tokens = 20
    response.usage.completion_tokens = 2
    response.usage.total_tokens = 22
    with patch("backend.config.shared_model", return_value="openai/gpt-oss-120b"):
        for model in (PathsResponse, SubtasksResponse, CriticVerdict):
            schema = model.model_json_schema()
            original = deepcopy(schema)
            callback = MagicMock()
            reply = provider.chat(
                [{"role": "user", "content": "Return JSON"}],
                response_schema=schema,
                stream_callback=callback,
                max_tokens=512,
            )
            kwargs = client.chat.completions.create.call_args.kwargs
            assert schema == original
            assert "stream" not in kwargs and "stream_options" not in kwargs
            assert callback.called and reply.usage and reply.usage["total_tokens"] == 22
            wire = kwargs["response_format"]["json_schema"]
            assert wire["strict"] is True
            root = wire["schema"]
            for node in [root, *root.get("$defs", {}).values()]:
                assert node["additionalProperties"] is False
                assert node["required"] == list(node["properties"])
                assert all("default" not in field for field in node["properties"].values())
            if model is SubtasksResponse:
                fields = root["$defs"]["Subtask"]["properties"]
                assert {"type": "null"} in fields["filename"]["anyOf"]
    assert client.chat.completions.create.call_count == 3


def test_init_no_sdk() -> None:
    """ImportError is swallowed â€” client stays None."""
    with patch.dict("sys.modules", {"openai": None}):
        p = OpenAIProvider(api_key="sk-test")
    assert p._client is None  # noqa: SLF001


def test_chat_requires_client() -> None:
    p = OpenAIProvider()  # no key â†’ no client
    import pytest  # noqa: F401
    with pytest.raises(RuntimeError, match="not configured"):
        p.chat([{"role": "user", "content": "hi"}])


def _mock_streaming_chunks(
    content: str = "hello",
    tool_calls: list | None = None,
    finish_reason: str = "stop",
) -> list:
    """Build a list of fake streaming chunk MagicMock objects.

    Each element mimics one delta chunk from the OpenAI streaming API.
    """
    chunks = []
    # Content delta chunk(s)
    if content:
        chunk = MagicMock()
        choice = MagicMock()
        choice.delta.content = content
        choice.delta.tool_calls = None
        choice.finish_reason = None
        chunk.choices = [choice]
        chunks.append(chunk)

    # Tool-call delta chunk(s)
    if tool_calls:
        tc = tool_calls[0]
        chunk = MagicMock()
        choice = MagicMock()
        choice.delta.content = None
        choice.delta.tool_calls = [tc]
        choice.finish_reason = None if finish_reason else None
        chunk.choices = [choice]
        chunks.append(chunk)

    # Final chunk with finish reason
    chunk = MagicMock()
    choice = MagicMock()
    choice.delta.content = None
    choice.delta.tool_calls = None
    choice.finish_reason = finish_reason
    chunk.choices = [choice]
    chunks.append(chunk)
    return chunks


def test_chat_basic() -> None:
    client = MagicMock()
    client.chat.completions.create.return_value = _mock_streaming_chunks()
    p = OpenAIProvider(api_key="sk-test")
    p._client = client  # noqa: SLF001
    reply = p.chat([{"role": "user", "content": "hi"}])
    assert reply.thought == "hello"
    assert reply.action is None


def test_chat_with_tool_calls() -> None:
    tc = MagicMock()
    tc.function.name = "write_file"
    tc.function.arguments = '{"path": "x.txt", "content": "hi"}'

    client = MagicMock()
    client.chat.completions.create.return_value = _mock_streaming_chunks(
        tool_calls=[tc]
    )
    p = OpenAIProvider(api_key="sk-test")
    p._client = client  # noqa: SLF001
    reply = p.chat(
        [{"role": "user", "content": "write"}],
        tools=[{"name": "write_file", "description": "write", "input_schema": {}}],
    )
    assert reply.action is not None
    assert reply.action["tool"] == "write_file"
    assert reply.action["args"] == {"path": "x.txt", "content": "hi"}


def test_chat_tool_call_bad_json() -> None:
    tc = MagicMock()
    tc.function.name = "write_file"
    tc.function.arguments = "not-json"

    client = MagicMock()
    client.chat.completions.create.return_value = _mock_streaming_chunks(
        tool_calls=[tc]
    )
    p = OpenAIProvider(api_key="sk-test")
    p._client = client  # noqa: SLF001
    reply = p.chat([{"role": "user", "content": "write"}], tools=[{"name": "write_file"}])
    assert reply.action is not None
    assert "raw" in reply.action["args"]

