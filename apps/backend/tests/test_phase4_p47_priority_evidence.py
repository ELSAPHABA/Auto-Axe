"""No silent omissions in the P4.7 crosswalk of approved Workflow §9 features."""

import re
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = ROOT / "docs/function/trading-workflow.md"
CROSSWALK = ROOT / "docs/development/PHASE_04_P47_PRIORITY_EVIDENCE.md"
SPEC_HEADING = "## 9. 전체 상세 기능 및 구현 우선순위"
CROSSWALK_HEADING = "## 승인 기능 우선순위 14개 대조"
SPEC_COLUMNS = ("우선순위", "기능", "이유")
CROSSWALK_COLUMNS = (
    "표 ID",
    "우선순위",
    "승인 기능(§9 원문)",
    "상태",
    "근거/확인된 범위",
    "남은 검증",
    "다음 증거",
)
APPROVED_COUNTS = {"P0": 5, "P1": 5, "P2": 4}
NONE_RECORDED = "해당 범위의 검증 근거 없음."
PLACEHOLDERS = {"todo", "tbd", "n/a", "none", "없음", "미정", "미확인", "미검증"}
REF_LINK = re.compile(r"\[([^\[\]]+)\]\[([^\[\]]+)\]")
REF_DEFINITION = re.compile(r"^\[([^\[\]]+)\]:[ \t]+(\S+)", re.MULTILINE)


