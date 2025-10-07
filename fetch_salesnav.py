#!/usr/bin/env python3
import argparse
import json
import sys
import time
from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qsl

import requests


def build_url_with_params(full_url: str, override_params: dict | None = None) -> str:
    """
    Given a full URL, override the query parameters with `override_params` keys provided.
    Returns the rebuilt URL.
    """
    sp = urlsplit(full_url)
    q = dict(parse_qsl(sp.query, keep_blank_values=True))
    if override_params:
        for k, v in override_params.items():
            if v is None:
                # remove key if None specified
                q.pop(k, None)
            else:
                q[k] = str(v)
    new_query = urlencode(q, doseq=True)
    return urlunsplit((sp.scheme, sp.netloc, sp.path, new_query, sp.fragment))


def perform_request(parsed: dict, override_params: dict | None = None, timeout: int = 30, verbose: bool = False, prefer_cookie_header: bool = False):
    method = parsed.get("method", "GET").upper()
    url_full = parsed.get("url", {}).get("full")
    if not url_full:
        raise ValueError("Parsed JSON missing url.full")

    # Preserve original URL string unless we need to override params (pagination)
    url = url_full if not override_params else build_url_with_params(url_full, override_params)
    headers = parsed.get("headers", {}) or {}
    cookies = parsed.get("cookies", {}) or {}

    body_info = parsed.get("body", {}) or {}
    body_present = body_info.get("present", False)
    body_text = body_info.get("text") if body_present else None

    if verbose:
        sys.stderr.write(f"Request {method} {url}\n")

    # Choose the appropriate requests call
    ses = requests.Session()
    # Don't send Cookie both in header and cookies; prefer cookies param if available
    # Remove 'Cookie' header to avoid duplication/conflicts
    cookie_header_present = any(k.lower() == "cookie" for k in headers.keys())
    if prefer_cookie_header and cookie_header_present:
        # Keep Cookie header exactly; don't pass cookies param
        req_headers = headers
        req_cookies = None
    else:
        # Remove 'Cookie' header to avoid duplication/conflicts and use cookies dict
        req_headers = {k: v for k, v in headers.items() if k.lower() != "cookie"}
        req_cookies = cookies or None

    if method == "GET":
        resp = ses.get(url, headers=req_headers, cookies=req_cookies, timeout=timeout)
    elif method in ("POST", "PUT", "PATCH", "DELETE"):
        # Send raw text as the body; content-type should already be in headers if needed
        resp = ses.request(method, url, headers=req_headers, cookies=req_cookies, data=body_text, timeout=timeout)
    else:
        resp = ses.request(method, url, headers=req_headers, cookies=req_cookies, data=body_text, timeout=timeout)

    if verbose:
        sys.stderr.write(f"Status: {resp.status_code}\n")

    # Try JSON first, fallback to text
    try:
        return {
            "status": resp.status_code,
            "headers": dict(resp.headers),
            "url": resp.url,
            "json": resp.json(),
            "text": None,
        }
    except ValueError:
        return {
            "status": resp.status_code,
            "headers": dict(resp.headers),
            "url": resp.url,
            "json": None,
            "text": resp.text,
        }


def paginate_and_collect(parsed: dict, start_param: str = "start", count_param: str = "count", max_pages: int = 1, delay: float = 0.0, timeout: int = 30, verbose: bool = False, prefer_cookie_header: bool = False):
    """
    Iterate pages by bumping `start` by `count` per page. Stops when `max_pages` reached.
    Returns a dict with meta and a list of page responses.
    """
    # Discover initial start/count from the URL if present
    url_full = parsed.get("url", {}).get("full", "")
    q = dict(parse_qsl(urlsplit(url_full).query, keep_blank_values=True))

    try:
        start = int(q.get(start_param, 0))
    except (TypeError, ValueError):
        start = 0
    try:
        count = int(q.get(count_param, 25))
    except (TypeError, ValueError):
        count = 25

    pages = []
    for i in range(max_pages):
        params = {start_param: start, count_param: count}
        page = perform_request(parsed, override_params=params, timeout=timeout, verbose=verbose, prefer_cookie_header=prefer_cookie_header)
        pages.append({
            "page_index": i,
            "start": start,
            "count": count,
            "response": page,
        })
        if verbose:
            sys.stderr.write(f"Fetched page {i} (start={start}, count={count})\n")
        start += count
        if delay > 0 and i < max_pages - 1:
            time.sleep(delay)

    return {
        "meta": {
            "start_param": start_param,
            "count_param": count_param,
            "initial_url": url_full,
            "requested_pages": max_pages,
        },
        "pages": pages,
    }


