# Goodreads Reviews Fetcher

This small tool fetches reviews for a given book title and author from Goodreads.

Install dependencies:

```bash
pip install -r requirements.txt
```

Usage (CLI):

```bash
python src/goodreads_reviews.py --title "The Hobbit" --author "J.R.R. Tolkien" --max-fetch 300 --limit 50
```

- `--max-fetch` controls how many reviews to fetch while paginating (default 500).
- `--limit` if provided returns a temporally stratified random sample of that many reviews.

Output is JSON printed to stdout. Each review object contains `text`, `rating`, `user`, `date`, and `likes`.

Note: This tool scrapes Goodreads pages. Be mindful of GoodReads' terms of service and rate limits.
Goodreads Reviews Fetcher

Simple Python tool to fetch reviews for a given book title and author from Goodreads.

Usage (after installing requirements):

python scripts/fetch_reviews.py --title "The Hobbit" --author "Tolkien" --max 5

Notes:
- This project scrapes Goodreads web pages; respect Goodreads terms of service and rate limits.
- If you have a Goodreads API key, prefer using the official API.
