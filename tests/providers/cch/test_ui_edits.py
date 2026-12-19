"""Focused UI tests for CCH unsaved-edit preservation, session race guards, and modals."""

from __future__ import annotations

from typing import Any

import pytest

from emulators.providers.cch.ui import render_desktop_ui

HOST_BASE = "https://cch.emulators.local"


def _between(text: str, start: str, end: str) -> str:
    s_idx = text.index(start)
    e_idx = text.index(end, s_idx + len(start))
    return text[s_idx:e_idx]


def test_unsaved_edits_guards_in_note_workflow_and_navigation() -> None:
    html = render_desktop_ui()

    # Adding a review note refreshes only /notes and /audit, never reloading the worksheet.
    note_handler = _between(
        html,
        'form.addEventListener("submit", async (e) => {',
        "body.appendChild(form);",
    )
    assert "refreshNotesAndAudit(" in note_handler
    assert "openReturn(" not in note_handler
    assert "loadDraftFromActive(" not in note_handler

    refresh_fn = _between(html, "async function refreshNotesAndAudit(", "async function openReturn(")
    assert "/notes" in refresh_fn
    assert "/audit" in refresh_fn
    assert "epoch !== sessionEpoch" in refresh_fn
    assert "loadDraftFromActive(" not in refresh_fn

    # Same-worksheet clicks and diagnostics must not discard unsaved edits.
    select_ws = _between(html, "function selectWorksheet(", "function renderWorksheet(")
    assert "if (wsId === activeWorksheetId) return;" in select_ws
    assert 'confirmDiscardUnsaved("switch worksheets")' in select_ws

    jump_diag = _between(html, "function jumpToDiagnostic(", "async function saveWorksheet(")
    assert "if (diag.worksheet_id === activeWorksheetId)" in jump_diag
    assert 'confirmDiscardUnsaved("jump to diagnostic")' in jump_diag
    assert jump_diag.index("if (diag.worksheet_id === activeWorksheetId)") < jump_diag.index(
        "loadDraftFromActive("
    )

    # All workflow and reset actions guard unsaved edits before running.
    for fn_start, fn_end, label in (
        ("async function calcReturn(", "async function submitReview(", "recalculate"),
        ("async function submitReview(", "async function markReady(", "submit for review"),
        ("async function markReady(", "async function reopenReturn(", "mark this return ready"),
        ("async function reopenReturn(", "async function resetDemo(", "reopen this return"),
        ("async function resetDemo(", "async function bootAs(", "reset the demo state"),
    ):
        body = _between(html, fn_start, fn_end)
        assert f'confirmDiscardUnsaved("{label}")' in body
        assert body.index("confirmDiscardUnsaved(") < body.index("await ")

    # Switching users restores the select value if the user declines discarding edits.
    user_switch = _between(
        html,
        '$("userSwitch").addEventListener("change", () => {',
        '$("btnManager").addEventListener(',
    )
    assert 'confirmDiscardUnsaved("switch users")' in user_switch
    assert '$("userSwitch").value = currentUserId;' in user_switch


def test_calculate_shortcut_respects_tab_and_return_lock() -> None:
    html = render_desktop_ui()
    assert '$("btnCalc").disabled = !(onReturnTab && hasRet && !isLocked)' in html
    shortcut = _between(html, 'if (e.key === "F9")', "calcReturn();")
    assert 'if (!$("btnCalc").disabled)' in shortcut
    calculate = _between(html, "async function calcReturn(", "await api(")
    assert 'activeReturn.status === "Ready for Filing"' in calculate


