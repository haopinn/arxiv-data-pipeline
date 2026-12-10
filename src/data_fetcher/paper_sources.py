"""Paper metadata from arXiv and OpenAlex. What is collected here does not depend on who reads it later."""
import os
import time
import xml.etree.ElementTree as ET
from datetime import date

from src.config import ARXIV_FETCHER_BATCH_SIZE
from src.data_processor.arxiv_parser import ARXIV_ENTRY_ELMT_TAG, ArxivMetadataTransformer, ArxivRawMetadataParser
from src.utils.http_client import build_http_session_with_retry

ARXIV_URL_ENDPOINT = "https://export.arxiv.org/api/query"
OPENALEX_URL_ENDPOINT = "https://api.openalex.org/works"
OPENALEX_PAGE_SIZE = 100
TOTAL_RESULTS_TAG = "{http://a9.com/-/spec/opensearch/1.1/}totalResults"

# Small categories in full, plus keywords for papers filed elsewhere (cs.LG, cs.CL ...).
ARXIV_QUERY = " OR ".join(
    ["cat:cs.DB", "cat:stat.AP", "cat:stat.ME", "cat:econ.EM", "cat:econ.GN"]
    + [
        f'abs:"{keyword}"'
        for keyword in (
            "house price", "house prices", "housing price", "housing prices", "real estate", "property valuation", "hedonic",
            "kriging", "geostatistical", "geographically weighted", "spatial cross-validation", "spatial conformal",
            "text-to-SQL", "NL2SQL", "data agent", "semantic layer",
            "geocoding", "address parsing", "GIS agent", "geospatial agent",
            "tabular data", "tabular foundation",
        )
    ]
)

OPENALEX_QUALITY = ",".join(
    [
        "primary_location.source.is_core:true",  # established venues, which leaves out Kaggle, Zenodo and the like
        "has_abstract:true",
        "locations.source.id:!S4306400194",  # arXiv, which has its own source here
    ]
)
OPENALEX_TOPICS = "|".join(
    [
        "T10632",  # Housing Market and Economics
        "T11911",  # Spatial and Panel Data Analysis
        "T14390",  # Real estate and construction management
        "T13920",  # Urban Planning and Valuation
        "T10757",  # Geographic Information Systems Studies
        "T12325",  # Urban Design and Spatial Analysis
        "T10317",  # Advanced Database Systems and Queries
        "T11719",  # Data Quality and Management
    ]
)
OPENALEX_KEYWORDS = (
    '("house price" OR "housing price" OR "property price" OR "property valuation" OR "automated valuation" OR "mass appraisal")'
    ' OR "text-to-SQL" OR "NL2SQL"'
    ' OR ((kriging OR "geographically weighted" OR "spatial cross-validation") AND (housing OR "real estate" OR property))'
)

# Data engineering, machine learning engineering and data agents. cs.DB above already covers databases and pipelines.
AI_ENGINEERING_KEYWORDS = [
    "LLM agent", "LLM agents", "LLM-as-a-judge", "agent evaluation", "agent benchmark", "function calling",
    "data lineage", "schema drift", "schema evolution", "data observability", "data freshness", "log anomaly detection", "AIOps",
    "retrieval-augmented generation", "context engineering", "agent memory", "agent skills",
    "MLOps", "data drift", "concept drift", "feature store", "LLM serving", "LLM routing", "model routing",
    "prompt injection", "agent security",
]


def fetch_arxiv(query: str, start: date, end: date) -> list[dict]:
    http = build_http_session_with_retry()
    papers, offset, total = [], 0, 1
    while offset < total:
        time.sleep(3)  # arXiv API terms: one request every three seconds
        response = http.get(
            ARXIV_URL_ENDPOINT,
            params={
                "search_query": f"({query}) AND submittedDate:[{start:%Y%m%d}0000 TO {end:%Y%m%d}2359]",
                "start": offset,
                "max_results": ARXIV_FETCHER_BATCH_SIZE,
                "sortBy": "submittedDate",
                "sortOrder": "ascending",
            },
            timeout=60,
        )
        response.raise_for_status()
        root = ET.fromstring(response.content)
        total = int(root.findtext(TOTAL_RESULTS_TAG))
        entries = root.findall(ARXIV_ENTRY_ELMT_TAG)
        if not entries and offset < total:
            raise RuntimeError(f"arXiv returned an empty page at {offset} of {total}")
        for entry in entries:
            paper = ArxivRawMetadataParser.from_xml(entry, metrics_provider=None)
            _, arxiv_id = ArxivMetadataTransformer.parse_arxiv_id(paper.arxiv_url)
            papers.append(
                {
                    "paper_id": arxiv_id,
                    "title": " ".join(paper.title.split()),
                    "summary": " ".join(paper.summary.split()),
                    "published": paper.published,
                    "url": f"https://arxiv.org/abs/{arxiv_id}",
                    "venue": f"arXiv {paper.primary_category}",
                }
            )
        offset += ARXIV_FETCHER_BATCH_SIZE
    return papers


def abstract_text(inverted_index: dict[str, list[int]]) -> str:
    """OpenAlex stores an abstract as {word: [positions]}."""
    words = {position: word for word, positions in inverted_index.items() for position in positions}
    return " ".join(words[position] for position in sorted(words))


def fetch_openalex(query: str, start: date, end: date) -> list[dict]:
    http = build_http_session_with_retry()
    if key := os.environ.get("OPENALEX_API_KEY"):
        http.headers["Authorization"] = f"Bearer {key}"  # in a header, because request errors print the URL
    papers, page, total = [], 0, 1
    while page * OPENALEX_PAGE_SIZE < total:
        page += 1
        time.sleep(1)  # without an API key, complex searches are limited to one per second
        response = http.get(
            OPENALEX_URL_ENDPOINT,
            params={
                "filter": f"{query},{OPENALEX_QUALITY},from_publication_date:{start},to_publication_date:{end}",
                "select": "id,doi,title,publication_date,primary_location,abstract_inverted_index",
                "per-page": OPENALEX_PAGE_SIZE,
                "page": page,
            },
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        total = body["meta"]["count"]
        papers += [
            {
                "paper_id": work["id"].rsplit("/", 1)[-1],
                "title": " ".join(work["title"].split()),
                "summary": abstract_text(work["abstract_inverted_index"]),
                "published": work["publication_date"],
                "url": work["doi"] or work["id"],
                "venue": work["primary_location"]["source"]["display_name"],
            }
            for work in body["results"]
            if work["title"]
        ]
    return papers


SOURCES = {
    "arxiv": (fetch_arxiv, ARXIV_QUERY),
    "openalex-topics": (fetch_openalex, f"primary_topic.id:{OPENALEX_TOPICS}"),
    "openalex-keywords": (fetch_openalex, f"title_and_abstract.search:{OPENALEX_KEYWORDS}"),
    # "root cause analysis" alone would bring in medicine and manufacturing.
    "arxiv-ai": (fetch_arxiv, " OR ".join([f'abs:"{k}"' for k in AI_ENGINEERING_KEYWORDS] + ['abs:"root cause analysis"'])),
    "openalex-ai": (
        fetch_openalex,
        "title_and_abstract.search:"
        + " OR ".join(f'"{k}"' for k in AI_ENGINEERING_KEYWORDS)
        + ' OR ("root cause analysis" AND ("language model" OR microservice OR cloud))',
    ),
}
