"""Accept only bounded, canonical ScopeProof workbooks. Never extract supplied members."""

from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from scopeproof_core.verification.sheet_pack import sheet_plan
from tests.verification.test_sheet_pack import saved_pair


def workbook(store):
    states = saved_pair(store)
    sources = {s.review.review_id: s for s in states}
    plan = sheet_plan(sources, "QA", [(key, "AC-01") for key in sources])
    return sources, plan, plan.archive(plan.preview_sha256)


def test_archive_checks_whole_packet_and_exact_filename_body_identity(tmp_path):
    from scopeproof_core.storage.json_store import JsonReviewStore
    from scopeproof_core.verification.worksheet_archive import (
        MAX_WORKBOOK_BYTES,
        WorksheetArchive,
        returned_files,
    )

    sources, plan, raw = workbook(JsonReviewStore(tmp_path))
    opened = WorksheetArchive.read(raw)
    assert [s.context.review_id for s in opened.sheets] == list(sources)
    assert opened.sheets == tuple(row.sheet for row in plan.sheets)
    with pytest.raises(ValueError):
        returned_files((raw,))
    returned = opened.return_zip()
    assert returned_files((returned,)) == tuple(s.export().encode() for s in opened.sheets)
    with pytest.raises(ValueError):
        returned_files((returned, opened.sheets[0].export().encode()))
    changed = bytearray(raw)
    changed[raw.index(b"AC-01") + 4] = ord("2")
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(plan.sheets[0].filename, opened.sheets[0].export())
    for bad in (
        raw[:-1], raw + b"!", bytes(changed), b"stub" + raw, buffer.getvalue(),
        raw.replace(b"checks-01", b"../bad-01"), b"X" * (MAX_WORKBOOK_BYTES + 1),
    ):
        with pytest.raises(ValueError):
            WorksheetArchive.read(bad)
    a, b = opened.sheets
    for replacement in (a, b.model_copy(update={
        "context": b.context.model_copy(update={"reviewer_sha256": "0" * 64}),
    })):
        with pytest.raises(ValueError):
            WorksheetArchive(sheets=(a, replacement))
