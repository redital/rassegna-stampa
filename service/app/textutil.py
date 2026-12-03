"""Utilità per il testo."""
import re
from html.parser import HTMLParser


class _Stripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("p", "br", "div", "li"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(raw: str) -> str:
    """Toglie i tag HTML e normalizza gli spazi. Non genera né riassume nulla."""
    if not raw:
        return ""
    parser = _Stripper()
    parser.feed(raw)
    parser.close()
    return re.sub(r"\s+", " ", "".join(parser.parts)).strip()
