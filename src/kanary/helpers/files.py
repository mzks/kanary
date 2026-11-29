"""File helpers: FileSource, LogCountSource, CSVSource, and FileOutput (JSON Lines)."""

import codecs
from collections.abc import Mapping
import csv
from datetime import datetime, timezone
import glob
import json
import os
from pathlib import Path
import re
from typing import Any

from ..models import AlertEvent, PollResult
from ..output import Output, event_record
from ..plugin_files import path_beside_plugin
from ..source import Source, inputs, no_update
from ..values import json_ready, to_datetime, to_number, to_timezone


class FileSource(Source):
    """Watch files and file patterns.

    For a single path:
      <name>.exists        1 or 0
      <name>.age_seconds   seconds since the last modification
      <name>.size_bytes
      <name>.value         the last line as a number (only with read_last_line)

    For a glob pattern ("/data/run_*.root", "logs/**/*.txt") the same inputs
    describe the newest matching file, plus <name>.count (matching files) and
    <name>.total_size_bytes. exists is 1 when anything matches.

    paths is a dict of input name to path or pattern, or a list of them; a
    list entry is named after its file name ("daily.tar.gz") or, for a
    pattern, its fixed part ("*.root" -> "root"). Relative paths are resolved
    next to the plugin file.
    """

    paths: dict[str, str] | list[str] = {}
    read_last_line: bool = False
    encoding: str = "utf-8"

    def poll(self) -> PollResult:
        named = self.named_paths()
        now = datetime.now(timezone.utc)
        items: list[tuple[str, Any, datetime | None, dict[str, Any]]] = []
        for name, raw in named.items():
            path = path_beside_plugin(self, raw)
            if _is_pattern(raw):
                matches = [Path(match) for match in glob.glob(str(path), recursive=True)]
                matches = [match for match in matches if match.is_file()]
                meta = {"pattern": str(path)}
                items.append((f"{name}.count", len(matches), None, meta))
                items.append((f"{name}.total_size_bytes", sum(m.stat().st_size for m in matches), None, meta))
                if not matches:
                    items.append((f"{name}.exists", 0, None, meta))
                    continue
                path = max(matches, key=lambda match: match.stat().st_mtime)
            items.extend(self.describe_file(name, path, now))
        return inputs(items)

    def named_paths(self) -> dict[str, str]:
        if isinstance(self.paths, Mapping):
            named = {str(name): str(path) for name, path in self.paths.items()}
        elif isinstance(self.paths, (list, tuple, set, frozenset)):
            named = {}
            for raw in sorted(str(path) for path in self.paths):
                name = _name_for(raw)
                if name in named:
                    raise ValueError(f"FileSource.paths: {raw!r} and {named[name]!r} both get the name {name!r}; use a dict")
                named[name] = raw
        else:
            raise ValueError("FileSource.paths must be a dict of name -> path or a list of paths")
        if not named:
            raise ValueError("FileSource.paths is empty; list file paths or glob patterns")
        return named

    def describe_file(self, name: str, path: Path, now: datetime) -> list[tuple[str, Any, Any, dict[str, Any]]]:
        meta = {"path": str(path)}
        try:
            stat = path.stat()
        except FileNotFoundError:
            return [(f"{name}.exists", 0, None, meta)]
        modified = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        items = [
            (f"{name}.exists", 1, None, meta),
            (f"{name}.age_seconds", (now - modified).total_seconds(), None, meta),
            (f"{name}.size_bytes", stat.st_size, None, meta),
        ]
        if self.read_last_line:
            line = last_line(path, encoding=self.encoding)
            number = to_number(line) if line is not None else None
            if number is not None:
                items.append((f"{name}.value", number, modified, {**meta, "line": line}))
        return items


def _is_pattern(path: str) -> bool:
    return any(char in path for char in "*?[")


