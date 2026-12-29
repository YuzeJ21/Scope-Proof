"""Offline observation capture. No review store, network client, gate or model call."""

from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from threading import Event
from typing import TypeVar
from uuid import uuid4

import streamlit as st

from apps.web.deferred_exports import _leased_download
from apps.web.report_candidates import render_scan
from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES
from scopeproof_core.reviews.ci_continuation import MAX_CI_CONTINUATION_BYTES
from scopeproof_core.reviews.ci_shared_sources import SharedCISource
from scopeproof_core.schemas.models import ReviewBundle
from scopeproof_core.verification.ci_files import check_upload_sizes
from scopeproof_core.verification.handoff_returns import shared_references
from scopeproof_core.verification.junit_pack import (
    MAX_PACK_RECEIPT_BYTES,
    JUnitPack,
    PreparedMember,
    ReceivedPack,
    check_report_sizes,
    inspect_received_pack,
    pack_junit_reports,
    restore_junit_pack,
)
from scopeproof_core.verification.report_candidates import ReportArchive
from scopeproof_core.verification.session import (
    CaseNote,
    ObservationDraft,
    VerificationSheet,
    read_sheet,
    session_context,
)
from scopeproof_core.verification.worksheet_archive import MAX_WORKBOOK_BYTES, WorksheetArchive
from scopeproof_core.verification.worksheet_ci import (
    RerunChoice,
    RerunChoicesRequired,
    WorkbookCI,
    WorkbookInputs,
    WorkbookReruns,
    WorksheetRerun,
    compare_workbook_reruns,
    compare_worksheet_rerun,
    inspect_worksheet_ci,
    reveal_rerun_tests,
    scan_workbook,
    scan_worksheet,
    workbook_inputs,
)
from scopeproof_core.verification.worksheet_retests import plan_retests


@dataclass
class _Editor:
    sheet: VerificationSheet
    index: int
    key: str = field(default_factory=lambda: uuid4().hex)
    ci_key: str = field(default_factory=lambda: uuid4().hex)
    prepared: bool = False
    reviewing: bool = False
    editable: tuple[int, ...] = ()
    workbook: WorksheetArchive | None = field(default=None, repr=False)
    position: int = 0
    case_entry: tuple[int, int, bool] | None = None
    focus_case: tuple[int, int] | None = None
    edit_number: int = 0

    def updated_archive(self) -> WorksheetArchive:
        if (
            self.workbook is None
            or self.workbook.sheets[self.position].context != self.sheet.context
        ):
            raise ValueError("Reopen the original worksheet ZIP.")
        sheets = list(self.workbook.sheets)
        sheets[self.position] = self.sheet
        return WorksheetArchive(sheets=tuple(sheets))

    def matches(self, bundle: ReviewBundle | None, reviewer: str) -> bool:
        if not bundle:
            return False
        try:
            return session_context(bundle, reviewer) == self.sheet.context
        except ValueError:
            return False


def start_capture(sheet: VerificationSheet, *, resume_at: str | None = None) -> None:
    if "observation_editor" in st.session_state:
        return
    unfinished = tuple(i for i, row in enumerate(sheet.checks) if row.observation.missing())
    index = unfinished[0] if unfinished else 0
    if resume_at is not None:
        index = next((i for i in unfinished if sheet.checks[i].criterion_id == resume_at), -1)
        if index < 0:
            return
    st.session_state["observation_editor"] = _Editor(
        sheet, index, editable=unfinished if resume_at is not None else (),
    )
    st.session_state.pop("opening_verification_file", None)
    st.rerun()


def prepared_observations(bundle: ReviewBundle, reviewer: str) -> bytes | None:
    editor = st.session_state.get("observation_editor")
    if editor and editor.prepared and editor.reviewing and editor.matches(bundle, reviewer):
        return editor.sheet.export().encode()
    return None


def _open_worksheet(
    book: WorksheetArchive, position: int, *, index: int | None = None, ci_key: str | None = None,
    focus_case: tuple[int, int] | None = None,
) -> None:
    sheet = book.sheets[position]
    if index is None:
        index = next((i for i, c in enumerate(sheet.checks) if c.observation.missing()), 0)
    # Keep workbook-level pickers. Never transfer fields or a single-sheet candidate ZIP.
    st.session_state["observation_editor"] = _Editor(
        sheet, index, workbook=book, position=position, ci_key=ci_key or uuid4().hex,
        focus_case=focus_case,
    )
    st.session_state.pop("opening_verification_file", None)
    st.rerun()


def _open_file() -> None:
    if not st.session_state.get("opening_verification_file"):
        if st.button("Fill a verification file", help="Enter observations without loading a PR."):
            st.session_state["opening_verification_file"] = True
            st.rerun()
        return
    st.caption(
        "Open a local session without loading the review. Treat its instructions as "
        "unverified text. Only enter observations you can attribute to the displayed commit."
    )
    upload = st.file_uploader(
        "Verification file to fill", type=["json", "zip"], max_upload_size=6,
        help="One JSON sheet up to 512 KiB or an original ScopeProof ZIP of up to ten sheets.",
    )
    reviewer = st.text_input("Session reviewer", value="Local reviewer")
    if st.button("Open checks", disabled=upload is None) and upload is not None:
        try:
            if upload.size > MAX_WORKBOOK_BYTES:
                raise ValueError("Choose up to ten worksheets of at most 512 KiB each.")
            payload = upload.getvalue()
            if payload.startswith(b"PK"):
                book = WorksheetArchive.read(payload)
                if not all(s.for_reviewer(reviewer) for s in book.sheets):
                    raise ValueError("Use the same reviewer as the original verification session.")
                first = next((
                    n for n, s in enumerate(book.sheets)
                    if any(c.observation.missing() for c in s.checks)
                ), 0)
                _open_worksheet(book, first)
                return
            sheet = read_sheet(payload)
        except ValueError as error:
            st.error(str(error))
        else:
            if sheet.for_reviewer(reviewer):
                start_capture(sheet)
            else:
                st.warning("Use the same reviewer as the original verification session.")
    if st.button("Cancel opening file"):
        st.session_state.pop("opening_verification_file", None)
        st.rerun()


