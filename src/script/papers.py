# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["duckdb", "fastembed", "pandas", "prometheus-client", "pydantic>=2.11.5,<3", "pyiceberg>=0.9.1,<0.10", "requests"]
# ///
"""Paper library: `crawl` fills it, `search` queries it, `digest` reports on it for house_pricing."""
import argparse
from datetime import date

from src.pipeline.house_pricing_digest import write_digest
from src.pipeline.paper_crawl import crawl
from src.storage.paper_store import PaperStore, open_state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("crawl", help="fetch every month that is missing or still recent")
    search = commands.add_parser("search", help="find stored papers by meaning and keyword, in English")
    search.add_argument("text")
    digest = commands.add_parser("digest", help="write a house_pricing digest")
    digest.add_argument("--days", type=int, default=90, help="consider papers published in the last DAYS days")
    args = parser.parse_args()

    store = PaperStore()
    if args.command == "crawl":
        crawl(store, open_state(), date.today())
    elif args.command == "digest":
        write_digest(store, open_state(), args.days)
    else:
        for hit in store.search(args.text, 20):
            print(f"{hit['published'][:10]}  {hit['url']}  {hit['title']}  ({hit['venue']})")


if __name__ == "__main__":
    main()
