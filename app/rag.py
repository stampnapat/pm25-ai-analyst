"""Small retrieval index over the curated knowledge docs.

Character n-gram TF-IDF instead of embeddings: Thai has no spaces between words, so word
tokenizers need a segmenter, while char n-grams work for Thai and English with zero extra
services or API keys. The corpus is a few dozen chunks, so this is fast and good enough;
the eval set measures it (retrieval hit rate) so a swap to embeddings can be justified by numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import linear_kernel

from app.config import settings


@dataclass
class Chunk:
    doc_id: str
    doc_title: str
    source: str
    url: str
    heading: str
    text: str


def _parse_front_matter(raw: str) -> tuple[dict[str, str], str]:
    meta: dict[str, str] = {}
    if raw.startswith("---"):
        _, fm, body = raw.split("---", 2)
        for line in fm.strip().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        return meta, body
    return meta, raw


def load_chunks(knowledge_dir: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(knowledge_dir.glob("*.md")):
        meta, body = _parse_front_matter(path.read_text(encoding="utf-8"))
        for section in re.split(r"\n(?=## )", body.strip()):
            lines = section.strip().splitlines()
            if not lines or not lines[0].startswith("## "):
                continue
            chunks.append(Chunk(
                doc_id=path.stem,
                doc_title=meta.get("title", path.stem),
                source=meta.get("source", ""),
                url=meta.get("url", ""),
                heading=lines[0][3:].strip(),
                text="\n".join(lines[1:]).strip(),
            ))
    return chunks


class KnowledgeIndex:
    def __init__(self, knowledge_dir: Path | None = None):
        self.chunks = load_chunks(knowledge_dir or settings.knowledge_dir)
        self.vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True)
        corpus = [f"{c.heading}\n{c.heading}\n{c.text}" for c in self.chunks]  # heading weighted twice
        self.matrix = self.vectorizer.fit_transform(corpus)

    def search(self, query: str, k: int = 3, min_score: float = 0.05) -> list[tuple[Chunk, float]]:
        scores = linear_kernel(self.vectorizer.transform([query]), self.matrix).ravel()
        ranked = scores.argsort()[::-1][:k]
        return [(self.chunks[i], float(scores[i])) for i in ranked if scores[i] >= min_score]


_index: KnowledgeIndex | None = None


def get_index() -> KnowledgeIndex:
    global _index
    if _index is None:
        _index = KnowledgeIndex()
    return _index
