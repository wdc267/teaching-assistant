"""OpenAI 兼容 embedding 客户端（附录 B4.6）。

只在教材入库与检索时使用，不进入对话模型调用链路。
任何失败都抛 ``EmbeddingError``，由调用方决定降级（运行时退化为 FTS-only）。
"""

from __future__ import annotations

import math

from openai import AsyncOpenAI

from app.config import Settings


class EmbeddingError(RuntimeError):
    """embedding 服务不可用、配置缺失或返回格式异常。"""


def is_configured(settings: Settings) -> bool:
    """base_url 与 model 都配置了才尝试调用；key 可为空以兼容无鉴权服务。"""
    return bool(settings.embedding_base_url and settings.embedding_model)


async def embed_texts(
    texts: list[str],
    settings: Settings,
    *,
    batch_size: int | None = None,
    timeout: float | None = None,
    max_retries: int = 0,
) -> list[list[float]]:
    """批量获取 embedding，返回顺序与 ``texts`` 一致。

    按 ``embedding_batch_size`` 分批请求；响应按 ``index`` 排序，
    避免部分供应商乱序返回。
    """
    items = [t for t in texts]
    if not items:
        return []
    if not is_configured(settings):
        raise EmbeddingError("embedding backend is not configured")
    if any(not isinstance(text, str) or not text.strip() for text in items):
        raise EmbeddingError("embedding input contains empty text")

    size = max(1, batch_size or settings.embedding_batch_size)
    client: AsyncOpenAI | None = None
    out: list[list[float]] = []
    dim: int | None = None
    try:
        try:
            client = AsyncOpenAI(
                base_url=settings.embedding_base_url,
                api_key=settings.embedding_api_key or "missing",
                max_retries=max_retries,
            )
        except Exception as exc:  # noqa: BLE001 - 配置错误也要可降级
            raise EmbeddingError(f"embedding client init failed: {exc}") from exc

        for start in range(0, len(items), size):
            batch = items[start : start + size]
            resp = await client.embeddings.create(
                model=settings.embedding_model,
                input=batch,
                timeout=(
                    timeout if timeout is not None else settings.embedding_timeout
                ),
            )

            data = sorted(resp.data, key=lambda item: getattr(item, "index", 0))
            if len(data) != len(batch):
                raise EmbeddingError(
                    f"embedding count mismatch: sent {len(batch)}, got {len(data)}"
                )
            if {getattr(item, "index", -1) for item in data} != set(range(len(batch))):
                raise EmbeddingError("embedding response has invalid index values")
            for item in data:
                vector = [float(x) for x in item.embedding]
                if not vector:
                    raise EmbeddingError("embedding returned an empty vector")
                if not all(math.isfinite(x) for x in vector):
                    raise EmbeddingError("embedding returned non-finite values")
                if not any(abs(x) > 0 for x in vector):
                    raise EmbeddingError("embedding returned a zero vector")
                if dim is None:
                    dim = len(vector)
                elif len(vector) != dim:
                    raise EmbeddingError("embedding dimension changed between batches")
                out.append(vector)
    except EmbeddingError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转成可降级的错误
        raise EmbeddingError(f"embedding request failed: {exc}") from exc
    finally:
        if client is not None:
            await client.close()
    return out


async def embed_query(
    text: str, settings: Settings, *, timeout: float | None = None
) -> list[float]:
    """单条查询向量；空文本直接报错，由调用方降级。"""
    text = (text or "").strip()
    if not text:
        raise EmbeddingError("empty embedding query")
    vectors = await embed_texts([text], settings, batch_size=1, timeout=timeout)
    if not vectors:
        raise EmbeddingError("embedding returned no vector")
    return vectors[0]
