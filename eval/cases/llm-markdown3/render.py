import markdown


def render(text):
    return markdown.markdown(text, ["markdown.extensions.tables", "markdown.extensions.fenced_code"])
