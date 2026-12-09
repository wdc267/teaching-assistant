from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.db import session as db_session
from app.db.models import KbBook, KbChunk
from app.services import knowledge


def test_tokenize_chinese_bigram():
    assert knowledge.tokenize_fts("循环变量") == ["循环", "环变", "变量"]


def test_tokenize_mixed_and_digits():
    tokens = knowledge.tokenize_fts("for 循环中的 range 123")
    assert "for" in tokens
    assert "range" in tokens
    assert "循环" in tokens
    assert all(not t.isdigit() for t in tokens)


def test_query_terms_dedupes_and_limits():
    terms = knowledge.query_terms("列表 列表 元素", limit=3)
    assert len(terms) <= 3
    assert len(set(terms)) == len(terms)
    # 单个 CJK 字会被保留；重复的 bigram 不重复出现
    assert knowledge.query_terms("循环循环") == ["循环", "环循"]


def test_build_query_truncates_each_part():
    query = knowledge.build_query("a" * 300, "b" * 300, "")
    assert len(query) <= 401


def test_render_references_respects_budget_and_format():
    refs = [
        knowledge.Reference("3.2.2", "在列表中添加元素", "列表可以保存多个元素。", 3, -2.0),
        knowledge.Reference("6.2", "使用字典", "字典是一系列键值对。", 2, -1.0),
    ]
    rendered = knowledge.render_references(refs, 40)
    assert rendered.startswith("[1] 3.2.2 在列表中添加元素｜")
    assert len(rendered) <= 40
    assert "页码" not in rendered


async def _seed() -> None:
    async with db_session.SessionFactory() as db:
        book = KbBook(title="测试教材", edition="t", source_hash="hash-1", page_count=10)
        db.add(book)
        await db.flush()

        prose = KbChunk(
            book_id=book.id,
            section_no="3.2.2",
            section_title="在列表中添加元素",
            chunk_type="prose",
            content="在列表中添加元素可以使用 append 方法，列表会按顺序保存元素。",
            content_fts=" ".join(
                knowledge.tokenize_fts("在列表中添加元素可以使用 append 方法，列表会按顺序保存元素。")
            ),
        )
        code = KbChunk(
            book_id=book.id,
            section_no="3.2.2",
            section_title="在列表中添加元素",
            chunk_type="code",
            content="列表 添加 元素 append 示例代码",
            content_fts=" ".join(knowledge.tokenize_fts("列表 添加 元素 append 示例代码")),
        )
        exercise = KbChunk(
            book_id=book.id,
            section_no="3.2",
            section_title="动手试一试",
            chunk_type="exercise",
            content="列表 添加 元素 练习题",
            content_fts=" ".join(knowledge.tokenize_fts("列表 添加 元素 练习题")),
        )
        cls = KbChunk(
            book_id=book.id,
            section_no="9.1",
            section_title="创建和使用类",
            chunk_type="prose",
            content="在 Python 中定义类使用 class 关键字，类是一类对象的模板。",
            content_fts=" ".join(
                knowledge.tokenize_fts("在 Python 中定义类使用 class 关键字，类是一类对象的模板。")
            ),
        )
        db.add_all([prose, code, exercise, cls])
        await db.flush()
        await db.execute(
            text("INSERT INTO kb_chunks_fts (chunk_id, content_fts) VALUES (:id, :fts)"),
            [
                {"id": prose.id, "fts": prose.content_fts},
                {"id": cls.id, "fts": cls.content_fts},
            ],
        )
        await db.commit()


async def test_search_returns_prose_only(db):
    await _seed()
    settings = get_settings()
    refs = await knowledge.search("列表怎么添加元素", settings)
    assert refs
    assert all(r.section_no == "3.2.2" for r in refs)
    assert all("示例代码" not in r.content for r in refs)
    assert all("练习题" not in r.content for r in refs)


async def test_search_returns_empty_when_no_match(db):
    await _seed()
    settings = get_settings()
    assert await knowledge.search("字典的键值对如何存储", settings) == []


async def test_retrieve_disabled_returns_empty(db, monkeypatch):
    await _seed()
    settings = get_settings()
    monkeypatch.setattr(settings, "rag_enabled", False)
    assert await knowledge.retrieve("列表怎么添加元素", settings) == ""


async def test_retrieve_timeout_returns_empty(db, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "rag_timeout_ms", 10)

    async def slow(*_args, **_kwargs):
        await asyncio.sleep(1)
        return []

    monkeypatch.setattr(knowledge, "search", slow)
    assert await knowledge.retrieve("列表怎么添加元素", settings) == ""


