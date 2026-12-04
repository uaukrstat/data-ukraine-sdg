"""Export and import the editable indicator TXT archive used by this project."""

import argparse
import csv
import io
import json
from pathlib import Path
import re
import sys
import zipfile

import yaml


ROOT = Path(__file__).resolve().parents[1]
INDICATOR_ID = r"\d+-\d+-\d+(?:-a)?"
HEADINGS = ("META EN", "META UK", "CONFIG CSV", "DATA CSV")
MARKER = re.compile(r"^===== (.*?) =====[ \t]*\r?$", re.MULTILINE)


class ArchiveError(ValueError):
    """An archive cannot safely be applied."""


class UniqueKeyLoader(yaml.SafeLoader):
    """Reject duplicate keys in edited YAML instead of losing values."""


def unique_mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str):
            raise ArchiveError("YAML mapping keys must be strings")
        if key in result:
            raise ArchiveError(f"Duplicate YAML key: {key}")
        result[key] = loader.construct_object(value_node)
    return result


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping
)


def mapping(text: str, label: str, strict: bool = True) -> dict:
    try:
        value = yaml.load(
            text.lstrip("\ufeff"),
            Loader=UniqueKeyLoader if strict else yaml.SafeLoader,
        )
    except yaml.YAMLError as exc:
        raise ArchiveError(f"{label}: {exc}") from exc
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ArchiveError(f"{label}: expected a YAML mapping")
    return value


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def dump_mapping(value: dict) -> str:
    return yaml.safe_dump(value, allow_unicode=True, sort_keys=False, width=100000)


def same_value(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            same_value(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            same_value(a, b) for a, b in zip(left, right)
        )
    return left == right


def legacy_meta_mapping(text: str, label: str, repair_quotes: bool) -> dict:
    try:
        return mapping(text, label)
    except ArchiveError:
        if not repair_quotes:
            raise
        lines = text.splitlines(keepends=True)
        repaired = []
        for line in lines:
            match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*:[ \t]+')([^\r\n]*)(')(\r?\n)?", line)
            if match:
                body = re.sub(r"(?<!')'(?!')", "''", match.group(2))
                line = match.group(1) + body + match.group(3) + (match.group(4) or "")
            repaired.append(line)
        candidate = "".join(repaired)
        if candidate == text:
            raise
        result = mapping(candidate, label)
        print(f"WARNING: repaired unescaped apostrophes in {label}", file=sys.stderr)
        return result


def parse_sections(text: str, label: str) -> dict:
    matches = list(MARKER.finditer(text))
    if not matches or text[:matches[0].start()].strip("\ufeff \t\r\n"):
        raise ArchiveError(f"{label}: expected section headings")
    sections = {}
    for index, match in enumerate(matches):
        name = match.group(1)
        if name not in HEADINGS or name in sections:
            raise ArchiveError(f"{label}: unknown or duplicate section {name!r}")
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections[name] = text[match.end():end].strip("\r\n").lstrip("\ufeff")
    for required in ("META EN", "META UK", "DATA CSV"):
        if required not in sections:
            raise ArchiveError(f"{label}: missing {required}")
    return sections


def csv_rows(text: str, label: str) -> list:
    try:
        rows = [row for row in csv.reader(io.StringIO(text), strict=True) if row]
    except csv.Error as exc:
        raise ArchiveError(f"{label}: {exc}") from exc
    if rows:
        header = rows[0]
        if "Year" not in header or "Value" not in header:
            raise ArchiveError(f"{label}: CSV header must include Year and Value")
        if len(set(header)) != len(header) or any(not name for name in header):
            raise ArchiveError(f"{label}: empty or duplicate CSV column")
        for number, row in enumerate(rows[1:], 2):
            if len(row) > len(header):
                raise ArchiveError(
                    f"{label}: CSV row {number} has {len(row)} cells; "
                    f"expected at most {len(header)}"
                )
            row.extend([""] * (len(header) - len(row)))
    return rows


def report_token(text: str, label: str) -> str:
    if text.startswith(("'", '"')):
        try:
            value = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ArchiveError(f"{label}: {exc}") from exc
        if not isinstance(value, str):
            raise ArchiveError(f"{label}: expected a string")
        return value
    return text


def parse_report(text: str, label: str) -> dict:
    result = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        key, separator, value = line.partition(": ")
        if not separator:
            if line.endswith(":"):
                key, value = line[:-1], ""
            else:
                raise ArchiveError(f"{label}:{number}: expected key: value")
        key = report_token(key, label)
        if not key or key in result:
            raise ArchiveError(f"{label}:{number}: empty or duplicate key {key!r}")
        result[key] = report_token(value, label)
    return result


def check_report_values(values: dict, label: str) -> None:
    for key, value in values.items():
        if (
            not isinstance(key, str)
            or not isinstance(value, str)
            or ": " in key
            or any(char in key + value for char in "\r\n")
        ):
            raise ArchiveError(f"{label}: report requires single-line string keys/values")


def archive_files(source: Path) -> dict:
    if source.is_dir():
        return {
            path.relative_to(source).as_posix(): read_text(path)
            for path in source.rglob("*")
            if path.is_file()
        }
    with zipfile.ZipFile(source) as archive:
        result = {}
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            if entry.filename in result:
                raise ArchiveError(f"Duplicate archive entry: {entry.filename}")
            result[entry.filename] = archive.read(entry).decode("utf-8-sig")
        return result


