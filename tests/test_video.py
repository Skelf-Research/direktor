"""Tests for video creation helpers."""

from pathlib import Path

from direktor.core.video import _build_drawtext_filter, _escape_filter_path


def test_escape_filter_path_windows_font_path() -> None:
    """A Windows font path survives both FFmpeg parsing levels."""
    font_path = Path(r"C:\fonts\mexcellent_3d.ttf")

    assert _escape_filter_path(font_path) == r"C\\:\\\\fonts\\\\mexcellent_3d.ttf"


def test_build_drawtext_filter_special_characters(tmp_path: Path) -> None:
    """Keywords with filtergraph characters go through textfile= verbatim."""
    keywords = [
        ("AI: the basics", 0.0, 5.0),
        ("Hello, world", 5.0, 10.0),
        ("100%", 10.0, 15.0),
        ("it's", 15.0, 20.0),
    ]
    font_path = Path(r"C:\fonts\mexcellent_3d.ttf")

    filter_string, text_files = _build_drawtext_filter(
        keywords, font_path, tmp_path
    )

    expected = ",".join(
        "drawtext=fontfile="
        + r"C\\:\\\\fonts\\\\mexcellent_3d.ttf"
        + ":fontsize=24:fontcolor=white:"
        + "box=1:boxcolor=black@0.5:boxborderw=5:x=(w-tw)/2:y=h-th-20:"
        + f"expansion=none:textfile={tmp_path}/drawtext_keyword_{index}.txt:"
        + f"enable='between(t,{start},{end})'"
        for index, (_, start, end) in enumerate(keywords)
    )
    assert filter_string == expected
    assert [path.read_text(encoding="utf-8") for path in text_files] == [
        keyword for keyword, _, _ in keywords
    ]


def test_build_drawtext_filter_no_keywords(tmp_path: Path) -> None:
    """No keywords means no filter and no text files."""
    filter_string, text_files = _build_drawtext_filter(
        [], Path("font.ttf"), tmp_path
    )

    assert filter_string == ""
    assert text_files == []
