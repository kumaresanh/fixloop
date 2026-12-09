from render import render


def test_table():
    html = render("| a | b |\n|---|---|\n| 1 | 2 |")
    assert "<table>" in html and "<td>1</td>" in html


def test_fenced_code():
    assert "<code>" in render("```\nx = 1\n```")
