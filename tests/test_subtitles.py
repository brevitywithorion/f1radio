# Copyright 2026 4f4d
# Licensed under the Apache License, Version 2.0

"""Interchange, offline placement and edit lists with synthetic local transcripts."""

from __future__ import annotations

import csv
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from f1radio.cli import main
from f1radio.projects import Project, ProjectEntry
from f1radio.recording import Segment
from f1radio.replay import RadioTimeline
from f1radio.subtitles import edit_list, parse_subtitles, render_subtitles, subtitle_cues
from f1radio.transcripts import Caption, Transcript, TranscriptStore

ORIGIN = datetime(2026, 3, 29, 5, 14, tzinfo=timezone.utc)
A = ProjectEntry("f1r1_" + "a" * 64, 2026, "Test", "Race", None, None, "AAA", 1,
                 "2026-03-29T06:14:02.079+01:00", "published", "", (), False,
                 None, None, "1" * 64, 10.0)
B = replace(A, clip_id="f1r1_" + "b" * 64, driver="BBB", driver_number=2,
            sha256="2" * 64, segment=Segment(4, 9))


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("socket.socket.connect", lambda *args: pytest.fail("unexpected network"))
    library = TranscriptStore("library")
    library.save(Transcript(A, 0, 10, (Caption(1, 4, "draft"),),
                            revision=(Caption(1, 2, "one"), Caption(2.25, 4, "two"))))
    library.save(Transcript(B, 5, 8, (Caption(0.25, 2, "three"),)))
    return library


@pytest.mark.parametrize("fmt", ["srt", "vtt"])
def test_round_trip_unicode_multiline_and_overlap(fmt):
    cues = (Caption(0, 1.123, "<box> & -->\nTyres? 🏎"),
            Caption(0, 0.001, "&amp;"), Caption(360001.1, 360001.2, "ok"))
    text = render_subtitles(cues, fmt)
    assert text.startswith("WEBVTT\n\n" if fmt == "vtt" else "1\n")
    assert "&lt;box&gt; &amp; --&gt;" in text and "100:00:01" in text
    assert parse_subtitles("\ufeff" + text.replace("\n", "\r\n"), fmt) == cues
    assert render_subtitles(parse_subtitles(text, fmt), fmt) == text


def test_milliseconds_and_webvtt_short_form():
    text = render_subtitles([Caption(59.9995, 60.001, "ok")], "srt")
    assert "00:01:00,000 --> 00:01:00,001" in text
    assert parse_subtitles("WEBVTT\n\nturn 2\n01:00.000 --> 01:00.001\n&notebook", "vtt") == (
        Caption(60, 60.001, "&notebook"),)
    with pytest.raises(ValueError, match="millisecond"):
        render_subtitles([Caption(0, 0.0001, "too short")], "srt")
    with pytest.raises(ValueError, match="order"):
        render_subtitles([Caption(2, 3, "late"), Caption(0, 1, "early")], "vtt")
    with pytest.raises(ValueError):
        render_subtitles([], "vtt")


@pytest.mark.parametrize("text,fmt", [
    ("", "srt"), ("WEBVTT\n\n", "vtt"), ("WEBVTT\n00:00.000 --> 00:01.000\nA", "vtt"),
    ("1\n00:00:00,000 --> 00:00:01,000\nA", "txt"),
    ("1\n00:00:00.000 --> 00:00:01.000\nA", "srt"),
    ("1\n00:01:60,000 --> 00:02:01,000\nA", "srt"),
    ("1\n00:01:01,000 --> 00:01:01,000\nA", "srt"),
    ("1\n00:01:01,000 --> 00:01:00,000\nA", "srt"),
    ("1\n00:00:00,000 --> 00:00:01,000", "srt"),
    ("1\n00:00:00,000 --> 00:00:01,000\nA\n2\n00:00:02,000 --> 00:00:03,000\nB", "srt"),
    ("WEBVTT\n\n00:00.000 --> 00:01.000 align:left\nA", "vtt"),
    ("WEBVTT\n\nNOTE\n00:00.000 --> 00:01.000\nA", "vtt"),
    ("WEBVTT\n\n00:00.000 --> 00:01.000\n<i>A</i>", "vtt"),
    ("WEBVTT\n\n00:02.000 --> 00:03.000\nA\n\n00:00.000 --> 00:01.000\nB", "vtt"),
    ("WEBVTT\n\n00:00.000 --> 00:01.000\nA\x00", "vtt"),
])
def test_reject_bad_imports(text, fmt):
    with pytest.raises(ValueError):
        parse_subtitles(text, fmt)


