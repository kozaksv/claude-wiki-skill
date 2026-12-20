"""Conditions 1, 3–5. Run from the candidate repository root."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path("scripts/wiki.py").resolve()
INDEX = """# Index

## Concepts

- [Foo](concepts/foo.md) — Details worth loading on demand.

## Recipes

- [Tea](recipes/tea.md) — Steeping instructions.
"""
CATALOG_START = "<!-- wiki:catalog:start -->"
CATALOG_END = "<!-- wiki:catalog:end -->"


class OutlineContract(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        repo = Path(directory.name)
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
        self.wiki = repo / "wiki"
        self.index = self.wiki / "index.md"
        self.outline = self.wiki / "index-outline.md"
        self.catalog = self.wiki / "catalog.json"
        self.write("index.md", INDEX)
        self.write("concepts/foo.md", "# Foo — деталі\n\n## History\n\nOld guidance.\n")
        self.write("recipes/tea.md", "# Tea\n\nUse hot water.\n")
        self.write("loose.md", "# Loose: notes\n")
        self.write("extras/long.md", "# Перший другий третій четвертий п’ятий\n")

    def write(self, relative, content):
        path = self.wiki / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def snapshot(self):
        return {
            path.relative_to(self.wiki): path.read_bytes()
            for path in self.wiki.rglob("*") if path.is_file()
        }

    def cli(self, command, *options, status=0):
        result = subprocess.run(
            [sys.executable, str(CLI), command, "--wiki", str(self.wiki), *options],
            capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        if status:
            self.assertTrue(result.stderr)
        return result.stdout

    # Conditions 1 and 5.
    def test_preview_and_regeneration_preserve_legacy_wiki_and_emit_each_page_once(self):
        before = self.snapshot()
        preview = self.cli("outline")
        self.assertEqual(self.snapshot(), before)
        lines = preview.decode("utf-8").splitlines()
        self.assertEqual(lines[0], "# Index Outline")
        self.assertIn("## Concepts [L3-L5]", lines)
        self.assertIn("concepts/foo.md: деталі", lines)
        self.assertIn("recipes/tea.md", lines)
        self.assertIn("## root/", lines)
        self.assertIn("loose.md: notes", lines)
        self.assertIn("## extras/", lines)
        title = next(line.removeprefix("extras/long.md: ") for line in lines
                     if line.startswith("extras/long.md: "))
        self.assertEqual(title, "Перший другий…")
        pages = [line.split(": ", 1)[0] for line in lines if line and not line.startswith("#")]
        self.assertCountEqual(pages, [
            "concepts/foo.md", "recipes/tea.md", "loose.md", "extras/long.md",
        ])
        self.cli("outline", "--check", status=1)
        self.cli("outline", "--write", "--check", status=1)
        self.assertEqual(self.snapshot(), before)
        self.cli("outline", "--write")
        self.assertEqual(self.snapshot(), before | {Path(self.outline.name): preview})
        self.cli("outline", "--write")
        self.assertEqual(self.outline.read_bytes(), preview)
        self.cli("outline", "--check")

    # Conditions 1 and 3.
    def test_nested_ranges_preserve_the_parent_and_assign_each_primary_link_once(self):
        self.write("index.md", """# Index

## Concepts

### Architecture

- [Foo](concepts/foo.md) — see also [Tea](recipes/tea.md).
```md
### This is code
```

## Recipes
- [[recipes/tea.md]]
- [[concepts/foo.md]]
""")
        preview = self.cli("outline").decode("utf-8").splitlines()
        parent = preview.index("## Concepts [L3-L10]")
        child = preview.index("### Architecture [L5-L10]")
        foo = preview.index("concepts/foo.md: деталі")
        recipes = preview.index("## Recipes [L12-L14]")
        tea = preview.index("recipes/tea.md")
        self.assertEqual(preview.count("concepts/foo.md: деталі"), 1)
        self.assertLess(parent, child)
        self.assertLess(child, foo)
        self.assertLess(foo, recipes)
        self.assertLess(recipes, tea)

        source_lines = self.index.read_bytes().splitlines()
        selected = self.cli("index-section", "--section", "Concepts")
        self.assertEqual(selected.splitlines(), source_lines[2:10])
        self.cli("index-section", "--section", "This is code", status=1)

    # Condition 3.
    def test_section_selection_excludes_generated_catalog_and_rejects_unknown_or_ambiguous_titles(self):
        self.write("index.md", INDEX.replace(
            "## Recipes", f"{CATALOG_START}\nGenerated description\n{CATALOG_END}\n\n## Recipes",
        ))
        before = self.snapshot()
        listing = self.cli("index-section", "--list").decode("utf-8").splitlines()
        self.assertEqual(len([line for line in listing if "[L" in line]), 2)
        concepts = next(line for line in listing if "Concepts" in line)
        line_range = concepts[concepts.index("[L"):]
        selection = self.cli("index-section", "--section", f"cOnCePtS {line_range}")
        self.assertIn(b"[Foo](concepts/foo.md)", selection)
        self.assertNotIn(b"Generated description", selection)
        self.assertNotIn(b"Steeping instructions.", selection)
        self.cli("index-section", "--section", "Unknown", status=1)
        self.assertEqual(self.snapshot(), before)
        self.index.write_text(self.index.read_text() + "\n## Concepts\n\nOther concepts.\n")
        self.cli("index-section", "--section", "concepts", status=1)

    # Condition 4.
    def test_catalog_check_catches_missing_outline_and_visible_drift(self):
        self.cli("catalog", "--write")
        self.cli("catalog", "--check")
        entries = json.loads(self.catalog.read_bytes())["pages"]
        self.assertNotIn("index-outline.md", {page["path"] for page in entries})
        self.assertTrue(self.outline.is_file(), "catalog --write must generate the outline")
        self.outline.unlink()
        self.cli("outline", "--check", status=1)
        self.cli("catalog", "--check", status=1)
        self.cli("catalog", "--write")

        changes = [
            lambda: self.write("loose.md", "# Changed heading\n"),
            lambda: self.write("new.md", "# New page\n"),
            lambda: (self.wiki / "loose.md").unlink(),
            lambda: self.index.write_text(self.index.read_text().replace("## Recipes", "## Drinks")),
        ]
        for change in changes:
            change()
            self.cli("outline", "--check", status=1)
            self.cli("catalog", "--check", status=1)
            self.cli("catalog", "--write")
            self.cli("outline", "--check")
            self.cli("catalog", "--check")

    # Condition 4.
    def test_catalog_detects_a_title_tail_change_that_preserves_outline_bytes(self):
        self.cli("catalog", "--write")
        self.assertTrue(self.outline.is_file(), "catalog --write must generate the outline")
        outline_before = self.outline.read_bytes()
        self.write("extras/long.md", "# Перший другий третій четвертий шостий\n")
        self.assertEqual(self.cli("outline"), outline_before)
        self.cli("outline", "--check")
        self.cli("catalog", "--check", status=1)

    # Condition 4.
    def test_split_history_regenerates_navigation_for_the_new_page(self):
        self.cli("catalog", "--write")
        self.cli(
            "split-history", "--page", "concepts/foo.md", "--heading", "History",
            "--destination", "history/foo-old.md", "--write",
        )
        self.assertTrue(self.outline.is_file(), "split-history --write must generate the outline")
        self.assertIn(b"history/foo-old.md", self.outline.read_bytes())
        self.cli("outline", "--check")
        self.cli("catalog", "--check")


if __name__ == "__main__":
    unittest.main()