def _table(text: str, heading: str, columns: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """Require one simple literal pipe grid in the named heading, not general Markdown."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line == heading]
    assert len(starts) == 1, f"expected one heading: {heading}"
    first = starts[0] + 1
    end = next(
        (i for i in range(first, len(lines)) if lines[i].lstrip().startswith(("## ", "# "))),
        len(lines),
    )
    candidate_lines = [i for i in range(first, end) if "|" in lines[i]]
    assert len(candidate_lines) >= 3, f"required header and rows absent: {heading}"
    assert not any(line.strip() for line in lines[first : candidate_lines[0]]), (
        f"grid must begin directly after its heading: {heading}"
    )
    assert candidate_lines == list(range(candidate_lines[0], candidate_lines[-1] + 1)), (
        f"multiple or interrupted grids under: {heading}"
    )

    rows = []
    for i in candidate_lines:
        line = lines[i].rstrip()
        assert line.startswith("|") and line.endswith("|"), f"non-grid row on line {i + 1}"
        cells = tuple(cell.strip() for cell in line[1:-1].split("|"))
        assert len(cells) == len(columns) and all(cells), f"malformed row on line {i + 1}"
        rows.append(cells)
    assert rows[0] == columns, f"wrong columns under: {heading}"
    assert all(re.fullmatch(r":?-{3,}:?", cell) for cell in rows[1]), (
        f"missing separator: {heading}"
    )
    return tuple(rows[2:])


def _expected_rows(spec: str) -> tuple[tuple[str, str, str], ...]:
    normative = _table(spec, SPEC_HEADING, SPEC_COLUMNS)
    priorities = Counter(priority for priority, _, _ in normative)
    assert priorities == APPROVED_COUNTS, f"approved §9 inventory changed: {priorities}"
    assert len({label for _, label, _ in normative}) == len(normative), "duplicate §9 literal label"
    ordinal: Counter[str] = Counter()
    expected = []
    for priority, label, _ in normative:
        ordinal[priority] += 1
        expected.append((f"{priority}-{ordinal[priority]:02d}", priority, label))
    return tuple(expected)


def _substantive(value: str) -> bool:
    normalized = value.strip(" \t*~\x60.,;:!?。…").casefold()
    return normalized not in PLACEHOLDERS and any(char.isalnum() for char in normalized)


def _check_reference(ref: str, definitions: dict[str, list[str]]) -> None:
    links = definitions.get(ref.casefold(), [])
    assert len(links) == 1, f"evidence reference is missing or ambiguous: {ref}"
    target = urlsplit(links[0])
    relative = Path(unquote(target.path))
    assert target.path and not (target.scheme or target.netloc or target.query), (
        f"evidence must point to a local file: {ref}"
    )
    assert not relative.is_absolute(), f"evidence link must be relative: {ref}"
    path = (CROSSWALK.parent / relative).resolve()
    assert path != CROSSWALK and path.is_relative_to(ROOT) and path.is_file(), (
        f"evidence file is missing, circular or outside the repo: {ref}"
    )


def _check_crosswalk(spec: str, crosswalk: str) -> None:
    approved = _expected_rows(spec)
    listed = _table(crosswalk, CROSSWALK_HEADING, CROSSWALK_COLUMNS)
    assert len(listed) == len({row[0] for row in listed}), "duplicate priority crosswalk ID"
    assert tuple(row[:3] for row in listed) == approved, (
        "crosswalk must match every approved §9 ID, priority and literal label in order"
    )
    definitions: dict[str, list[str]] = {}
    for ref, target in REF_DEFINITION.findall(crosswalk):
        definitions.setdefault(ref.casefold(), []).append(target)
    for row_id, _, _, status, evidence, gap, next_evidence in listed:
        assert status in {"PARTIAL", "OPEN"}, f"{row_id} claims an unsupported status"
        assert _substantive(gap) and _substantive(next_evidence), (
            f"{row_id} needs a non-placeholder verification gap and next evidence"
        )
        links = REF_LINK.findall(evidence)
        if status == "OPEN":
            assert NONE_RECORDED in evidence, f"{row_id} must explicitly record absent evidence"
        else:
            assert links and NONE_RECORDED not in evidence, (
                f"{row_id} needs bounded linked evidence"
            )
        for label, ref in links:
            assert _substantive(label), f"{row_id} has a placeholder evidence label"
            _check_reference(ref, definitions)


@pytest.fixture(scope="module")
def priority_documents() -> tuple[str, str]:
    return SPEC.read_text(encoding="utf-8"), CROSSWALK.read_text(encoding="utf-8")


def test_crosswalk_maps_all_14_literal_priorities_once_with_evidence_or_explicit_gap(
    priority_documents: tuple[str, str],
) -> None:
    _check_crosswalk(*priority_documents)


def _mutate_first_row(markdown: str, change: str) -> str:
    rows = markdown.splitlines()
    i = next(i for i, line in enumerate(rows) if line.startswith("| P0-01 |"))
    row = rows[i]
    values = [part.strip() for part in row[1:-1].split("|")]
    if change == "drop":
        del rows[i]
    elif change == "duplicate":
        rows.insert(i, row)
    elif change == "extra":
        rows.insert(i, row.replace("| P0-01 |", "| P0-99 |", 1))
    elif change == "not-grid":
        rows[i] = row[1:]
    elif change == "fenced":
        end = next(j for j in range(i, len(rows)) if not rows[j].strip())
        rows.insert(end, "\x60" * 3)
        rows.insert(rows.index(CROSSWALK_HEADING) + 1, "\x60" * 3 + "md")
    else:
        unresolved = "[only evidence][test-only-unresolved-ref]"
        edits = {
            "wrong-priority": {1: "P1"},
            "wrong-title": {2: values[2] + " (summary)"},
            "unsupported-status": {3: "VERIFIED"},
            "unacknowledged-open": {3: "OPEN", 4: unresolved},
            "unsupported-partial": {3: "PARTIAL", 4: NONE_RECORDED},
            "dangling-link": {3: "PARTIAL", 4: unresolved},
            "empty-gap": {5: ""},
            "placeholder-next": {6: "TBD."},
        }[change]
        rows[i] = "| " + " | ".join(edits.get(j, part) for j, part in enumerate(values)) + " |"
    return "\n".join(rows)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("drop", "match every approved"),
        ("duplicate", "duplicate priority"),
        ("extra", "match every approved"),
        ("wrong-priority", "match every approved"),
        ("wrong-title", "match every approved"),
        ("not-grid", "non-grid row"),
        ("fenced", "begin directly after its heading"),
        ("unsupported-status", "unsupported status"),
        ("unacknowledged-open", "explicitly record absent evidence"),
        ("unsupported-partial", "bounded linked evidence"),
        ("dangling-link", "missing or ambiguous"),
        ("empty-gap", "malformed row"),
        ("placeholder-next", "verification gap and next evidence"),
    ],
)
def test_priority_crosswalk_fails_closed_on_an_edited_grid(
    priority_documents: tuple[str, str], change: str, error: str
) -> None:
    spec, crosswalk = priority_documents
    with pytest.raises(AssertionError, match=error):
        _check_crosswalk(spec, _mutate_first_row(crosswalk, change))


def test_approval_inventory_change_requires_explicit_review(priority_documents: tuple[str, str]):
    spec, crosswalk = priority_documents
    lines = spec.splitlines()
    first = lines.index(SPEC_HEADING)
    i = next(i for i in range(first, len(lines)) if lines[i].startswith("| P0 |"))
    lines[i] = lines[i].replace("| P0 |", "| P1 |", 1)
    with pytest.raises(AssertionError, match="approved §9 inventory changed"):
        _check_crosswalk("\n".join(lines), crosswalk)
