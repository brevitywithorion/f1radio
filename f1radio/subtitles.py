# Copyright 2026 4f4d
# Licensed under the Apache License, Version 2.0

"""Plain-text subtitle interchange and offline placement on three distinct clocks."""

from __future__ import annotations

import csv
import io
import json
import re
import sys
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from html import escape, unescape
from typing import Iterable, Mapping, Optional, Union

from f1radio.clock import ReplayClock, _seconds
from f1radio.projects import Project, ProjectEntry
from f1radio.replay import RadioTimeline, _timestamp
from f1radio.transcripts import Caption, TranscriptStore, entries, read_input, write_new


def _separator(format):
    if format not in ("srt", "vtt"):
        raise ValueError("Choose srt or vtt")
    return "," if format == "srt" else "."


def _decimal(seconds):
    return Decimal(str(_seconds(seconds)))


def _ms(seconds):
    value = int((_decimal(seconds) * 1000).to_integral_value(rounding=ROUND_HALF_UP))
    if not 0 <= value < 1_000_000 * 3_600_000:  # Up to six hour digits, as in _read_stamp.
        raise ValueError("Subtitle time outside the supported range")
    return value


def _stamp(ms, separator):
    seconds, fraction = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}{separator}{fraction:03}"


def render_subtitles(cues: Iterable[Caption], format: str) -> str:
    """Render ordered, possibly overlapping captions with millisecond precision."""
    separator = _separator(format)
    blocks = []
    previous = -1
    for n, cue in enumerate(cues, 1):
        if not isinstance(cue, Caption) or cue.start < previous:
            raise ValueError("Expected captions in start-time order")
        previous = cue.start
        start, end = _ms(cue.start), _ms(cue.end)
        if end <= start:
            raise ValueError(f"Cue {n} has no duration at millisecond precision")
        times = f"{_stamp(start, separator)} --> {_stamp(end, separator)}"
        prefix = f"{n}\n" if format == "srt" else ""
        blocks.append(f"{prefix}{times}\n{escape(cue.text, quote=False)}")
    if not blocks:
        raise ValueError("No captions to export")
    header = "WEBVTT\n\n" if format == "vtt" else ""
    return header + "\n\n".join(blocks) + "\n"


def _read_stamp(value, separator):
    hours = r"([0-9]{2,6}):" if separator == "," else r"(?:([0-9]{2,6}):)?"
    match = re.fullmatch(hours + r"([0-5][0-9]):([0-5][0-9])" + re.escape(separator)
                         + r"([0-9]{3})", value)
    if not match:
        raise ValueError("Invalid subtitle timestamp")
    h, m, s, ms = map(int, match.groups("0"))
    return ((h * 3600 + m * 60 + s) * 1000 + ms) / 1000


def parse_subtitles(text: str, format: str) -> tuple[Caption, ...]:
    """Read plain SRT or WebVTT. Reject unsupported markup, settings and metadata."""
    separator = _separator(format)
    if not isinstance(text, str):
        raise ValueError("Supply UTF-8 subtitle text")
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n(?:[ \t]*\n)+", text.strip("\n"))
    if format == "vtt" and blocks.pop(0).rstrip(" \t") != "WEBVTT":
        raise ValueError("Expected WEBVTT and a blank line")
    result = []
    for n, block in enumerate(blocks, 1):
        lines = block.split("\n")
        if format == "srt":
            if not re.fullmatch(r"[0-9]+", lines.pop(0)):
                raise ValueError(f"Expected an SRT index at cue {n}")
        elif "-->" not in lines[0]:
            identifier = lines.pop(0)
            if (not identifier.isprintable() or not identifier.strip()
                    or identifier.split()[0] in ("NOTE", "STYLE", "REGION")):
                raise ValueError(f"Unsupported WebVTT block at cue {n}")
        if len(lines) < 2:
            raise ValueError(f"Incomplete subtitle cue {n}")
        times = re.fullmatch(r"(\S+)[ \t]+-->[ \t]+(\S+)", lines.pop(0))
        if not times:
            raise ValueError(f"Invalid timing line at cue {n}")
        try:
            start, end = (_read_stamp(part, separator) for part in times.groups())
        except ValueError as exc:
            raise ValueError(f"Invalid subtitle timestamp at cue {n}") from exc
        if result and start < result[-1].start:
            raise ValueError("Expected captions in start-time order")
        body = "\n".join(lines)
        if "-->" in body or "<" in body:
            raise ValueError(f"Expected plain text and a blank line between cues at cue {n}")
        # Decode only complete escapes so literal text like "&notebook" stays intact.
        body = re.sub(r"&(amp|lt|gt|quot|apos);", lambda m: unescape(m[0]), body)
        result.append(Caption(start, end, body))
    if not result:
        raise ValueError("No captions to import")
    return tuple(result)


