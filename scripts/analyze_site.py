"""CLI for automatically discovering manga/manhwa site structure.

Examples:
  python scripts/analyze_site.py "https://example.com/manga/title/"
  python scripts/analyze_site.py "https://example.com/read/123" --json
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sites.discovery import analyze_site_url


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze a manga/manhwa URL")
    parser.add_argument("url", help="Series, catalog, or chapter URL")
    parser.add_argument("--json", action="store_true", help="Print the full JSON report")
    parser.add_argument("--pages", type=int, default=20, help="Maximum page count for future paginated parsing")
    args = parser.parse_args()

    report = asyncio.run(analyze_site_url(args.url, max_pages=args.pages))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"URL: {report.get('url', args.url)}")
        print(f"Host: {report.get('host', '')}")
        print(f"Type: {report.get('page_type', 'unknown')}")
        print(f"Frameworks: {', '.join(report.get('framework', {}).get('frameworks', [])) or 'unknown'}")
        print(f"Chapters: {report.get('chapter_count', 0)}")
        print(f"Images: {report.get('image_count', 0)}")
        print(f"API requests: {report.get('api_request_count', 0)}")
        print(f"Profile: {report.get('profile_path', '')}")
        if report.get("chapters"):
            print("\nSample chapters:")
            for item in report["chapters"][:10]:
                print(f"  {item.get('chapter', '') or '-'} | {item.get('title', '')} | {item.get('url', '')}")
        if report.get("api_requests"):
            print("\nCaptured API requests:")
            for item in report["api_requests"][:10]:
                print(f"  {item.get('method', 'GET')} | {item.get('url', '')}")
        if report.get("error"):
            print(f"Error: {report['error']}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