def _name_for(path: str) -> str:
    """An input name for a listed path: its file name, or the fixed part of a pattern."""
    base = Path(path).name
    if _is_pattern(base):
        base = re.sub(r"[._-]*(?:[*?]|\[[^\]]*\])+[._-]*", ".", base).strip(".") or Path(path).parent.name
    if not base or _is_pattern(base):
        raise ValueError(f"FileSource.paths: cannot name {path!r}; use a dict of name -> path")
    return base


def last_line(path: Path, *, encoding: str = "utf-8", block_size: int = 4096) -> str | None:
    """The last non-empty line of a file, reading only its end."""
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        data = b""
        while position > 0:
            step = min(block_size, position)
            position -= step
            handle.seek(position)
            data = handle.read(step) + data
            lines = [line for line in data.splitlines() if line.strip()]
            if len(lines) > 1 or (lines and position == 0):
                return lines[-1].decode(encoding, errors="replace").strip()
    return None


# Bytes before the read position remembered to detect a truncated-and-regrown file.
_TAIL_BYTES = 256


class LogCountSource(Source):
    """Count new log lines matching each pattern since the previous poll.

    patterns maps an input name to a regular expression. Each poll reports the
    number of matching lines written since the last poll, so ``interval`` sets
    the counting window. Rotation restarts from the beginning: a new file, a
    truncated file, or a truncated file that has already grown past the old
    position (detected by comparing the last bytes read). With start_at_end, lines written before startup are ignored.
    An init() override must set path / patterns first and then call super().init().
    """

    path: str | None = None
    patterns: dict[str, str] = {}
    start_at_end: bool = True
    encoding: str = "utf-8"
    max_bytes_per_poll: int = 10_000_000

    def init(self) -> None:
        if not self.path:
            raise ValueError("LogCountSource.path is not set")
        if not self.patterns:
            raise ValueError("LogCountSource.patterns is empty; map input names to regular expressions")
        self._compiled = {name: re.compile(pattern) for name, pattern in self.patterns.items()}
        self._file = path_beside_plugin(self, self.path)
        self._identity: tuple[int, int] | None = None
        self._offset = 0
        self._partial = b""
        self._tail = b""
        if self.start_at_end and self._file.exists():
            stat = self._file.stat()
            self._identity, self._offset = (stat.st_dev, stat.st_ino), stat.st_size
            with self._file.open("rb") as handle:
                handle.seek(max(0, self._offset - _TAIL_BYTES))
                self._tail = handle.read(_TAIL_BYTES)

    def poll(self) -> PollResult:
        counts = {name: 0 for name in self._compiled}
        last_match: dict[str, str] = {}
        for line in self._new_lines():
            for name, pattern in self._compiled.items():
                if pattern.search(line):
                    counts[name] += 1
                    last_match[name] = line[-300:]
        return inputs(
            [(name, count, None, {"last_line": last_match[name]} if name in last_match else {})
             for name, count in counts.items()],
            metadata={"path": str(self._file)},
        )

    def test_poll(self) -> PollResult:
        """The counts poll() would report now, keeping the read position for the next poll."""
        saved = (self._identity, self._offset, self._partial, self._tail)
        try:
            return self.poll()
        finally:
            self._identity, self._offset, self._partial, self._tail = saved

    def _new_lines(self) -> list[str]:
        try:
            stat = self._file.stat()
        except FileNotFoundError:
            return []  # not written yet, or between rotation steps
        identity = (stat.st_dev, stat.st_ino)
        with self._file.open("rb") as handle:
            if identity != self._identity or stat.st_size < self._offset or not self._same_tail(handle):
                # A new file, or truncated (logrotate copytruncate) even if it has grown again.
                self._identity, self._offset, self._partial, self._tail = identity, 0, b"", b""
            if stat.st_size == self._offset:
                return []
            handle.seek(self._offset)
            data = handle.read(self.max_bytes_per_poll)
        self._offset += len(data)
        self._tail = (self._tail + data)[-_TAIL_BYTES:]
        data = self._partial + data
        *complete, self._partial = data.split(b"\n")  # keep an unfinished last line for next time
        return [line.decode(self.encoding, errors="replace") for line in complete]

    def _same_tail(self, handle: Any) -> bool:
        """Do the bytes just before the read position still match what was read there?"""
        if not self._tail:
            return True
        handle.seek(self._offset - len(self._tail))
        return handle.read(len(self._tail)) == self._tail