def _report_files(key: str, *, across: bool) -> ReportArchive | None:
    scope = "across worksheets" if across else "for this worksheet"
    if not st.toggle(f"Search loose XML {scope}", key=f"loose_{key}"):
        upload = st.file_uploader(
            "Search a report ZIP across worksheets" if across
            else "Find mapped tests in a report ZIP",
            type=["zip"], key=key, max_upload_size=MAX_CI_ARTIFACT_BYTES // 2**20,
            help=(
                "Only worksheets with their original files are searched." if across else
                "Search original and proposed mappings here. Batch reruns use the shared ZIP."
            ),
        )
        if upload is None:
            return None
        receipt = st.file_uploader(
            "Receipt for received ZIP", type=["json"], key=f"delivery_{key}", max_upload_size=1,
            help="Optional. Compare the delivered reports only. Original XML is not checked.",
        )
        try:
            archive = ReportArchive.read(upload.getvalue())
            if receipt is None:
                return archive
            if receipt.size > MAX_PACK_RECEIPT_BYTES:
                raise ValueError("Choose a JUnit pack receipt up to 32 KiB.")
            comparison = inspect_received_pack(archive, receipt.getvalue())
        except ValueError as error:
            st.warning(str(error))
            return None
        _show_pack(comparison, key, across=across)
        return archive
    uploads = st.file_uploader(
        f"JUnit reports {scope}", type=["xml"], key=f"xml_{key}",
        accept_multiple_files=True, max_upload_size=1,
        help="One report per member in upload order. Up to 32 XML files and 4 MiB total.",
    )
    if not uploads:
        return None
    opaque = st.checkbox(
        f"Prepare opaque test IDs {scope}", key=f"opaque_{key}",
        help="Use only when the mappings use the corresponding pseudonyms.",
    )
    receipt = st.file_uploader(
        "Original JUnit pack receipt", type=["json"], key=f"pack_receipt_{key}",
        max_upload_size=1,
        help="Optional. Restore member order by original XML fingerprints. Keep duplicate files.",
    )
    try:
        check_report_sizes([u.size for u in uploads])
        if receipt is None:
            pack = pack_junit_reports((u.getvalue() for u in uploads), opaque_ids=opaque)
            order = tuple(range(1, len(uploads) + 1))
        else:
            if receipt.size > MAX_PACK_RECEIPT_BYTES:
                raise ValueError("Choose a JUnit pack receipt up to 32 KiB.")
            pack, order = restore_junit_pack(
                [u.getvalue() for u in uploads], receipt.getvalue(), opaque_ids=opaque,
            )
            st.caption(
                "All original XML files match and the ZIP reproduces the supplied receipt. "
                "Member numbers follow receipt order. Verify the source separately."
            )
    except ValueError as error:
        st.warning(str(error))
        return None
    _show_pack(pack, key, across=across, order=order)
    return pack.archive


def _show_pack(
    pack: JUnitPack | ReceivedPack, key: str, *, across: bool, order: tuple[int, ...] = (),
) -> None:
    received = isinstance(pack, ReceivedPack)
    st.caption(pack.guidance)
    label = "Received ZIP" if received else "Local ZIP"
    st.text(f"{label} · SHA-256 {pack.archive_sha256} · Repeated IDs {pack.repeated_tests}")
    if pack.conflicting_tests:
        noun = "test ID" if pack.conflicting_tests == 1 else "test IDs"
        st.warning(f"{pack.conflicting_tests} {noun} with opposing results. Inspect each job.")
    st.dataframe([{
        **({"XML input": order[r.member - 1]} if isinstance(r, PreparedMember) else {}),
        "ZIP member": r.member, "Same prepared bytes as": str(r.same_bytes_as or ""),
        "Passed": r.passed, "Failed or error": r.failed, "Skipped": r.skipped,
        "Passes with zero assertions": r.zero_assertion_passes, "Check warnings": r.warnings,
        **(
            {"Original XML SHA-256": r.original_xml_sha256} if isinstance(r, PreparedMember) else {}
        ),
        "Prepared XML SHA-256": r.report_sha256,
    } for r in pack.members], hide_index=True)
    # Retain only validated summaries in the callback, never XML or ZIP data.
    text = pack.model_dump_json(indent=2) + "\n"
    lease = Event()
    st.session_state["workbook_receipt_lease" if across else "sheet_receipt_lease"] = lease
    retry = (
        "Compare the ZIP and receipt again." if received
        else "Inspect the original XML files again."
    )
    st.download_button(
        "Download received ZIP comparison" if received else "Download JUnit pack receipt",
        data=_leased_download(lambda: text, lease, retry),
        key=f"receipt_{key}_{sha256(text.encode()).hexdigest()}", on_click="ignore",
        file_name="scopeproof-received-pack.json" if received else "scopeproof-junit-pack.json",
        mime="application/json",
        help="Fingerprints, case counts and conflicts. No file names, test names or diagnostics.",
    )


def _workbook_archive(editor: _Editor, inputs: WorkbookInputs | None) -> ReportArchive | None:
    book = editor.workbook
    if not inputs or not book or len(book.sheets) < 2:
        return None
    archive = _report_files(f"workbook_zip_{editor.ci_key}", across=True)
    if archive:
        _search_workbook(book, inputs, editor, archive)
    return archive


