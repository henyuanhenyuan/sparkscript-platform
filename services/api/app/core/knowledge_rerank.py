"""Second-stage query-to-document scoring for the fused candidate set."""

import re
import unicodedata

_WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+")
_HAN = re.compile(r"[\u3400-\u9fff]")


def _terms(text: str) -> tuple[str, set[str]]:
    words = _WORDS.findall(unicodedata.normalize("NFKC", text).casefold())
    terms = set()
    for word in words:
        if len(word) > 1 and _HAN.match(word):
            terms.update(word[index:index + 2] for index in range(len(word) - 1))
        else:
            terms.add(word)
    return " ".join(words), terms


def _match(query_phrase: str, query_terms: set[str], text: str) -> tuple[float, bool]:
    phrase, terms = _terms(text)
    coverage = len(query_terms & terms) / len(query_terms)
    return coverage, coverage == 1 and query_phrase in phrase


def rerank_candidates(query: str, candidates: list[dict]) -> list[dict]:
    query_phrase, query_terms = _terms(query)
    if not query_terms:
        return candidates
    scored = []
    for item in candidates:
        title_coverage, title_phrase = _match(query_phrase, query_terms, item["title"])
        body_coverage, body_phrase = _match(query_phrase, query_terms, item["content"])
        # Keep semantic/lexical recall order for ties and semantic-only queries.
        score = (
            0.50 * item["hybridScore"]
            + 0.15 * title_coverage + 0.05 * title_phrase
            + 0.20 * body_coverage + 0.10 * body_phrase
        )
        scored.append({**item, "rerankScore": round(score, 6)})
    return sorted(scored, key=lambda item: item["rerankScore"], reverse=True)