async def test_retrieve_failure_returns_empty(db, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "rag_enabled", True)

    async def boom(*_args, **_kwargs):
        raise RuntimeError("fts table missing")

    monkeypatch.setattr(knowledge, "search", boom)
    assert await knowledge.retrieve("列表怎么添加元素", settings) == ""


async def test_short_query_allows_single_term_match(db):
    await _seed()
    settings = get_settings()
    refs = await knowledge.search("类怎么定义", settings)
    assert any(r.section_no == "9.1" for r in refs)


def _configure_embedding(monkeypatch, model: str = "fake-embed"):
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://emb.test/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "test-key")
    monkeypatch.setattr(settings, "embedding_model", model)
    return settings


def _fake_embed(vector: list[float]):
    async def _embed(_text, _settings, *, timeout=None):  # noqa: ARG001
        return list(vector)

    return _embed


async def _seed_vectors(model: str = "fake-embed") -> None:
    async with db_session.SessionFactory() as db:
        book = KbBook(
            title="向量教材",
            edition="t",
            source_hash="hash-vec",
            page_count=10,
            embedding_model=model,
        )
        db.add(book)
        await db.flush()

        class_chunk = KbChunk(
            book_id=book.id,
            section_no="9.1",
            section_title="创建和使用类",
            chunk_type="prose",
            content="在 Python 中定义类使用 class 关键字，类是一类对象的模板。",
            content_fts=" ".join(
                knowledge.tokenize_fts(
                    "在 Python 中定义类使用 class 关键字，类是一类对象的模板。"
                )
            ),
            embedding=knowledge.pack_embedding([1.0, 0.0, 0.0]),
        )
        dict_chunk = KbChunk(
            book_id=book.id,
            section_no="6.2",
            section_title="使用字典",
            chunk_type="prose",
            content="字典是一系列键值对，键和值之间用冒号分隔。",
            content_fts=" ".join(
                knowledge.tokenize_fts("字典是一系列键值对，键和值之间用冒号分隔。")
            ),
            embedding=knowledge.pack_embedding([0.0, 1.0, 0.0]),
        )
        list_chunk = KbChunk(
            book_id=book.id,
            section_no="3.2",
            section_title="在列表中添加元素",
            chunk_type="prose",
            content="在列表中添加元素可以使用 append 方法。",
            content_fts=" ".join(
                knowledge.tokenize_fts("在列表中添加元素可以使用 append 方法。")
            ),
            embedding=knowledge.pack_embedding([0.6, 0.8, 0.0]),
        )
        db.add_all([class_chunk, dict_chunk, list_chunk])
        await db.flush()
        await db.execute(
            text("INSERT INTO kb_chunks_fts (chunk_id, content_fts) VALUES (:id, :fts)"),
            [
                {"id": chunk.id, "fts": chunk.content_fts}
                for chunk in (class_chunk, dict_chunk, list_chunk)
            ],
        )
        await db.commit()


def test_pack_embedding_normalizes_to_unit_length():
    blob = knowledge.pack_embedding([3.0, 4.0])
    assert knowledge.unpack_embedding(blob) == pytest.approx([0.6, 0.8])


def test_rrf_prefers_chunk_hit_by_both_paths():
    settings = get_settings()
    fts_refs = [
        knowledge.Reference("A", "a", "x", 2, -1.0, chunk_id=1),
        knowledge.Reference("B", "b", "x", 1, -2.0, chunk_id=2),
    ]
    vec_refs = [
        knowledge.Reference("B", "b", "x", 0, 0.9, chunk_id=2, cosine=0.9),
        knowledge.Reference("C", "c", "x", 0, 0.8, chunk_id=3, cosine=0.8),
    ]

    refs = knowledge._rrf_fuse(fts_refs, vec_refs, settings)

    assert [ref.chunk_id for ref in refs] == [2, 1, 3]
    assert refs[0].matched == 1
    assert refs[0].cosine == 0.9


async def test_vector_search_finds_chunk_without_fts_match(db, monkeypatch):
    await _seed_vectors()
    settings = _configure_embedding(monkeypatch)
    monkeypatch.setattr(
        knowledge.embeddings, "embed_query", _fake_embed([1.0, 0.0, 0.0])
    )

    # 与教材用语完全无关的口语查询，FTS 无命中，只能靠向量召回
    refs = await knowledge.search("嗯嗯嗯嗯", settings)

    assert refs
    assert refs[0].section_no == "9.1"
    assert refs[0].matched == 0
    assert refs[0].cosine == pytest.approx(1.0)
    assert all(ref.section_no != "6.2" for ref in refs)