def _search_workbook(
    book: WorksheetArchive, inputs: WorkbookInputs, editor: _Editor, archive: ReportArchive,
) -> None:
    try:
        search = scan_workbook(book, inputs, archive)
    except ValueError as error:
        st.warning(str(error))
        return
    index = search.index
    st.caption(index.guidance)
    if index.not_searched:
        st.caption("Not searched · worksheets " + ", ".join(map(str, index.not_searched)))
    if any(member.multiple_worksheets for member in index.members):
        st.warning(
            "Several worksheets share test IDs in the same report. Check the original job "
            "and tested commit before attributing a result to any PR."
        )
    rows = []
    choices = {}
    for member in index.members:
        for lead in member.leads or (None,):
            label = ""
            if lead and lead.recovery:
                label = lead.recovery.label()
                for cid in lead.current:
                    option = f"Member {member.member} · Worksheet {lead.sheet_number} · {cid}"
                    choices[f"{option} · {label}"] = (lead.sheet_number, cid)
            rows.append({
                "Member": member.member, "Report type": member.kind,
                "Same bytes as": str(member.same_bytes_as or ""),
                "Worksheet": str(lead.sheet_number) if lead else "No lead",
                "Current checks": ", ".join(lead.current) if lead else "",
                "Previous checks": ", ".join(lead.previous) if lead else "",
                "Possible recovery": label,
            })
    st.dataframe(rows, hide_index=True)
    if not search.targets:
        return
    key = f"workbook_inspect_{editor.ci_key}_{sha256(index.model_dump_json().encode()).hexdigest()}"
    chosen = None
    if choices:
        chosen = st.selectbox(
            "Inspect an Actions lead", list(choices), index=None, key=f"actions_{key}",
            placeholder="Choose a possible recovery without switching drafts",
            help="Check the source, checkout and mapping. A lead does not establish a result.",
        )
    if chosen:
        number, focus = choices[chosen]
    else:
        number = st.selectbox(
            "Inspect report leads on worksheet", list(search.targets), index=None, key=key,
            placeholder="Choose a worksheet without switching drafts",
        )
        if number is None:
            return
    sheet = book.sheets[number - 1]
    context = sheet.context
    st.text(f"Preview only · {context.repository} PR #{context.pr_number} · {context.head_sha}")
    scan = search.inspect(number)
    if not chosen:
        focus = next((
            c.criterion_id for c in scan.checks
            if c.current.members or (c.previous and c.previous.members)
        ), sheet.checks[0].criterion_id)
    render_scan(
        scan, focus=focus, key=f"{key}_{number}", label="Inspect workbook ZIP members for",
    )
    st.caption(
        f"End of preview. You are editing worksheet {editor.position + 1} · "
        f"PR #{editor.sheet.context.pr_number}. No observations were filled."
    )


def _select_reports(editor: _Editor) -> WorkbookInputs | None:
    book = editor.workbook or WorksheetArchive(sheets=(editor.sheet,))
    if not any(s.planned_ci for s in book.sheets):
        return None
    subject = "ZIP" if editor.workbook else "worksheet"
    uploads = st.file_uploader(
        f"Original CI files for this {subject}", accept_multiple_files=True, type=["json"],
        max_upload_size=(MAX_CI_CONTINUATION_BYTES + 2**20 - 1) // 2**20,
        key=f"worksheet_reports_{editor.ci_key}",
        help="Choose original manifests or saved comparisons once. They stay out of the return.",
    )
    if not uploads:
        return None
    try:
        check_upload_sizes([f.size for f in uploads], len(book.sheets))
        result = workbook_inputs(book, [f.getvalue() for f in uploads])
    except ValueError as error:
        st.warning(str(error))
        return None
    if editor.workbook:
        st.caption(result.summary.guidance)
        st.dataframe([
            {"Worksheet": row.sheet_number, "Check": row.criterion_id, "CI follow-up": row.label()}
            for row in result.summary.items
        ], hide_index=True)
    return result


def _rerun_preview(
    editor: _Editor, files: tuple[bytes, ...], archive: ReportArchive | None,
) -> None:
    sheet = editor.sheet
    upload = st.file_uploader(
        "Compare a new CI report", type=["json"],
        key=f"new_report_{editor.ci_key}_{editor.position}",
        max_upload_size=(MAX_CI_CONTINUATION_BYTES + 2**20 - 1) // 2**20,
        help="Choose a manifest or a saved comparison starting from the last assigned CI file.",
    )
    if upload is None:
        return
    try:
        report = compare_worksheet_rerun(sheet, files, upload.getvalue(), archive=archive)
    except ValueError as error:
        st.warning(str(error))
        return
    render_rerun_details(report, editor.index)
    _follow_up_lookup(report, sheet, files, upload.getvalue(), editor.ci_key)


def _follow_up_lookup(
    report: WorksheetRerun, sheet: VerificationSheet, files: tuple[bytes, ...],
    raw: bytes, key: str,
) -> None:
    plan = report.next_retests
    if plan and plan.tests and st.checkbox(
        "Show follow-up test IDs for local lookup",
        key=f"next_retests_{key}_{plan.preview_sha256}",
        help="Only the proposed tests in the follow-up list. IDs stay out of the return.",
    ):
        try:
            names = reveal_rerun_tests(sheet, files, raw, plan.preview_sha256)
        except ValueError as error:
            st.warning(str(error))
            return
        st.caption("Private manifest identifiers in table order. Verify runner names separately.")
        st.code(names, language=None)


