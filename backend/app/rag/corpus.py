from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


class CorpusDocument(BaseModel):
    slug: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    doc_type: Literal["runbook", "postmortem", "adr", "service_catalog"]
    service_name: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)
    content: str = Field(..., min_length=20)
    source_path: str

    @property
    def metadata(self) -> dict[str, Any]:
        return {
            "tags": self.tags,
            "source_path": self.source_path,
        }


def parse_markdown_document(path: Path) -> CorpusDocument:
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---"):
        raise ValueError(f"Missing YAML frontmatter in {path}")

    parts = raw.split("---", 2)
    if len(parts) < 3:
        raise ValueError(f"Malformed YAML frontmatter in {path}")

    frontmatter = yaml.safe_load(parts[1]) or {}
    body = parts[2].strip()

    return CorpusDocument(
        slug=frontmatter["slug"],
        title=frontmatter["title"],
        doc_type=frontmatter["doc_type"],
        service_name=frontmatter["service_name"],
        tags=[str(tag) for tag in frontmatter.get("tags", [])],
        content=body,
        source_path=path.name,
    )


def load_corpus(corpus_dir: Path | str = Path("data/corpus")) -> list[CorpusDocument]:
    directory = Path(corpus_dir)
    if not directory.exists():
        raise FileNotFoundError(f"Corpus directory not found: {directory}")

    docs = [parse_markdown_document(p) for p in sorted(directory.glob("*.md"))]
    slugs = [doc.slug for doc in docs]
    if len(slugs) != len(set(slugs)):
        raise ValueError("Duplicate document slugs found in corpus")
    return docs
