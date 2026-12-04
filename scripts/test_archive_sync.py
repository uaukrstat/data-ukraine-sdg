import contextlib
import io
from pathlib import Path
import tempfile
import unittest
import zipfile

import archive_sync as sync


class ArchiveSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.write("meta/1-1-1.yml", "title: Original\n")
        self.write("meta/uk/1-1-1.yml", "title: Ukrainian\n")
        self.write("indicator-config/1-1-1.yml",
                   "graph_type: line\ngraph_target_lines:\n- value: 40\n")
        self.write("data/indicator_1-1-1.csv", "Year,Value\n2024,40.0\n")
        for lang in ("en", "uk"):
            self.write(f"translations/{lang}/data.yml",
                       "age: Age\nextra: Preserve\n'460': Computer\n")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def apply(self, changes, dry_run=False):
        with contextlib.redirect_stdout(io.StringIO()):
            sync.apply_changes(changes, self.root, dry_run)

    def test_round_trip_preserves_bytes_and_timestamps(self):
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.root.rglob("*") if p.is_file()}
        changes = sync.plan_import(self.root, sync.export_files(self.root))
        self.assertEqual(changes, {})
        self.apply(changes)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                 for p in before})

    def test_import_changes_all_types_and_merges_legacy_config_and_reports(self):
        files = sync.export_files(self.root)
        files["indicator_txt/1-1-1.txt"] = (
            "===== META EN =====\ntitle: Changed\n\n"
            "===== META UK =====\ntitle: Changed UK\n\n"
            "===== CONFIG CSV =====\ngraph_target_lines:\n- value: 50\n\n"
            "===== DATA CSV =====\nYear,Value\n2024,50\n"
        )
        files["filter_localizations_report.en.txt"] = "age: New age\n"
        changes = sync.plan_import(self.root, files)
        self.assertEqual(len(changes), 5)
        original = {p: p.read_bytes() for p in changes}
        self.apply(changes, dry_run=True)
        self.assertEqual(original, {p: p.read_bytes() for p in changes})
        self.apply(changes)
        config = sync.mapping(sync.read_text(self.root / "indicator-config/1-1-1.yml"), "")
        self.assertEqual(config, {"graph_type": "line", "graph_target_lines": [{"value": 50}]})
        report = sync.mapping(sync.read_text(self.root / "translations/en/data.yml"), "")
        self.assertEqual(report, {"age": "New age", "extra": "Preserve", "460": "Computer"})
        self.assertEqual(sync.plan_import(self.root, files), {})

    def test_formatting_differences_are_not_changes(self):
        files = sync.export_files(self.root)
        name = "indicator_txt/1-1-1.txt"
        files[name] = files[name].replace("title: Original", "title: 'Original'")
        files[name] = files[name].replace("2024,40.0", '"2024","40.0"').replace("\n", "\r\n")
        self.assertEqual(sync.plan_import(self.root, files), {})

    def test_short_csv_rows_are_missing_trailing_cells(self):
        self.write("data/indicator_1-1-1.csv", "Year,Value\n2024\n")
        files = sync.export_files(self.root)
        name = "indicator_txt/1-1-1.txt"
        self.assertIn("2024\n", files[name])
        self.assertEqual(sync.plan_import(self.root, files), {})
        files[name] = files[name].replace("2024\n", "2024,\n")
        self.assertEqual(sync.plan_import(self.root, files), {})
        files[name] = files[name].replace("2024,\n", "2024,50\n")
        self.assertIn(self.root / "data/indicator_1-1-1.csv",
                      sync.plan_import(self.root, files))

    def test_invalid_yaml_and_csv_are_reported_before_any_writes(self):
        files = sync.export_files(self.root)
        name = "indicator_txt/1-1-1.txt"
        files[name] = files[name].replace("title: Original", "title: Changed")
        files[name] = files[name].replace("title: Ukrainian", "title: 'isn't valid'")
        files[name] = files[name].replace("2024,40.0", "2024,40.0,extra")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with self.assertRaises(sync.ArchiveError) as error:
            sync.plan_import(self.root, files)
        self.assertIn("META UK", str(error.exception))
        self.assertIn("CSV row 2", str(error.exception))
        self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_explicit_legacy_quote_repair_is_reported_and_preserves_text(self):
        files = sync.export_files(self.root)
        name = "indicator_txt/1-1-1.txt"
        files[name] = files[name].replace("title: Ukrainian", "title: 'health's service'")
        with self.assertRaises(sync.ArchiveError):
            sync.plan_import(self.root, files)
        warnings = io.StringIO()
        with contextlib.redirect_stderr(warnings):
            changes = sync.plan_import(self.root, files, repair_legacy_quotes=True)
        self.assertIn("repaired unescaped apostrophes", warnings.getvalue())
        self.apply(changes)
        self.assertEqual(sync.mapping(sync.read_text(self.root / "meta/uk/1-1-1.yml"), ""),
                         {"title": "health's service"})
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sync.plan_import(self.root, files, repair_legacy_quotes=True), {})

    def test_yaml_type_changes_are_not_ignored(self):
        self.write("meta/1-1-1.yml", "title: true\n")
        files = sync.export_files(self.root)
        name = "indicator_txt/1-1-1.txt"
        files[name] = files[name].replace("title: true", "title: 1")
        self.assertIn(self.root / "meta/1-1-1.yml", sync.plan_import(self.root, files))

    def test_optional_config_and_empty_data(self):
        files = {"indicator_txt/1-1-1.txt":
                 "===== META EN =====\ntitle: Original\n"
                 "===== META UK =====\ntitle: Ukrainian\n"
                 "===== DATA CSV =====\n"}
        changes = sync.plan_import(self.root, files)
        self.assertEqual(changes, {self.root / "data/indicator_1-1-1.csv": None})
        self.apply(changes)
        self.assertTrue((self.root / "indicator-config/1-1-1.yml").exists())
        self.assertEqual(sync.plan_import(self.root, files), {})

    def test_legacy_report_quotes_numeric_and_non_yaml_keys(self):
        report = (
            "460: computer\n]A500: advertising\n"
            "apostrophe: 'builders'' work'\ncolon: 'For reference: text'\n"
            "'true': 'true'\nempty: ''\n"
        )
        expected = {"460": "computer", "]A500": "advertising",
                    "apostrophe": "builders' work", "colon": "For reference: text",
                    "true": "true", "empty": ""}
        self.assertEqual(sync.parse_report(report, ""), expected)
        self.assertEqual(sync.parse_report(sync.dump_mapping(expected), ""), expected)

    def test_long_report_keys_remain_single_line(self):
        long_key = "long translation key " * 10
        self.write("translations/en/data.yml",
                   sync.dump_mapping({long_key: "translated"}))
        files = sync.export_files(self.root)
        report = files["filter_localizations_report.en.txt"]
        self.assertEqual(sync.parse_report(report, ""), {long_key: "translated"})
        self.assertEqual(sync.plan_import(self.root, files), {})

    def test_duplicate_and_unsafe_input_is_rejected(self):
        files = sync.export_files(self.root)
        name = "indicator_txt/1-1-1.txt"
        for text in (
            files[name].replace("title: Original", "title: First\ntitle: Second"),
            files[name] + "\n===== DATA CSV =====\n",
            files[name].replace("===== META UK =====", "===== UNKNOWN ====="),
        ):
            with self.subTest(text=text):
                with self.assertRaises(sync.ArchiveError):
                    sync.plan_import(self.root, {name: text})
        with self.assertRaises(sync.ArchiveError):
            sync.plan_import(self.root, {**files, "../outside.txt": "bad"})
        with self.assertRaises(sync.ArchiveError):
            sync.parse_report("age: First\nage: Second\n", "")

    def test_zip_and_directory_export_and_import(self):
        for name in ("out.zip", "out"):
            with self.subTest(name=name):
                destination = self.root / name
                with contextlib.redirect_stdout(io.StringIO()):
                    sync.export_archive(self.root, destination)
                files = sync.archive_files(destination)
                self.assertEqual(len(files), 3)
                self.assertEqual(sync.plan_import(self.root, files), {})
                with self.assertRaises(sync.ArchiveError):
                    sync.export_archive(self.root, destination)
        with zipfile.ZipFile(self.root / "out.zip") as archive:
            self.assertIn("indicator_txt/1-1-1.txt", archive.namelist())


if __name__ == "__main__":
    unittest.main()