def render_rerun_details(
    report: WorksheetRerun, index: int, *, focused: bool = False,
) -> None:
    st.caption(report.guidance)
    st.text(f"Proposed manifest · SHA-256 {report.proposed_sha256}")
    if report.check_sources:
        st.warning(
            "Review commit and source details on proposed report rows "
            + ", ".join(map(str, report.check_sources))
        )
    focus = report.checks[index]
    for check in (focus,) if focused else report.checks:
        st.text(check.summary())
    if plan := report.next_retests:
        cid = focus.criterion_id
        items = [
            t for t in plan.tests
            if not focused or any(link.startswith(cid + ".") for link in t.links)
        ]
        removed = [
            link for link in plan.removed_links if not focused or link.startswith(cid + ".")
        ]
        unmapped = [c for c in plan.unmapped if not focused or c == cid]
        st.markdown("**What still needs investigation**")
        st.caption(plan.guidance)
        if removed:
            st.warning("Check removed assigned positions · " + ", ".join(removed))
        if unmapped:
            st.warning("No proposed mapping · " + ", ".join(unmapped))
        if items:
            st.dataframe([{
                "Proposed retest": ", ".join(row.links),
                "Why inspect": " · ".join(row.reasons),
                "Original retest": str(row.original_number or "Outside original list"),
                "Proposed rows": row.proposed.label(),
                "Assigned positions": ", ".join(row.assigned_links) or "—",
                "Assigned rows": row.assigned.label(),
                "Earlier rows": row.earlier.label() if row.earlier else "—",
            } for row in items], hide_index=True)
        else:
            st.caption("No mapped follow-up tests listed. Check the report history and coverage.")
    if found := report.follow_up_reports:
        st.markdown("**Find follow-up tests in the report ZIP**")
        st.caption(found.guidance)
        st.text(f"ZIP · SHA-256 {found.archive_sha256}")
        st.dataframe([{
            "ZIP member": row.member, "Context": row.context,
            "Same bytes as": str(row.same_bytes_as or ""),
            "Warnings": "Inspect" if row.check_warnings else "",
            "Recovery lead": row.recovery.label() if row.recovery else "",
        } for row in found.members], hide_index=True)
        matches = [
            t for t in found.tests
            if not focused or any(link.startswith(focus.criterion_id + ".") for link in t.links)
        ]
        if matches:
            st.dataframe([{
                "Follow-up positions": ", ".join(t.links),
                "Pass members": ", ".join(map(str, t.passed)),
                "Failure members": ", ".join(map(str, t.failed)),
                "Skip members": ", ".join(map(str, t.skipped)),
                "ZIP disagreements": "Pass and failure" if t.conflict else "",
                "Check mapping": ", ".join(map(str, t.mapping_differs)),
                "Opposes proposal": ", ".join(map(str, t.opposes_proposed)),
                "Opposes assigned": ", ".join(map(str, t.opposes_assigned)),
                "Opposes earlier": ", ".join(map(str, t.opposes_earlier)),
            } for t in matches], hide_index=True)
    retests = report.retests
    if focused:
        retests = tuple(
            row for row in retests if any(
                link.startswith(focus.criterion_id + ".")
                for link in (*row.assigned_links, *row.proposed_links)
            )
        )
    if retests:
        st.markdown("**Follow the original retest list**")
        st.caption(
            "Numbers in the source columns refer to proposed report rows on this commit. "
            "A revised claim includes a test newly listed on an existing source. "
            "Check missing links and conflicting outcomes even if the new report shows a pass."
        )
        st.dataframe([{
            "Assigned retest": ", ".join(row.assigned_links),
            "Original reason": " · ".join(row.reasons),
            "Proposed positions": ", ".join(row.proposed_links) or "No selected link",
            "Reported rows": row.reported.label(),
            "Conflicting outcomes": "Inspect" if row.conflicting else "",
            "Repeated source and result": ", ".join(map(str, row.repeated_rows)),
            "Changed claim on existing source": ", ".join(map(str, row.revised_rows)),
            "Different source": ", ".join(map(str, row.different_source_rows)),
        } for row in retests], hide_index=True)
    if focus.proposed_to_assigned:
        st.text(
            f"{focus.criterion_id} · Proposed test → assigned test · " + ", ".join(
                f"{i} → {n or 'new'}" for i, n in enumerate(focus.proposed_to_assigned, 1)
            )
        )


_Result = TypeVar("_Result")


def choose_rerun_sheets(
    compare: Callable[[tuple[RerunChoice, ...]], _Result], key: str,
) -> _Result | None:
    """Show destinations only after validating the original assignment and candidate reports."""
    try:
        return compare(())
    except RerunChoicesRequired as menu:
        st.warning(
            "Some reports match several worksheets. Check the original job and commit, "
            "then choose one worksheet for each file. A choice only routes the comparison."
        )
        choices = []
        for number, labels in menu.candidates.items():
            st.text(f"File {number} · SHA-256 {menu.digests[number]}")
            chosen = st.selectbox(
                f"Worksheet for proposed file {number}", list(labels), index=None,
                format_func=labels.__getitem__, key=f"rerun_sheet_{key}_{menu.preview}_{number}",
            )
            if chosen is not None:
                choices.append(RerunChoice(
                    file_number=number, sheet_number=chosen, preview_sha256=menu.preview,
                ))
        if len(choices) != len(menu.candidates):
            st.caption("Choose each worksheet to compare the batch.")
            return None
    return compare(tuple(choices))


