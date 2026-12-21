import json
from datetime import date

import numpy as np
import pytest

from src.data_fetcher.paper_sources import abstract_text
from src.pipeline import house_pricing_digest, paper_crawl
from src.storage.paper_store import PaperStore, open_state


class FakeEmbedder:
    """Puts 'sql' texts on one axis and everything else on another."""

    def embed(self, texts, **_):
        for text in texts:
            vector = np.zeros(384, dtype=np.float32)
            vector[0 if "sql" in text.lower() else 1] = 1
            yield vector

    def query_embed(self, text):
        return self.embed([text])


@pytest.fixture
def store(tmp_path):
    return PaperStore(tmp_path, FakeEmbedder())


@pytest.fixture
def state(tmp_path):
    return open_state(tmp_path)


def paper(paper_id, title, published="2026-12-01"):
    return {"paper_id": paper_id, "title": title, "summary": "", "published": published, "url": "", "venue": ""}


def ids(hits):
    return [hit["paper_id"] for hit in hits]


def test_store_skips_known_ids_and_titles_even_after_restart(store, tmp_path):
    assert store.add([paper("1", "Kriging"), paper("2", "Text-to-SQL"), paper("W2", "Text-to-sql")]) == 2
    again = PaperStore(tmp_path, FakeEmbedder())
    assert again.add([paper("1", "Kriging (revised)"), paper("W2", "Text-to-sql")]) == 0


def test_a_vector_that_comes_back_broken_is_embedded_again(tmp_path):
    class GlitchOnce(FakeEmbedder):  # seen once in 140k papers and not repeatable
        glitched = False

        def embed(self, texts, **_):
            for vector in super().embed(texts):
                if not self.glitched:
                    self.glitched = True
                    vector = np.full(384, np.nan, dtype=np.float32)
                yield vector

    store = PaperStore(tmp_path, GlitchOnce())
    store.add([paper("1", "Kriging"), paper("2", "Text-to-SQL")])
    assert ids(store.search("sql", 10)) == ["2", "1"]


def test_search_ranks_by_meaning_and_filters(store):
    store.add([paper("1", "Kriging"), paper("2", "Text-to-SQL"), paper("3", "Old SQL", "2016-12-01")])
    assert ids(store.search("sql", 10))[-1] == "1"
    assert ids(store.search("sql", 10, since="2026-01-01", exclude=["2"])) == ["1"]


def test_search_finds_an_exact_name_that_the_embedding_misses(store):
    store.add([paper(str(i), f"Regression study {i}") for i in range(60)] + [paper("M", "Local models with MGWR")])
    assert "M" in ids(store.search("MGWR", 2))
    assert "M" not in ids(store.search("MGWR", 20, exclude=["M"]))


def test_search_survives_odd_input_and_sees_papers_added_elsewhere(store, tmp_path):
    store.add([paper("1", "Kriging")])
    for text in ('"', "AND OR NOT *", "text-to-SQL: (what?)", "房價"):
        assert ids(store.search(text, 5)) == ["1"]
    PaperStore(tmp_path, FakeEmbedder()).add([paper("2", "MGWR for housing")])
    assert ids(store.search("mgwr", 1)) == ["2"]


def test_crawl_resumes_and_one_broken_source_does_not_stop_the_other(store, state, monkeypatch, capsys):
    monkeypatch.setattr(paper_crawl, "FIRST_MONTH", date(2026, 7, 1))
    asked = []

    def broken(query, start, end):
        raise RuntimeError("down")

    def working(query, start, end):
        asked.append(f"{start:%m-%d}/{end:%m-%d}")
        return [paper(f"{start}", f"Paper {start}")]

    sources = {"broken": (broken, "q"), "working": (working, "q")}
    for _ in range(2):
        with pytest.raises(SystemExit):
            paper_crawl.crawl(store, state, date(2026, 12, 10), sources)
    first_run = ["12-01/12-31", "11-01/11-30", "10-01/10-31", "09-01/09-30", "08-01/08-31", "07-01/07-31"]
    assert asked == first_run + first_run[:4]  # July and August have settled
    first, second = (json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{"))
    assert first == {"event": "crawler_run", "new": 6, "sources": {"broken": {"found": 0, "new": 0}, "working": {"found": 6, "new": 6}}}
    assert second["sources"]["working"] == {"found": 4, "new": 0}


def test_digest_candidates_are_never_repeated(store, state):
    today = date.today().isoformat()
    store.add([paper("1", "Kriging", today), paper("2", "Text-to-SQL", today)])
    state.execute("INSERT INTO sent VALUES ('2', '')")
    assert ids(house_pricing_digest.candidates(store, state, 90)) == ["1"]


def test_digest_is_saved_and_its_papers_are_marked_as_sent(store, state, tmp_path, monkeypatch, capsys):
    asked = []

    def fake_ask(prompt, **_):
        asked.append(prompt)
        return "claude", "# house_pricing 論文週報"

    monkeypatch.setattr(house_pricing_digest, "ask", fake_ask)
    monkeypatch.setattr(house_pricing_digest, "DATA", tmp_path)
    store.add([paper("1", "Kriging", date.today().isoformat())])
    for _ in range(2):
        house_pricing_digest.write_digest(store, state, 90)
    assert len(asked) == 1 and '"title": "Kriging"' in asked[0]
    assert [f.read_text().splitlines()[0] for f in tmp_path.glob("digests/*.md")] == ["# house_pricing 論文週報"]
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")] == [
        {"event": "crawler_run", "papers": 1, "agent": "claude"}, {"event": "crawler_run", "papers": 0, "agent": None}]


def test_openalex_abstract_is_put_back_in_order():
    assert abstract_text({"prices": [1, 3], "House": [0], "are": [2]}) == "House prices are prices"