def test_repeated_trims_transcript_offset_and_review_filter(store):
    project = Project("Test", [replace(A, trim=Segment(1.5, 3)),
                               replace(B, trim=Segment(5.5, 7.5)),
                               replace(A, trim=Segment(2, 5))])
    expected = (Caption(0, 0.5, "one"), Caption(0.75, 1.5, "two"),
                Caption(1.6, 3.1, "three"), Caption(3.95, 5.7, "two"))
    assert subtitle_cues(project, store, clock="project", gap=0.1) == expected
    assert subtitle_cues(project, store, clock="project", gap=0.1, reviewed_only=True) == (
        expected[0], expected[1], expected[3])
    assert subtitle_cues(project, store, clock="clip", row=2) == (Caption(0, 1.5, "three"),)
    with pytest.raises(ValueError, match="review"):
        subtitle_cues(project, store, clock="clip", row=2, reviewed_only=True)
    with pytest.raises(ValueError, match="matching transcript"):
        subtitle_cues(Project(entries=[B]), store, clock="clip")  # A partial draft cannot cover 4–9.


def test_one_library_snapshot_and_no_rounding_per_cut(store, monkeypatch):
    project = Project(entries=[replace(A, trim=Segment(1, 1.1004))] * 11)
    snapshot = Mock(wraps=store.all)
    monkeypatch.setattr(store, "all", snapshot)
    cues = subtitle_cues(project, store, clock="project", gap=0.0001)
    snapshot.assert_called_once_with()
    assert cues[-1].start == edit_list(project, gap=0.0001)["entries"][-1]["timeline_start"] == 1.005
    assert parse_subtitles(render_subtitles(cues, "srt"), "srt")[-1] == Caption(1.005, 1.105, "one")


def test_replay_ties_overlaps_anchor_at_in_point_and_estimates(store):
    project = Project(entries=[replace(A, trim=Segment(1.5, 3)), replace(B, trim=Segment(5.25, 6))])
    cues = subtitle_cues(project, store, clock="replay", anchors={1: 3.5, 2: 3.5})
    assert cues == (Caption(3.5, 4, "[AAA] one"), Caption(3.5, 4.25, "[BBB] three"),
                    Caption(4.25, 5, "[AAA] two"))
    assert subtitle_cues(project, store, clock="replay", row=1, published_origin=ORIGIN)[0] == (
        Caption(3.579, 4.079, "[AAA estimated] one"))
    with pytest.raises(ValueError, match="anchor"):
        subtitle_cues(project, store, clock="replay", published_origin=ORIGIN)


def test_portable_timeline_uses_unique_library_duration_without_playback(store):
    row = dict(clip_id=A.clip_id, date=A.date, driver=A.driver,
               driver_number=A.driver_number, timing="published")
    Path("race.json").write_text(json.dumps(dict(year=A.year, race=A.race,
                                               session_type=A.session_type, clips=[row])))
    timeline = RadioTimeline.from_file("race.json")
    assert not timeline.clips[0].playback_source()
    assert subtitle_cues(timeline, store, clock="clip")[0] == Caption(1, 2, "one")
    assert subtitle_cues(timeline, store, clock="replay", anchors={1: 2})[0].start == 3
    with pytest.raises(ValueError, match="project"):
        subtitle_cues(timeline, store, clock="project")
    store.save(Transcript(replace(A, sha256="3" * 64), 0, 10, (Caption(0, 1, "another"),)))
    with pytest.raises(ValueError):
        subtitle_cues(timeline, store, clock="clip")


@pytest.mark.parametrize("options", [
    dict(clock="clip"), dict(clock="other"), dict(clock="clip", row=0),
    dict(clock="clip", row=3), dict(clock="project", row=1), dict(clock="project", gap=-1),
    dict(clock="project", gap=float("nan")), dict(clock="clip", row=1, gap=1),
    dict(clock="project", anchors={1: 1}), dict(clock="clip", row=1, published_origin=ORIGIN),
    dict(clock="replay"), dict(clock="replay", anchors={1: 0}),
    dict(clock="replay", anchors={1: -1, 2: 0}), dict(clock="replay", anchors={1: 1, 2: float("inf")}),
    dict(clock="replay", anchors={1: 1, 2: 2}, published_origin=ORIGIN),
    dict(clock="replay", published_origin=ORIGIN.replace(tzinfo=None)),
])
def test_invalid_clock_combinations(store, options):
    with pytest.raises(ValueError):
        subtitle_cues(Project(entries=[A, A]), store, **options)