def _batch_reruns(
    editor: _Editor, inputs: WorkbookInputs | None, archive: ReportArchive | None,
) -> tuple[bool, WorkbookReruns | None]:
    book = editor.workbook
    if not inputs or not book or len(book.sheets) < 2:
        return False, None
    uploads = st.file_uploader(
        "Compare new CI reports across worksheets", type=["json"], accept_multiple_files=True,
        key=f"reruns_{editor.ci_key}",
        max_upload_size=(MAX_CI_CONTINUATION_BYTES + 2**20 - 1) // 2**20,
        help="Optional. Choose one new manifest or continued comparison per affected worksheet.",
    )
    if not uploads:
        return False, None
    try:
        if len(uploads) > len(book.sheets):
            raise ValueError("Choose up to one new report for each worksheet in the ZIP.")
        check_upload_sizes([f.size for f in uploads], len(book.sheets))
        updates = [f.getvalue() for f in uploads]
        result = choose_rerun_sheets(
            lambda choices: compare_workbook_reruns(
                book, inputs, updates, archive=archive, choices=choices,
            ),
            editor.ci_key,
        )
        if result is None:
            return True, None
    except ValueError as error:
        st.warning(str(error))
        st.caption("No reruns compared. Clear these files to compare one worksheet directly.")
        return True, None
    st.caption(result.guidance)
    for title, numbers in (
        ("No new report", result.without_reruns),
        ("Missing originals", result.missing_originals),
        ("No CI planned", result.no_ci_planned),
    ):
        if numbers:
            st.caption(f"{title} · worksheets " + ", ".join(map(str, numbers)))
    for match in result.matches:
        ctx = book.sheets[match.sheet_number - 1].context
        st.text(
            f"Worksheet {match.sheet_number} · Proposed file {match.file_number} · "
            f"{ctx.repository} #{ctx.pr_number} · {ctx.head_sha[:12]}"
            + (" · Reviewer selected" if match.reviewer_selected else "")
        )
        with st.expander(f"Inspect proposed CI for worksheet {match.sheet_number}"):
            index = editor.index if match.sheet_number == editor.position + 1 else 0
            render_rerun_details(match.report, index)
            i = match.sheet_number - 1
            _follow_up_lookup(
                match.report, book.sheets[i], inputs.files[i],
                uploads[match.file_number - 1].getvalue(), f"{editor.ci_key}_{i}",
            )
    return True, result


def _retests(editor: _Editor, files: tuple[bytes, ...]) -> None:
    if not st.toggle(
        "Plan retests for this worksheet", key=f"retest_{editor.ci_key}_{editor.position}",
        help="Group unresolved tests using only the original CI files for this worksheet.",
    ):
        return
    try:
        selection = plan_retests(editor.sheet, files)
    except ValueError as error:
        st.warning(str(error))
        return
    plan = selection.preview
    st.caption(plan.guidance)
    if plan.removed_links:
        st.warning("Removed links at earlier positions · " + ", ".join(plan.removed_links))
    if plan.recovery.missing_attempts or plan.recovery.lost_observations:
        st.warning("Check missing attempts and lost reports separately from this list.")
    with st.expander("Original CI follow-up for these checks"):
        st.text(f"Reviewed commit · {plan.recovery.reviewed_head}")
        for line in plan.recovery.lines():
            st.text(line)
    if not plan.tests:
        st.caption("No current test IDs to list. Check for missing mappings and reports.")
        return
    st.dataframe([{
        "Current test positions": ", ".join(row.links),
        "Why inspect": " · ".join(row.reasons),
        "Current report rows": row.current.label(),
        "Earlier test positions": ", ".join(row.earlier_links) or "—",
        "Earlier report rows": row.previous.label() if row.previous else "—",
    } for row in plan.tests], hide_index=True)
    if st.checkbox(
        "Show exact test IDs for local lookup",
        key=f"retest_ids_{editor.ci_key}_{plan.preview_sha256}",
    ):
        st.caption(
            "Private identifiers in table order. Check the original cases before using your "
            "test runner. These IDs stay out of the return."
        )
        st.code(selection.reveal(plan.preview_sha256), language=None)


def _report_context(
    editor: _Editor, selection: WorkbookInputs | None, *, batch: bool,
) -> None:
    sheet = editor.sheet
    if not sheet.planned_ci:
        return
    cid = sheet.checks[editor.index].criterion_id
    candidate = None
    if selection and selection.files[editor.position]:
        _retests(editor, selection.files[editor.position])
        candidate = _report_files(f"candidate_reports_{editor.key}", across=False)
        if not batch:
            with st.expander("Check for CI changes since assignment"):
                _rerun_preview(editor, selection.files[editor.position], candidate)
    with st.expander(f"Inspect original CI for {cid}"):
        for index, digest in enumerate(sheet.planned_ci, 1):
            role = "Current" if index == len(sheet.planned_ci) else "Previous"
            st.text(f"{role} · SHA-256 {digest}")
        if selection is None:
            return
        files = selection.files[editor.position]
        if not files:
            item = next(row for row in selection.summary.items if (
                row.sheet_number == editor.position + 1 and row.criterion_id == cid
            ))
            st.caption(item.label())
            return
        try:
            view = inspect_worksheet_ci(sheet, cid, files)
        except ValueError as error:
            st.warning(str(error))
            return
        st.caption(view.guidance)
        for line in view.recovery.lines():
            st.text(line)
        pair = len(sheet.planned_ci) == 2
        rows = []
        for role, tests in (("Previous", view.previous), ("Current", view.current)):
            for test in tests:
                rows.append({
                    "File": role, "Test position": test.position,
                    "In other mapping": (
                        str(test.corresponding_position or "Absent") if pair else "—"
                    ),
                    "Pass rows": ", ".join(map(str, test.passed_rows)),
                    "Failure rows": ", ".join(map(str, test.failed_rows)),
                    "Skip rows": ", ".join(map(str, test.skipped_rows)),
                    "Other commit": ", ".join(map(str, test.other_commit_rows)),
                })
        if rows:
            st.dataframe(rows, hide_index=True)
        if candidate:
            try:
                scan = scan_worksheet(sheet, files, candidate)
            except ValueError as error:
                st.warning(str(error))
            else:
                render_scan(scan, focus=cid, key=f"inspect_zip_{editor.key}")