def _bounds(entry: ProjectEntry, row: int, fallback_duration=None):
    span = entry.trim or entry.segment
    if span:
        return _decimal(span.start_seconds), _decimal(span.end_seconds)
    duration = entry.duration_seconds if entry.duration_seconds is not None else fallback_duration
    if duration is None:
        raise ValueError(f"Row {row} needs a known duration or explicit trim")
    return Decimal(0), _decimal(duration)


def _layout(rows, gap):
    """Use decimal seconds until final output to avoid rounding each individual cut."""
    gap = _decimal(gap)
    if gap < 0:
        raise ValueError("Gap cannot be negative")
    position = Decimal(0)
    for row, entry in rows:
        start, end = _bounds(entry, row)
        stop = position + (end - start)
        if float(position) >= _seconds(float(stop)):
            raise ValueError(f"Row {row} is too short at this timeline position")
        yield row, entry, start, end, position, stop
        position = stop + gap


def edit_list(project: Project, *, gap: float = 0.0) -> dict:
    """Return a portable list of half-open source and edit intervals in seconds."""
    project._validate()
    if not project.entries:
        raise ValueError("Choose a nonempty project")
    picks = []
    for row, entry, start, end, position, stop in _layout(enumerate(project.entries, 1), gap):
        picks.append(dict(row=row, clip_id=entry.clip_id, sha256=entry.sha256, driver=entry.driver,
                          source_start=float(start), source_end=float(end),
                          timeline_start=float(position), timeline_end=float(stop), note=entry.note))
    return dict(schema_version=1, kind="edit_list", title=project.title,
                gap_seconds=gap, entries=picks)