def test_missing_audio_and_unknown_duration_do_not_collapse_the_edit(store):
    unknown = replace(A, clip_id="f1r1_" + "c" * 64, sha256=None, duration_seconds=None)
    project = Project(entries=[unknown, A])
    with pytest.raises(ValueError, match="duration"):
        edit_list(project)
    with pytest.raises(ValueError, match="duration"):
        subtitle_cues(project, store, clock="project", reviewed_only=True)
    project.entries[0] = replace(unknown, trim=Segment(1, 3))
    assert edit_list(project)["entries"][1]["timeline_start"] == 2
    with pytest.raises(ValueError, match="matching transcript"):
        subtitle_cues(project, store, clock="project")
    project.entries[0] = replace(A, sha256="9" * 64)
    with pytest.raises(ValueError, match="matching transcript"):
        subtitle_cues(project, store, clock="project")


def test_cli_exports_and_no_overwrite(store, capsys):
    Project(entries=[A, A]).save("cuts.json")
    base = ["subtitles", "cuts.json", "--library", "library", "--clock", "replay",
            "--format", "vtt", "--json", "-o", "cuts.vtt"]
    for args in ([], ["--anchor", "1=0", "--anchor", "1=2"], ["--anchor", "invalid"]):
        with pytest.raises(SystemExit):
            main(base + args)
        assert not Path("cuts.vtt").exists()
    capsys.readouterr()
    main(base + ["--estimate-published", ORIGIN.isoformat()])
    output = capsys.readouterr()
    assert "Warning" in output.err
    assert json.loads(output.out) == dict(clock="replay", cues=4, format="vtt", estimated=True)
    saved = Path("cuts.vtt").read_text(encoding="utf-8")
    assert parse_subtitles(saved, "vtt")[0] == Caption(3.079, 4.079, "[AAA estimated] one")
    args = ["--anchor", "1=3.4", "--anchor", "2=1"]
    with pytest.raises(SystemExit):
        main(base + args)
    assert Path("cuts.vtt").read_text(encoding="utf-8") == saved
    main(base[:-1] + ["new.vtt"] + args)
    assert parse_subtitles(Path("new.vtt").read_text(encoding="utf-8"), "vtt")[0].start == 2


def test_cli_edit_list_matches_subtitles_and_neutralizes_csv(store, capsys):
    project = Project("Demo", [replace(A, trim=Segment(1, 2), note='  =SUM(1,2)'),
                               replace(A, note='quote "and" comma,')])
    project.save("project.json")
    base = ["edit-list", "project.json", "--gap", "0.5", "--json", "--format"]
    main(base + ["json", "-o", "cuts.json"])
    data = json.loads(capsys.readouterr().out)
    assert data == json.loads(Path("cuts.json").read_text()) == edit_list(project, gap=0.5)
    assert data["entries"][1] == dict(row=2, clip_id=A.clip_id, driver="AAA", sha256=A.sha256,
                                      source_start=0, source_end=10, timeline_start=1.5,
                                      timeline_end=11.5, note='quote "and" comma,')
    main(base + ["csv", "-o", "cuts.csv"])
    with open("cuts.csv", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [r["note"] for r in rows] == ["'  =SUM(1,2)", 'quote "and" comma,']
    main(["subtitles", "project.json", "--library", "library", "--clock", "project",
          "--gap", "0.5", "--format", "srt", "-o", "cuts.srt"])
    srt = parse_subtitles(Path("cuts.srt").read_text(), "srt")
    assert srt[1].start == data["entries"][1]["timeline_start"] + 1


@pytest.mark.parametrize("fmt,timing", [
    ("srt", "00:00:60,000 --> 00:01:01,000"),
    ("srt", "00:00:02,000 --> 00:01:60,000"),
    ("vtt", "00:02.000 --> 00:60.000"),
    ("vtt", "bad --> 00:03.000"),
])
def test_invalid_timestamp_names_cue_without_caption(fmt, timing):
    caption = "Fictional purple lantern caption 🏎"
    if fmt == "srt":
        text = f"1\n00:00:00,000 --> 00:00:01,000\nFirst\n\n9\n{timing}\n{caption}\n"
    else:
        text = f"WEBVTT\n\n00:00.000 --> 00:01.000\nFirst\n\nsecond\n{timing}\n{caption}\n"
    with pytest.raises(ValueError) as error:
        parse_subtitles(text, fmt)
    message = str(error.value)
    assert "timestamp" in message and "cue 2" in message
    assert caption not in message