_DELIMITER_NAMES = {"comma": ",", "tab": "\t", "\\t": "\t", "semicolon": ";", "space": " ", "whitespace": " "}
_UTF8_BOM = b"\xef\xbb\xbf"
# Characters that select inputs (source:input, glob): a column named with one cannot
# be picked by a rule under its own name.
_SELECTOR_CHARS = ":*?["
_LINE_METADATA_CHARS = 500


class CSVSource(Source):
    """Read the last complete line of a CSV file, such as a data logger writes.

    ``path`` is one file, or a glob pattern for the newest matching file
    (relative paths are next to the plugin file). The first ``skip_lines``
    lines are not part of the table. ``columns`` names the inputs:

    - a dict of input name -> column name: the next line is the header
    - empty: the same header, and every column but the timestamp columns,
      under its own name
    - a list: the file has no header line; the list names the columns in
      order (None skips one), and every line after skip_lines is data

    ``timestamp_column`` is a column, or a list of columns joined with a space
    in that order (["Date", "Time"]); None takes the file's modification
    time. The text is read with ``timestamp_format`` (strptime) when set, else
    as ISO 8601 with "/" allowed in the date (2026/11/24 10:00:00), else as
    unix time; override parse_timestamp() for anything else. A time without a
    time zone is in ``timestamp_timezone``, or this host's local time.

    A number (as kanary.to_number() reads it: "ON" is 1) becomes a float, an
    empty field has no value, and other text is kept as it is. A last line
    without a newline is still being written and is not read; a file with no
    data line yet gives kanary.no_update().
    """

    path: str | None = None
    columns: dict[str, str] | list[str | None] = {}
    timestamp_column: str | list[str] | None = None
    timestamp_format: str | None = None
    # Times without a time zone are in this zone ("UTC", "Asia/Tokyo", "+09:00");
    # None means this host's local time.
    timestamp_timezone: str | None = None
    skip_lines: int = 0
    delimiter: str = ","
    encoding: str = "utf-8"

    def poll(self) -> PollResult:
        self._check_settings()
        path = self.find_file()
        has_header = isinstance(self.columns, Mapping)
        metadata: dict[str, Any] = {"path": str(path)}
        with path.open("rb") as handle:
            head = self._head(handle, self.skip_lines + (1 if has_header else 0))
            if head is None:
                what = "header" if has_header else "data"
                return no_update(reason=f"no complete {what} line yet", metadata=metadata)
            raw = _last_complete_line(handle, handle.tell())
            modified = datetime.fromtimestamp(os.fstat(handle.fileno()).st_mtime, tz=timezone.utc)
        if raw is None:
            return no_update(reason="no complete data line yet", metadata=metadata)
        header = self.split_line(self._decode(head[-1])) if has_header else None
        wanted, times = self._plan(header, len(head))
        text = self._decode(raw)
        fields = self.split_line(text)

        def field(index: int, column: str) -> str:
            if index >= len(fields):
                raise ValueError(f"the line {_cut(text)!r} has {len(fields)} fields; column {column!r} is field {index + 1}")
            return fields[index]

        timestamp = modified
        if times:
            label = " + ".join(column for column, _ in times)
            moment = " ".join(field(index, column) for column, index in times).strip()
            if not moment:
                raise ValueError(f"{label} is empty in the line {_cut(text)!r}")
            try:
                timestamp = self.parse_timestamp(moment)
            except (ValueError, OverflowError, OSError) as error:
                hint = str(error) if self.timestamp_format else "set timestamp_format"
                raise ValueError(f"{label}: cannot read {moment!r} as a time: {hint}") from None
        items = []
        for name, index, column in wanted:
            value = field(index, column)
            if value == "":
                items.append((name, None, timestamp, {"column": column, "error": "empty"}))
                continue
            number = to_number(value)
            items.append((name, value if number is None else number, timestamp, {"column": column}))
        return inputs(items, metadata={**metadata, "line": _cut(text, _LINE_METADATA_CHARS)})

    def find_file(self) -> Path:
        """The file to read: path, or the newest file that matches it."""
        if not self.path:
            raise ValueError(f"{type(self).__name__}.path is not set")
        path = path_beside_plugin(self, self.path)
        if not _is_pattern(str(self.path)):
            return path
        matches = [Path(match) for match in glob.glob(str(path), recursive=True)]
        matches = [match for match in matches if match.is_file()]
        if not matches:
            raise FileNotFoundError(f"no file matches {path}")
        return max(matches, key=lambda match: match.stat().st_mtime)

    def split_line(self, text: str) -> list[str]:
        """The fields of one line, without the spaces around them."""
        delimiter = self._delimiter()
        if delimiter == " ":
            return text.split()
        return [part.strip() for part in next(csv.reader([text], delimiter=delimiter), [])]

    def parse_timestamp(self, text: str) -> datetime:
        """The time of a line, from the text of its timestamp column(s)."""
        if self.timestamp_format:
            moment: Any = datetime.strptime(text, self.timestamp_format)
        else:
            try:
                moment = datetime.fromisoformat(text.replace("/", "-"))
            except ValueError:
                moment = float(text)  # unix time
        return to_datetime(moment, naive_timezone=self.timestamp_timezone)

    def _check_settings(self) -> None:
        name = type(self).__name__
        if not isinstance(self.columns, (Mapping, list, tuple)):
            raise ValueError(f"{name}.columns must be a dict of input name -> column name, or a list of column names")
        skip = self.skip_lines
        if isinstance(skip, bool) or not isinstance(skip, int) or skip < 0:
            raise ValueError(f"{name}.skip_lines must be a number of lines (0 or more), not {skip!r}")
        if self.timestamp_timezone:
            try:
                to_timezone(self.timestamp_timezone)
            except ValueError as error:
                raise ValueError(f"{name}.timestamp_timezone: {error}") from None
        self._delimiter()
        self._timestamp_columns()

    def _delimiter(self) -> str:
        value = self.delimiter
        if isinstance(value, str) and len(value) > 1:
            value = _DELIMITER_NAMES.get(value.strip().lower(), value)
        if isinstance(value, str) and len(value) == 1:
            return value
        raise ValueError(
            f"{type(self).__name__}.delimiter must be one character such as ',', '\\t', ';', or ' ' "
            f"(or comma, tab, semicolon, space), not {self.delimiter!r}"
        )

    def _timestamp_columns(self) -> list[str]:
        value = self.timestamp_column
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, (list, tuple)) and value and all(isinstance(column, str) and column for column in value):
            return list(value)
        raise ValueError(f"{type(self).__name__}.timestamp_column must be a column, a list of columns, or None")

    def _head(self, handle: Any, count: int) -> list[bytes] | None:
        """The first count lines (after a UTF-8 BOM), or None while one is incomplete."""
        if codecs.lookup(self.encoding).name not in ("utf-8", "utf-8-sig") or handle.read(3) != _UTF8_BOM:
            handle.seek(0)
        lines = []
        for _ in range(count):
            line = handle.readline()
            if not line.endswith(b"\n"):
                return None
            lines.append(line)
        return lines

    def _decode(self, raw: bytes) -> str:
        return raw.decode(self.encoding, errors="replace").rstrip("\r\n")

    def _plan(self, header: list[str] | None, header_line: int) -> tuple[list[tuple[str, int, str]], list[tuple[str, int]]]:
        """(input name, field index, column) for each input, and (column, field index) for the time."""
        name = type(self).__name__
        time_columns = self._timestamp_columns()
        if header is None:
            listed = list(self.columns)
            for column in listed:
                if column is not None and (not isinstance(column, str) or not column):
                    raise ValueError(f"{name}.columns: {column!r} is not a name; use a text name, or None to skip the column")
            positions = {column: index for index, column in enumerate(listed) if column is not None}
            if len(positions) != sum(column is not None for column in listed):
                twice = next(column for column in positions if listed.count(column) > 1)
                raise ValueError(f"{name}.columns: {twice!r} is listed twice")
            for column in time_columns:
                if column not in positions:
                    raise ValueError(f"{name}.timestamp_column: {column!r} is not in columns {list(positions)}")
            wanted = [(column, index, column) for column, index in positions.items() if column not in time_columns]
            return wanted, [(column, positions[column]) for column in time_columns]

        found: dict[str, list[int]] = {}
        for index, column in enumerate(header):
            found.setdefault(column, []).append(index)

        def find(column: str, setting: str) -> int:
            indexes = found.get(column)
            if not indexes:
                raise ValueError(
                    f"{setting}: no column {column!r}; the header on line {header_line}, "
                    f"split at {self._delimiter()!r}, has {header}"
                )
            if len(indexes) > 1:
                numbers = ", ".join(str(index + 1) for index in indexes)
                raise ValueError(
                    f"column {column!r} appears {len(indexes)} times in the header (columns {numbers}); "
                    "name the columns with a list in columns, and skip the header line with skip_lines"
                )
            return indexes[0]

        times = [(column, find(column, f"{name}.timestamp_column")) for column in time_columns]
        if self.columns:
            wanted = [(str(key), find(str(column), f"{name}.columns"), str(column)) for key, column in self.columns.items()]
            return wanted, times
        wanted = []
        for column in found:
            if not column or column in time_columns:
                continue
            index = find(column, f"{name}.columns")
            if any(char in column for char in _SELECTOR_CHARS):
                raise ValueError(
                    f"column {column!r} cannot be an input name as it is (':', '*', '?', and '[' select inputs); "
                    f"name it in columns, such as {{'name': {column!r}}}"
                )
            wanted.append((column, index, column))
        return wanted, times