def export_files(root: Path) -> dict:
    ids = set()
    for folder, pattern, prefix in (
        ("meta", "*.yml", ""),
        ("meta/uk", "*.yml", ""),
        ("indicator-config", "*.yml", ""),
        ("data", "indicator_*.csv", "indicator_"),
    ):
        for path in (root / folder).glob(pattern):
            ident = path.stem[len(prefix):]
            if re.fullmatch(INDICATOR_ID, ident):
                ids.add(ident)
    if not ids:
        raise ArchiveError(f"No indicators found in {root}")
    files = {}
    for ident in sorted(ids):
        sections = []
        for name, path in (
            ("META EN", root / "meta" / f"{ident}.yml"),
            ("META UK", root / "meta" / "uk" / f"{ident}.yml"),
            ("CONFIG CSV", root / "indicator-config" / f"{ident}.yml"),
            ("DATA CSV", root / "data" / f"indicator_{ident}.csv"),
        ):
            if name == "CONFIG CSV" and not path.exists():
                continue
            text = read_text(path).strip("\r\n") if path.exists() else ""
            if name == "DATA CSV":
                csv_rows(text, str(path))
            else:
                mapping(text, str(path))
            if MARKER.search(text):
                raise ArchiveError(f"{path}: content contains a reserved section heading")
            sections.append(f"===== {name} =====\n{text}\n")
        files[f"indicator_txt/{ident}.txt"] = "\n".join(sections)
    for language in ("en", "uk"):
        path = root / "translations" / language / "data.yml"
        values = mapping(read_text(path), str(path), strict=False)
        check_report_values(values, str(path))
        files[f"filter_localizations_report.{language}.txt"] = "".join(
            f"{json.dumps(key, ensure_ascii=False)}: "
            f"{json.dumps(value, ensure_ascii=False)}\n"
            for key, value in values.items()
        )
    return files


def plan_import(root: Path, files: dict, repair_legacy_quotes: bool = False) -> dict:
    changes = {}
    errors = []
    indicators = 0

    def plan_yaml(path: Path, incoming: dict, merge: bool = False) -> None:
        current = mapping(read_text(path), str(path), strict=False) if path.exists() else {}
        desired = {**current, **incoming} if merge else incoming
        if not same_value(desired, current):
            changes[path] = dump_mapping(desired)

    for name, text in sorted(files.items()):
        indicator = re.fullmatch(rf"indicator_txt/({INDICATOR_ID})\.txt", name)
        report = re.fullmatch(r"filter_localizations_report\.(en|uk)\.txt", name)
        if not indicator and not report:
            errors.append(f"Unexpected archive file: {name}")
            continue
        if report:
            try:
                incoming = parse_report(text, name)
                plan_yaml(root / "translations" / report.group(1) / "data.yml",
                          incoming, merge=True)
            except ArchiveError as exc:
                errors.append(f"{name}: {exc}")
            continue
        indicators += 1
        ident = indicator.group(1)
        try:
            sections = parse_sections(text, name)
        except ArchiveError as exc:
            errors.append(str(exc))
            continue
        for section, body in sections.items():
            try:
                if section == "DATA CSV":
                    path = root / "data" / f"indicator_{ident}.csv"
                    rows = csv_rows(body, name)
                    current = csv_rows(read_text(path), str(path)) if path.exists() else []
                    if rows != current:
                        changes[path] = body + "\n" if rows else None
                else:
                    label = f"{name} [{section}]"
                    if section in ("META EN", "META UK"):
                        incoming = legacy_meta_mapping(body, label, repair_legacy_quotes)
                    else:
                        incoming = mapping(body, label)
                    if section == "CONFIG CSV":
                        path = root / "indicator-config" / f"{ident}.yml"
                    elif section == "META EN":
                        path = root / "meta" / f"{ident}.yml"
                    else:
                        path = root / "meta" / "uk" / f"{ident}.yml"
                    plan_yaml(path, incoming, merge=section == "CONFIG CSV")
            except ArchiveError as exc:
                errors.append(str(exc))
    if not indicators:
        errors.append("No indicator TXT files found")
    if errors:
        raise ArchiveError("\n".join(errors))
    return changes


def apply_changes(changes: dict, root: Path, dry_run: bool) -> None:
    for path, content in sorted(changes.items()):
        action = "DELETE" if content is None else "UPDATE" if path.exists() else "CREATE"
        print(f"{action} {path.relative_to(root)}")
        if not dry_run:
            if content is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8", newline="")
    print(f"{'Would change' if dry_run else 'Changed'} {len(changes)} file(s).")


def export_archive(root: Path, destination: Path) -> None:
    files = export_files(root)
    if destination.suffix.lower() == ".zip":
        if destination.exists():
            raise ArchiveError(f"Destination already exists: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(destination, "x", zipfile.ZIP_DEFLATED) as archive:
            for name, text in files.items():
                archive.writestr(name, text.encode("utf-8"))
    else:
        if destination.exists():
            raise ArchiveError(f"Destination already exists: {destination}")
        destination.mkdir(parents=True)
        for name, text in files.items():
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="")
    print(f"Exported {len(files)} file(s) to {destination}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="Export to a new ZIP or directory")
    export.add_argument("destination", type=Path)
    importer = commands.add_parser("import", help="Update repository from a ZIP or directory")
    importer.add_argument("source", type=Path)
    importer.add_argument("--dry-run", action="store_true", help="Validate and show changes only")
    importer.add_argument(
        "--repair-legacy-quotes", action="store_true",
        help="Repair unescaped apostrophes in single-line metadata YAML strings",
    )
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        for folder in ("meta", "indicator-config", "data", "translations"):
            if not (root / folder).is_dir():
                raise ArchiveError(f"Not a data repository: missing {root / folder}")
        if args.command == "export":
            export_archive(root, args.destination.resolve())
        else:
            changes = plan_import(
                root, archive_files(args.source.resolve()), args.repair_legacy_quotes
            )
            apply_changes(changes, root, args.dry_run)
    except (ArchiveError, OSError, UnicodeError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
