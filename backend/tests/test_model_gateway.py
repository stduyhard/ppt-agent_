import json
from types import SimpleNamespace

import httpx
from openai import InternalServerError

from app.services.model_gateway import ModelGateway, _ModelConfig, _OpenAICompatibleClient


def test_sdk_client_retries_transient_errors() -> None:
    client = _OpenAICompatibleClient(
        _ModelConfig(
            base_url="http://gateway.test/v1",
            api_key="test-key",
            model="test-model",
            path="/embeddings",
            timeout_seconds=60,
        )
    )._get_sdk_client()

    assert client.max_retries == 2
    client.close()


def test_extracts_json_after_thinking_text() -> None:
    text = '<think>Ignore the example {"ok": false}.</think>\n{"ok": true}'

    extracted = ModelGateway()._extract_wrapped_json(text)

    assert extracted is not None
    assert json.loads(extracted) == {"ok": True}


def test_embedding_server_crash_falls_back_to_keyword_search() -> None:
    client = _OpenAICompatibleClient(
        _ModelConfig(
            base_url="http://gateway.test/v1",
            api_key="test-key",
            model="qwen3-embedding:4b",
            path="/embeddings",
            timeout_seconds=60,
        )
    )
    response = httpx.Response(500, request=httpx.Request("POST", "http://gateway.test/v1/embeddings"))

    def crash(**_: object) -> None:
        raise InternalServerError(
            "llama-server process has terminated: signal: segmentation fault (core dumped)",
            response=response,
            body={"error": {"code": "bad_response_status_code"}},
        )

    client._sdk_client = SimpleNamespace(embeddings=SimpleNamespace(create=crash))  # type: ignore[assignment]

    assert client.embed_texts(["diagnostic"]) == []


def test_embedding_dimensions_are_forwarded() -> None:
    client = _OpenAICompatibleClient(
        _ModelConfig(
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            api_key="test-key",
            model="text-embedding-v4",
            path="/embeddings",
            timeout_seconds=60,
            dimensions=1536,
        )
    )
    captured: dict[str, object] = {}

    def create(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(data=[SimpleNamespace(embedding=[0.1, 0.2])])

    client._sdk_client = SimpleNamespace(embeddings=SimpleNamespace(create=create))  # type: ignore[assignment]

    assert client.embed_texts(["diagnostic"]) == [[0.1, 0.2]]
    assert captured["dimensions"] == 1536
