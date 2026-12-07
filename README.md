# omdb-crawler-and-indexes
crawler.py → extractor.py → movies.tsv
indexer.py movies_without_errors.tsv → search.py indexes/own_movies ...
Spark (docker compose up): extract_wiki.py → clean_csv.py → process.py → output/joined
Lucene (coady/pylucene): build_index.py → cli_search.py / verify_index.py / compare_indexes.py
