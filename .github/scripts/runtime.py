"""Resolve the project's IDE version using explicit official release-note pairs.

GameMaker's RSS feeds and legacy release-note JSON do not expose these pairs.
The release page retains headings for older patch releases as well as the
current release. Missing or conflicting pairs fail instead of selecting latest.
"""

import argparse
from html.parser import HTMLParser
import os
from pathlib import Path
import re
from urllib.request import Request, urlopen


class ReleaseHeadings(HTMLParser):
    def __init__(self):
        super().__init__()
        self.headings = []
        self.tag = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2"):
            self.tag = tag
            self.parts = []

    def handle_data(self, data):
        if self.tag:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if self.tag == tag:
            self.headings.append(" ".join("".join(self.parts).split()))
            self.tag = None


def read_ide_version(project_text):
    # YYP permits trailing commas, so it cannot be read with json.loads.
    versions = re.findall(r'"IDEVersion"\s*:\s*"([^"\r\n]*)"', project_text)
    if len(versions) != 1 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", versions[0]):
        raise ValueError("The project must contain exactly one valid IDEVersion.")
    return versions[0]


def runtime_from_notes(ide_version, release_notes):
    parser = ReleaseHeadings()
    parser.feed(release_notes)
    parser.close()
    runtimes = set()
    for heading in parser.headings:
        pair = re.match(
            r"^([0-9]+\.[0-9]+\.[0-9]+)\b(?!\.).*?\bIDE\s+([0-9]+)\s*/\s*"
            r"GMS2\s+(?:Runtime|RT)\s+([0-9]+)\b(?!\.)",
            heading,
        )
        if pair and f"{pair[1]}.{pair[2]}" == ide_version:
            runtimes.add(f"{pair[1]}.{pair[3]}")
    if len(runtimes) != 1:
        raise ValueError(
            f"Expected one explicit official runtime pair for IDE {ide_version}; "
            f"found {sorted(runtimes)}. Check the project version and release-note format."
        )
    return runtimes.pop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="GameMaker .yyp project")
    args = parser.parse_args()
    ide_version = read_ide_version(args.project.read_text(encoding="utf-8-sig"))
    year, series, _, _ = ide_version.split(".")
    url = f"https://releases.gamemaker.io/release-notes/{year}/{series}"
    request = Request(url, headers={"User-Agent": "DyNode-CI"})
    with urlopen(request, timeout=30) as response:
        release_notes = response.read().decode("utf-8")
    runtime = runtime_from_notes(ide_version, release_notes)
    print(f"GameMaker IDE {ide_version} -> runtime {runtime}")
    print(f"Official release notes: {url}")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"runtime-version={runtime}\n")


if __name__ == "__main__":
    main()