def render_shared_ci_rows(
    groups: tuple[SharedCISource, ...], key: str,
) -> dict[tuple[int, str], str]:
    if not groups:
        return {}
    conflicts = sum(g.cross_build_conflict for g in groups)
    same = sum(g.same_build_conflict for g in groups)
    st.warning(
        f"{len(groups)} CI sources cited across worksheets. "
        "Check the tested commit and the mapping on each worksheet."
    )
    if same:
        st.warning(f"Opposing results on the same build for the same test · {same} sources")
    if conflicts:
        st.warning(f"Opposing results across builds for the same test · {conflicts} sources")
    flags = {}
    for group in groups:
        for use in group.uses:
            for cid in use.criterion_ids:
                flags.setdefault((use.sheet_number, cid), "Shared CI source")
            for cid in use.conflicts:
                flags[use.sheet_number, cid] = "Opposing CI results"
    index = 0
    if len(groups) > 1:
        index = st.selectbox(
            "Shared CI citation", range(len(groups)), key=f"offline_shared_{key}",
            format_func=lambda i: f"{i + 1} · {groups[i].kind} · {len(groups[i].uses)} rows"
            + (" · Opposing results" if groups[i].opposing_results else ""),
        )
    group = groups[index]
    st.caption(f"{group.kind} · Count report rows from one within each input")
    if group.different_heads:
        st.warning("These citations refer to different commits.")
    offset = 0
    if len(group.uses) > 10:
        page = st.selectbox(
            "Shared citation page", range(1, (len(group.uses) + 9) // 10 + 1),
            key=f"offline_rows_{key}_{index}",
        )
        offset = (page - 1) * 10
    for use in group.uses[offset:offset + 10]:
        st.text(
            f"Worksheet {use.sheet_number} · {use.role} row {use.report_row} · "
            + ", ".join(use.criterion_ids)
        )
        if use.same_build_opposed_criteria:
            st.text("Opposing results on the same build · " + ", ".join(
                use.same_build_opposed_criteria,
            ))
        if use.opposed_criteria:
            st.text("Opposing results across builds · " + ", ".join(use.opposed_criteria))
    return flags


def _worksheet_list(
    editor: _Editor, ci: WorkbookCI | None = None, reruns: WorkbookReruns | None = None,
) -> None:
    book = editor.updated_archive()
    st.markdown("**Worksheets in this ZIP**")
    reports = reruns or ci
    source_flags = render_shared_ci_rows(reports.shared_sources, editor.ci_key) if reports else {}
    groups = shared_references(book.sheets)
    shared = {
        (use.file_number, use.criterion_id): n
        for n, group in enumerate(groups, 1) for use in group.checks
    }
    for n, group in enumerate(groups[:3], 1):
        st.warning(f"Group {n} · {group.message()}")
    if len(groups) > 3:
        st.caption(f"{len(groups)} shared references. Inspect each group in the check list below.")
    hints = {(r.sheet_number, r.criterion_id): r.label() for r in ci.items} if ci else {}
    updates = {}
    for match in reruns.matches if reruns else ():
        for row in match.report.checks:
            flags = []
            if row.conflicts or row.assigned_conflicts:
                flags.append("Rerun conflict")
            if row.added or row.removed:
                flags.append("Mapping changed")
            if row.lost_rows:
                flags.append("Prior results missing")
            if row.failed or row.skipped or row.missing or not row.proposed_to_assigned:
                flags.append("Check proposed results")
            if row.attempt_gaps or match.report.check_sources:
                flags.append("Check sources")
            updates[match.sheet_number, row.criterion_id] = " · ".join(flags) or "Inspect rerun"
    labels = {}
    for n, sheet in enumerate(book.sheets, 1):
        context = sheet.context
        missing = sum(bool(row.observation.missing()) for row in sheet.checks)
        st.text(
            f"{n} · {context.repository} #{context.pr_number} · {context.review_id} · "
            f"{context.head_sha[:12]} · {missing} of {len(sheet.checks)} unfinished"
        )
        for i, check in enumerate(sheet.checks):
            fields = check.observation.missing()
            progress = "Missing " + ", ".join(fields) if fields else "Awaiting inspection"
            group_id = shared.get((n, check.criterion_id))
            suffix = f" · Shared reference group {group_id}" if group_id else ""
            if flag := source_flags.get((n, check.criterion_id)):
                suffix += f" · {flag}"
            if hint := hints.get((n, check.criterion_id)):
                suffix += f" · {hint}"
            if update := updates.get((n, check.criterion_id)):
                suffix += f" · {update}"
            labels[n - 1, i] = f"File {n} · {check.criterion_id} · {progress}{suffix}"
        if not editor.prepared and n != editor.position + 1 and st.button(
            f"Open worksheet {n}", key=f"switch_{editor.key}_{n}",
        ):
            _open_worksheet(book, n - 1, ci_key=editor.ci_key)
    if editor.prepared:
        if groups:
            with st.expander("Inspect shared references by check"):
                for (file, index), label in labels.items():
                    check = book.sheets[file].checks[index]
                    if (file + 1, check.criterion_id) in shared:
                        st.text(label)
        return
    selected = st.selectbox(
        "Jump to a worksheet check", list(labels), index=None, format_func=labels.__getitem__,
        key=f"jump_check_{editor.key}",
    )
    if (
        selected is not None and selected != (editor.position, editor.index)
        and st.button("Open selected check", key=f"jump_{editor.key}_{selected}")
    ):
        position, index = selected
        if position == editor.position:
            editor.index = index
            st.rerun()
        _open_worksheet(book, position, index=index, ci_key=editor.ci_key)


def _choose_case(editor: _Editor, key: str) -> None:
    check = editor.sheet.checks[editor.index]
    notes = {(r.guide, r.case): r.status for r in check.case_notes()}
    labels = {
        (number, case): (
            f"Sentence {guide.sentence} · {guide.focus.title()} · Case {case} · "
            f"{notes[number, case]} · {text}"
        ) for number, guide in enumerate(check.scenarios, 1)
        for case, text in enumerate(guide.cases, 1)
    }
    if editor.focus_case is not None:
        st.session_state[f"{key}_case"] = editor.focus_case
        editor.focus_case = None
    selected = st.selectbox(
        "Case to record", list(labels), index=None, key=f"{key}_case",
        format_func=labels.__getitem__, placeholder="Optional · choose a case from this check",
    )
    if selected is None:
        return
    observed, skipped = st.columns(2)
    record = observed.button("Record actual case result", key=f"{key}_observed_{selected}")
    omit = skipped.button("Record why this case was not run", key=f"{key}_skip_{selected}")
    if record or omit:
        editor.case_entry = (*selected, omit)
        st.rerun()


def _case_entry(editor: _Editor, key: str, entry: tuple[int, int, bool]) -> None:
    number, case, skipped = entry
    guide = editor.sheet.checks[editor.index].scenarios[number - 1]
    st.text(f"{guide.label()}\nCase {case} · {guide.cases[case - 1]}")
    st.caption(
        "This adds an editable note to the current check. Use the same environment and "
        "artifact reference only if they apply. Leave out credentials and private logs."
    )
    values = {}
    if skipped:
        values["not_run"] = st.text_input("Reason not run", key=f"{key}_reason", max_chars=4096)
    else:
        values["setup"] = st.text_input(
            "Actual input or action", key=f"{key}_input", max_chars=4096,
        )
        values["result"] = st.text_input(
            "Observed case result", key=f"{key}_actual", max_chars=4096,
        )
    if st.button(
        "Add to limitations" if skipped else "Append case observation", key=f"{key}_append",
    ):
        if not all(value.strip() for value in values.values()):
            st.warning("Enter the reason." if skipped else "Enter both your action and the result.")
        else:
            try:
                note = CaseNote(guide=number, case=case, **values)
                updated = editor.sheet.with_case_note(editor.index, note)
            except ValueError:
                st.warning(
                    "The note was not added. Remove control characters or shorten the entry "
                    "to fit the current fields and the 512 KiB worksheet limit."
                )
            else:
                editor.sheet = updated
                editor.case_entry = None
                editor.edit_number += 1
                st.rerun()
    if st.button("Cancel case note", key=f"{key}_cancel"):
        editor.case_entry = None
        editor.edit_number += 1
        st.rerun()


def _edit(editor: _Editor, ci: WorkbookCI | None, reruns: WorkbookReruns | None) -> None:
    check = editor.sheet.checks[editor.index]
    st.markdown(f"**Check {editor.index + 1} of {len(editor.sheet.checks)}**")
    st.text(f"{check.criterion_id} · Required {check.required_level.value}")
    st.text(check.requirement)
    st.text(check.question)
    key = f"capture_{editor.key}_{editor.index}_{editor.edit_number}"
    if editor.case_entry:
        _case_entry(editor, key, editor.case_entry)
        return
    if check.interaction:
        st.text(editor.sheet.interaction_text(check))
    if check.extra:
        st.caption("Additional question selected for this check. Review the full requirement.")
        st.text(check.extra.text())
    if check.scenarios:
        st.caption(
            "Selected cases are prompts only. Record what you actually checked and the outcome "
            "of each case. Explain any omissions under limitations."
        )
        for guide in check.scenarios:
            st.text(guide.text())
    st.caption(
        "Describe what you observed, including failures. Keep credentials and sensitive logs "
        "out of the file. You can leave checks unfinished and download your progress."
    )
    original = check.observation
    try:
        draft = ObservationDraft(
            scenario=st.text_area(
                "What did you check?", original.scenario, key=f"{key}_scenario", max_chars=8192,
            ),
            environment=st.text_input(
                "Where did you run it?", original.environment, key=f"{key}_env", max_chars=4096,
            ),
            artifact_reference=st.text_input(
                "Artifact reference", original.artifact_reference, key=f"{key}_ref", max_chars=4096,
            ),
            result=st.text_input(
                "What did you observe?", original.result, key=f"{key}_result", max_chars=4096,
            ),
            limitations=st.text_area(
                "Limitations (optional)", original.limitations, key=f"{key}_limits", max_chars=8192,
            ),
        )
    except ValueError:
        st.error("Remove control characters from the observation before continuing.")
        return
    if draft != original:
        editor.sheet = editor.sheet.with_observation(editor.index, draft)
    if check.scenarios:
        _choose_case(editor, key)
    if not draft.environment:
        previous = next((
            row for row in reversed(editor.sheet.checks[:editor.index])
            if row.observation.environment.strip()
        ), None)
        if previous:
            environment = previous.observation.environment
            st.text(f"Earlier environment · {environment}")
            if st.button(
                f"Reuse environment from {previous.criterion_id}", key=f"{key}_reuse",
                help="Copy only the environment if this check used the same setup.",
            ):
                updated = ObservationDraft(**{**draft.model_dump(), "environment": environment})
                editor.sheet = editor.sheet.with_observation(editor.index, updated)
                editor.key = uuid4().hex
                st.rerun()
    if missing := draft.missing():
        st.caption("Still blank · " + ", ".join(name.replace("_", " ") for name in missing))
    indices = editor.editable or tuple(range(len(editor.sheet.checks)))
    position = indices.index(editor.index)
    prev, nxt = st.columns(2)
    if prev.button("Previous check", key=f"{key}_previous", disabled=position == 0):
        editor.index = indices[position - 1]
        st.rerun()
    last = position + 1 == len(indices)
    if nxt.button("Next check", key=f"{key}_next", disabled=last):
        editor.index = indices[position + 1]
        st.rerun()
    if editor.workbook:
        _worksheet_list(editor, ci, reruns)
    label = "Prepare return ZIP" if editor.workbook else "Prepare return file"
    if st.button(label, key=f"{key}_prepare"):
        try:
            if editor.workbook:
                editor.updated_archive().return_zip()
            else:
                editor.sheet.export()
        except ValueError as error:
            st.error(str(error))
        else:
            editor.prepared = True
            st.rerun()


def _revisit_cases(editor: _Editor) -> None:
    book = editor.updated_archive() if editor.workbook else None
    sheets = book.sheets if book else (editor.sheet,)
    choices = {}
    counts = {}
    for position, sheet in enumerate(sheets):
        for index, check in enumerate(sheet.checks):
            for row in check.case_notes():
                counts[row.status] = counts.get(row.status, 0) + 1
                if not row.revisit or (editor.editable and index not in editor.editable):
                    continue
                guide = check.scenarios[row.guide - 1]
                prefix = f"File {position + 1} · " if book else ""
                choices[position, index, row.guide, row.case] = (
                    f"{prefix}{check.criterion_id} · Sentence {guide.sentence} · "
                    f"{guide.focus.title()} · Case {row.case} · {row.status}"
                )
    if not counts:
        return
    st.text("Case notes · " + " · ".join(f"{label} {n}" for label, n in counts.items()))
    st.caption(
        "This counts editable labels only. Check free-form notes and repeated entries against "
        "the original evidence. Labels cannot establish execution or acceptance."
    )
    if not choices:
        return
    selection = st.selectbox(
        "Case note to revisit", list(choices), format_func=choices.__getitem__, index=None,
        key=f"revisit_case_{editor.key}_{editor.edit_number}",
    )
    if selection is None or not st.button(
        "Revisit selected case", key=f"revisit_{editor.key}_{selection}",
    ):
        return
    position, index, guide, case = selection
    if book:
        _open_worksheet(
            book, position, index=index, ci_key=editor.ci_key, focus_case=(guide, case),
        )
    editor.prepared = editor.reviewing = False
    editor.index = index
    editor.focus_case = guide, case
    editor.edit_number += 1
    st.rerun()


def _preview(editor: _Editor, bundle: ReviewBundle | None) -> None:
    _revisit_cases(editor)
    if editor.workbook:
        _worksheet_list(editor)
        output = editor.updated_archive().return_zip()
        st.caption(
            "The return ZIP includes every worksheet and all observations, including partial "
            "drafts. Keep it private. Only the matching saved reviews can reconcile this work."
        )
        if st.checkbox(
            "Include all worksheets and observations in a private return ZIP",
            key=f"return_consent_{editor.key}_{sha256(output).hexdigest()}",
        ):
            lease = Event()
            st.session_state["observation_download"] = lease
            st.download_button(
                "Download return ZIP",
                _leased_download(lambda: output, lease, "Prepare the return ZIP again."),
                file_name="scopeproof-returns.zip", mime="application/zip", on_click="ignore",
                key=f"return_{editor.key}",
            )
        if st.button("Continue editing", key=f"edit_{editor.key}"):
            editor.prepared = False
            st.rerun()
        return
    output = editor.sheet.export()
    for check in editor.sheet.checks:
        missing = check.observation.missing()
        state = f"{len(missing)} fields missing" if missing else "Awaiting review"
        st.text(f"{check.criterion_id} · {state}")
    lease = Event()
    st.session_state["observation_download"] = lease
    st.download_button(
        "Download return file",
        _leased_download(lambda: output, lease, "The draft changed. Prepare the file again."),
        file_name="verification-return.json", mime="application/json", on_click="ignore",
        key=f"return_{editor.key}",
    )
    if st.button("Continue editing", key=f"edit_{editor.key}"):
        editor.prepared = editor.reviewing = False
        st.rerun()
    reviewer = st.session_state.get("decision_reviewer", "Local reviewer")
    if editor.matches(bundle, reviewer):
        if st.button("Review these observations", key=f"review_{editor.key}"):
            editor.reviewing = True
            st.session_state["show_verification_session"] = True
        if editor.reviewing:
            st.markdown("[Inspect the returned checks](#decision-progress)")
    else:
        st.caption(
            "Return the file in the matching saved review using the same decision reviewer. "
            "You can also reopen it here to finish missing fields."
        )


def render_session_capture(bundle: ReviewBundle | None) -> None:
    editor = st.session_state.get("observation_editor")
    if editor is None:
        _open_file()
        return
    with st.container(border=True):
        st.markdown("### Offline observations")
        context = editor.sheet.context
        st.text(
            f"{context.repository} #{context.pr_number} · Revision {context.revision}\n"
            f"Review {context.review_id} · Commit {context.head_sha}"
        )
        st.caption(
            "This worksheet is separate from the active review. Changes stay in this session "
            "until you download them. No check is run or decision recorded."
        )
        if editor.editable:
            st.caption(
                "Resumed worksheet. Navigation skips completed entries. The private return "
                "keeps their observations unchanged. Only matching open checks are included."
            )
        reports = _select_reports(editor)
        archive = _workbook_archive(editor, reports)
        batch, reruns = _batch_reruns(editor, reports, archive)
        _report_context(editor, reports, batch=batch)
        if editor.prepared:
            _preview(editor, bundle)
        else:
            _edit(editor, reports.summary if reports else None, reruns)
        if st.checkbox(
            "Discard this worksheet and its edits", key=f"discard_{editor.key}",
        ) and st.button("Close worksheet", key=f"close_{editor.key}"):
            del st.session_state["observation_editor"]
            st.rerun()
