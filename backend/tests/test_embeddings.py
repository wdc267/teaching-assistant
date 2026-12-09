from __future__ import annotations

import pytest

from app.config import get_settings
from app.llm import embeddings


class _Item:
    def __init__(self, index: int, embedding: list[float]) -> None:
        self.index = index
        self.embedding = embedding


class _Response:
    def __init__(self, data: list[_Item]) -> None:
        self.data = data


class _EmbeddingsAPI:
    def __init__(self, responses: list[_Response], calls: list[dict]) -> None:
        self._responses = responses
        self._calls = calls

    async def create(self, *, model: str, input, timeout):  # noqa: A002
        self._calls.append(
            {"model": model, "input": list(input), "timeout": timeout}
        )
        return self._responses.pop(0)


class _FakeClient:
    def __init__(self, responses: list[_Response], calls: list[dict], **kwargs) -> None:
        self.embeddings = _EmbeddingsAPI(responses, calls)
        self.kwargs = kwargs

    async def close(self) -> None:
        pass


def _install(monkeypatch, responses: list[_Response]) -> list[dict]:
    calls: list[dict] = []
    monkeypatch.setattr(
        embeddings, "AsyncOpenAI", lambda **kwargs: _FakeClient(responses, calls, **kwargs)
    )
    return calls


def _configure(monkeypatch) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "embedding_base_url", "https://emb.test/v1")
    monkeypatch.setattr(s, "embedding_api_key", "test-key")
    monkeypatch.setattr(s, "embedding_model", "test-model")


async def test_embed_texts_batches_and_sorts_by_index(monkeypatch):
    _configure(monkeypatch)
    calls = _install(
        monkeypatch,
        [
            _Response([_Item(1, [0.0, 1.0]), _Item(0, [1.0, 0.0])]),
            _Response([_Item(0, [0.5, 0.5])]),
        ],
    )

    vectors = await embeddings.embed_texts(
        ["a", "b", "c"], get_settings(), batch_size=2
    )

    assert [call["input"] for call in calls] == [["a", "b"], ["c"]]
    assert all(call["model"] == "test-model" for call in calls)
    assert vectors == [[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]]


async def test_embed_texts_wraps_client_errors(monkeypatch):
    _configure(monkeypatch)

    class _Broken:
        def __init__(self, **kwargs) -> None:
            self.embeddings = self

        async def create(self, **kwargs):
            raise RuntimeError("boom")

        async def close(self) -> None:
            pass

    monkeypatch.setattr(embeddings, "AsyncOpenAI", lambda **kwargs: _Broken(**kwargs))

    with pytest.raises(embeddings.EmbeddingError):
        await embeddings.embed_texts(["a"], get_settings())


async def test_embed_texts_rejects_zero_vector(monkeypatch):
    _configure(monkeypatch)
    _install(monkeypatch, [_Response([_Item(0, [0.0, 0.0])])])

    with pytest.raises(embeddings.EmbeddingError):
        await embeddings.embed_texts(["a"], get_settings())


async def test_embed_texts_rejects_dimension_change(monkeypatch):
    _configure(monkeypatch)
    _install(
        monkeypatch,
        [
            _Response([_Item(0, [1.0, 0.0])]),
            _Response([_Item(0, [1.0, 0.0, 0.0])]),
        ],
    )

    with pytest.raises(embeddings.EmbeddingError):
        await embeddings.embed_texts(["a", "b"], get_settings(), batch_size=1)


async def test_embed_texts_requires_configuration(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "embedding_base_url", "")
    monkeypatch.setattr(s, "embedding_model", "")

    with pytest.raises(embeddings.EmbeddingError):
        await embeddings.embed_texts(["a"], s)


async def test_embed_texts_rejects_empty_text(monkeypatch):
    _configure(monkeypatch)

    with pytest.raises(embeddings.EmbeddingError):
        await embeddings.embed_texts(["a", "  "], get_settings())
