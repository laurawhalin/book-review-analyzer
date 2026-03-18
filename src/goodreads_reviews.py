from typing import List, Dict, Optional
import requests
import time
import re
import random
from datetime import datetime
import json
from typing import Tuple

# optional language detection
try:
    from langdetect import detect_langs  # type: ignore
except Exception:
    detect_langs = None
from dateutil import parser as date_parser
from bs4 import BeautifulSoup
from urllib.parse import urljoin, quote_plus
import html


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
    sess = session or requests.Session()
    soup = _get_soup(search_url, session=sess)

    anchors = soup.select("a.bookTitle")
    if not anchors:
        return None

    # Try to find a non-study-guide result that matches the requested author
    title_low = title.lower()
    author_low = author.lower()

    # First pass: prefer anchors whose nearby author matches requested author
    for anchor in anchors:
        href = anchor.get("href")
        if not href:
            continue
        candidate = urljoin("https://www.goodreads.com", href.split("?")[0])
        # find an author element near the anchor
        author_node = None
        try:
            author_node = anchor.find_next("a", class_=("authorName", "authorName__container"))
        except Exception:
            author_node = None
        author_text = (author_node.get_text(" ", strip=True) if author_node else "").lower()
        # simple author match heuristic
        if author_low in author_text or any(part in author_text for part in author_low.split()):
            # check whether this candidate appears to be a study guide
            sg = detect_study_guide(candidate, session=sess)
            if not sg:
                return candidate

    # Second pass: pick the first candidate that is not a study guide
    for anchor in anchors:
        href = anchor.get("href")
        if not href:
            continue
        candidate = urljoin("https://www.goodreads.com", href.split("?")[0])
        sg = detect_study_guide(candidate, session=sess)
        if not sg:
            return candidate

    # If all candidates are study-guides (or detection failed), return None to indicate no suitable book found
    return None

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


def _strip_emojis(text: str) -> str:
    # broad emoji ranges
    try:
        emoji_pattern = re.compile(
            "[\U0001F600-\U0001F64F"  # emoticons
            "\U0001F300-\U0001F5FF"  # symbols & pictographs
            "\U0001F680-\U0001F6FF"  # transport & map symbols
            "\U0001F1E0-\U0001F1FF"  # flags (iOS)
            "\U00002702-\U000027B0"
            "\U000024C2-\U0001F251"
            "]+",
            flags=re.UNICODE,
        )
        return emoji_pattern.sub("", text)
    except re.error:
        # Fallback: remove common surrogate ranges
        return re.sub(r"[\ud800-\udfff]", "", text)


