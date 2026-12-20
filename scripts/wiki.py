#!/usr/bin/env python3
"""Deterministic Wiki navigation and policy tools. Python 3.9+, standard library."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import sys
import tempfile
from urllib.parse import unquote

START = "<!-- wiki:catalog:start -->"
END = "<!-- wiki:catalog:end -->"
OUTLINE = "index-outline.md"
OUTLINE_TITLE_MAX_BYTES = 34
POLICY = "policy.json"
LINK_RE = re.compile(r"\[\[([^\[\]]+)\]\]|(?<!!)\[([^\]]*)\]\(([^)]+)\)")


class WikiError(ValueError):
    pass


def safe_relative(value):
    path = PurePosixPath(value)
    if (not value or path.is_absolute() or "\\" in value or ":" in value
            or any(p in (".", "..", "") for p in value.split("/"))
            or any(ord(c) < 32 for c in value)):
        raise WikiError(f"Invalid wiki-relative path: {value!r}")
    return path


def page_path(value):
    path = safe_relative(value)
    return (path.suffix.lower() == ".md"
            and value not in ("index.md", OUTLINE, "schema.md", "log.md")
            and path.parts[0] != "log"
            and not any(p.startswith(".") for p in path.parts))


class Wiki:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise WikiError("Wiki root must be a directory")

    def path(self, relative):
        path = self.root
        for part in safe_relative(relative).parts:
            path = path / part
            if path.is_symlink():
                raise WikiError(f"Symlink is not a wiki file: {relative}")
            if path.exists() and not (path.is_dir() or path.is_file()):
                raise WikiError(f"Not a regular file/directory: {relative}")
        return path

    def read(self, relative):
        path = self.path(relative)
        # Do not block on a FIFO or follow a final-component symlink.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise WikiError(f"Not a regular file: {relative}")
            return stream.read()

    def pages(self):
        def onerror(error):
            raise error
        found = []
        for directory, dirs, files in os.walk(self.root, followlinks=False, onerror=onerror):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            if Path(directory) == self.root:
                dirs[:] = [d for d in dirs if d != "log"]
            for name in dirs + files:
                relative = (Path(directory) / name).relative_to(self.root).as_posix()
                if name.startswith("."):
                    continue
                self.path(relative)  # Never silently omit a symlink from a "complete" inventory.
            for name in files:
                relative = (Path(directory) / name).relative_to(self.root).as_posix()
                if page_path(relative):
                    found.append(relative)
        return sorted(found)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise WikiError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(wiki, name, absent):
    try:
        value = json.loads(wiki.read(name), object_pairs_hook=unique_pairs)
    except FileNotFoundError:
        return absent
    except (json.JSONDecodeError, UnicodeError) as error:
        raise WikiError(f"Invalid {name}; repair it before policy changes or cleanup") from error
    if not isinstance(value, dict):
        raise WikiError(f"{name} must be a JSON object")
    return value


def atomic_write(path, content):
    fd, temporary = tempfile.mkstemp(prefix=".wiki-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_batch(wiki, changes):
    """Preflight all files, atomic replacement per file, rollback ordinary failures.

    A process/power failure between replacements still needs Git recovery;
    this is deliberately not advertised as a filesystem-wide transaction.
    """
    targets, before = {}, {}
    for name in changes:
        targets[name] = wiki.path(name)
        try:
            before[name] = wiki.read(name)
        except FileNotFoundError:
            before[name] = None
    written = []
    try:
        for name, content in changes.items():
            if before[name] == content:
                continue
            targets[name].parent.mkdir(parents=True, exist_ok=True)
            wiki.path(name)  # Recheck after parent creation.
            atomic_write(targets[name], content)
            written.append(name)
    except (OSError, WikiError):
        for name in reversed(written):
            if before[name] is None:
                targets[name].unlink()
            else:
                atomic_write(targets[name], before[name])
        raise


def headings(text, *, for_split=False):
    """ATX headings and 1-based ranges; destructive splits reject ambiguity."""
    rows, fence = [], None
    lines = text.splitlines()
    frontmatter = bool(lines and lines[0] == "---")
    for number, line in enumerate(lines, 1):
        if frontmatter:
            if number > 1 and line in ("---", "..."):
                frontmatter = False
            continue
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if match:
            token, rest = match.groups()
            if fence is None:
                fence = (token[0], len(token))
            elif token[0] == fence[0] and len(token) >= fence[1] and not rest.strip():
                fence = None
            continue
        if fence:
            continue
        # This scanner is not a full Markdown block parser. A Setext
        # underline can end the requested section even though it has no #.
        # Refuse ambiguous thematic breaks too; never guess when moving text.
        if for_split and re.match(r"^ {0,3}(?:=+|-+)[ \t]*$", line):
            raise WikiError("Possible Setext heading or thematic break; "
                            "use the reviewed Split workflow")
        match = re.match(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$", line)
        if match:
            rows.append({"level": len(match[1]), "heading": re.sub(r"\s+#+\s*$", "", match[2]),
                         "start_line": number})
    for pos, row in enumerate(rows):
        row["end_line"] = next((n["start_line"] - 1 for n in rows[pos + 1:]
                                if n["level"] <= row["level"]), len(lines))
    return rows


def catalog(wiki, overrides=None):
    overrides = overrides or {}
    pages = []
    for path in sorted(set(wiki.pages()) | set(overrides)):
        data = overrides[path] if path in overrides else wiki.read(path)
        sections = headings(data.decode("utf-8"))
        title = next((h["heading"] for h in sections if h["level"] == 1), Path(path).stem)
        pages.append({"path": path, "title": title, "bytes": len(data),
                      "sha256": hashlib.sha256(data).hexdigest(),
                      "git_blob_sha1": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest(),
                      "kind": "history" if path.startswith("history/") else "page",
                      "sections": [h for h in sections if h["level"] == 2]})
    return {"version": 1, "pages": pages}


def generated_index(original, inventory):
    def label(text):
        # Keep user-derived titles from creating extra Markdown or HTML.
        return re.sub(r"[\\`*_{}\[\]<>|]", "", text).replace("\n", " ")
    block = [START, "## All pages (generated)", "",
             "Exact paths; regenerate with the Wiki catalog tool.", ""]
    for kind, heading in (("page", "Pages"), ("history", "History")):
        pages = [p for p in inventory["pages"] if p["kind"] == kind]
        if pages:
            block.extend(["### " + heading, ""])
            # Markdown links encode unusual filenames without changing exact catalog paths.
            from urllib.parse import quote
            block.extend(f'- [{label(p["title"])}]({quote(p["path"], safe="/")})' for p in pages)
            block.append("")
    block.append(END)
    rendered = "\n".join(block)
    if START not in original and END not in original:
        return original.rstrip() + "\n\n" + rendered + "\n"
    if original.count(START) != 1 or original.count(END) != 1 or original.index(START) > original.index(END):
        raise WikiError("Malformed/duplicate managed catalog markers in index.md")
    start, end = original.index(START), original.index(END) + len(END)
    return original[:start] + rendered + original[end:]


def parse_index_sections(index_text):
    """Parse curated ATX H2/H3 sections in index.md with 1-based inclusive bounds."""
    lines = index_text.splitlines()
    frontmatter = bool(lines and lines[0] == "---")
    fence = None
    in_catalog = False
    catalog_start_line = None
    catalog_end_seen = False
    all_headings = []
    current_curated = None
    for number, line in enumerate(lines, 1):
        if frontmatter:
            if number > 1 and line in ("---", "..."):
                frontmatter = False
            continue
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if match:
            token, rest = match.groups()
            if fence is None:
                fence = (token[0], len(token))
            elif token[0] == fence[0] and len(token) >= fence[1] and not rest.strip():
                fence = None
            continue
        if fence:
            continue
        stripped = line.strip()
        if START in line or END in line:
            if line.count(START) > 1 or line.count(END) > 1 or (START in line and END in line):
                raise WikiError("Malformed/duplicate managed catalog markers in index.md")
            if START in line:
                if in_catalog or catalog_start_line is not None or stripped != START:
                    raise WikiError("Malformed/duplicate managed catalog markers in index.md")
                in_catalog = True
                catalog_start_line = number
                current_curated = None
                continue
            if END in line:
                if not in_catalog or catalog_end_seen or stripped != END:
                    raise WikiError("Malformed/duplicate managed catalog markers in index.md")
                in_catalog = False
                catalog_end_seen = True
                current_curated = None
                continue
        if in_catalog:
            continue
        heading_match = re.match(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$", line)
        if heading_match:
            level = len(heading_match[1])
            heading_text = re.sub(r"\s+#+\s*$", "", heading_match[2])
            entry = {"level": level, "heading": heading_text, "start_line": number, "direct_lines": []}
            all_headings.append(entry)
            if level in (2, 3):
                current_curated = entry
            elif level == 1:
                current_curated = None
            continue
        if current_curated is not None:
            current_curated["direct_lines"].append(line)
    if in_catalog:
        raise WikiError("Malformed/duplicate managed catalog markers in index.md")
    curated = []
    for pos, row in enumerate(all_headings):
        next_end = next((n["start_line"] - 1 for n in all_headings[pos + 1:]
                         if n["level"] <= row["level"]), len(lines))
        if catalog_start_line is not None and catalog_start_line > row["start_line"]:
            next_end = min(next_end, catalog_start_line - 1)
        end = next_end
        while end > row["start_line"] and not lines[end - 1].strip():
            end -= 1
        if row["level"] in (2, 3):
            curated.append({
                "level": row["level"],
                "heading": row["heading"],
                "start_line": row["start_line"],
                "end_line": end,
                "direct_lines": row["direct_lines"],
            })
    return curated


def _normalize_relative_candidate(target):
    target = target.strip()
    if not target or target.startswith("/") or "\\" in target:
        return None
    norm = posixpath.normpath(target)
    if norm in ("", ".", "..") or norm.startswith("../") or norm.startswith("/"):
        return None
    return norm


def _resolve_bullet_primary_page(line, page_set, by_stem):
    match = re.match(r"^[ \t]*[-*+][ \t]+(.+)$", line)
    if not match:
        return None
    body = match.group(1)
    for link in LINK_RE.finditer(body):
        if link.group(1) is not None:
            raw = link.group(1).split("|", 1)[0].split("#", 1)[0].strip()
            if raw.startswith("./"):
                raw = raw[2:]
            raw = raw.lstrip("/")
            if not raw:
                continue
            cand = _normalize_relative_candidate(raw)
            if cand:
                if cand in page_set:
                    return cand
                if cand + ".md" in page_set:
                    return cand + ".md"
            if "/" not in raw:
                stem = raw[:-3] if raw.lower().endswith(".md") else raw
                matches = by_stem.get(stem, [])
                if len(matches) == 1:
                    return matches[0]
        else:
            raw = link.group(3).strip()
            if raw.startswith("<") and ">" in raw:
                raw = raw[1:raw.index(">")].strip()
            else:
                raw = re.split(r"\s+[\"'(]", raw, maxsplit=1)[0].strip()
            lowered = raw.lower()
            if (not raw or raw.startswith("#")
                    or re.match(r"^[a-z][a-z0-9+.-]*:", lowered)):
                continue
            raw = raw.split("#", 1)[0].split("?", 1)[0]
            for variant in (unquote(raw), raw):
                if variant.startswith("./"):
                    variant = variant[2:]
                cand = _normalize_relative_candidate(variant)
                if not cand:
                    continue
                if cand in page_set:
                    return cand
                if cand + ".md" in page_set:
                    return cand + ".md"
    return None


def _norm_token(text):
    return re.sub(r"[\s_\-–—:/.,()]+", " ", text.casefold()).strip()


def truncate_utf8_word(text, max_bytes=OUTLINE_TITLE_MAX_BYTES):
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    ellipsis = "…"
    budget = max_bytes - len(ellipsis.encode("utf-8"))
    cut = text.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    if len(cut) < len(text) and not text[len(cut)].isspace():
        space = cut.rfind(" ")
        if space > 0:
            cut = cut[:space]
    cut = cut.rstrip(" ,;:-–—/(")
    if not cut:
        cut = text.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip()
    return cut + ellipsis


def outline_title(path, raw_title):
    title = " ".join(raw_title.split())
    if not title:
        return ""
    stem = PurePosixPath(path).stem
    if _norm_token(title) == _norm_token(stem):
        return ""
    match = re.match(r"^(.+?)(?:\s+[—–-]\s+|:\s+)(.+)$", title)
    if match and _norm_token(match.group(1)) == _norm_token(stem):
        title = match.group(2).strip()
    if not title or _norm_token(title) == _norm_token(stem):
        return ""
    return truncate_utf8_word(title, OUTLINE_TITLE_MAX_BYTES)


def render_outline(index_text, inventory):
    all_pages = [p["path"] for p in inventory["pages"]]
    page_set = set(all_pages)
    page_titles = {p["path"]: p["title"] for p in inventory["pages"]}
    by_stem = {}
    for p in all_pages:
        by_stem.setdefault(PurePosixPath(p).stem, []).append(p)
    sections = parse_index_sections(index_text)
    section_pages = [[] for _ in sections]
    seen = set()
    for idx, section in enumerate(sections):
        for line in section["direct_lines"]:
            primary = _resolve_bullet_primary_page(line, page_set, by_stem)
            if primary and primary not in seen:
                seen.add(primary)
                section_pages[idx].append(primary)
    emit = [bool(pages) for pages in section_pages]
    for idx, section in enumerate(sections):
        if section["level"] == 2 and not emit[idx]:
            if any(
                sections[j]["level"] == 3
                and section["start_line"] < sections[j]["start_line"] <= section["end_line"]
                and bool(section_pages[j])
                for j in range(idx + 1, len(sections))
            ):
                emit[idx] = True

    def format_entry(path):
        title = outline_title(path, page_titles[path])
        return f"{path}: {title}" if title else path

    out = ["# Index Outline"]
    for idx, section in enumerate(sections):
        if not emit[idx]:
            continue
        out.append("")
        out.append(f'{"#" * section["level"]} {section["heading"]} [L{section["start_line"]}-L{section["end_line"]}]')
        for p in section_pages[idx]:
            out.append(format_entry(p))

    unreferenced = [p for p in all_pages if p not in seen]
    if unreferenced:
        groups = {}
        for p in unreferenced:
            key = p.split("/", 1)[0] + "/" if "/" in p else "root/"
            groups.setdefault(key, []).append(p)
        ordered_keys = sorted(k for k in groups if k != "root/")
        if "root/" in groups:
            ordered_keys.append("root/")
        for key in ordered_keys:
            out.append("")
            out.append(f"## {key}")
            for p in groups[key]:
                out.append(format_entry(p))
    return "\n".join(out) + "\n"


def select_index_section(index_text, query):
    sections = parse_index_sections(index_text)
    cleaned = re.sub(r"^#{1,6}\s+", "", query.strip()).strip()
    explicit_range = None
    range_match = re.match(r"^(.*?)\s*\[L(\d+)-L(\d+)\]\s*$", cleaned)
    if range_match:
        cleaned = range_match.group(1).strip()
        explicit_range = (int(range_match.group(2)), int(range_match.group(3)))
    norm_query = cleaned.casefold()
    matches = [s for s in sections if s["heading"].strip().casefold() == norm_query]
    if len(matches) > 1 and explicit_range is not None:
        matches = [s for s in matches if (s["start_line"], s["end_line"]) == explicit_range]
    if not matches:
        raise WikiError(f"Section not found: {query!r}")
    if len(matches) > 1:
        raise WikiError(f"Ambiguous section heading: {query!r}")
    selected = matches[0]
    lines = index_text.splitlines()
    return "\n".join(lines[selected["start_line"] - 1 : selected["end_line"]]) + "\n"


def ensure_outline_writable(wiki):
    pol = read_json(wiki, POLICY, {"pages": {}})
    pages = pol.get("pages") if isinstance(pol, dict) else None
    pol_rec = pages.get(OUTLINE) if isinstance(pages, dict) else None
    if isinstance(pol_rec, dict) and pol_rec.get("protected") is True:
        raise WikiError(
            f"Protected existing {OUTLINE}; rename or migrate it before writing the generated outline"
        )
    usage = read_json(wiki, ".usage.json", {})
    usage_rec = usage.get(OUTLINE) if isinstance(usage, dict) else None
    if isinstance(usage_rec, dict) and (usage_rec.get("protected") is True or usage_rec.get("pinned") is True):
        raise WikiError(
            f"Protected legacy {OUTLINE}; rename or migrate it before writing the generated outline"
        )
    try:
        raw = wiki.read(OUTLINE)
    except FileNotFoundError:
        return
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        raise WikiError(
            f"Existing {OUTLINE} is not a managed outline (non-UTF-8); "
            "rename or migrate it before writing the generated outline"
        )
    if text == "# Index Outline" or text.startswith("# Index Outline\n") or text.startswith("# Index Outline\r\n"):
        return
    raise WikiError(
        f"Existing {OUTLINE} is not a managed outline (missing '# Index Outline' header); "
        "rename or migrate it before writing the generated outline"
    )


def policy(wiki):
    data = read_json(wiki, POLICY, {"version": 1, "pages": {}})
    if type(data.get("version")) is not int or data["version"] != 1 or not isinstance(data.get("pages"), dict):
        raise WikiError("Unsupported policy.json; cleanup is blocked until repaired")
    for name, record in data["pages"].items():
        if not page_path(name) or not isinstance(record, dict) or type(record.get("protected")) is not bool:
            raise WikiError(f"Invalid policy record: {name}")
    return data


def legacy_protection(wiki):
    data = read_json(wiki, ".usage.json", {})
    result = {}
    for name, record in data.items():
        if name.startswith("_"):
            continue
        if not page_path(name) or not isinstance(record, dict):
            raise WikiError(f"Invalid legacy policy record: {name}")
        for field in ("protected", "pinned"):
            if field in record and type(record[field]) is not bool:
                raise WikiError(f"Invalid legacy {field} for {name}")
        result[name] = record.get("protected", False) or record.get("pinned", False)
    return result


def effective_protection(wiki, path):
    data = policy(wiki)
    if path in data["pages"]:
        return data["pages"][path]["protected"]
    return legacy_protection(wiki).get(path, False)


def migrate_policy(wiki):
    data = policy(wiki)
    for name, protected in legacy_protection(wiki).items():
        if protected and name not in data["pages"]:
            data["pages"][name] = {"protected": True}
    return data


def split_history(wiki, page, heading, destination):
    if not page_path(page) or not page_path(destination) or not destination.startswith("history/"):
        raise WikiError("Use a knowledge page and a destination under history/")
    if effective_protection(wiki, page):
        raise WikiError(f"Protected page: {page}")
    if wiki.path(destination).exists():
        raise WikiError(f"Destination already exists: {destination}")
    original = wiki.read(page).decode("utf-8")
    matches = [h for h in headings(original, for_split=True)
               if h["level"] == 2 and h["heading"] == heading]
    if len(matches) != 1:
        raise WikiError("History heading must identify exactly one H2 section")
    section = matches[0]
    lines = original.splitlines(keepends=True)
    start, end = section["start_line"], section["end_line"]
    body = "".join(lines[start:end])
    if not body.strip():
        raise WikiError("History section is empty")
    # Reference definitions may live outside this section. Conservatively
    # reject link/HTML markers, including shortcut references and images,
    # instead of moving a reference without its definition. Literal markers
    # (also in code) and wikilinks go through the reviewed workflow as well.
    if re.search(r"[\[<]|\]\(", heading + "\n" + body):
        raise WikiError("Section contains possible links or markup; "
                        "use the reviewed Split workflow to relocate links")
    from urllib.parse import quote
    import posixpath
    forward = quote(posixpath.relpath(destination, posixpath.dirname(page) or "."), safe="/")
    back = quote(posixpath.relpath(page, posixpath.dirname(destination)), safe="/")
    current = "".join(lines[:start]) + f"\nSee [historical records]({forward}).\n\n" + "".join(lines[end:])
    history = f"# {heading}\n\nHistorical records extracted from [{page}]({back}).\n\n" + body
    return {destination: history.encode(), page: current.encode()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("catalog", "outline", "index-section", "protect", "unprotect", "policy-report", "migrate-policy", "split-history"):
        command = sub.add_parser(name)
        command.add_argument("--wiki", required=True)
        if name in ("catalog", "outline", "migrate-policy", "split-history"):
            command.add_argument("--write", action="store_true", help="apply changes (default: preview)")
        if name == "catalog":
            command.add_argument("--check", action="store_true", help="fail if catalog/index/outline differ from actual files")
        if name == "outline":
            command.add_argument("--check", action="store_true", help="fail if index-outline.md differs from generated outline")
        if name == "index-section":
            group = command.add_mutually_exclusive_group(required=True)
            group.add_argument("--list", action="store_true", help="list curated sections with [Lstart-Lend]")
            group.add_argument("--section", help="print exact [Lstart-Lend] slice of selected curated section")
        if name in ("protect", "unprotect", "split-history"):
            command.add_argument("--page", required=True)
        if name == "split-history":
            command.add_argument("--heading", required=True)
            command.add_argument("--destination", required=True)
    args = parser.parse_args(argv)
    try:
        wiki = Wiki(args.wiki)
        if args.command == "catalog":
            if args.check and args.write:
                raise WikiError("--check and --write are mutually exclusive")
            data = catalog(wiki)
            if args.check or args.write:
                original = wiki.read("index.md").decode("utf-8")
                updated_index = generated_index(original, data)
                changes = {"catalog.json": json_bytes(data),
                           "index.md": updated_index.encode("utf-8"),
                           OUTLINE: render_outline(updated_index, data).encode("utf-8")}
                if args.check:
                    for name, expected in changes.items():
                        try:
                            actual = wiki.read(name)
                        except FileNotFoundError:
                            actual = None
                        if actual != expected:
                            raise WikiError(f"Stale {name}; run catalog --wiki {wiki.root} --write")
                else:
                    ensure_outline_writable(wiki)
                    write_batch(wiki, changes)
            else:
                sys.stdout.buffer.write(json_bytes(data))
        elif args.command == "outline":
            if args.check and args.write:
                raise WikiError("--check and --write are mutually exclusive")
            original = wiki.read("index.md").decode("utf-8")
            data = catalog(wiki)
            expected = render_outline(original, data).encode("utf-8")
            if args.check:
                try:
                    actual = wiki.read(OUTLINE)
                except FileNotFoundError:
                    actual = None
                if actual != expected:
                    raise WikiError(f"Stale {OUTLINE}; run outline --wiki {wiki.root} --write")
            elif args.write:
                ensure_outline_writable(wiki)
                write_batch(wiki, {OUTLINE: expected})
            else:
                sys.stdout.buffer.write(expected)
        elif args.command == "index-section":
            original = wiki.read("index.md").decode("utf-8")
            if args.list:
                for section in parse_index_sections(original):
                    print(f'{"#" * section["level"]} {section["heading"]} [L{section["start_line"]}-L{section["end_line"]}]')
            else:
                sys.stdout.write(select_index_section(original, args.section))
        elif args.command in ("protect", "unprotect"):
            if not page_path(args.page):
                raise WikiError("Protection applies to knowledge pages")
            wiki.read(args.page)
            data = migrate_policy(wiki)  # Preserve other legacy pins on first policy write.
            record = data["pages"].setdefault(args.page, {})
            record["protected"] = args.command == "protect"
            write_batch(wiki, {POLICY: json_bytes(data)})
            print(f'{args.page}: protected={record["protected"]}')
        elif args.command == "migrate-policy":
            data = migrate_policy(wiki)
            if args.write:
                write_batch(wiki, {POLICY: json_bytes(data)})
            else:
                sys.stdout.buffer.write(json_bytes(data))
        elif args.command == "policy-report":
            sys.stdout.buffer.write(json_bytes({p: effective_protection(wiki, p) for p in wiki.pages()}))
        else:
            changes = split_history(wiki, args.page, args.heading, args.destination)
            if args.write:
                ensure_outline_writable(wiki)
                original_index = wiki.read("index.md").decode("utf-8")
                data = catalog(wiki, changes)
                updated_index = generated_index(original_index, data)
                changes.update({"catalog.json": json_bytes(data),
                                "index.md": updated_index.encode("utf-8"),
                                OUTLINE: render_outline(updated_index, data).encode("utf-8")})
                write_batch(wiki, changes)
            else:
                print(json.dumps({p: data.decode() for p, data in changes.items()}, ensure_ascii=False, indent=2))
        return 0
    except (WikiError, OSError, UnicodeError) as error:
        print(f"wiki: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
