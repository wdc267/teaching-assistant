from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable


class LLMError(Exception):
    """模型调用失败（超时、5xx、返回非法 JSON 等）。"""


@runtime_checkable
class ChatLLM(Protocol):
    """LLM 适配层接口。换供应商只需新增一个实现，业务代码不动。"""

    async def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float = 0.0,
        timeout: float = 8.0,
        max_tokens: int | None = None,
    ) -> dict:
        """返回已解析的 JSON 对象。失败抛 LLMError。

        max_tokens 必须给：推理模型不设上限时会生成很长的思考链，
        16s+ 才返回，导致判定超时。
        """

    async def chat_text(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float = 0.0,
        timeout: float = 15.0,
        max_tokens: int | None = None,
    ) -> str:
        """返回纯文本回复（不要求 JSON）。用于摘要等自由文本场景。"""

    def chat_stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float = 0.7,
        timeout: float = 60.0,
        max_tokens: int | None = None,
        usage_out: list[dict] | None = None,
    ) -> AsyncIterator[str]:
        """逐块产出文本增量。

        ``usage_out`` 是调用方提供的可变列表：实现方在流结束时若能拿到
        token 用量，就往里 append 一个 dict（附录 B5.3）。拿不到就什么都不做，
        不能因此让流失败——用量只是观测数据。
        """