def clean_review_text(text: Optional[str], keep_emojis: bool = True) -> Optional[str]:
    if not text:
        return None
    # If the text contains HTML, remove tags and unescape entities
    try:
        cleaned = BeautifulSoup(text, "html.parser").get_text(" ", strip=True)
    except Exception:
        cleaned = re.sub(r"<[^>]+>", "", text)
    cleaned = html.unescape(cleaned)
    # normalize whitespace
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not keep_emojis:
        cleaned = _strip_emojis(cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def clean_reviews(reviews: List[Dict], min_words: int = 4, keep_emojis: bool = True) -> List[Dict]:
    out: List[Dict] = []
    seen: set = set()
    for r in reviews:
        text = r.get("text")
        cleaned = clean_review_text(text, keep_emojis=keep_emojis)
        if not cleaned:
            continue
        # drop extremely short reviews (<= min_words-1 words)
        word_count = len([w for w in cleaned.split() if w.strip()])
        if word_count < min_words:
            continue
        key = cleaned.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        nr = dict(r)
        nr["text"] = cleaned
        out.append(nr)
    return out


def _is_english_langdetect(text: str, prob_threshold: float = 0.70) -> bool:
    try:
        probs = detect_langs(text)
        if not probs:
            return False
        top = probs[0]
        return top.lang == "en" and top.prob >= prob_threshold
    except Exception:
        return False


def _is_english_heuristic(text: str, word_threshold: float = 0.3) -> bool:
    # Heuristic: require a high fraction of words to be Latin (ASCII letters).
    # This filters out non-Latin languages (Arabic, Cyrillic, etc.) even if they contain some English words.
    if not text or not isinstance(text, str):
        return False
    # find word-like tokens (unicode letters)
    words = re.findall(r"[\w'-]+", text, flags=re.UNICODE)
    if not words:
        return False
    latin_words = 0
    total = 0
    for w in words:
        # consider a word Latin if it contains at least one ASCII letter and no letters outside ASCII+basic punctuation
        if re.search(r"[A-Za-z]", w):
            # count as latin-only if proportion of ASCII letters in token is high
            ascii_letters = len(re.findall(r"[A-Za-z]", w))
            total_letters = len(re.findall(r"[A-Za-z\u00C0-\u017F]", w)) or ascii_letters
            if total_letters == 0:
                continue
            if (ascii_letters / total_letters) >= 0.7:
                latin_words += 1
        total += 1
    if total == 0:
        return False
    frac = latin_words / total
    # require 70%+ words to be latin-like to treat as English
    return frac >= 0.7


def is_english(text: Optional[str]) -> bool:
    if not text:
        return False
    # prefer langdetect when available
    if detect_langs:
        if _is_english_langdetect(text):
            return True
        # if langdetect present but low confidence, fall back to heuristic
    return _is_english_heuristic(text)


def detect_study_guide(book_url: str, session: Optional[requests.Session] = None) -> Optional[str]:
    """Return a short reason string if the book page looks like a study guide, else None.

    Detection heuristics:
    - Look for keywords in title/`titleComplete` (e.g. 'SparkNotes', 'CliffsNotes', 'Study Guide')
    - Check primary contributor name (e.g. 'SparkNotes')
    - Check description/publisher for guide-like phrases
    """
    sess = session or requests.Session()
    try:
        soup = _get_soup(book_url, session=sess, delay=0.2)
    except Exception:
        return None

    # try __NEXT_DATA__ JSON first (new frontend)
    script = soup.find("script", {"id": "__NEXT_DATA__"})
    keywords = ["sparknotes", "cliffsnotes", "study guide", "studyguide", "study-guide", "guide", "companion", "summary"]
    reasons = []
    if script and script.string:
        try:
            data = json.loads(script.string)
            apollo = data.get("props", {}).get("pageProps", {}).get("apolloState", {})
            # find Book node
            for k, v in apollo.items():
                if isinstance(v, dict) and v.get("__typename") == "Book":
                    # titleComplete
                    tc = v.get("titleComplete") or v.get("title") or ""
                    desc = v.get("description") or v.get("description({\"stripped\":true})") or ""
                    primary = None
                    p = v.get("primaryContributorEdge") or {}
                    node = p.get("node") if isinstance(p, dict) else None
                    if node and isinstance(node, dict):
                        primary = node.get("name")
                    lower = (tc + " " + str(primary or "") + " " + str(desc)).lower()
                    for kw in keywords:
                        if kw in lower:
                            reasons.append(f"found keyword '{kw}' in title/primary contributor/description")
                    # publisher or other details
                    details = v.get("details") or {}
                    pub = details.get("publisher") if isinstance(details, dict) else None
                    if pub and any(kw in str(pub).lower() for kw in keywords):
                        reasons.append(f"publisher looks like a guide: {pub}")
                    break
        except Exception:
            pass

    # fallback: inspect visible text
    if not reasons:
        page_text = soup.get_text(" ", strip=True).lower()
        for kw in keywords:
            if kw in page_text:
                reasons.append(f"found keyword '{kw}' in page text")
                break

    if reasons:
        return "; ".join(reasons)
    return None


if __name__ == "__main__":
    # Quick smoke test when run directly (won't run requests if imported)
    import argparse
    import json

    parser = argparse.ArgumentParser()
    parser.add_argument("--title", required=True)
    parser.add_argument("--author", required=True)
    parser.add_argument("--max-fetch", type=int, default=200, help="how many reviews to fetch while paginating")
    parser.add_argument("--limit", type=int, default=None, help="if set, return this many temporally-stratified random reviews")
    parser.add_argument("--min-words", type=int, default=4, help="minimum words required in a review to keep it (default 4)")
    parser.add_argument("--remove-emojis", action="store_true", help="remove emojis from review text")
    parser.add_argument("--only-english", action="store_true", help="keep only reviews detected as English")
    args = parser.parse_args()
    url = search_book(args.title, args.author)
    if not url:
        print("Book not found on Goodreads")
    else:
        # sanity-check whether the found book is a study guide / SparkNotes / CliffsNotes
        sg = detect_study_guide(url)
        # per user request, silently skip study-guide pages (search_book won't return them)

        revs = fetch_reviews(url, max_fetch=args.max_fetch, limit=args.limit)
        # clean results per user preference: remove short reviews, HTML, duplicates
        revs = clean_reviews(revs, min_words=args.min_words, keep_emojis=not args.remove_emojis)
        # optionally filter to English-only
        if args.only_english:
            revs = [r for r in revs if is_english(r.get("text"))]
        print(json.dumps(revs, ensure_ascii=False, indent=2))