async def test_vector_search_applies_min_cosine(db, monkeypatch):
    await _seed_vectors()
    settings = _configure_embedding(monkeypatch)
    monkeypatch.setattr(settings, "rag_min_cosine", 0.35)
    monkeypatch.setattr(
        knowledge.embeddings, "embed_query", _fake_embed([0.0, 1.0, 0.0])
    )

    refs = await knowledge.search("嗯嗯嗯嗯", settings)

    assert any(ref.section_no == "6.2" for ref in refs)
    # 9.1 的余弦为 0，低于阈值，必须被丢弃
    assert all(ref.section_no != "9.1" for ref in refs)


async def test_embedding_failure_falls_back_to_fts(db, monkeypatch):
    await _seed_vectors()
    settings = _configure_embedding(monkeypatch)

    async def boom(*_args, **_kwargs):
        raise knowledge.embeddings.EmbeddingError("service down")

    monkeypatch.setattr(knowledge.embeddings, "embed_query", boom)

    refs = await knowledge.search("列表怎么添加元素", settings)

    assert any(ref.section_no == "3.2" for ref in refs)


async def test_embedding_timeout_falls_back_to_fts(db, monkeypatch):
    await _seed_vectors()
    settings = _configure_embedding(monkeypatch)
    monkeypatch.setattr(settings, "rag_embed_timeout_ms", 10)
    monkeypatch.setattr(settings, "rag_timeout_ms", 800)

    async def slow(*_args, **_kwargs):
        await asyncio.sleep(1)
        return [1.0, 0.0, 0.0]

    monkeypatch.setattr(knowledge.embeddings, "embed_query", slow)

    refs = await knowledge.search("列表怎么添加元素", settings)

    assert any(ref.section_no == "3.2" for ref in refs)


async def test_model_mismatch_skips_vectors_without_calling_api(db, monkeypatch):
    await _seed_vectors(model="old-model")
    settings = _configure_embedding(monkeypatch, model="new-model")
    called = False

    async def track(*_args, **_kwargs):
        nonlocal called
        called = True
        return [1.0, 0.0, 0.0]

    monkeypatch.setattr(knowledge.embeddings, "embed_query", track)

    assert await knowledge.search("嗯嗯嗯嗯", settings) == []
    assert called is False


async def test_malformed_embeddings_are_skipped(db, monkeypatch):
    async with db_session.SessionFactory() as session:
        book = KbBook(
            title="坏向量教材",
            edition="t",
            source_hash="hash-bad",
            page_count=1,
            embedding_model="fake-embed",
        )
        session.add(book)
        await session.flush()
        bad_length = KbChunk(
            book_id=book.id,
            section_no="1.1",
            section_title="坏长度",
            chunk_type="prose",
            content="坏长度向量。",
            content_fts=" ".join(knowledge.tokenize_fts("坏长度向量。")),
            embedding=b"\x00\x01",
        )
        good = KbChunk(
            book_id=book.id,
            section_no="1.2",
            section_title="正常向量",
            chunk_type="prose",
            content="正常向量。",
            content_fts=" ".join(knowledge.tokenize_fts("正常向量。")),
            embedding=knowledge.pack_embedding([0.0, 1.0, 0.0]),
        )
        wrong_dim = KbChunk(
            book_id=book.id,
            section_no="1.3",
            section_title="维度不符",
            chunk_type="prose",
            content="维度不符向量。",
            content_fts=" ".join(knowledge.tokenize_fts("维度不符向量。")),
            embedding=knowledge.pack_embedding([1.0, 0.0]),
        )
        session.add_all([bad_length, good, wrong_dim])
        await session.flush()
        await session.execute(
            text("INSERT INTO kb_chunks_fts (chunk_id, content_fts) VALUES (:id, :fts)"),
            [
                {"id": chunk.id, "fts": chunk.content_fts}
                for chunk in (bad_length, good, wrong_dim)
            ],
        )
        await session.commit()

    settings = _configure_embedding(monkeypatch)
    monkeypatch.setattr(
        knowledge.embeddings, "embed_query", _fake_embed([0.0, 1.0, 0.0])
    )

    refs = await knowledge.search("嗯嗯嗯嗯", settings)

    assert [ref.section_no for ref in refs] == ["1.2"]
