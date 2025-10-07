#!/usr/bin/env python3
import re
import shlex
import sys
import json
from urllib.parse import urlsplit, parse_qsl, unquote
from pathlib import Path

NOISE_HEADERS = [
    # transport/browser noise
    "host", "connection", "content-length", "accept-language", "accept-encoding",
    "cache-control", "pragma", "upgrade-insecure-requests", "origin", "referer",
    "dnt", "te", "sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site",
    "sec-fetch-user", "if-none-match", "if-modified-since",
]
NOISE_PREFIXES = [
    "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform", "sec-gpc",
]
ESSENTIAL_HEADERS = [
    # always keep if present
    "authorization", "content-type", "accept", "cookie",
]

def is_noise_header(name: str, keep_user_agent: bool) -> bool:
    n = name.lower().strip()
    if n in ESSENTIAL_HEADERS:
        return False
    if n == "user-agent":
        return not keep_user_agent
    if n in NOISE_HEADERS:
        return True
    for p in NOISE_PREFIXES:
        if n.startswith(p):
            return True
    # Default: keep unknown headers (e.g., X-* API headers)
    return False

def parse_curl_tokens(tokens):
    method = None
    url = None
    headers = []
    data_list = []
    cookie_header = None
    flags = {
        "compressed": False,
        "location": False,
    }

    it = iter(range(len(tokens)))
    i = 0
    while i < len(tokens):
        t = tokens[i]
        def next_token():
            nonlocal i
            i += 1
            return tokens[i] if i < len(tokens) else None

        if t in ("-X", "--request"):
            m = next_token()
            if m:
                method = m.upper()
        elif t in ("--url",):
            u = next_token()
            if u:
                url = u
        elif t in ("-H", "--header"):
            h = next_token()
            if h:
                headers.append(h)
        elif t in ("-d", "--data", "--data-raw", "--data-binary", "--data-ascii", "--data-urlencode"):
            d = next_token()
            if d is not None:
                data_list.append((t, d))
        elif t in ("-b", "--cookie"):
            c = next_token()
            if c:
                # normalize to Cookie header so we can dedupe/merge
                cookie_header = f"Cookie: {c}"
        elif t == "--compressed":
            flags["compressed"] = True
        elif t in ("-L", "--location"):
            flags["location"] = True
        elif t.startswith("http://") or t.startswith("https://"):
            # bare URL
            url = t
        # ignore: --insecure, --silent, etc. (they don't affect request shape)
        i += 1

    # Deduplicate headers, last one wins
    merged_headers = {}
    for h in headers:
        if ":" not in h:
            continue
        name, value = h.split(":", 1)
        merged_headers[name.strip()] = value.strip()

    # Merge cookie header from -b/--cookie if present
    if cookie_header:
        name, value = cookie_header.split(":", 1)
        merged_headers[name.strip()] = value.strip()

    return method, url, merged_headers, data_list, flags

def simplify(headers, keep_user_agent=False):
    cleaned = {}
    for name, value in headers.items():
        if is_noise_header(name, keep_user_agent=keep_user_agent):
            continue
        cleaned[name] = value
    return cleaned

def detect_method(method, data_list):
    if method:
        return method
    # curl defaults to GET unless data is present, then POST
    return "POST" if data_list else "GET"

def combine_data(data_list):
    # If multiple -d are present, curl concatenates with & for urlencoded,
    # but for raw/binary we’ll join with & as a safe default.
    if not data_list:
        return None, None
    # Prefer the last data flag to decide style
    last_flag = data_list[-1][0]
    body = "&".join([d for _, d in data_list])
    content_type_hint = None
    if last_flag in ("--data-binary",):
        content_type_hint = None
    return body, content_type_hint

def format_curl(url, method, headers, data, flags, multiline=True):
    parts = ["curl"]
    if flags.get("location"):
        parts.append("-L")
    # Only add --compressed if present in original
    if flags.get("compressed"):
        parts.append("--compressed")
    parts += ["-X", method, "--url", shlex.quote(url)]

    for name, value in headers.items():
        parts += ["-H", shlex.quote(f"{name}: {value}")]

    if data is not None:
        parts += ["--data-raw", shlex.quote(data)]

    if multiline:
        # Nice readable layout
        out = ["\\\n  ".join([" ".join(parts[:1])] + [" ".join(parts[1:])])]
        # The above produces a single line; re-chunk for readability:
        rebuilt = ["curl \\"]
        i = 1
        # rebuild in logical groups
        def add(chunk):
            rebuilt.append(f"  {chunk} \\")
        if flags.get("location"):
            add("-L")
        if flags.get("compressed"):
            add("--compressed")
        add(f"-X {method}")
        add(f"--url {shlex.quote(url)}")
        for name, value in headers.items():
            add(f"-H {shlex.quote(f'{name}: {value}')}")
        if data is not None:
            add(f"--data-raw {shlex.quote(data)}")
        if rebuilt[-1].endswith("\\"):
            rebuilt[-1] = rebuilt[-1][:-2]  # drop trailing backslash
        return "\n".join(rebuilt)
    else:
        return " ".join(parts)

