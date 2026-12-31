from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from backend.app.rag.corpus import CorpusDocument


class DocumentChunk(BaseModel):
    document_slug: str
    chunk_index: int
    section_title: str
    content: str
    token_count: int
    metadata: dict[str, Any] = Field(default_factory=dict)


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _split_large_section(text: str, max_chars: int, overlap_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]

    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""

    for para in paragraphs:
        candidate = f"{current}\n\n{para}".strip() if current else para
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                chunks.append(current)
                tail = current[-overlap_chars:].strip() if overlap_chars > 0 else ""
                current = f"{tail}\n\n{para}".strip() if tail else para
            else:
                # Single paragraph longer than max_chars: hard slice with overlap
                start = 0
                step = max(1, max_chars - overlap_chars)
                while start < len(para):
                    chunks.append(para[start : start + max_chars].strip())
                    start += step
                current = ""

    if current:
        chunks.append(current)
    return chunks


def chunk_document(
    doc: CorpusDocument,
    max_chars: int = 1200,
    overlap_chars: int = 150,
) -> list[DocumentChunk]:
    """Split a Markdown document by H2 sections while preserving contextual headers."""
    # Split on level-2 headings (## ...)
    raw_sections = re.split(r"(?m)^(?=##\s+)", doc.content.strip())
    raw_sections = [s.strip() for s in raw_sections if s.strip()]

    results: list[DocumentChunk] = []
    chunk_idx = 0

    for section in raw_sections:
        lines = section.splitlines()
        first_line = lines[0].strip()
        if first_line.startswith("## "):
            section_title = first_line.removeprefix("## ").strip()
            section_body = "\n".join(lines[1:]).strip()
        elif first_line.startswith("# "):
            section_title = "Overview"
            section_body = "\n".join(lines[1:]).strip()
        else:
            section_title = "General"
            section_body = section

        if not section_body:
            continue

        header = (
            f"[{doc.doc_type.upper()}] {doc.title}\n"
            f"Service: {doc.service_name} | Section: {section_title}\n\n"
        )
        effective_max = max(250, max_chars - len(header))
        sub_parts = _split_large_section(section_body, effective_max, overlap_chars)

        for part in sub_parts:
            full_content = f"{header}{part}".strip()
            results.append(
                DocumentChunk(
                    document_slug=doc.slug,
                    chunk_index=chunk_idx,
                    section_title=section_title,
                    content=full_content,
                    token_count=estimate_tokens(full_content),
                    metadata={
                        "doc_type": doc.doc_type,
                        "service_name": doc.service_name,
                        "section_title": section_title,
                        "tags": doc.tags,
                    },
                )
            )
            chunk_idx += 1

    return results
