from typing import List, Dict, Optional
import requests
import time
import re
import random
from datetime import datetime
import json
from dateutil import parser as date_parser
from bs4 import BeautifulSoup
from urllib.parse import urljoin, quote_plus


def _get_soup(url: str, session: Optional[requests.Session] = None, delay: float = 0.5) -> BeautifulSoup:
    sess = session or requests.Session()
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0 Safari/537.36"
    }
    r = sess.get(url, headers=headers, timeout=15)
    r.raise_for_status()
    time.sleep(delay)
    return BeautifulSoup(r.text, "html.parser")


def search_book(title: str, author: str, session: Optional[requests.Session] = None) -> Optional[str]:
    """Search Goodreads for the book and return the canonical book page URL or None.

    The function returns the first matching book page URL found on the Goodreads search results.
    """
    q = f"{title} {author}"
    search_url = "https://www.goodreads.com/search?q=" + quote_plus(q)
    soup = _get_soup(search_url, session=session)
    anchor = soup.select_one("a.bookTitle")
    if not anchor:
        return None
    href = anchor.get("href")
    if not href:
        return None
    return urljoin("https://www.goodreads.com", href.split("?")[0])

def _parse_review_node(node: BeautifulSoup) -> Dict:
    # Text: prefer expanded/full readable span if present
    text = None
    text_container = node.select_one("span.readable") or node.select_one("div.reviewText")
    if text_container:
        spans = text_container.find_all("span")
        if len(spans) >= 2:
            text = spans[-1].get_text(" ", strip=True)
        else:
            text = text_container.get_text(" ", strip=True)
    else:
        text = node.get_text(" ", strip=True)

    # Rating: try a few selectors and regex patterns
    rating = None
    star_node = node.select_one("span.staticStars, span.minirating, span.rating, div.rating")
    if star_node:
        s = star_node.get_text(" ", strip=True)
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:out of\s*5|of\s*5|/5)", s)
        if m:
            try:
                rating = float(m.group(1))
            except Exception:
                rating = None
        else:
            # count star icons as fallback
            filled = star_node.select("i.icon-star, i.icon-star-full, svg[aria-hidden='true']")
            if filled:
                rating = float(len(filled))

    # Date
    date_text = None
    date_node = node.select_one("a.reviewDate, span.reviewDate, span.date, div.date, span.value")
    if date_node:
        date_text = date_node.get_text(" ", strip=True)

    # Likes: look for explicit likes counters or nearby text with 'like'
    likes = 0
    likes_node = node.select_one("a.likesCount, span.likesCount, a[href*='#likes']")
    if likes_node:
        m = re.search(r"(\d+)", likes_node.get_text())
        if m:
            likes = int(m.group(1))
    else:
        # fuzzy search inside node text
        m = re.search(r"(\d+)\s+likes?", node.get_text(), re.IGNORECASE)
        if m:
            likes = int(m.group(1))

    # User
    user = None
    user_node = node.select_one("a.user, a.userLink, a.authorName, a.gr-hyperlink, a.reviewAuthor")
    if user_node:
        user = user_node.get_text(" ", strip=True)

    return {"text": text, "rating": rating, "user": user, "date": date_text, "likes": likes}


