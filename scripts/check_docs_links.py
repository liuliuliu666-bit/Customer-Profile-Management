"""Validate local Markdown links without requiring a network connection."""
from pathlib import Path
import os
import re
import sys
from urllib.parse import unquote, urlsplit


LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
SKIP_DIRS = {".git", ".local", ".venv", "node_modules", "dist", "__pycache__"}


def slug(value):
    value = re.sub(r"<[^>]+>", "", value).strip().lower()
    value = re.sub(r"[^\w\u4e00-\u9fff -]", "", value)
    return re.sub(r"\s+", "-", value)


def headings(path):
    result = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
        if match:
            result.add(slug(match.group(1)))
    return result


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    failures = []
    checked = 0
    sources = []
    for directory, directories, files in os.walk(root):
        directories[:] = [name for name in directories if name not in SKIP_DIRS]
        sources.extend(Path(directory) / name for name in files if name.endswith(".md"))
    for source in sorted(sources):
        text = source.read_text(encoding="utf-8")
        for raw in LINK.findall(text):
            target = raw.strip().strip("<>").split(None, 1)[0]
            parsed = urlsplit(target)
            if parsed.scheme in {"http", "https", "mailto", "file"}:
                continue
            checked += 1
            local = source.parent / unquote(parsed.path) if parsed.path else source
            if not local.exists():
                failures.append(f"{source.relative_to(root)} -> missing {target}")
                continue
            if parsed.fragment and local.suffix.lower() == ".md":
                if slug(unquote(parsed.fragment)) not in headings(local):
                    failures.append(f"{source.relative_to(root)} -> missing anchor {target}")
    print(f"markdown_files={len(sources)} local_links={checked} failures={len(failures)}")
    for failure in failures:
        print(failure)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