def _csv(data):
    def safe(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
            return "'" + value
        return value

    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n", quoting=csv.QUOTE_ALL)
    writer.writerow(data["entries"][0])
    for pick in data["entries"]:
        writer.writerow([safe(value) for value in pick.values()])
    return stream.getvalue()


def _placement(rows, anchors, published_origin):
    if published_origin is not None:
        if anchors is not None:
            raise ValueError("Choose anchors or publication estimates, not both")
        replay = ReplayClock(published_origin)
        positions = {}
        for row, entry in rows:
            if entry.timing_basis != "published" or entry.segment:
                raise ValueError(f"Row {row} needs a playback anchor instead of a publication estimate")
            start = _decimal(entry.trim.start_seconds) if entry.trim else 0
            positions[row] = _decimal(replay.elapsed(_timestamp(entry.date))) + start
    else:
        if (not isinstance(anchors, Mapping) or any(type(n) is not int for n in anchors)
                or set(anchors) != {row for row, _ in rows}):
            raise ValueError("Supply --anchor ROW=SECONDS for each selected replay row "
                             "or opt in with --estimate-published UTC")
        positions = {row: _decimal(value) for row, value in anchors.items()}
    if any(position < 0 for position in positions.values()):
        raise ValueError("A selected row starts before replay zero. Adjust the origin or trim")
    return positions


def subtitle_cues(source: Union[Project, RadioTimeline], store: TranscriptStore, *, clock: str,
                  row: Optional[int] = None, gap: float = 0.0, reviewed_only: bool = False,
                  anchors: Optional[Mapping[int, float]] = None,
                  published_origin: Optional[datetime] = None) -> tuple[Caption, ...]:
    """Place locally stored captions. Each replay anchor refers to the selected in-point."""
    if clock not in ("clip", "project", "replay"):
        raise ValueError("Choose clip, project or replay")
    if clock == "project" and (not isinstance(source, Project) or row is not None):
        raise ValueError("Project time needs a whole project without --row")
    if clock != "project" and gap != 0:
        raise ValueError("--gap requires project time")
    if clock != "replay" and (anchors is not None or published_origin is not None):
        raise ValueError("Only replay time accepts playback anchors or estimates")
    picks = source.entries if isinstance(source, Project) else entries(source)
    rows = list(enumerate(picks, 1))
    if row is not None:
        if type(row) is not int or not 1 <= row <= len(rows):
            raise ValueError("Choose an existing --row starting at 1")
        rows = [rows[row - 1]]
    if not rows or (clock == "clip" and len(rows) != 1):
        raise ValueError("Choose one --row for clip time or a nonempty selection")
    if clock == "project":
        # The same edit must be reproducible from the project alone.
        placements = {n: position for n, _, _, _, position, _ in _layout(rows, gap)}
    elif clock == "replay":
        placements = _placement(rows, anchors, published_origin)
    else:
        placements = {rows[0][0]: Decimal(0)}
    records = store.all()
    result = []
    for number, pick in rows:
        transcript = store.for_entry(pick, records=records)
        if transcript is None:
            raise ValueError(f"Row {number} needs a matching transcript covering the selection")
        if reviewed_only and not transcript.reviewed:
            continue
        start, end = _bounds(pick, number, transcript.entry.duration_seconds)
        position = placements[number]
        label = ""
        if clock == "replay":
            estimate = " estimated" if published_origin is not None else ""
            label = f"[{pick.driver}{estimate}] "
        origin = _decimal(transcript.start)
        for cue in transcript.cues:
            left = max(start, origin + _decimal(cue.start))
            right = min(end, origin + _decimal(cue.end))
            # Imported float trims can cross an adjacent cue by a few ULPs.
            if right - left > Decimal("1e-8"):
                result.append(Caption(float(position + (left - start)),
                                      float(position + (right - start)), label + cue.text))
    if not result:
        raise ValueError("No captions match this selection and review filter")
    return tuple(sorted(result, key=lambda cue: cue.start))


def _anchors(values):
    if not values:
        return None
    result = {}
    for value in values:
        try:
            row, time = value.split("=")
            number, seconds = int(row), float(time)
        except ValueError as error:
            raise ValueError("Use --anchor ROW=SECONDS") from error
        if number in result:
            raise ValueError(f"Duplicate anchor for row {number}")
        result[number] = seconds
    return result


def _run(args):
    from f1radio.cli import _text

    source = read_input(args.file)
    if args.format in ("json", "csv"):
        if not isinstance(source, Project):
            raise ValueError("An edit list needs a project")
        report = edit_list(source, gap=args.gap)
        text = (_csv(report) if args.format == "csv" else
                json.dumps(report, allow_nan=False, ensure_ascii=False, indent=2) + "\n")
    else:
        origin = _timestamp(args.estimate_published) if args.estimate_published is not None else None
        cues = subtitle_cues(source, TranscriptStore(args.library), clock=args.clock,
                             row=args.row, gap=args.gap, reviewed_only=args.reviewed_only,
                             anchors=_anchors(args.anchor), published_origin=origin)
        text = render_subtitles(cues, args.format)
        report = dict(clock=args.clock, format=args.format, cues=len(cues), estimated=origin is not None)
        if origin is not None:
            print("Warning: estimated replay times use publication as audio start. "
                  "Speech may be out of sync.", file=sys.stderr)
    write_new(args.output, text)
    print(json.dumps(report, allow_nan=False) if args.json else f"Saved {_text(args.output)}")


def register_commands(subparsers):
    def command(name, description, formats):
        parser = subparsers.add_parser(name, help=description)
        parser.add_argument("file", help="Local JSON file")
        parser.add_argument("-o", "--output", required=True, help="New output file")
        parser.add_argument("--format", choices=formats, required=True)
        parser.add_argument("--gap", type=float, default=0.0, help="Seconds between project picks")
        parser.add_argument("--json", action="store_true", help="Print machine-readable results")
        parser.set_defaults(func=_run)
        return parser

    command("edit-list", "Export project source and edit times", ("json", "csv"))
    parser = command("subtitles", "Export stored captions offline", ("srt", "vtt"))
    parser.add_argument("--clock", required=True, choices=("clip", "project", "replay"))
    parser.add_argument("--row", type=int, help="Select one clip or replay row, starting at 1")
    parser.add_argument("--library", help="Local transcript directory")
    parser.add_argument("--reviewed-only", action="store_true", help="Keep draft picks silent")
    timing = parser.add_mutually_exclusive_group()
    timing.add_argument("--anchor", action="append", metavar="ROW=SECONDS",
                        help="Replay time at the selected in-point, repeat for every row")
    timing.add_argument("--estimate-published", metavar="UTC",
                        help="Estimate replay times from publication dates and an ISO replay origin")