def read_input_arg():
    # Supports: stdin, a file path, or a direct string argument
    if not sys.stdin.isatty():
        return sys.stdin.read().strip()
    if len(sys.argv) >= 2 and sys.argv[1] == "--help":
        print("Usage: parse_curl.py [--keep-user-agent] [--print-curl] [--no-simplify] [path/to/file] or pipe a curl via stdin")
        sys.exit(0)
    # Always keep User-Agent by default so it is preserved in output
    keep_user_agent = True
    print_curl = False
    no_simplify = False
    args = []
    for a in sys.argv[1:]:
        if a == "--keep-user-agent":
            # Backward compat: no-op since we always keep it now
            keep_user_agent = True
        elif a == "--print-curl":
            print_curl = True
        elif a == "--no-simplify":
            no_simplify = True
        else:
            args.append(a)
    content = ""
    if args:
        p = Path(args[0])
        if p.exists():
            content = p.read_text()
        else:
            content = " ".join(args)
    return content, keep_user_agent, print_curl, no_simplify

def normalize_multiline(curl_text: str) -> str:
    # Join backslash-continued lines
    lines = curl_text.splitlines()
    buf = []
    cur = ""
    for ln in lines:
        s = ln.rstrip()
        if s.endswith("\\"):
            cur += s[:-1] + " "
        else:
            cur += s
            buf.append(cur)
            cur = ""
    if cur:
        buf.append(cur)
    return " ".join(buf)

def parse_url_components(url: str):
    sp = urlsplit(url)
    params_list = parse_qsl(sp.query, keep_blank_values=True)
    # map to dict of lists to preserve duplicates
    params = {}
    for k, v in params_list:
        params.setdefault(k, []).append(v)
    return {
        "full": url,
        "scheme": sp.scheme,
        "host": sp.netloc,
        "path": sp.path or "/",
        "query_string": sp.query,
        "params": params,
    }

def parse_cookies_from_headers(headers: dict):
    cookies_hdr = None
    for k, v in headers.items():
        if k.lower() == "cookie":
            cookies_hdr = v
            break
    if not cookies_hdr:
        return {}
    cookies = {}
    # Split by ';' pairs
    for part in cookies_hdr.split(";"):
        if not part.strip():
            continue
        if "=" in part:
            name, val = part.split("=", 1)
            cookies[name.strip()] = unquote(val.strip())
        else:
            cookies[part.strip()] = ""
    return cookies

def main():
    inp = read_input_arg()
    if isinstance(inp, tuple):
        # Backward/forward compatibility with potential 2-, 3-, or 4-item tuple
        if len(inp) == 4:
            curl_text, keep_user_agent, print_curl, no_simplify = inp
        elif len(inp) == 3:
            curl_text, keep_user_agent, print_curl = inp
            no_simplify = False
        else:
            curl_text, keep_user_agent = inp
            print_curl = False
            no_simplify = False
    else:
        curl_text, keep_user_agent, print_curl, no_simplify = inp, False, False, False

    if not curl_text.strip():
        print("No input provided. Pipe a curl command or pass a file/string.")
        sys.exit(1)

    curl_line = normalize_multiline(curl_text)
    # Extract the portion starting at "curl"
    m = re.search(r"(?:^|\s)(curl\b.*)$", curl_line, flags=re.IGNORECASE)
    if not m:
        print("Could not find a curl command in the input.")
        sys.exit(1)
    curl_cmd = m.group(1)

    # Tokenize respecting quotes
    tokens = shlex.split(curl_cmd)
    if not tokens or tokens[0].lower() != "curl":
        print("Input does not start with curl.")
        sys.exit(1)
    tokens = tokens[1:]  # drop "curl"

    method, url, headers, data_list, flags = parse_curl_tokens(tokens)
    method = detect_method(method, data_list)
    if not url:
        print("No URL found in curl.")
        sys.exit(1)

    body, _ = combine_data(data_list)
    cleaned_headers = headers if no_simplify else simplify(headers, keep_user_agent=keep_user_agent)

    # Build structured JSON/dict output
    url_struct = parse_url_components(url)
    cookies_struct = parse_cookies_from_headers(cleaned_headers)
    result = {
        "method": method,
        "url": url_struct,
        "headers": cleaned_headers,
        "cookies": cookies_struct,
        "body": {
            "present": body is not None,
            "text": body,
        },
        "flags": {
            "location": bool(flags.get("location")),
            "compressed": bool(flags.get("compressed")),
        },
    }

    print(json.dumps(result, indent=2, ensure_ascii=False))

    # Optionally also print a simplified curl for convenience
    if print_curl:
        out = format_curl(url, method, cleaned_headers, body, flags, multiline=True)
        print("\n----------\n" + out)

if __name__ == "__main__":
    main()