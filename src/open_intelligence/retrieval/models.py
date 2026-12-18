"""The result format shared by every retriever (vector today, graph on Day 13)."""
from dataclasses import asdict, dataclass, field


@dataclass
class RetrievedChunk:
    chunk_id: str
    paper_id: int
    text: str
    score: float                      # similarity from the retriever (higher = better)
    source: str = "vector"            # vector | graph | both (after fusion)
    rank: int = 0                     # 1 = best, set by the retriever
    section: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    access_level: str | None = None
    year: int | None = None
    title: str | None = None          # paper details, added from Postgres
    doi: str | None = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    def citation(self) -> str:
        """Short label for the answer, e.g. 'Self-RAG (2023), Method, p. 4'."""
        parts = [f"{self.title or f'paper {self.paper_id}'} ({self.year or 'n.d.'})"]
        if self.section:
            parts.append(self.section)
        if self.page_start:
            parts.append(f"p. {self.page_start}" if self.page_start == self.page_end or not self.page_end
                         else f"pp. {self.page_start}-{self.page_end}")
        return ", ".join(parts)