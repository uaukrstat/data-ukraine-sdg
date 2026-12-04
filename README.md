# Open SDG - Data starter

This is a starter repository to help in implementing the [Open SDG](https://github.com/open-sdg/open-sdg) platform. [See here for documentation](https://open-sdg.readthedocs.io)

## Editable TXT archive

[scripts/archive_sync.py](scripts/archive_sync.py) exports the current **local
repository**, not the published website, and imports edited ZIP archives or
directories. Run from the repository root (Python 3.11+):

```powershell
python -m pip install -r scripts\requirements-archive.txt
python scripts\archive_sync.py export C:\Temp\sdg-export.zip
python scripts\archive_sync.py import C:\Temp\sdg-edited.zip --dry-run
python scripts\archive_sync.py import C:\Temp\sdg-edited.zip
git diff
```

The export destination must not already exist. Use a destination without `.zip`
to export a directory. `--root C:\path\to\repository` before the subcommand selects
a different repository.

The archive contains `indicator_txt/<id>.txt` with `META EN`, `META UK`, optional
`CONFIG CSV`, and `DATA CSV` sections, plus
`filter_localizations_report.en.txt` and `filter_localizations_report.uk.txt`.
Despite its historical name, **CONFIG CSV contains YAML**, not CSV. Exports
include the complete indicator configuration and both local `data.yml`
translation dictionaries. Other translation namespaces, languages and public
assets are outside this format.

Import behavior:

- All input is validated before any repository file is changed. Invalid YAML,
  duplicate keys/sections, malformed CSV and unexpected archive files are errors.
  ZIP entries are read without extraction.
- Some older archives contain unescaped apostrophes in single-line, single-quoted
  metadata values (for example `здоров'я`). To explicitly repair those values
  during import, add `--repair-legacy-quotes` to both the dry-run and import
  commands. Each repaired section produces a warning; review the preview.
  Other invalid YAML still prevents the entire import.
- Metadata sections replace the corresponding English/Ukrainian YAML mappings.
  Configuration keys and translation entries are **merged**, preserving entries
  absent from older/partial archives. Set a configuration key to `[]` or `''` to
  clear its value; omitting the section or key leaves it unchanged.
- Translation reports use single-line `key: value` entries. YAML-quoted strings
  are decoded; numeric-looking keys remain strings. Multiline translations and
  keys containing `: ` cannot be represented in this report format.
- An empty `DATA CSV` section removes the indicator's CSV file if present
  (`DELETE` in the preview). Indicators absent from the archive are untouched.
- Only semantic changes are written: YAML formatting/key order and CSV quoting
  or line endings alone do not trigger updates. CSV row order and cell text,
  including numeric precision, are preserved. Short CSV rows are treated as
  having empty trailing cells, as in existing data files; extra cells are
  rejected. Unchanged files retain their
  contents and modification times. Repeating an import changes zero files.
- The script does not commit, push or publish. Review `--dry-run` and `git diff`,
  then commit/push through the normal deployment workflow. Back up or commit
  local edits before importing. I/O failures are reported but do not roll back
  writes already completed.

Tests:

```powershell
python -m unittest discover -s scripts -p test_archive_sync.py
```

