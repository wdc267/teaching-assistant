"""输出后置防泄漏校验（PRD 9.5）。

设计要点：回复很短（引导语多为 1-2 句），逐块扫描的开销可以忽略，
因此可以在流式过程中一边输出一边检测；一旦命中就由调用方发 reset 事件。
纯函数，无外部依赖，便于单测。

重要：**不能因为缩进就判为代码**。LLM 用 markdown 输出列表时，
编号列表的续行必然带 2-4 空格缩进（"1. xxx\\n   继续说明"），
用缩进做特征会把正常引导语全部误杀。代码特征只认：代码块、
函数调用、关键字语法、赋值与比较运算符。
"""

from __future__ import annotations

import re

_CODE_BLOCK = re.compile(r"```")

# 代码特征：必须是"代码里才有的语法"，不能是"排版上的样子"
_CODE_FEATURES = [
    # 已知的函数调用（带括号且括号内非空或紧接英文标识符）
    re.compile(
        r"\b(print|input|range|len|int|str|float|list|dict|tuple|set|open|append|"
        r"split|join|sort|sorted|sum|min|max|abs|enumerate|zip)\s*\(",
        re.IGNORECASE,
    ),
    # Python 关键字 + 语法符号
    re.compile(r"\b(def|class|import|from)\s+[A-Za-z_]\w*"),
    re.compile(r"\b(for|while)\s+[A-Za-z_]\w*\s+(in|range)\b"),
    re.compile(r"\b(if|elif)\s+[A-Za-z_]\w*\s*(==|!=|<|>|<=|>=)"),
    re.compile(r"\breturn\b\s+[^\n，。？！]*$", re.MULTILINE),
    # 赋值语句：标识符 = 值（排除 markdown 粗体 **、箭头 =>、比较 ==）
    re.compile(r"(?<![\w*])[A-Za-z_]\w*\s*=\s*(?![-=>])\S"),
    # 复合赋值 / 自增：s += i, n -= 1, x *= 2
    re.compile(r"[A-Za-z_]\w*\s*(\+=|-=|\*=|/=|//=|%=)\s*\S"),
    # 比较运算符
    re.compile(r"[=!<>]="),
    # 带下划线的标识符 / 驼峰式变量名（中文引导语里不会出现）
    re.compile(r"\b[a-z]+_[a-z_]+\b"),
]

# 终值答案句式
_FINAL_ANSWER = [
    re.compile(r"(答案|结果|输出)\s*(是|为|应该是|等于)\s*[:：]?\s*[-+]?\d"),
    re.compile(r"正确答案"),
    re.compile(r"等于\s*[-+]?\d+\s*$", re.MULTILINE),
]


def check(text: str) -> tuple[bool, str]:
    """返回 (是否命中违规, 命中的规则名)。"""
    if not text:
        return False, ""

    if _CODE_BLOCK.search(text):
        return True, "code_block"

    for pattern in _CODE_FEATURES:
        if pattern.search(text):
            return True, f"code_feature:{pattern.pattern}"

    for pattern in _FINAL_ANSWER:
        if pattern.search(text):
            return True, f"final_answer:{pattern.pattern}"

    return False, ""


def is_safe(text: str) -> bool:
    return not check(text)[0]