def test_session_epoch_and_abort_guards_prevent_stale_responses() -> None:
    html = render_desktop_ui()

    # mintToken rejects superseded responses before storing bearerToken.
    mint_fn = _between(html, "async function mintToken(", "async function api(")
    assert "if (epoch !== sessionEpoch) throw staleError();" in mint_fn
    assert mint_fn.index("if (epoch !== sessionEpoch)") < mint_fn.index("bearerToken = data.access_token")

    # api forwards AbortSignal and discards late responses after session switch.
    api_fn = _between(html, "async function api(", "function updateRibbonState(")
    assert "fetchOpts.signal = o.signal;" in api_fn
    assert "if (reqEpoch !== sessionEpoch) throw staleError();" in api_fn

    # bootAs increments epoch, aborts in-flight requests, and clears prior user state immediately.
    boot_fn = _between(html, "async function bootAs(", "function openReviewModal(")
    mint_pos = boot_fn.index("await mintToken(")
    assert boot_fn.index("const epoch = ++sessionEpoch;") < mint_pos
    assert boot_fn.index("abortPendingRequests();") < mint_pos
    assert boot_fn.index("bearerToken = null;") < mint_pos
    assert boot_fn.index("returnsList = [];") < mint_pos
    assert boot_fn.index("activeReturn = null;") < mint_pos
    assert boot_fn.index("closeReview();") < mint_pos
    assert boot_fn.index("closeNr();") < mint_pos

    # loadManager and openReturn abort superseded calls and verify epoch + request sequence.
    load_mgr = _between(html, "async function loadManager(", "function sortReturns(")
    assert "if (managerAbortController) managerAbortController.abort();" in load_mgr
    assert "const reqSeq = ++managerReqSeq;" in load_mgr
    assert "if (epoch !== sessionEpoch || reqSeq !== managerReqSeq) return false;" in load_mgr

    open_ret = _between(html, "async function openReturn(", "function loadDraftFromActive(")
    assert "if (returnAbortController) returnAbortController.abort();" in open_ret
    assert "const reqSeq = ++returnReqSeq;" in open_ret
    assert "if (epoch !== sessionEpoch || reqSeq !== returnReqSeq) return false;" in open_ret
    assert "if (!o.force && !confirmDiscardUnsaved(" in open_ret


def test_modals_preserve_inputs_and_render_inline_errors() -> None:
    html = render_desktop_ui()

    review_modal = _between(html, 'id="reviewModal"', 'id="newReturnModal"')
    assert 'id="reviewError"' in review_modal
    nr_modal = _between(html, 'id="newReturnModal"', "<script>")
    assert 'id="newReturnError"' in nr_modal

    # Review modal warns before discarding edits, closes only after success, and renders errors inline.
    review_confirm = _between(
        html,
        '$("reviewConfirm").addEventListener("click", async () => {',
        "// New Return modal",
    )
    assert 'confirmDiscardUnsaved("submit a review decision")' in review_confirm
    assert review_confirm.index("await api(") < review_confirm.index("closeReview();")
    assert 'showModalError("reviewError", err.message)' in review_confirm

    # New Return modal closes only after success, renders errors inline, and keeps dirty return open.
    nr_confirm = _between(
        html,
        '$("newReturnConfirm").addEventListener("click", async () => {',
        "// Keyboard shortcuts",
    )
    assert nr_confirm.index("await api(") < nr_confirm.index("closeNr();")
    assert 'showModalError("newReturnError", err.message)' in nr_confirm
    assert "if (dirtyFields.size > 0)" in nr_confirm


@pytest.mark.asyncio
async def test_ui_route_preserves_offline_and_dom_safety_invariants(make_client: Any) -> None:
    async with make_client("cch") as client:
        resp = await client.get(f"{HOST_BASE}/ui")
        assert resp.status_code == 200
        html = resp.text
        for forbidden in (
            "http://",
            "https://",
            "localStorage",
            "sessionStorage",
            "document.cookie",
            "innerHTML",
            "outerHTML",
            "document.write",
        ):
            assert forbidden not in html
        assert "./_emulator/tokens" in html
        assert "./_emulator/reset" in html
        assert 'id="reviewError"' in html
        assert 'id="newReturnError"' in html
