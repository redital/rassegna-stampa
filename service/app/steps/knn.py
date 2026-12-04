"""Punteggio k-NN sui macro-topic. Funzioni pure, senza database né rete.

Per un articolo si prendono i k esempi più simili. Lo score di un macro-topic è
    somma(similarità^p dei vicini che appartengono a quel macro-topic) / k
quindi cresce sia con la similarità dei vicini sia con il loro numero: 3 vicini su 5 dello stesso
macro-topic pesano più di uno solo, e se tutti i vicini sono lontani lo score resta basso.
"""
from collections import Counter, defaultdict


def score_macros(neighbors: list[dict], subtopic_to_macro: dict, k: int, power: float = 1.0):
    """neighbors: [{"subtopic", "similarity"}]. Restituisce (score per macro-topic, vicini per macro-topic)."""
    sums: dict[str, float] = defaultdict(float)
    counts: Counter = Counter()
    for n in neighbors:
        macro = subtopic_to_macro.get(n["subtopic"])
        if macro is None:
            continue
        sums[macro] += max(float(n["similarity"]), 0.0) ** power
        counts[macro] += 1
    k = max(int(k), 1)
    return {m: s / k for m, s in sums.items()}, dict(counts)


def rank(scores: dict) -> list[tuple[str, float]]:
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


def select_topics(scores: dict, min_score: float, max_topics: int, max_drop_from_top: float):
    """Macro-topic che passano la soglia minima, al massimo max_topics.

    Con max_drop_from_top > 0 si scartano quelli che distano dal primo più di quel valore;
    con 0 passano tutti quelli sopra la soglia minima.
    """
    ranked = rank(scores)
    if not ranked or ranked[0][1] < min_score:
        return []
    top = ranked[0][1]
    kept = [
        (m, s)
        for m, s in ranked
        if s >= min_score and (max_drop_from_top <= 0 or top - s <= max_drop_from_top + 1e-12)
    ]
    return kept[: max(1, int(max_topics))]


def candidates_above(scores: dict, min_score: float, limit: int) -> list[tuple[str, float]]:
    return [(m, s) for m, s in rank(scores) if s >= min_score][: max(1, int(limit))]


def ambiguity(scores: dict, min_score: float, gray_margin: float, close_margin: float) -> str | None:
    """Perché conviene chiedere al giudice: "gray" (miglior score appena sopra la soglia),
    "close" (candidati molto vicini tra loro), oppure None."""
    ranked = [(m, s) for m, s in rank(scores) if s >= min_score]
    if not ranked:
        return None
    if ranked[0][1] < min_score + gray_margin - 1e-12:
        return "gray"
    for (_, a), (_, b) in zip(ranked, ranked[1:]):
        if a - b <= close_margin + 1e-12:
            return "close"
    return None
