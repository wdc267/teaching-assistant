from __future__ import annotations

from app.services import syntax_check


def _render(text: str) -> str:
    return syntax_check.render_checks(syntax_check.check_message(text))


# ---------- 围栏代码块 ----------
def test_valid_fenced_python():
    report = syntax_check.check_message(
        "看我的代码：\n```python\nfor i in range(3):\n    print(i)\n```"
    )
    assert len(report.checks) == 1
    item = report.checks[0]
    assert item.ok and not item.skipped
    assert item.line is None
    assert "第 1 段代码：语法正确" in syntax_check.render_checks(report)


def test_fenced_syntax_error_reports_line_without_source():
    secret = "TOKEN_SHOULD_NOT_ECHO"
    report = syntax_check.check_message(
        f"```python\nx = 1\nfor i in range(3)  # {secret}\n```"
    )
    item = report.checks[0]
    assert not item.ok
    assert item.line == 2
    rendered = syntax_check.render_checks(report)
    assert "第 2 行附近无法解析" in rendered
    # 只回显 SyntaxError.msg，绝不回显源码行
    assert secret not in rendered


def test_non_python_fences_are_ignored():
    assert syntax_check.check_message(
        "```javascript\nconst x = ;\n```"
    ).checks == ()
    assert syntax_check.check_message(
        "```text\nfor i in range(3)\n```"
    ).checks == ()
    assert syntax_check.check_message(
        "~~~python\nprint(1)\n~~~"
    ).checks


def test_indented_fence_is_dedented():
    report = syntax_check.check_message(
        "```python\n    for i in range(3):\n        print(i)\n```"
    )
    assert report.checks[0].ok


def test_unclosed_fence_does_not_crash():
    # 未闭合围栏按普通文本处理，代码行仍可被无围栏提取
    report = syntax_check.check_message("```python\nfor i in range(3):\n    print(i)")
    assert len(report.checks) == 1
    assert report.checks[0].ok


# ---------- 无围栏文本 ----------
def test_loose_code_with_prose_is_checked():
    report = syntax_check.check_message(
        "我运行后输出是 0\n\nfor i in range(1, 101):\n    s = s + i\nprint(s)"
    )
    assert len(report.checks) == 1
    assert report.checks[0].ok


def test_loose_syntax_error_is_reported():
    report = syntax_check.check_message(
        "s = 0\nfor i in range(1, 101)\n    s = s + i"
    )
    assert len(report.checks) == 1
    item = report.checks[0]
    assert not item.ok
    assert item.line == 2


def test_prose_only_has_no_checks():
    assert syntax_check.check_message("我觉得 s=0 应该放在循环前面").checks == ()
    assert syntax_check.check_message("这个循环怎么写？").checks == ()
    assert syntax_check.check_message("s=0").checks == ()


def test_single_line_print_is_checked():
    report = syntax_check.check_message("print(sum(range(1, 101)))")
    assert len(report.checks) == 1
    assert report.checks[0].ok


def test_indented_fragment_is_ignored():
    # 只截到循环体/函数体时无法单独解析，不能据此误报
    assert syntax_check.check_message(
        "    for i in range(3):\n        print(i)"
    ).checks == ()


def test_chinese_comment_does_not_split_code_block():
    report = syntax_check.check_message(
        "for i in range(3):\n    # 打印\n    print(i)  # 累加"
    )
    assert len(report.checks) == 1
    assert report.checks[0].ok


def test_chinese_string_literal_in_body_is_kept():
    report = syntax_check.check_message(
        'for i in range(3):\n    print("开始")\n    print("结束")'
    )
    assert len(report.checks) == 1
    assert report.checks[0].ok


# ---------- 边界与容错 ----------
def test_empty_messages():
    assert syntax_check.check_message("").checks == ()
    assert syntax_check.check_message("   \n  ").checks == ()
    assert _render("") == ""


def test_block_limit_and_omitted_note():
    text = "\n".join(f"```python\nprint({i})\n```" for i in range(5))
    report = syntax_check.check_message(text)
    assert len(report.checks) == syntax_check.MAX_BLOCKS
    assert report.omitted == 2
    assert "另有 2 段代码未检查" in syntax_check.render_checks(report)


def test_oversized_block_is_skipped():
    code = "x = 1\n" * 2000
    report = syntax_check.check_message(f"```python\n{code}\n```")
    assert report.checks[0].skipped
    assert "未检查" in syntax_check.render_checks(report)


def test_check_never_executes_code(tmp_path):
    target = tmp_path / "pwned.txt"
    text = (
        "```python\n"
        f"open({str(target)!r}, 'w').write('x')\n"
        "while True:\n"
        "    pass\n"
        "```"
    )
    report = syntax_check.check_message(text)
    assert report.checks and report.checks[0].ok
    # 只 ast.parse，不执行；否则这里会卡死并写出文件
    assert not target.exists()
