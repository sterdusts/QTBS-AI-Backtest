"""Render the local research notes for display in the report pane."""
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

_PARSER = MarkdownIt("commonmark", {"html": False}).enable("table")


def _public_link(href):
    try:
        url = urlsplit(href)
        return url.scheme in {"https", "http"} and bool(url.netloc)
    except ValueError:
        return False


def render_notes(text):
    env = {}
    tokens = _PARSER.parse(text, env)
    for token in tokens:
        if not token.children:
            continue
        links = []
        for child in token.children:
            if child.type == "image":
                child.type = "text"
                child.attrs.clear()
                child.children = None
            elif child.type == "link_open":
                safe = _public_link(child.attrGet("href") or "")
                links.append(safe)
                if safe:
                    child.attrSet("target", "_blank")
                    child.attrSet("rel", "noopener noreferrer")
                else:
                    child.tag = "span"
                    child.attrs.clear()
            elif child.type == "link_close" and links and not links.pop():
                child.tag = "span"
    return _PARSER.renderer.render(tokens, _PARSER.options, env)
