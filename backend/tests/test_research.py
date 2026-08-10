from types import SimpleNamespace

from app.services.research import ResearchService


def test_chunk_embeddings_respect_provider_batch_limit() -> None:
    batch_sizes: list[int] = []
    service = ResearchService.__new__(ResearchService)
    service.models = SimpleNamespace(
        embed_texts=lambda texts: batch_sizes.append(len(texts)) or [[0.0] for _ in texts]
    )
    service.session = SimpleNamespace(add=lambda _: None, flush=lambda: None)
    document = SimpleNamespace(id="document-id")
    chunk_records = [
        {
            "document": document,
            "chunk": {
                "chunk_index": index,
                "section_path": "section",
                "content_md": str(index),
                "content_for_embedding": str(index),
                "token_count": 1,
            },
        }
        for index in range(33)
    ]

    service._store_chunk_embeddings(chunk_records)

    assert batch_sizes == [32, 1]
