"""Step blacklist: esclude gli articoli che corrispondono a una regola (deterministico)."""
import re
from collections import Counter
from urllib.parse import urlparse

from .. import db
from ..config import ConfigError
from ..context import RunContext


def _compile(patterns, kind: str) -> list[tuple]:
    compiled = []
    for pattern in patterns or []:
        try:
            compiled.append((f"{kind}:{pattern}", re.compile(str(pattern), re.IGNORECASE)))
        except re.error as exc:
            raise ConfigError(f"steps.blacklist.{kind}: regex non valida {pattern!r}: {exc}") from exc
    return compiled


def run(ctx: RunContext) -> dict:
    rules = (ctx.config.get("steps") or {}).get("blacklist") or {}
    categories = [str(c) for c in rules.get("categories") or []]
    feeds = [str(f) for f in rules.get("feeds") or []]
    url_rules = _compile(rules.get("url_patterns"), "url_patterns")
    kw_rules = _compile(rules.get("keywords"), "keywords")

    def first_match(item) -> str | None:
        category = item.category.lower()
        for c in categories:
            if category == c.lower():
                return f"categories:{c}"
        feed = item.feed_title.lower()
        host = urlparse(item.url).netloc.lower()
        for f in feeds:
            if f.lower() in feed or f.lower() in host:
                return f"feeds:{f}"
        for name, rx in url_rules:
            if rx.search(item.url):
                return name
        text = f"{item.title} {item.excerpt}"
        for name, rx in kw_rules:
            if rx.search(text):
                return name
        return None

    checked = ctx.alive()
    by_rule: Counter = Counter()
    pairs = []
    for item in checked:
        rule = first_match(item)
        pairs.append((rule, item.id))
        if rule:
            item.drop_reason = "blacklist"
            item.detail = rule
            by_rule[rule] += 1

    with db.connect() as conn:
        db.set_blacklisted(conn, pairs)
    return {"checked": len(checked), "dropped": sum(by_rule.values()), "by_rule": dict(by_rule)}
