"""OpenAI 兼容协议的实现（DeepSeek / Qwen / GLM / Moonshot / OpenAI 均可）。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from openai import APIError, APITimeoutError, AsyncOpenAI

from app.config import Settings
from app.llm.base import LLMError


class OpenAICompatLLM:
    def __init__(self, settings: Settings) -> None:
        self._client = AsyncOpenAI(
            base_url=settings.model_base_url,
            api_key=settings.model_api_key or "missing",
            max_retries=0,
        )

    async def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float = 0.0,
        timeout: float = 8.0,
        max_tokens: int | None = None,
    ) -> dict:
        # 优先请求 json_object 模式；部分兼容实现不支持，降级为纯文本解析。
        # 只有"疑似不支持 response_format"时才降级，认证/网络错误直接抛出，
        # 避免无意义的重复请求。
        for use_json_mode in (True, False):
            extra: dict = {"response_format": {"type": "json_object"}} if use_json_mode else {}
            if max_tokens:
                # 推理模型必须有上限，否则思考链可长达数千 token
                extra["max_tokens"] = max_tokens
            try:
                resp = await self._client.chat.completions.create(
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    timeout=timeout,
                    **extra,
                )
            except APITimeoutError as exc:
                raise LLMError(f"judge timeout: {exc}") from exc
            except APIError as exc:
                if use_json_mode and _looks_like_param_unsupported(exc):
                    continue
                raise LLMError(f"judge api error: {exc}") from exc

            raw = (resp.choices[0].message.content or "").strip()
            try:
                data = _extract_json(raw)
            except ValueError:
                if use_json_mode:
                    continue
                raise LLMError(f"judge returned non-json: {raw[:200]}") from None
            if isinstance(data, dict):
                return data
        raise LLMError("judge returned invalid json")

    async def chat_text(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float = 0.0,
        timeout: float = 15.0,
        max_tokens: int | None = None,
    ) -> str:
        extra: dict = {}
        if max_tokens:
            extra["max_tokens"] = max_tokens
        try:
            resp = await self._client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=temperature,
                timeout=timeout,
                **extra,
            )
        except APITimeoutError as exc:
            raise LLMError(f"text timeout: {exc}") from exc
        except APIError as exc:
            raise LLMError(f"text api error: {exc}") from exc
        return (resp.choices[0].message.content or "").strip()

    async def chat_stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float = 0.7,
        timeout: float = 60.0,
        max_tokens: int | None = None,
        usage_out: list[dict] | None = None,
    ) -> AsyncIterator[str]:
        # 流式响应默认不返回 usage，必须显式要求；部分兼容实现不认这个参数，
        # 所以失败时去掉重试一次（与 chat_json 的 response_format 降级同思路）。
        for include_usage in (True, False):
            extra: dict = {}
            if max_tokens:
                extra["max_tokens"] = max_tokens
            if include_usage:
                extra["stream_options"] = {"include_usage": True}
            try:
                stream = await self._client.chat.completions.create(
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    timeout=timeout,
                    stream=True,
                    **extra,
                )
            except APITimeoutError as exc:
                raise LLMError(f"gen request failed: {exc}") from exc
            except APIError as exc:
                if include_usage and _looks_like_stream_options_unsupported(exc):
                    continue
                raise LLMError(f"gen request failed: {exc}") from exc
            break

        try:
            async for chunk in stream:
                # usage-only chunk 的 choices 为空，必须在 continue 之前取走
                usage = getattr(chunk, "usage", None)
                if usage is not None and usage_out is not None:
                    usage_out.append(
                        {
                            "model": getattr(chunk, "model", None) or model,
                            "prompt_tokens": getattr(usage, "prompt_tokens", None),
                            "completion_tokens": getattr(usage, "completion_tokens", None),
                        }
                    )
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                text = getattr(delta, "content", None)
                if text:
                    yield text
        except (APITimeoutError, APIError) as exc:
            raise LLMError(f"gen stream failed: {exc}") from exc
        finally:
            # 生成器被提前 close（护栏命中后 break）时也必须关闭底层 HTTP 流，
            # 否则连接悬挂，多次触发会耗尽连接池。
            await stream.close()


def _looks_like_param_unsupported(exc: APIError) -> bool:
    """判断 4xx 是否因为供应商不支持 response_format，而不是认证/限流等其他错误。"""
    status = getattr(exc, "status_code", None)
    if status not in (400, 404, 422):
        return False
    text = str(exc).lower()
    return any(k in text for k in ("response_format", "json_object", "json mode", "unsupported"))


def _looks_like_stream_options_unsupported(exc: APIError) -> bool:
    """4xx 是否因为供应商不认 ``stream_options`` / ``include_usage``。"""
    status = getattr(exc, "status_code", None)
    if status not in (400, 404, 422):
        return False
    text = str(exc).lower()
    return any(
        k in text
        for k in ("stream_options", "include_usage", "unsupported", "unrecognized", "unknown")
    )


def _extract_json(raw: str) -> dict:
    """容忍 ```json 包裹与前后多余文本。"""
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no json object") from None
        return json.loads(text[start : end + 1])
