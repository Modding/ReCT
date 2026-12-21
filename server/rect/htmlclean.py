"""Allowlist filter for the HTML of the legal pages (imprint, privacy policy).

The admin pastes this HTML, often from a generator. Only plain text markup is kept:
headings, paragraphs, lists, tables, emphasis and links to http(s), mailto and tel.
Everything else (scripts, styles, forms, meta refresh, event handlers, attributes)
is dropped, so the public page cannot redirect, run code or phish even if the
admin account is taken over.
"""

from html import escape
from html.parser import HTMLParser

ALLOWED_TAGS = {
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "br", "hr", "div", "span", "section",
    "ul", "ol", "li", "dl", "dt", "dd", "strong", "b", "em", "i", "u", "small", "sub", "sup",
    "blockquote", "address", "table", "thead", "tbody", "tr", "th", "td", "a",
}
VOID_TAGS = {"br", "hr"}
# Content of these is dropped too, not only the tags.
DROP_CONTENT = {"script", "style", "template", "noscript", "iframe", "object", "svg", "math", "title", "head"}
LINK_PREFIXES = ("https://", "http://", "mailto:", "tel:", "#")


class _Cleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[str] = []
        self.skip = 0  # depth inside DROP_CONTENT elements

    def handle_starttag(self, tag, attrs):
        if tag in DROP_CONTENT:
            self.skip += 1
            return
        if self.skip or tag not in ALLOWED_TAGS:
            return
        if tag == "a":
            href = next((v for k, v in attrs if k == "href" and v), "").strip()
            if href.lower().startswith(LINK_PREFIXES):
                external = not href.startswith("#")
                rel = ' rel="noopener noreferrer" target="_blank"' if external else ""
                self.out.append(f'<a href="{escape(href)}"{rel}>')
            else:
                self.out.append("<a>")
        else:
            self.out.append(f"<{tag}>")
        if tag not in VOID_TAGS:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag in DROP_CONTENT:
            self.skip -= 1
        elif tag in self.open and tag not in VOID_TAGS and self.open[-1] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in DROP_CONTENT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag not in self.open:
            return
        while self.open:  # close what is still open inside, so the output stays well-formed
            inner = self.open.pop()
            self.out.append(f"</{inner}>")
            if inner == tag:
                break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(escape(data, quote=False))


def clean(source: str) -> str:
    parser = _Cleaner()
    parser.feed(source)
    parser.close()
    parser.out.extend(f"</{tag}>" for tag in reversed(parser.open))
    return "".join(parser.out).strip()
