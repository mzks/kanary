# kanary-template: csv
# kind: source
# level: basic
# summary: Read the newest line of a CSV file, such as a data logger writes (CSVSource).
# summary-ja: data logger などが書く CSV file の最新の行を読む (CSVSource)。
import kanary


@kanary.source(source_id="template.csv", interval=1 * kanary.minute)
class TemplateCsv(kanary.CSVSource):
    description = "TODO: describe the logger and what its columns are."

    # One file, or a glob pattern: the newest matching file (relative paths are next to
    # this plugin file). Only its last complete line is read; a line without its newline
    # is still being written and waits for the next poll.
    path = "/data/logger/*.csv"  # TODO

    # Lines before the table, such as the logger's model and serial number.
    skip_lines = 0
    # "," (default), "\t", ";", or " " for columns lined up with spaces.
    delimiter = ","
    # The text encoding; "cp932" for Shift_JIS from a Japanese logger.
    encoding = "utf-8"

    # The line after skip_lines is the header. Input name -> column name; leave it empty
    # to read every column under its own name.
    columns = {
        "room_a": "CH1",  # TODO
        "room_b": "CH2",
    }
    # A file without a header line: name its columns in order, None skips one, and every
    # line after skip_lines is data:
    #   columns = ["date", "time", None, "room_a", "room_b"]

    # The column with the time, or several joined with a space in this order (a date
    # column and a time column). None takes the file's modification time.
    timestamp_column = ["Date", "Time"]  # TODO
    # Read as ISO 8601 ("2026-11-24T10:00:00", "/" in the date is fine), or a number as
    # unix time. Any other form needs its strptime format, e.g. "24.11.2026 10:00":
    # timestamp_format = "%d.%m.%Y %H:%M"
    # A time without a time zone is this host's local time; a logger clock on another
    # zone ("UTC", "Asia/Tokyo", "+09:00"):
    # timestamp_timezone = "UTC"

    # Numbers become floats ("ON" / "OFF" become 1 / 0), an empty field has no value,
    # and other text, such as a status column, stays text for an ExpectedValueRule.