def _last_complete_line(handle: Any, start: int, block_size: int = 4096) -> bytes | None:
    """The last non-blank line after byte ``start`` that ends with a newline."""
    handle.seek(0, os.SEEK_END)
    position = handle.tell()
    data = b""
    while position > start:
        step = min(block_size, position - start)
        position -= step
        handle.seek(position)
        data = handle.read(step) + data
        lines = data[: data.rfind(b"\n") + 1].split(b"\n")[:-1]
        if position > start:
            lines = lines[1:]  # it may have begun before position
        for line in reversed(lines):
            if line.strip():
                return line
    return None


def _cut(text: str, limit: int = 200) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


class FileOutput(Output):
    """Append each event as one JSON line. A relative path is resolved next to the plugin file.

    Rotate the file with logrotate (copytruncate) or similar. An init() override
    must set path first and then call super().init().
    """

    path: str | None = None
    include_payload: bool = False  # also write the rule's payload (values, extra) as "payload"

    def init(self) -> None:
        if not self.path:
            raise ValueError("FileOutput.path is not set")
        self._file = path_beside_plugin(self, self.path)
        self._file.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event: AlertEvent) -> dict[str, Any]:
        """The JSON object written per event; override to reshape it.

        kanary.event_record(event) is the default object, for example
        ``return {**kanary.event_record(event), "host": "daq01"}``.
        """
        record = event_record(event)
        if self.include_payload:
            record["payload"] = event.payload
        return record

    def emit(self, event: AlertEvent) -> None:
        line = json.dumps(json_ready(self.record(event)), ensure_ascii=False, default=str)
        with self._file.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