def load_parsed_json(path: str | None):
    """
    Load JSON produced by parse_curl.py. Be lenient if the input also contains
    a simplified curl after a separator (when --print-curl is used). In that case,
    parse only the first JSON block.
    """
    def parse_text(txt: str):
        # Try strict JSON first
        try:
            return json.loads(txt)
        except json.JSONDecodeError:
            pass
        # Known separator printed by parse_curl.py when --print-curl is supplied
        if "\n----------\n" in txt:
            head = txt.split("\n----------\n", 1)[0].strip()
            return json.loads(head)
        # Fallback: attempt to extract first JSON object heuristically
        # by finding the first '{' and trying to decode progressively
        start = txt.find("{")
        if start != -1:
            cand = txt[start:]
            # try trimming trailing lines progressively
            lines = cand.splitlines()
            for i in range(len(lines), 0, -1):
                chunk = "\n".join(lines[:i]).strip()
                try:
                    return json.loads(chunk)
                except json.JSONDecodeError:
                    continue
        raise

    if path and path != "-":
        with open(path, "r", encoding="utf-8") as f:
            txt = f.read()
            return parse_text(txt)
    # stdin
    txt = sys.stdin.read()
    return parse_text(txt)


def main():
    ap = argparse.ArgumentParser(description="Use parse_curl.py output to perform LinkedIn Sales Navigator requests, with optional pagination.")
    ap.add_argument("--input", "-i", help="Path to JSON produced by parse_curl.py (or - for stdin)", default="-")
    ap.add_argument("--out", "-o", help="Write output JSON to this path (default: stdout)")
    ap.add_argument("--max-pages", type=int, default=1, help="Number of pages to fetch by incrementing start by count")
    ap.add_argument("--delay", type=float, default=0.0, help="Delay in seconds between pages")
    ap.add_argument("--timeout", type=int, default=30, help="Request timeout in seconds")
    ap.add_argument("--start-param", default="start", help="Query parameter name for pagination start (default: start)")
    ap.add_argument("--count-param", default="count", help="Query parameter name for pagination count (default: count)")
    ap.add_argument("--verbose", "-v", action="store_true", help="Verbose logging to stderr")
    ap.add_argument("--prefer-cookie-header", action="store_true", help="Send original Cookie header as-is and do not use parsed cookies")

    args = ap.parse_args()

    parsed = load_parsed_json(args.input)

    if args.max_pages and args.max_pages > 1:
        result = paginate_and_collect(
            parsed,
            start_param=args.start_param,
            count_param=args.count_param,
            max_pages=args.max_pages,
            delay=args.delay,
            timeout=args.timeout,
            verbose=args.verbose,
            prefer_cookie_header=args.prefer_cookie_header,
        )
    else:
        single = perform_request(parsed, override_params=None, timeout=args.timeout, verbose=args.verbose, prefer_cookie_header=args.prefer_cookie_header)
        result = {"meta": {"requested_pages": 1, "initial_url": parsed.get("url", {}).get("full")}, "pages": [{"page_index": 0, "response": single}]}

    out_json = json.dumps(result, indent=2, ensure_ascii=False)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(out_json)
    else:
        sys.stdout.write(out_json + "\n")


if __name__ == "__main__":
    main()
