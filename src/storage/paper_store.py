"""Papers and their embeddings in Parquet, searched by meaning (DuckDB) and by keyword (SQLite FTS5)."""
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from fastembed import TextEmbedding

DATA = Path("data")
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"  # 384 dimensions
POOL = 50  # candidates taken from each of the two rankings
RRF_K = 10  # below the usual 60, which is meant for long lists and lets two middling ranks beat one first place


def open_state(data: Path = DATA) -> sqlite3.Connection:
    data.mkdir(exist_ok=True)
    state = sqlite3.connect(data / "state.sqlite")
    state.execute("CREATE TABLE IF NOT EXISTS crawled (source TEXT, month TEXT, PRIMARY KEY (source, month))")
    state.execute("CREATE TABLE IF NOT EXISTS sent (paper_id TEXT PRIMARY KEY, sent_at TEXT NOT NULL)")
    return state


class PaperStore:
    def __init__(self, data: Path = DATA, embedder=None):
        self.folder = data / "papers"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.files = str(self.folder / "*.parquet")
        self.embedder = embedder or TextEmbedding(EMBEDDING_MODEL, cache_dir=str(data / "model"), threads=4)
        self.text = sqlite3.connect(data / "text.sqlite", timeout=60)
        self.text.execute("CREATE TABLE IF NOT EXISTS indexed (file TEXT PRIMARY KEY)")
        self.text.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS paper_text"
            " USING fts5(paper_id UNINDEXED, published UNINDEXED, title, summary, tokenize = 'porter unicode61')"
        )
        self.seen = set()
        if any(self.folder.glob("*.parquet")):
            for paper_id, title in duckdb.sql(f"SELECT paper_id, title FROM read_parquet('{self.files}')").fetchall():
                self.seen |= {paper_id, title.casefold()}

    def add(self, papers: list[dict]) -> int:
        """Store the papers that are new by id and by title: sources overlap, and one paper can have several ids."""
        new = []
        for paper in papers:
            keys = {paper["paper_id"], paper["title"].casefold()}
            if self.seen.isdisjoint(keys):
                new.append(paper)
            self.seen |= keys
        if not new:
            return 0

        frame = pd.DataFrame(new)
        texts = (frame.title + "\n" + frame.summary).tolist()
        vectors = list(self.embedder.embed(texts, batch_size=4))
        for i, vector in enumerate(vectors):
            # A NaN is stored as NULL and breaks every later search. Seen once, gone when embedded again.
            if not np.isfinite(vector).all():
                vectors[i] = next(iter(self.embedder.embed([texts[i]])))
                if not np.isfinite(vectors[i]).all():
                    raise RuntimeError(f"no usable vector for {new[i]['paper_id']}")
        frame["embedding"] = [vector.tolist() for vector in vectors]

        target = self.folder / f"{datetime.now():%Y%m%dT%H%M%S%f}.parquet"
        partial = target.with_suffix(".partial")
        duckdb.sql(f"COPY (SELECT * REPLACE (embedding::FLOAT[384] AS embedding) FROM frame) TO '{partial}' (FORMAT parquet)")
        partial.rename(target)
        return len(new)

    def search(self, text: str, limit: int, since: str = "", exclude: list[str] = ()) -> list[dict]:
        """Merge the ranking by meaning with the ranking by keyword (reciprocal rank fusion)."""
        scores = {}
        for ranking in (self._by_meaning(text, since, exclude), self._by_keyword(text, since, exclude)):
            for rank, paper_id in enumerate(ranking, start=1):
                scores[paper_id] = scores.get(paper_id, 0) + 1 / (RRF_K + rank)
        best = sorted(scores, key=scores.get, reverse=True)[:limit]
        papers = duckdb.execute(
            "SELECT paper_id, title, summary, published, url, venue FROM read_parquet($files)"
            " WHERE paper_id IN (SELECT unnest($best::VARCHAR[]))",
            {"files": self.files, "best": best},
        ).df()
        return sorted(papers.to_dict("records"), key=lambda paper: best.index(paper["paper_id"]))

    # shortcut: brute-force scan, 0.2 s at 150k papers. Copy the vectors into a DuckDB table when that gets slow.
    def _by_meaning(self, text: str, since: str, exclude: list[str]) -> list[str]:
        result = duckdb.execute(
            """
            SELECT paper_id
            FROM read_parquet($files)
            WHERE published >= $since AND paper_id NOT IN (SELECT unnest($exclude::VARCHAR[]))
            ORDER BY array_cosine_similarity(embedding::FLOAT[384], $vector::FLOAT[384]) DESC
            LIMIT $pool
            """,
            {
                "vector": next(iter(self.embedder.query_embed(text))).tolist(),
                "files": self.files,
                "since": since,
                "exclude": list(exclude),
                "pool": POOL,
            },
        )
        return result.df()["paper_id"].tolist()

    def _by_keyword(self, text: str, since: str, exclude: list[str]) -> list[str]:
        self._index_new_files()
        # Quoted, so that no word is read as FTS5 syntax and "text-to-SQL" stays one phrase.
        words = " OR ".join(f'"{word}"' for word in re.findall(r"\w+(?:-\w+)*", text))
        if not words:
            return []
        rows = self.text.execute(
            "SELECT paper_id FROM paper_text WHERE paper_text MATCH ? AND published >= ?"
            " AND paper_id NOT IN (SELECT value FROM json_each(?)) ORDER BY rank LIMIT ?",
            (words, since, json.dumps(list(exclude)), POOL),
        )
        return [row[0] for row in rows]

    def _index_new_files(self):
        """The Parquet files are the source of truth, so the crawler does not need to know about this index."""
        with self.text:
            self.text.execute("BEGIN IMMEDIATE")  # or two searches at once could index the same file twice
            done = {row[0] for row in self.text.execute("SELECT file FROM indexed")}
            for file in self.folder.glob("*.parquet"):
                if file.name not in done:
                    rows = duckdb.sql(f"SELECT paper_id, published, title, summary FROM read_parquet('{file}')").fetchall()
                    self.text.executemany("INSERT INTO paper_text VALUES (?, ?, ?, ?)", rows)
                    self.text.execute("INSERT INTO indexed VALUES (?)", (file.name,))
