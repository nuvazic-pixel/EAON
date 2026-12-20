"""Optional explicit, unauthenticated, metadata-only GitHub discovery."""
import argparse
import json
import re
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request

QUERY = "pathfinding python algorithms"
LIMIT = 5
MAX_BYTES = 2_000_000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_json(path):
    if not path.startswith(("/search/repositories?", "/repos/")):
        raise ValueError("Unsupported API path")
    url = "https://api.github.com" + path
    req = Request(url, headers={"Accept":"application/vnd.github+json",
                               "User-Agent":"EAON-GENOME/0.3"})
    with build_opener(NoRedirect()).open(req, timeout=10) as response:
        body = response.read(MAX_BYTES+1)
    if len(body) > MAX_BYTES:
        raise ValueError("API response too large")
    return json.loads(body)


def discover(fetch=get_json):
    """Fixed public query; at most 1 search + 5 commit lookups; fail closed."""
    data = fetch("/search/repositories?" + urlencode({"q": QUERY, "per_page": LIMIT}))
    if data.get("incomplete_results") or not isinstance(data.get("items"), list):
        raise ValueError("Incomplete or invalid results")
    results = []
    seen = set()
    for item in data["items"][:LIMIT]:
        repo, ref = item.get("full_name"), item.get("default_branch")
        if (item.get("private") is not False or not isinstance(repo, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
                or any(x in (".","..") for x in repo.split("/"))
                or not isinstance(ref, str) or not ref or len(ref) > 200):
            continue
        if repo in seen:
            continue
        sha = fetch("/repos/"+repo+"/commits/"+quote(ref,safe="")).get("sha")
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha):
            raise ValueError("Unpinned result")
        seen.add(repo)
        results.append({"repository": repo, "commit": sha,
                        "status":"UNREVIEWED_METADATA_ONLY"})
    if not results:
        raise ValueError("No candidate metadata")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists")
    records = discover()
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(records, f, indent=2)
        f.write("\n")
    print(f"Discovered {len(records)} pinned metadata records; no external code executed.")


if __name__ == "__main__":
    main()
