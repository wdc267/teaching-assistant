from __future__ import annotations

# 固定话术（PRD 6.4）：由代码直接返回，不调用 LLM，保证一致性
TEXT_NEED_NAME = "请先输入你的姓名，格式：姓名xxx"
TEXT_PLEA_FOR_ANSWER = (
    "抱歉，我无法直接提供完整答案。请你描述一下当前遇到的具体困惑，"
    "我会为你提供对应的引导支持。"
)
TEXT_OFFTOPIC = (
    "我是信息技术课的学习助手，只能帮你解决课堂上的编程学习问题。"
    "我们回到刚才的问题吧，你卡在哪一步了？"
)
TEXT_GUARD_FALLBACK = "我们先换个角度：你能说说你现在想解决的是哪一步吗？"
TEXT_LLM_ERROR = "我这边暂时没能理清你的问题，可以再描述一次吗？"

# 判定服务不可用：必须让学生知道「这次不算数」，而不是静默按不确定处理
TEXT_JUDGE_UNAVAILABLE = (
    "系统暂时没能判断你的回答，这一轮不计入。"
    "可以先继续描述你的思路，或稍后再试一次。"
)

# 姓名门禁（PRD 8.1）
NAME_PATTERN = r"^\s*姓名\s*(\S{1,20})\s*$"

# 新会话的默认标题
DEFAULT_SESSION_TITLE = "新的对话"
TITLE_MAX_LEN = 20