def fetch_reviews(book_url: str, max_fetch: int = 500, limit: Optional[int] = None, session: Optional[requests.Session] = None, delay: float = 0.5) -> List[Dict]:
    """Fetch reviews from a Goodreads book page, paginating until `max_fetch` or pages exhausted.

    If `limit` is provided and fewer than fetched reviews, returns a temporally stratified random sample of `limit` reviews.

    Each review dict contains: text, rating, user, date (string), likes (int).
    """
    sess = session or requests.Session()
    reviews: List[Dict] = []

    # Attempt to discover base show URL and numeric id
    base = book_url.split("?")[0]
    # Goodreads pages are paginated with ?page=N
    page = 1
    while len(reviews) < max_fetch:
        page_url = f"{base}?page={page}"
        try:
            soup = _get_soup(page_url, session=sess, delay=delay)
        except Exception:
            break

        # Prefer review nodes that include a data-review-id attribute
        review_nodes = soup.select("div[data-review-id]")
        if not review_nodes:
            review_nodes = soup.select("div.review, div.friendReviews, div.reviewElement, div.reviewStacked, div.reviewItem")

            # New Goodreads frontend embeds reviews in a JSON blob inside a script#__NEXT_DATA__.
            # If no review nodes found via selectors, try extracting from that JSON as a fallback.
            if not review_nodes:
                try:
                    script = soup.find("script", {"id": "__NEXT_DATA__"})
                    if script and script.string:
                        data = json.loads(script.string)
                        apollo = data.get("props", {}).get("pageProps", {}).get("apolloState", {})
                        # build user map
                        users = {k: v.get("name") for k, v in apollo.items() if k.startswith("User:") and isinstance(v, dict)}
                        parsed_reviews = []
                        for k, v in apollo.items():
                            if isinstance(v, dict) and v.get("__typename") == "Review":
                                text = v.get("text")
                                rating = v.get("rating")
                                likes = v.get("likeCount") or v.get("like_count") or 0
                                # creator ref like 'User:12345'
                                creator = None
                                creator_ref = None
                                cr = v.get("creator")
                                if isinstance(cr, dict):
                                    creator_ref = cr.get("__ref")
                                if creator_ref and creator_ref in users:
                                    creator = users.get(creator_ref)
                                # createdAt often in milliseconds
                                date_text = None
                                ca = v.get("createdAt")
                                if isinstance(ca, (int, float)):
                                    try:
                                        date_text = datetime.fromtimestamp(ca / 1000).isoformat()
                                    except Exception:
                                        date_text = str(ca)

                                parsed_reviews.append({
                                    "text": text,
                                    "rating": float(rating) if rating is not None else None,
                                    "user": creator,
                                    "date": date_text,
                                    "likes": int(likes) if isinstance(likes, (int, float, str)) and str(likes).isdigit() else 0,
                                })

                        if parsed_reviews:
                            reviews.extend(parsed_reviews)
                            # we have injected parsed reviews, so break pagination loop
                            break
                except Exception:
                    pass
        if not review_nodes:
            break

        new_found = 0
        for node in review_nodes:
            if len(reviews) >= max_fetch:
                break
            parsed = _parse_review_node(node)
            # basic dedupe: skip if text already present
            if any(r.get("text") == parsed.get("text") for r in reviews):
                continue
            reviews.append(parsed)
            new_found += 1

        if new_found == 0:
            # no new reviews on this page -> stop
            break

        page += 1

    # If a limit is requested, perform temporally-aware sampling
    if limit is not None and limit > 0 and len(reviews) > limit:
        sampled = sample_reviews_by_time(reviews, limit)
        return sampled

    # Otherwise, return up to max_fetch or all collected
    return reviews[: (limit if limit is not None else len(reviews))]


def sample_reviews_by_time(reviews: List[Dict], limit: int) -> List[Dict]:
    # Try to parse dates; reviews without parseable dates go to the end
    parsed: List[tuple] = []
    no_date: List[Dict] = []
    for r in reviews:
        dt = None
        if r.get("date"):
            try:
                dt = date_parser.parse(r.get("date"))
            except Exception:
                dt = None
        if dt:
            parsed.append((dt, r))
        else:
            no_date.append(r)

    parsed.sort(key=lambda x: x[0])
    timeline = [r for _, r in parsed]
    # Combine timeline + undated at end
    ordered = timeline + no_date

    # If fewer items than limit, return all
    if len(ordered) <= limit:
        return ordered

    # Stratified sampling: divide into `limit` buckets and pick one from each
    out: List[Dict] = []
    n = len(ordered)
    for i in range(limit):
        start = (i * n) // limit
        end = ((i + 1) * n) // limit
        if start >= end:
            end = min(start + 1, n)
        bucket = ordered[start:end]
        if bucket:
            out.append(random.choice(bucket))

    # If we somehow have fewer due to rounding, fill randomly
    while len(out) < limit:
        cand = random.choice(ordered)
        if cand not in out:
            out.append(cand)

    return out


if __name__ == "__main__":
    # Quick smoke test when run directly (won't run requests if imported)
    import argparse
    import json

    parser = argparse.ArgumentParser()
    parser.add_argument("--title", required=True)
    parser.add_argument("--author", required=True)
    parser.add_argument("--max-fetch", type=int, default=200, help="how many reviews to fetch while paginating")
    parser.add_argument("--limit", type=int, default=None, help="if set, return this many temporally-stratified random reviews")
    args = parser.parse_args()
    url = search_book(args.title, args.author)
    if not url:
        print("Book not found on Goodreads")
    else:
        revs = fetch_reviews(url, max_fetch=args.max_fetch, limit=args.limit)
        print(json.dumps(revs, ensure_ascii=False, indent=2))
