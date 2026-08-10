import httpx

from app.core.config import Settings
from app.services.mcp_gateway import McpGateway


def test_jina_reader_preserves_source_scheme(monkeypatch) -> None:
    requested_urls: list[str] = []

    def get(url: str, **_: object) -> httpx.Response:
        requested_urls.append(url)
        return httpx.Response(
            200,
            text="# Example\n\n" + "body " * 30,
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr("app.services.mcp_gateway.httpx.get", get)
    gateway = McpGateway(Settings(_env_file=None, mcp_jina_url="https://r.jina.ai"))

    gateway.read_url_markdown("https://example.com/article")

    assert requested_urls == ["https://r.jina.ai/https://example.com/article"]


def test_jina_reader_retries_transient_transport_error(monkeypatch) -> None:
    requested_urls: list[str] = []

    def get(url: str, **_: object) -> httpx.Response:
        requested_urls.append(url)
        request = httpx.Request("GET", url)
        if len(requested_urls) == 1:
            raise httpx.ConnectError(
                "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol",
                request=request,
            )
        return httpx.Response(200, text="# Example\n\n" + "body " * 30, request=request)

    monkeypatch.setattr("app.services.mcp_gateway.httpx.get", get)
    gateway = McpGateway(Settings(_env_file=None, mcp_jina_url="https://r.jina.ai"))

    result = gateway.read_url_markdown("https://example.com/article")

    assert result.provider == "jina"
    assert requested_urls == [
        "https://r.jina.ai/https://example.com/article",
        "https://r.jina.ai/https://example.com/article",
    ]
