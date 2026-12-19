"""Regression tests for Drake desktop UI unsaved-edit, identity-switch, and modal handling."""

from __future__ import annotations

import re
from typing import Any

import pytest

from emulators.testing.helpers import bearer, mint

API = "https://drake.emulators.local"
ADMIN_HEADERS = bearer("drake_halcyon_local")


def _extract_inline_script(html_body: str) -> str:
    matches = re.findall(r"<script>(.*?)</script>", html_body, re.DOTALL)
    assert len(matches) == 1, f"Expected 1 inline <script> block, found {len(matches)}"
    return matches[0]


def _extract_js_block(script: str, header: str) -> str:
    idx = script.index(header)
    brace_start = script.index("{", idx + len(header))
    depth = 0
    i = brace_start
    length = len(script)
    while i < length:
        ch = script[i]
        if ch in ('"', "'"):
            quote = ch
            i += 1
            while i < length:
                if script[i] == "\\":
                    i += 2
                    continue
                if script[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if script[i : i + 2] == "//":
            nl = script.find("\n", i + 2)
            i = length if nl == -1 else nl + 1
            continue
        if script[i : i + 2] == "/*":
            end = script.find("*/", i + 2)
            assert end != -1, "Unterminated block comment in inline script"
            i = end + 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return script[brace_start : i + 1]
        i += 1
    raise AssertionError(f"Unclosed block for header: {header}")


def _assert_balanced_delimiters(script: str) -> None:
    pairs = {"}": "{", ")": "(", "]": "["}
    stack: list[str] = []
    i = 0
    length = len(script)
    while i < length:
        ch = script[i]
        if ch in ('"', "'"):
            quote = ch
            i += 1
            while i < length:
                if script[i] == "\\":
                    i += 2
                    continue
                if script[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if script[i : i + 2] == "//":
            nl = script.find("\n", i + 2)
            i = length if nl == -1 else nl + 1
            continue
        if script[i : i + 2] == "/*":
            end = script.find("*/", i + 2)
            assert end != -1, "Unterminated block comment in inline script"
            i = end + 2
            continue
        if ch in ("{", "(", "["):
            stack.append(ch)
        elif ch in pairs:
            assert stack and stack[-1] == pairs[ch], f"Mismatched delimiter {ch!r} at offset {i}"
            stack.pop()
        i += 1
    assert not stack, f"Unclosed delimiters remaining in inline script: {stack}"


@pytest.mark.asyncio
async def test_ui_unsaved_edits_and_locked_guards(make_client: Any) -> None:
    async with make_client("drake") as client:
        resp = await client.get(f"{API}/ui")
        assert resp.status_code == 200
        html_body = resp.text

    # Preserve offline/XSS/storage invariants
    for forbidden in (
        "http://",
        "https://",
        "innerHTML",
        "localStorage",
        "sessionStorage",
        "document.cookie",
    ):
        assert forbidden not in html_body

    assert 'id="banner-unsaved"' in html_body
    script = _extract_inline_script(html_body)
    _assert_balanced_delimiters(script)

    # Save preserves unsaved edits on other screens via applyServerReturn(res.data, [code])
    save_fn = _extract_js_block(script, "async function saveCurrentScreen()")
    assert "applyServerReturn(res.data, [code])" in save_fn
    assert "state.draft = deepClone(" not in save_fn
    assert 'ret.status === "review_ready"' in save_fn

    # Workflow actions block when unsaved edits exist and never blindly overwrite state.draft
    calc_fn = _extract_js_block(script, "async function calculateReturn()")
    assert 'guardUnsavedEdits("calculating")' in calc_fn
    assert 'ret.status === "review_ready"' in calc_fn
    assert "applyServerReturn(res.data, [])" in calc_fn
    assert "state.draft = deepClone(" not in calc_fn

    ready_fn = _extract_js_block(script, "async function markReviewReady(notes)")
    assert 'guardUnsavedEdits("marking Review Ready")' in ready_fn
    assert "applyServerReturn(res.data, [])" in ready_fn
    assert "state.draft = deepClone(" not in ready_fn

    reopen_fn = _extract_js_block(script, "async function reopenReturn()")
    assert 'guardUnsavedEdits("reopening the return")' in reopen_fn
    assert "applyServerReturn(res.data, [])" in reopen_fn
    assert "state.draft = deepClone(" not in reopen_fn

    # Toolbar and Screen 90 disable recalculation while return is locked (review_ready)
    toolbar_fn = _extract_js_block(script, "function updateToolbarButtons()")
    assert "els.btnCalc.disabled = !(ret && !locked);" in toolbar_fn
    screen90_fn = _extract_js_block(script, "function renderScreen90()")
    assert "disabled: locked" in screen90_fn

    # Filtering to 0 matches does not wipe an open return's unsaved draft
    load_fn = _extract_js_block(script, "async function loadReturns(autoOpenFirst, expectedEpoch)")
    assert "else if (autoOpenFirst && state.returns.length === 0)" in load_fn

    # Return switch and preparer switch guard unsaved edits
    open_fn = _extract_js_block(script, "async function openReturn(returnId, announce, opts)")
    assert "hasUnsavedEdits()" in open_fn
    assert "confirmDiscardUnsaved(" in open_fn

    prep_change = _extract_js_block(script, 'els.preparerSelect.addEventListener("change", () =>')
    assert "hasUnsavedEdits()" in prep_change
    assert "confirmDiscardUnsaved(" in prep_change
    assert "els.preparerSelect.value =" in prep_change


@pytest.mark.asyncio
async def test_ui_identity_switch_stale_response_guards(make_client: Any) -> None:
    async with make_client("drake") as client:
        resp = await client.get(f"{API}/ui")
        assert resp.status_code == 200
        script = _extract_inline_script(resp.text)

        # mintTokenForUser returns token data without mutating global authToken directly
        mint_fn = _extract_js_block(script, "async function mintTokenForUser(userId, signal)")
        assert "authToken =" not in mint_fn

        # bootAsUser increments sessionEpoch, aborts prior requests, clears authToken, and checks epoch
        boot_fn = _extract_js_block(script, "async function bootAsUser(userId)")
        assert "sessionEpoch += 1;" in boot_fn
        assert "sessionAbortController.abort();" in boot_fn
        assert "new AbortController()" in boot_fn
        assert "authToken = null;" in boot_fn
        assert "if (isStaleSession(epoch)) return;" in boot_fn
        assert "if (sess.aborted || isStaleSession(epoch)) return;" in boot_fn
        assert "await loadReturns(true, epoch);" in boot_fn

        # loadReturns and openReturn discard aborted, stale-epoch, or out-of-order responses
        load_fn = _extract_js_block(script, "async function loadReturns(autoOpenFirst, expectedEpoch)")
        assert "if (res.aborted || isStaleSession(epoch) || reqSeq !== listRequestSeq)" in load_fn

        open_fn = _extract_js_block(script, "async function openReturn(returnId, announce, opts)")
        assert "if (res.aborted || isStaleSession(epoch) || reqSeq !== openRequestSeq)" in open_fn

        # Mutating actions also discard stale-session responses
        for header in (
            "async function saveCurrentScreen()",
            "async function calculateReturn()",
            "async function markReviewReady(notes)",
            "async function reopenReturn()",
            'els.newReturnForm.addEventListener("submit", async (ev) =>',
        ):
            body = _extract_js_block(script, header)
            assert "if (res.aborted || isStaleSession(epoch)) return;" in body

        # Verify backend identity switch contract (p001 authorized vs p007 unauthorized)
        p001_hdr = bearer(await mint(client, API, user="p001"))
        p007_hdr = bearer(await mint(client, API, user="p007"))
        r_admin = await client.get(f"{API}/api/v1/returns", headers=p001_hdr)
        r_unauth = await client.get(f"{API}/api/v1/returns", headers=p007_hdr)
        assert r_admin.status_code == 200
        assert r_admin.json()["count"] == 10
        assert r_unauth.status_code == 403


@pytest.mark.asyncio
async def test_ui_new_return_modal_error_and_preservation(make_client: Any) -> None:
    async with make_client("drake") as client:
        resp = await client.get(f"{API}/ui")
        assert resp.status_code == 200
        html_body = resp.text

        # Inline error banner lives inside #new-return-form with role="alert"
        modal_idx = html_body.index('id="new-return-form"')
        modal_end = html_body.index("</form>", modal_idx)
        modal_html = html_body[modal_idx:modal_end]
        assert 'id="new-return-error"' in modal_html
        assert 'role="alert"' in modal_html
        assert 'id="btn-submit-new-return"' in modal_html

        script = _extract_inline_script(html_body)
        submit_fn = _extract_js_block(script, 'els.newReturnForm.addEventListener("submit", async (ev) =>')

        # On error: inline error shown, modal NOT closed and form NOT reset
        err_branch_idx = submit_fn.index("if (!res.ok)")
        close_idx = submit_fn.index("closeNewReturnModal();")
        reset_idx = submit_fn.index("els.newReturnForm.reset();")
        assert err_branch_idx < close_idx
        assert err_branch_idx < reset_idx
        err_branch = submit_fn[err_branch_idx:close_idx]
        assert "setNewReturnError(msg);" in err_branch
        assert "return;" in err_branch

        # On success while current return has unsaved edits: preserve current draft
        assert "const keepCurrentDirty = hasUnsavedEdits();" in submit_fn
        assert "if (!keepCurrentDirty)" in submit_fn

        # Background shortcuts do not fire or reset modal while modal is open
        keydown_fn = _extract_js_block(script, 'document.addEventListener("keydown", (ev) =>')
        assert 'if (els.modal.classList.contains("open"))' in keydown_fn

        # Real backend round-trip: invalid DOB & state -> 422 error message; corrected -> 201 Created
        r_bad_dob = await client.post(
            f"{API}/api/v1/returns",
            headers=ADMIN_HEADERS,
            json={
                "first_name": "Ada",
                "last_name": "Lovelace",
                "date_of_birth": "1985/06/15",
                "state": "IL",
            },
        )
        assert r_bad_dob.status_code == 422
        assert "YYYY-MM-DD" in r_bad_dob.json()["error"]["message"]

        r_bad_state = await client.post(
            f"{API}/api/v1/returns",
            headers=ADMIN_HEADERS,
            json={
                "first_name": "Ada",
                "last_name": "Lovelace",
                "date_of_birth": "1985-06-15",
                "state": "I",
            },
        )
        assert r_bad_state.status_code == 422
        assert "2-letter" in r_bad_state.json()["error"]["message"]

        r_ok = await client.post(
            f"{API}/api/v1/returns",
            headers=ADMIN_HEADERS,
            json={
                "first_name": "Ada",
                "last_name": "Lovelace",
                "date_of_birth": "1985-06-15",
                "state": "IL",
            },
        )
        assert r_ok.status_code == 201
        created = r_ok.json()
        assert created["screens"]["1"]["first_name"] == "Ada"
        assert created["screens"]["1"]["state"] == "IL"


@pytest.mark.asyncio
async def test_multi_screen_sequential_save_contract(make_client: Any) -> None:
    """Verify sequential screen saves (Screen 20 then Screen 1) keep both edits cleanly."""
    async with make_client("drake") as client:
        r0 = await client.get(f"{API}/api/v1/returns/DRK-2025-001", headers=ADMIN_HEADERS)
        assert r0.status_code == 200
        v0 = r0.json()["version"]

        r_s20 = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/20",
            headers=ADMIN_HEADERS,
            json={"ira_deduction": "1500.00", "expected_version": v0},
        )
        assert r_s20.status_code == 200
        v1 = r_s20.json()["version"]
        assert v1 == v0 + 1
        assert r_s20.json()["screens"]["20"]["ira_deduction"] == "1500.00"

        r_s1 = await client.put(
            f"{API}/api/v1/returns/DRK-2025-001/screens/1",
            headers=ADMIN_HEADERS,
            json={"city": "Boston", "expected_version": v1},
        )
        assert r_s1.status_code == 200
        final = r_s1.json()
        assert final["screens"]["1"]["city"] == "Boston"
        assert final["screens"]["20"]["ira_deduction"] == "1500.00"
