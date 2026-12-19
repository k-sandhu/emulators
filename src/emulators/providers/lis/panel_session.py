"""Interactive 24x80 panel session engine for native 3270/5250 LIS terminals."""

from __future__ import annotations

import math
import re
import shlex
import unicodedata
from dataclasses import dataclass
from io import StringIO
from typing import Any

import httpx

from .panel import COLS, ROW, ROWS, Aid, Panel

VALID_MODES = ("5250", "3270")
VALID_CONDITIONS = ("acceptable", "hemolyzed", "lipemic", "qns", "clotted")
VALID_STATUSES = ("ordered", "collected", "in_lab", "preliminary", "final", "amended", "cancelled")
VALID_PRIORITIES = ("routine", "stat", "asap")

WORKLIST_PAGE_SIZE = 10
RESULTS_PAGE_SIZE = 8
CUSTODY_PAGE_SIZE = 4
LABEL_MAX_WIDTH = 9
BODY_ROWS = 18  # Rows 3..20 inclusive (1-based).

_NUMERIC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_DIGITS_RE = re.compile(r"^\d+$")
_ACC_PREFIX_RE = re.compile(r"^ACC-", re.IGNORECASE)
_ORDER_PREFIX_RE = re.compile(r"^ord[-_]", re.IGNORECASE)
_SPEC_PREFIX_RE = re.compile(r"^spec[-_]", re.IGNORECASE)
_LOOKUP_PREFIX_RE = re.compile(r"^(?:ACC-|ord[-_]|spec[-_])", re.IGNORECASE)
_CLINICAL_PATH = re.compile(
    r"v1/(?:orders|specimens|patients)(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?(?:/results|/verify|/custody|/receive)?"
)

_RECEIVE_OPT_KEYS = frozenset({"cond", "condition", "vol", "volume_ml", "loc", "storage", "notes"})
_RESULT_OPT_KEYS = frozenset({"inst", "instrument_id", "notes"})
_VERIFY_OPT_KEYS = frozenset({"by", "verified_by", "comments", "notes"})

_SCREEN_IDS: dict[str, dict[str, str]] = {
    "5250": {
        "signon": "SIGNON",
        "worklist": "WRKLAB",
        "lookup": "DSPACCN",
        "detail": "DSPORD",
        "results": "DSPRSLT",
        "receive": "RCVSPEC",
        "verify": "VRFYORD",
        "confirm": "CONFIRM",
        "help": "HLPKBD",
    },
    "3270": {
        "signon": "LISSIGN",
        "worklist": "LISWORK",
        "lookup": "LISACCN",
        "detail": "LISORD",
        "results": "LISRSLT",
        "receive": "LISRCV",
        "verify": "LISVFY",
        "confirm": "LISCONF",
        "help": "LISHELP",
    },
}

_FKEY_ACTIONS: dict[str, dict[str, str]] = {
    "5250": {
        "F1": "help",
        "F2": "worklist",
        "F3": "exit",
        "F4": "lookup",
        "F5": "refresh",
        "F6": "switch_mode",
        "F7": "page_up",
        "F8": "page_down",
        "F9": "verify",
        "F10": "receive",
        "F11": "results",
        "F12": "cancel",
    },
    "3270": {
        "F1": "help",
        "F2": "lookup",
        "F3": "exit",
        "F4": "results",
        "F5": "receive",
        "F6": "verify",
        "F7": "page_up",
        "F8": "page_down",
        "F9": "switch_mode",
        "F10": "refresh",
        "F11": "signoff",
        "F12": "cancel",
    },
}

_FKEY_HINT_BAR: dict[str, str] = {
    "5250": "F1Hlp F2Wrk F3Ext F4Lkp F5Rfr F6:3270 F7Up F8Dn F9Vfy F10Rcv F11Res F12Can",
    "3270": "PF: 1Hlp 2Lkp 3End 4Res 5Rcv 6Vfy 7Up 8Dn 9:5250 10Rfr 11Off 12Can",
}

_VALID_AID_KEYS = frozenset({"ENTER", "CLEAR", "PGUP", "PGDN", "UNKNOWN", *(f"F{i}" for i in range(1, 13))})

_GLOBAL_VERBS = frozenset(
    {
        "WRK",
        "WORK",
        "LIST",
        "WRKLAB",
        "TOP",
        "UP",
        "PGUP",
        "BACK",
        "DOWN",
        "PGDN",
        "NEXT",
        "HELP",
        "HLP",
        "?",
        "SIGNOFF",
        "LOGOFF",
        "BYE",
        "MODE",
        "3270",
        "5250",
        "REFRESH",
        "RFR",
        "CLEAR",
        "CANCEL",
        "CAN",
        "FLT",
        "FILTER",
        "ACC",
        "LOOKUP",
        "DET",
        "DETAIL",
        "ORD",
        "RES",
        "RSLT",
        "RESULTS",
        "RCV",
        "RECEIVE",
        "VFY",
        "VERIFY",
        "ADD",
        "POST",
        "SET",
        "RESULT",
        "GO",
        "5",
        "2",
        "3",
        "4",
        "S",
        "D",
        "R",
        "C",
        "V",
    }
)


@dataclass(frozen=True)
class _ApiError:
    status: int
    code: str
    message: str


@dataclass(frozen=True)
class _PendingMutation:
    kind: str  # "receive" | "result" | "verify"
    title: str
    endpoint: str
    payload: dict[str, Any]
    summary: tuple[str, ...]
    return_screen: str
    order_id: str | None = None
    specimen_id: str | None = None


def _cp037(value: Any) -> str:
    """Normalize dynamic text to single-line printable CP037 text, preserving Latin-1 accents."""
    if value is None:
        return "-"
    raw = unicodedata.normalize("NFC", str(value).replace("\r\n", "\n"))
    chars: list[str] = []
    for ch in raw:
        if ch in "\r\n\t\u00a0":
            chars.append(" ")
            continue
        if not ch.isprintable():
            chars.append("?")
            continue
        try:
            encoded = ch.encode("cp037")
        except UnicodeEncodeError:
            chars.append("?")
            continue
        if len(encoded) == 1 and 0x40 <= encoded[0] <= 0xFE:
            chars.append(ch)
        else:
            chars.append("?")
    return "".join(chars)


def _pad(text: str, width: int = COLS) -> str:
    clean = _cp037(text)
    if len(clean) >= width:
        return clean[:width]
    return clean + (" " * (width - len(clean)))


def _stamp(iso: Any) -> str:
    if not iso:
        return "-"
    return _cp037(iso).replace("T", " ").replace("Z", "")[:16]


def _date_short(iso: Any) -> str:
    if not iso:
        return "-"
    return _cp037(iso)[:10]


def _storage_text(loc: Any) -> str:
    if not isinstance(loc, dict):
        return "-"
    parts = [_cp037(loc.get(k)) for k in ("rack", "box", "slot") if loc.get(k)]
    return "/".join(parts) if parts else "-"


def _redact(text: str, secret: str | None) -> str:
    raw = str(text)
    if secret:
        raw = raw.replace(secret, "[REDACTED]")
    return _cp037(raw)


def _error_text(err: _ApiError) -> str:
    """Include the HTTP status code when not already present in the error code or message."""
    if err.status and str(err.status) not in err.code and str(err.status) not in err.message:
        return f"HTTP {err.status}: {err.message}"
    return err.message


def _first_order_id(data: dict[str, Any] | None) -> str | None:
    items = (data or {}).get("data")
    if isinstance(items, list) and items and isinstance(items[0], dict) and items[0].get("order_id"):
        return str(items[0]["order_id"])
    return None


def _split_tokens(raw: str) -> list[str]:
    """Allow unquoted free text, but never absorb an ID after a closing quote."""
    stream = StringIO(raw)
    lexer = shlex.shlex(stream, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens: list[str] = []
    free_text = False
    start = 0
    for token in lexer:
        # shlex decodes quotes. Keep the original span to distinguish notes=ok
        # from notes="ok" even when the quoted text is only one word.
        end = stream.tell()
        spelling = raw[start:end].strip()
        start = end
        key, sep, _ = token.partition("=")
        if free_text and not sep:
            if _LOOKUP_PREFIX_RE.match(token) or _DIGITS_RE.fullmatch(token):
                raise ValueError("Ambiguous target in unquoted text")
            tokens[-1] += " " + token
            continue
        tokens.append(token)
        free_text = bool(
            sep
            and key.lower() in ("notes", "comments")
            and not spelling.partition("=")[2].startswith(("'", '"'))
        )
    return tokens


def _parse_kv_and_args(tokens: list[str]) -> tuple[list[str], dict[str, str]]:
    """Separate positional tokens from named options after tokenization."""
    positional: list[str] = []
    opts: dict[str, str] = {}
    for tok in tokens:
        if "=" in tok:
            key, val = tok.split("=", 1)
            opts[key.strip().lower()] = val.strip()
        else:
            positional.append(tok)
    return positional, opts


def _parse_value(raw: str) -> float | str:
    if _NUMERIC_RE.match(raw):
        return float(raw)
    return raw


class PanelSession:
    """Stateful 24x80 LIS workflow shared by native TN3270 and TN5250 transports."""

    def __init__(self, client: httpx.AsyncClient, mode: str) -> None:
        if mode not in VALID_MODES:
            raise ValueError(f"Unsupported terminal mode {mode!r}; expected '3270' or '5250'.")
        self._client = client
        self._mode = mode
        self._screen = "signon"
        self._prev_screen = "worklist"
        self._api_key: str | None = None

        self._orders: list[dict[str, Any]] = []
        self._total_orders = 0
        self._has_more = False
        self._next_cursor: str | None = None
        self._cursor_stack: list[str | None] = [None]
        self._filters: dict[str, str] = {"status": "", "priority": "", "patient_mrn": ""}

        self._selected_order_id = ""
        self._order_detail: dict[str, Any] | None = None
        self._patient_detail: dict[str, Any] | None = None
        self._specimen_detail: dict[str, Any] | None = None
        self._custody_log: list[dict[str, Any]] = []
        self._custody_page = 0
        self._order_results: list[dict[str, Any]] = []
        self._results_page = 0
        self._receive_specimen_id = ""
        self._verify_order_id = ""
        self._last_alerts: list[dict[str, Any]] = []
        self._pending: _PendingMutation | None = None

        self._status_code = "[RDY]"
        self._status_msg = "Enter hidden LIS API key and press ENTER (F1=Help, F3=Exit)."

    def initial(self) -> Panel:
        """Return the initial hidden sign-on panel synchronously."""
        return self._render()

    async def handle(self, aid: Aid) -> Panel | None:
        """Process one terminal AID input and return the next Panel, or None to disconnect."""
        key = aid.key if aid.key in _VALID_AID_KEYS else "UNKNOWN"
        text = aid.text if isinstance(aid.text, str) else ""

        if key == "UNKNOWN":
            self._set_status("[AID]", f"Unrecognized attention key {aid.key!r}.")
            return self._render()

        if self._screen == "signon":
            return await self._handle_signon(key, text)

        if self._screen == "help":
            return await self._handle_help(key)

        if self._screen == "confirm":
            return await self._handle_confirm(key, text)

        if key == "ENTER":
            return await self._handle_enter(text)
        if key == "CLEAR":
            return await self._handle_action("refresh")
        if key == "PGUP":
            return await self._handle_action("page_up")
        if key == "PGDN":
            return await self._handle_action("page_down")

        action = _FKEY_ACTIONS[self._mode].get(key)
        if action:
            return await self._handle_action(action)
        self._set_status("[AID]", f"Key {key} is not mapped in {self._mode} mode.")
        return self._render()

    # -- Auth & session lifecycle ---------------------------------------------------------

    def _clear_active_order(self) -> None:
        self._selected_order_id = ""
        self._order_detail = None
        self._patient_detail = None
        self._specimen_detail = None
        self._custody_log = []
        self._custody_page = 0
        self._order_results = []
        self._results_page = 0
        self._receive_specimen_id = ""
        self._verify_order_id = ""
        self._last_alerts = []
        self._pending = None

    def _clear_session(self) -> None:
        self._api_key = None
        self._orders = []
        self._total_orders = 0
        self._has_more = False
        self._next_cursor = None
        self._cursor_stack = [None]
        self._filters = {"status": "", "priority": "", "patient_mrn": ""}
        self._clear_active_order()
        self._prev_screen = "worklist"
        self._screen = "signon"

    def _set_status(self, code: str, message: str) -> None:
        self._status_code = _cp037(code)
        self._status_msg = _cp037(message)

    def _go(self, screen: str) -> None:
        if screen not in ("help", "confirm"):
            self._pending = None
        if self._screen != screen and self._screen not in ("help", "confirm"):
            self._prev_screen = self._screen
        if screen != "help" and self._prev_screen == "confirm":
            self._prev_screen = "worklist"
        self._screen = screen

    def _require_auth(self) -> bool:
        if not self._api_key:
            self._clear_session()
            self._set_status("[AUTH]", "Sign on required. Enter hidden LIS API key.")
            return False
        return True

    def _handle_unauthorized(self, err: _ApiError) -> None:
        self._clear_session()
        self._set_status(f"[{err.code}]", f"Session unauthorized: {_error_text(err)}. Sign on again.")

    async def _request(
        self,
        method: str,
        rel_path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        api_key_override: str | None = None,
    ) -> tuple[dict[str, Any] | None, _ApiError | None]:
        """Issue an authenticated X-API-Key request against the supplied LIS AsyncClient."""
        key = api_key_override if api_key_override is not None else self._api_key
        if not key:
            return None, _ApiError(401, "UNAUTHORIZED", "Missing LIS API key.")
        if not _CLINICAL_PATH.fullmatch(rel_path):
            return None, _ApiError(400, "INVALID_ID", "Use a valid clinical record ID.")
        if not key.isascii() or not key.isprintable():
            return None, _ApiError(401, "UNAUTHORIZED", "Expected an ASCII lab key.")

        headers = {"Accept": "application/json", "X-API-Key": key}
        try:
            resp = await self._client.request(
                method,
                rel_path,
                params=params,
                json=json_body,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            detail = _redact(f"{type(exc).__name__}: {exc}", key)
            return None, _ApiError(0, "CONN_ERR", f"Request failed ({detail}).")

        payload: Any = None
        if resp.content:
            try:
                payload = resp.json()
            except ValueError:
                payload = None

        if not resp.is_success:
            if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                raw_err = payload["error"]
                code = _redact(str(raw_err.get("code") or f"HTTP_{resp.status_code}"), key)
                msg = _redact(
                    str(raw_err.get("message") or f"HTTP {resp.status_code} error."),
                    key,
                )
            else:
                code = f"HTTP_{resp.status_code}"
                msg = _redact(resp.reason_phrase or f"Request failed with HTTP {resp.status_code}.", key)
            return None, _ApiError(resp.status_code, code, msg)

        if payload is None:
            return {}, None
        if not isinstance(payload, dict):
            return None, _ApiError(resp.status_code, "BAD_RESP", "Unexpected non-object JSON response.")
        return payload, None

    # -- Screen handlers ------------------------------------------------------------------

    async def _handle_signon(self, key: str, text: str) -> Panel | None:
        if key == "F1":
            self._prev_screen = "signon"
            self._screen = "help"
            self._set_status("[HELP]", "Viewing key hints for 5250 and 3270 modes.")
            return self._render()
        if key == "F3" or (self._mode == "3270" and key == "F11"):
            self._clear_session()
            return None
        if key == _mode_switch_key(self._mode):
            self._switch_mode()
            return self._render()
        if key == "CLEAR":
            self._set_status("[RDY]", "Enter hidden LIS API key and press ENTER (F1=Help, F3=Exit).")
            return self._render()
        if key != "ENTER":
            self._set_status("[AUTH]", "Sign on first: enter hidden API key and press ENTER.")
            return self._render()

        candidate = text.strip()
        if not candidate:
            self._set_status("[VAL]", "API key is required to sign on.")
            return self._render()

        data, err = await self._request(
            "GET",
            "v1/orders",
            params={"limit": WORKLIST_PAGE_SIZE},
            api_key_override=candidate,
        )
        if err is not None:
            self._api_key = None
            safe_msg = _redact(_error_text(err), candidate)
            self._set_status(f"[{err.code}]", f"Sign-on rejected: {safe_msg}")
            return self._render()

        assert data is not None
        self._api_key = candidate
        self._apply_worklist_page(data)
        self._screen = "worklist"
        self._prev_screen = "worklist"
        self._set_status("[OK]", f"Signed on. Loaded {len(self._orders)} of {self._total_orders} order(s).")
        return self._render()

    async def _handle_help(self, key: str) -> Panel | None:
        if key == _mode_switch_key(self._mode):
            self._switch_mode()
            return self._render()
        if self._mode == "3270" and key == "F11":
            self._clear_session()
            return None
        if key in ("F3", "F12", "ENTER", "CLEAR"):
            if not self._api_key:
                self._screen = "signon"
                self._set_status("[RDY]", "Enter hidden LIS API key and press ENTER (F1=Help, F3=Exit).")
                return self._render()
            target = self._prev_screen
            if self._pending is not None and target == "confirm":
                if key == "F3":
                    self._pending = None
                    self._prev_screen = "worklist"
                    self._screen = "worklist"
                    await self._load_worklist(reset_page=False)
                else:
                    self._screen = "confirm"
                    self._set_status("[CONF]", "Type YES to confirm or NO / F12 to cancel.")
            elif key == "F3" and target != "worklist":
                self._pending = None
                self._prev_screen = "worklist"
                self._screen = "worklist"
                await self._load_worklist(reset_page=False)
            else:
                if target in ("signon", "confirm"):
                    target = "worklist"
                self._pending = None
                self._screen = target
                self._set_status("[OK]", f"Returned to {_SCREEN_IDS[self._mode][self._screen]}.")
            return self._render()
        if key == "F1":
            self._set_status("[HELP]", "Press F12, F3, or ENTER to return from Help.")
            return self._render()
        action = _FKEY_ACTIONS[self._mode].get(key)
        if action and self._api_key:
            if action not in ("switch_mode", "help", "page_up", "page_down"):
                self._pending = None
                if self._prev_screen == "confirm":
                    self._prev_screen = "worklist"
            return await self._handle_action(action)
        self._set_status("[HELP]", "Press F12, F3, or ENTER to return from Help.")
        return self._render()

    async def _handle_confirm(self, key: str, text: str) -> Panel | None:
        if key == "F1":
            self._prev_screen = "confirm"
            self._screen = "help"
            return self._render()
        if self._mode == "3270" and key == "F11":
            self._clear_session()
            return None
        if key == "F12":
            return self._abort_pending("Mutation cancelled; no changes sent.")
        if key == "F3":
            self._pending = None
            self._prev_screen = "worklist"
            if not self._require_auth():
                return self._render()
            self._screen = "worklist"
            await self._load_worklist(reset_page=False)
            return self._render()
        if key == _mode_switch_key(self._mode):
            self._switch_mode()
            return self._render()
        if key != "ENTER":
            self._set_status("[CONF]", "Type YES to confirm or NO / F12 to cancel.")
            return self._render()

        answer = text.strip().upper()
        if answer in ("SIGNOFF", "LOGOFF", "BYE"):
            self._clear_session()
            return None
        if answer in ("NO", "N", "CANCEL", "ABORT"):
            return self._abort_pending("Mutation cancelled; no changes sent.")
        if answer not in ("YES", "Y"):
            self._set_status("[CONF]", "Confirm required: enter YES to execute or NO / F12 to cancel.")
            return self._render()

        pending = self._pending
        self._pending = None
        if pending is None:
            self._go("worklist")
            self._set_status("[OK]", "No pending action.")
            return self._render()

        return await self._execute_pending(pending)

    def _abort_pending(self, message: str) -> Panel:
        target = self._pending.return_screen if self._pending is not None else "worklist"
        self._pending = None
        self._go(target if target in _SCREEN_IDS[self._mode] else "worklist")
        self._set_status("[CAN]", message)
        return self._render()

    async def _execute_pending(self, pending: _PendingMutation) -> Panel:
        if not self._require_auth():
            return self._render()

        data, err = await self._request("POST", pending.endpoint, json_body=pending.payload)
        if err is not None:
            if err.status == 401:
                self._handle_unauthorized(err)
                return self._render()
            self._go(pending.return_screen)
            self._set_status(f"[{err.code}]", _error_text(err))
            return self._render()

        assert data is not None
        if pending.kind == "receive":
            self._specimen_detail = data
            oid = str(data.get("order_id") or pending.order_id or "")
            sid = str(data.get("id") or pending.specimen_id or "") or None
            if oid:
                ok = await self._load_order_bundle(oid, "receive", specimen_id=sid, quiet=True)
                if not self._api_key:
                    return self._render()
                if not ok:
                    self._go("receive")
            else:
                self._go("receive")
            loc = _storage_text(data.get("storage_location"))
            self._set_status(
                "[RCV]",
                f"Specimen {_cp037(data.get('id'))} received ({_cp037(data.get('condition'))}) at {loc}.",
            )
            return self._render()

        if pending.kind == "result":
            alerts = data.get("critical_alerts")
            self._last_alerts = list(alerts) if isinstance(alerts, list) else []
            oid = pending.order_id or str(data.get("order_id") or "")
            if oid:
                ok = await self._load_order_bundle(oid, "results", quiet=True)
                if not self._api_key:
                    return self._render()
                if not ok:
                    self._go("results")
            else:
                self._go("results")
            if self._last_alerts:
                self._set_status(
                    "[CRIT]",
                    f"Result saved with {len(self._last_alerts)} CRITICAL alert(s)! Read-back required.",
                )
            else:
                self._set_status("[SAVED]", "Result recorded.")
            return self._render()

        # Verify
        order = data.get("order")
        results = data.get("results")
        if isinstance(order, dict):
            self._order_detail = order
            self._selected_order_id = str(order.get("id") or "")
            self._verify_order_id = self._selected_order_id
        if isinstance(results, list):
            self._order_results = results
        oid = pending.order_id or (str(order.get("id")) if isinstance(order, dict) else "")
        if oid:
            ok = await self._load_order_bundle(oid, "detail", quiet=True)
            if not self._api_key:
                return self._render()
            if not ok:
                self._go("detail")
        else:
            self._go("detail")
        acc = _cp037((self._order_detail or {}).get("accession_number"))
        verifier = _cp037((self._order_detail or {}).get("verified_by") or "system")
        self._set_status("[FINAL]", f"Order {acc} verified FINAL by {verifier}.")
        return self._render()

    async def _handle_action(self, action: str) -> Panel | None:
        if action == "switch_mode":
            self._switch_mode()
            return self._render()
        if action == "help":
            if self._screen != "help":
                self._prev_screen = self._screen
            self._screen = "help"
            self._set_status("[HELP]", "Viewing key hints for 5250 and 3270 modes.")
            return self._render()
        if action == "signoff":
            self._clear_session()
            return None
        if action == "cancel":
            self._pending = None
            if self._screen == "worklist":
                self._set_status("[OK]", "Already on worklist.")
                return self._render()
            back = self._prev_screen
            if back in ("signon", "confirm", "help"):
                back = "worklist"
            self._screen = back
            self._set_status("[CAN]", f"Returned to {_SCREEN_IDS[self._mode][back]}.")
            return self._render()
        if action == "exit":
            if self._screen == "worklist":
                self._clear_session()
                return None
            await self._load_worklist(reset_page=False)
            return self._render()

        if not self._require_auth():
            return self._render()

        if action == "worklist":
            await self._load_worklist(reset_page=False)
        elif action == "lookup":
            self._go("lookup")
            self._set_status("[RDY]", "Enter accession (ACC-...), order ID, specimen ID, or row #.")
        elif action == "refresh":
            await self._refresh_current()
        elif action == "page_up":
            await self._page_up()
        elif action == "page_down":
            await self._page_down()
        elif action == "results":
            await self._open_order_screen("results")
        elif action == "receive":
            if self._order_detail and not self._receive_specimen_id:
                self._receive_specimen_id = str(self._order_detail.get("specimen_id") or "")
            self._go("receive")
            self._set_status(
                "[RDY]",
                "Enter condition or RCV [id] [cond=...] [vol=...] [loc=R/B/S].",
            )
        elif action == "verify":
            if self._order_detail and not self._verify_order_id:
                self._verify_order_id = str(self._order_detail.get("id") or "")
            self._go("verify")
            self._set_status("[RDY]", "Enter GO or VFY [by=...] [comments=...] to stage verify.")
        return self._render()

    def _switch_mode(self) -> None:
        self._mode = "3270" if self._mode == "5250" else "5250"
        self._set_status("[MOD]", f"Switched to {self._mode} layout.")

    async def _refresh_current(self) -> None:
        if self._screen == "worklist":
            await self._load_worklist(reset_page=False)
        elif self._screen in ("detail", "results", "receive", "verify") and self._order_detail:
            sid = self._receive_specimen_id or None if self._screen == "receive" else None
            await self._load_order_bundle(str(self._order_detail["id"]), self._screen, specimen_id=sid)
        else:
            await self._load_worklist(reset_page=False)

    async def _page_up(self) -> None:
        if self._screen == "results":
            if self._results_page <= 0:
                self._set_status("[TOP]", "Already at first page of results.")
                return
            self._results_page -= 1
            self._set_status("[OK]", f"Results page {self._results_page + 1}.")
            return
        if self._screen == "detail":
            if self._custody_page <= 0:
                self._set_status("[TOP]", "Already at first custody page.")
                return
            self._custody_page -= 1
            self._set_status("[OK]", f"Custody page {self._custody_page + 1}.")
            return
        if self._screen != "worklist":
            self._set_status("[PGUP]", "Paging applies to worklist, results, and custody log.")
            return
        if len(self._cursor_stack) <= 1:
            self._set_status("[TOP]", "Already at first page of worklist.")
            return
        await self._load_worklist(reset_page=False, cursors=self._cursor_stack[:-1])

    async def _page_down(self) -> None:
        if self._screen == "results":
            max_page = max(0, (len(self._order_results) - 1) // RESULTS_PAGE_SIZE)
            if self._results_page >= max_page:
                self._set_status("[BOT]", "Already at last page of results.")
                return
            self._results_page += 1
            self._set_status("[OK]", f"Results page {self._results_page + 1}.")
            return
        if self._screen == "detail":
            max_page = max(0, (len(self._custody_log) - 1) // CUSTODY_PAGE_SIZE)
            if self._custody_page >= max_page:
                self._set_status("[BOT]", "Already at last custody page.")
                return
            self._custody_page += 1
            self._set_status("[OK]", f"Custody page {self._custody_page + 1}.")
            return
        if self._screen != "worklist":
            self._set_status("[PGDN]", "Paging applies to worklist, results, and custody log.")
            return
        if not self._has_more or not self._next_cursor:
            self._set_status("[BOT]", "Already at bottom of worklist.")
            return
        await self._load_worklist(reset_page=False, cursors=[*self._cursor_stack, self._next_cursor])

    async def _open_order_screen(self, target: str) -> None:
        oid = str((self._order_detail or {}).get("id") or self._selected_order_id or "")
        if not oid:
            self._go("lookup")
            self._set_status("[SEL]", "Select or look up an order first.")
            return
        await self._load_order_bundle(oid, target)

    # -- Command parsing ------------------------------------------------------------------

    def _is_direct_lookup_token(self, token: str) -> bool:
        if not token:
            return False
        if _LOOKUP_PREFIX_RE.match(token):
            return True
        return any(
            token in (o.get("id"), o.get("specimen_id"), o.get("accession_number")) for o in self._orders
        )

    async def _handle_enter(self, raw_text: str) -> Panel | None:
        cmd = raw_text.strip()
        if not cmd:
            if self._screen == "worklist" and not self._orders:
                await self._load_worklist(reset_page=False)
            return self._render()

        try:
            tokens = _split_tokens(cmd)
        except ValueError:
            self._set_status("[VAL]", "Check quotes. Put IDs before free text or quote notes/comments.")
            return self._render()
        head = tokens[0].upper()
        rest = tokens[1:]
        upper = cmd.upper()

        # Global commands available on every authenticated screen
        if upper in ("3270", "MODE 3270"):
            self._mode = "3270"
            self._set_status("[MOD]", "Switched to 3270 layout.")
            return self._render()
        if upper in ("5250", "MODE 5250"):
            self._mode = "5250"
            self._set_status("[MOD]", "Switched to 5250 layout.")
            return self._render()
        if head in ("HELP", "HLP", "?"):
            return await self._handle_action("help")
        if head in ("SIGNOFF", "LOGOFF", "BYE"):
            return await self._handle_action("signoff")
        if head in ("WRK", "WORK", "LIST", "WRKLAB"):
            await self._load_worklist(reset_page=False)
            return self._render()
        if head == "TOP":
            await self._load_worklist(reset_page=True)
            return self._render()
        if head in ("UP", "PGUP", "BACK"):
            await self._page_up()
            return self._render()
        if head in ("DOWN", "PGDN", "NEXT"):
            await self._page_down()
            return self._render()
        if head in ("REFRESH", "RFR", "CLEAR"):
            await self._refresh_current()
            return self._render()
        if head in ("CANCEL", "CAN"):
            return await self._handle_action("cancel")
        if head in ("FLT", "FILTER"):
            await self._apply_filter_command(rest)
            return self._render()
        if head in ("ACC", "LOOKUP"):
            if rest:
                await self._lookup_and_open(rest[0], "detail")
            else:
                self._go("lookup")
                self._set_status("[RDY]", "Enter accession (ACC-...), order ID, specimen ID, or row #.")
            return self._render()

        if len(tokens) == 1 and (
            self._is_direct_lookup_token(cmd)
            or (self._screen in ("worklist", "lookup") and _DIGITS_RE.fullmatch(cmd))
        ):
            target = self._screen if self._screen in ("receive", "verify") else "detail"
            await self._lookup_and_open(cmd, target)
            return self._render()

        # Screen-specific direct inputs take priority for shorthand mutations/lookups.
        if self._screen == "lookup" and head not in _GLOBAL_VERBS:
            await self._lookup_and_open(cmd, "detail")
            return self._render()

        if self._screen == "receive" and head not in _GLOBAL_VERBS:
            await self._handle_receive_args(tokens, direct_input=True)
            return self._render()

        if self._screen == "verify" and head not in _GLOBAL_VERBS:
            await self._handle_verify_args(tokens, direct_input=True)
            return self._render()

        if self._screen == "results" and head not in _GLOBAL_VERBS:
            self._stage_result_from_tokens(tokens)
            return self._render()

        # Row options (5250: 5/2/3/4, 3270: S/R/C/V, shared: D/R/V)
        if await self._try_row_option(head, rest):
            return self._render()

        if head in ("DET", "DETAIL", "ORD"):
            if rest:
                await self._lookup_and_open(rest[0], "detail")
            else:
                await self._open_order_screen("detail")
            return self._render()

        if head in ("RES", "RSLT", "RESULTS"):
            if rest:
                await self._lookup_and_open(rest[0], "results")
            else:
                await self._open_order_screen("results")
            return self._render()

        if head in ("RCV", "RECEIVE"):
            await self._handle_receive_command(rest)
            return self._render()

        if head in ("VFY", "VERIFY"):
            await self._handle_verify_command(rest)
            return self._render()

        if head in ("ADD", "POST", "SET", "RESULT"):
            self._stage_result_from_tokens(rest)
            return self._render()

        if head == "GO":
            if self._screen == "receive":
                self._stage_receive(self._receive_specimen_id, {})
            elif self._screen == "verify":
                self._stage_verify(self._verify_order_id, {})
            else:
                self._set_status("[VAL]", "GO applies on the Receive or Verify screen.")
            return self._render()

        if self._screen == "worklist" and _DIGITS_RE.match(cmd):
            await self._lookup_and_open(cmd, "detail")
            return self._render()

        err_code = "[IKJ56500I]" if self._mode == "3270" else "[CPF0006]"
        self._set_status(err_code, f"Unknown command '{_cp037(cmd)}'. Press F1 or type HELP.")
        return self._render()

    async def _try_row_option(self, head: str, rest: list[str]) -> bool:
        if self._mode == "5250":
            opt_map = {
                "5": "detail",
                "D": "detail",
                "2": "results",
                "R": "results",
                "3": "receive",
                "4": "verify",
                "V": "verify",
            }
            invalid_code = "[CPF9898]"
            if head in ("S", "C") and rest:
                self._set_status(invalid_code, f"Invalid 5250 option '{head}'. Use 5=Det 2=Res 3=Rcv 4=Vfy.")
                return True
        else:
            opt_map = {"S": "detail", "D": "detail", "R": "results", "C": "receive", "V": "verify"}
            invalid_code = "[ISPP101]"
            if head in ("5", "2", "3", "4") and rest:
                self._set_status(invalid_code, f"Invalid 3270 option '{head}'. Use S=Det R=Res C=Rcv V=Vfy.")
                return True

        target = opt_map.get(head)
        if target is None:
            return False

        if rest:
            await self._lookup_and_open(rest[0], target)
        else:
            await self._open_order_screen(target)
        return True

    async def _apply_filter_command(self, tokens: list[str]) -> None:
        if not tokens or tokens[0].upper() in ("CLEAR", "RESET", "ALL"):
            await self._load_worklist(
                reset_page=True, filters={"status": "", "priority": "", "patient_mrn": ""}
            )
            return
        filters = self._filters.copy()
        _, opts = _parse_kv_and_args(tokens)
        if not opts:
            self._set_status("[VAL]", "Use FLT status=<s> prio=<p> mrn=<m> or FLT RESET.")
            return
        for key, val in opts.items():
            norm = "" if val.lower() in ("all", "none", "*") else val
            if key == "status":
                if norm and norm not in VALID_STATUSES:
                    self._set_status("[VAL]", f"Status must be one of {', '.join(VALID_STATUSES)}.")
                    return
                filters["status"] = norm
            elif key in ("prio", "priority"):
                low = norm.lower()
                if low and low not in VALID_PRIORITIES:
                    self._set_status("[VAL]", f"Priority must be one of {', '.join(VALID_PRIORITIES)}.")
                    return
                filters["priority"] = low
            elif key in ("mrn", "patient_mrn"):
                filters["patient_mrn"] = norm
            else:
                self._set_status("[VAL]", f"Unknown filter '{key}'. Use status=, prio=, mrn=.")
                return
        await self._load_worklist(reset_page=True, filters=filters)

    # -- Receive, Result, Verify staging --------------------------------------------------

    async def _handle_receive_command(self, tokens: list[str]) -> None:
        if not tokens:
            if self._order_detail and not self._receive_specimen_id:
                self._receive_specimen_id = str(self._order_detail.get("specimen_id") or "")
            self._go("receive")
            self._set_status(
                "[RDY]",
                "Enter condition or RCV [id] [cond=...] [vol=...] [loc=R/B/S].",
            )
            return
        await self._handle_receive_args(tokens, direct_input=False)

    async def _handle_receive_args(self, tokens: list[str], *, direct_input: bool) -> None:
        positional, opts = _parse_kv_and_args(tokens)
        if len(positional) > 1:
            self._set_status("[VAL]", "Use one specimen ID and named receive options.")
            return
        if positional and not opts:
            first = positional[0]
            if first.lower() in VALID_CONDITIONS and (direct_input or self._screen == "receive"):
                self._stage_receive(self._receive_specimen_id, {"cond": first.lower()})
                return
            if not direct_input or self._is_direct_lookup_token(first) or _DIGITS_RE.match(first):
                await self._lookup_and_open(first, "receive")
                return
            self._set_status(
                "[VAL]",
                f"Invalid condition '{_cp037(first)}'. Use {', '.join(VALID_CONDITIONS)}.",
            )
            return

        spec_id = self._receive_specimen_id
        if positional:
            first = positional[0]
            if first.lower() in VALID_CONDITIONS:
                opts.setdefault("cond", first.lower())
            else:
                target = await self._resolve_target(first)
                if target is None:
                    return
                resolved_oid, resolved_sid = target
                if not await self._load_order_bundle(
                    resolved_oid, "receive", specimen_id=resolved_sid, quiet=True
                ):
                    return
                spec_id = resolved_sid or self._receive_specimen_id
        self._stage_receive(spec_id, opts)

    def _stage_receive(self, specimen_id: str, opts: dict[str, str]) -> None:
        if not self._require_auth():
            return
        unknown = [k for k in opts if k not in _RECEIVE_OPT_KEYS]
        if unknown:
            self._set_status("[VAL]", f"Unknown receive option '{_cp037(unknown[0])}'.")
            return
        sid = specimen_id.strip()
        if not sid:
            self._set_status("[VAL]", "Select an order/specimen before receiving.")
            return
        cond = (opts.get("cond") or opts.get("condition") or "acceptable").lower()
        if cond not in VALID_CONDITIONS:
            self._set_status("[VAL]", f"Condition must be one of {', '.join(VALID_CONDITIONS)}.")
            return
        payload: dict[str, Any] = {"condition": cond}
        vol_raw = opts.get("vol") or opts.get("volume_ml")
        if vol_raw:
            try:
                vol = float(vol_raw)
                if not math.isfinite(vol) or vol <= 0:
                    raise ValueError
            except ValueError:
                self._set_status("[VAL]", "Volume (mL) must be a positive number.")
                return
            payload["volume_ml"] = vol

        loc_raw = opts.get("loc") or opts.get("storage")
        if loc_raw:
            parts = [p.strip() for p in loc_raw.split("/") if p.strip()]
            if len(parts) != 3:
                self._set_status("[VAL]", "Storage must be rack/box/slot (e.g. R-01/B-01/A1).")
                return
            payload["storage_location"] = {"rack": parts[0], "box": parts[1], "slot": parts[2]}

        notes = opts.get("notes")
        if notes:
            payload["notes"] = notes

        acc = _cp037((self._order_detail or {}).get("accession_number"))
        summary = [
            f"Accession  : {acc}",
            f"Specimen ID: {_cp037(sid)}",
            f"Condition  : {cond}",
        ]
        if "volume_ml" in payload:
            summary.append(f"Volume (mL): {payload['volume_ml']}")
        if "storage_location" in payload:
            summary.append(f"Storage    : {_storage_text(payload['storage_location'])}")
        if notes:
            summary.append(f"Notes      : {_cp037(notes)}")

        self._receive_specimen_id = sid
        self._pending = _PendingMutation(
            kind="receive",
            title="RECEIVE SPECIMEN",
            endpoint=f"v1/specimens/{sid}/receive",
            payload=payload,
            summary=tuple(summary),
            return_screen="receive",
            order_id=str((self._order_detail or {}).get("id") or "") or None,
            specimen_id=sid,
        )
        self._screen = "confirm"
        self._set_status("[CONF]", "Type YES to receive specimen or NO / F12 to cancel.")

    def _stage_result_from_tokens(self, tokens: list[str]) -> None:
        if not self._require_auth():
            return
        order = self._order_detail
        if not order:
            self._set_status("[VAL]", "Select or look up an order before entering results.")
            return
        if order.get("status") == "cancelled":
            self._set_status("[ORDER_CANCELLED]", "Order is cancelled; result entry is locked.")
            return
        positional, opts = _parse_kv_and_args(tokens)
        unknown = [k for k in opts if k not in _RESULT_OPT_KEYS]
        if unknown:
            self._set_status("[VAL]", f"Unknown result option '{_cp037(unknown[0])}'.")
            return
        if len(positional) != 2:
            self._set_status("[VAL]", "Use ADD <test_code> <value> [inst=<id>] [notes=...].")
            return
        test_code = positional[0].strip()
        raw_val = positional[1].strip()
        if not test_code or not raw_val:
            self._set_status("[VAL]", "Both test_code and value are required.")
            return
        parsed_val = _parse_value(raw_val)
        item: dict[str, Any] = {"test_code": test_code, "value": parsed_val}
        notes = opts.get("notes")
        if notes:
            item["notes"] = notes
        payload: dict[str, Any] = {"results": [item]}
        inst = opts.get("inst") or opts.get("instrument_id")
        if inst:
            payload["instrument_id"] = inst

        oid = str(order["id"])
        acc = _cp037(order.get("accession_number"))
        summary = [
            f"Accession  : {acc}",
            f"Order ID   : {_cp037(oid)}",
            f"Test Code  : {_cp037(test_code)}",
            f"Value      : {_cp037(parsed_val)}",
        ]
        if inst:
            summary.append(f"Instrument : {_cp037(inst)}")
        if notes:
            summary.append(f"Notes      : {_cp037(notes)}")

        self._pending = _PendingMutation(
            kind="result",
            title="ENTER ANALYTE RESULT",
            endpoint=f"v1/orders/{oid}/results",
            payload=payload,
            summary=tuple(summary),
            return_screen="results",
            order_id=oid,
        )
        self._screen = "confirm"
        self._set_status("[CONF]", "Type YES to post result or NO / F12 to cancel.")

    async def _handle_verify_command(self, tokens: list[str]) -> None:
        if not tokens:
            if self._order_detail and not self._verify_order_id:
                self._verify_order_id = str(self._order_detail.get("id") or "")
            if self._screen == "verify" and self._verify_order_id:
                self._stage_verify(self._verify_order_id, {})
                return
            self._go("verify")
            self._set_status("[RDY]", "Enter GO or VFY [by=...] [comments=...] to stage verify.")
            return
        await self._handle_verify_args(tokens, direct_input=False)

    async def _handle_verify_args(self, tokens: list[str], *, direct_input: bool) -> None:
        positional, opts = _parse_kv_and_args(tokens)
        if len(positional) > 1:
            self._set_status("[VAL]", "Use one order ID and named verification options.")
            return
        if positional and not opts:
            first = positional[0]
            if not direct_input or self._is_direct_lookup_token(first) or _DIGITS_RE.match(first):
                await self._lookup_and_open(first, "verify")
                return
            self._set_status("[VAL]", "Enter GO, VFY, or by=<id> comments=<text>.")
            return

        oid = self._verify_order_id
        if positional:
            target = await self._resolve_target(positional[0])
            if target is None:
                return
            resolved_oid, resolved_sid = target
            if not await self._load_order_bundle(
                resolved_oid, "verify", specimen_id=resolved_sid, quiet=True
            ):
                return
            oid = self._verify_order_id
        self._stage_verify(oid, opts)

    def _stage_verify(self, order_id: str, opts: dict[str, str]) -> None:
        if not self._require_auth():
            return
        unknown = [k for k in opts if k not in _VERIFY_OPT_KEYS]
        if unknown:
            self._set_status("[VAL]", f"Unknown verify option '{_cp037(unknown[0])}'.")
            return
        oid = order_id.strip()
        if not oid:
            self._set_status("[VAL]", "Select an order before verifying results.")
            return
        payload: dict[str, Any] = {}
        verifier = opts.get("by") or opts.get("verified_by")
        if verifier:
            payload["verified_by"] = verifier
        comments = opts.get("comments") or opts.get("notes")
        if comments:
            payload["comments"] = comments

        acc = _cp037((self._order_detail or {}).get("accession_number"))
        summary = [
            f"Accession  : {acc}",
            f"Order ID   : {_cp037(oid)}",
            f"Results    : {len(self._order_results)} analyte(s)",
            f"Verified By: {_cp037(verifier or '(API key actor)')}",
        ]
        if comments:
            summary.append(f"Comments   : {_cp037(comments)}")

        self._verify_order_id = oid
        self._pending = _PendingMutation(
            kind="verify",
            title="VERIFY & RELEASE FINAL RESULTS",
            endpoint=f"v1/orders/{oid}/verify",
            payload=payload,
            summary=tuple(summary),
            return_screen="verify",
            order_id=oid,
        )
        self._screen = "confirm"
        self._set_status("[CONF]", "Type YES to verify final or NO / F12 to cancel.")

    # -- Data loading ---------------------------------------------------------------------

    def _apply_worklist_page(self, data: dict[str, Any]) -> None:
        raw_orders = data.get("data")
        self._orders = [o for o in raw_orders if isinstance(o, dict)] if isinstance(raw_orders, list) else []
        self._total_orders = int(data.get("total") or len(self._orders))
        self._has_more = bool(data.get("has_more"))
        nxt = data.get("next_cursor")
        self._next_cursor = str(nxt) if nxt else None
        if not self._selected_order_id and self._orders:
            self._selected_order_id = str(self._orders[0].get("id") or "")

    async def _load_worklist(
        self,
        *,
        reset_page: bool,
        cursors: list[str | None] | None = None,
        filters: dict[str, str] | None = None,
    ) -> bool:
        if not self._require_auth():
            return False
        cursors = [None] if reset_page else cursors or self._cursor_stack
        filters = filters or self._filters
        params: dict[str, Any] = {"limit": WORKLIST_PAGE_SIZE}
        cursor = cursors[-1]
        if cursor:
            params["cursor"] = cursor
        for field in ("status", "priority", "patient_mrn"):
            if filters.get(field):
                params[field] = filters[field]

        data, err = await self._request("GET", "v1/orders", params=params)
        if err is not None:
            if err.status == 401:
                self._handle_unauthorized(err)
            else:
                self._set_status(f"[{err.code}]", _error_text(err))
            return False

        assert data is not None
        raw_orders = data.get("data")
        total = int(data.get("total") or 0)
        if not raw_orders and len(cursors) > 1 and total > 0:
            cursors = [None]
            params.pop("cursor", None)
            data, err = await self._request("GET", "v1/orders", params=params)
            if err is not None:
                if err.status == 401:
                    self._handle_unauthorized(err)
                else:
                    self._set_status(f"[{err.code}]", _error_text(err))
                return False
            assert data is not None

        self._cursor_stack = cursors
        self._filters = filters
        self._apply_worklist_page(data)
        self._go("worklist")
        self._set_status(
            "[OK]",
            f"Loaded {len(self._orders)} of {self._total_orders} order(s) (page {len(self._cursor_stack)}).",
        )
        return True

    async def _resolve_target(self, raw_query: str) -> tuple[str, str | None] | None:
        q = raw_query.strip()
        if not q:
            self._set_status("[VAL]", "Enter an accession, order ID, specimen ID, or row #.")
            return None

        if _DIGITS_RE.match(q):
            idx = int(q)
            if 1 <= idx <= len(self._orders):
                return str(self._orders[idx - 1]["id"]), None
            self._set_status("[VAL]", f"Row #{idx} is out of range (1..{len(self._orders)}).")
            return None

        if _ORDER_PREFIX_RE.match(q):
            return q, None

        if _SPEC_PREFIX_RE.match(q):
            spec, err = await self._request("GET", f"v1/specimens/{q}")
            if err is not None:
                if err.status == 401:
                    self._handle_unauthorized(err)
                else:
                    self._set_status(f"[{err.code}]", _error_text(err))
                return None
            if spec and spec.get("order_id"):
                return str(spec["order_id"]), str(spec.get("id") or q)
            self._set_status("[NOTFOUND]", f"Specimen '{_cp037(q)}' has no associated order.")
            return None

        if _ACC_PREFIX_RE.match(q):
            by_acc, err = await self._request("GET", "v1/specimens", params={"accession_number": q.upper()})
            if err is not None:
                if err.status == 401:
                    self._handle_unauthorized(err)
                else:
                    self._set_status(f"[{err.code}]", _error_text(err))
                return None
            if oid := _first_order_id(by_acc):
                return oid, None

        # Direct order ID lookup for non-prefixed IDs (and canonical ORDER_NOT_FOUND on missing ACC).
        ord_data, ord_err = await self._request("GET", f"v1/orders/{q}")
        if ord_err is None:
            if ord_data and ord_data.get("id"):
                return str(ord_data["id"]), None
            self._set_status("[NOTFOUND]", f"No match found for '{_cp037(q)}'.")
            return None
        if ord_err.status == 401:
            self._handle_unauthorized(ord_err)
            return None
        if ord_err.status != 404:
            self._set_status(f"[{ord_err.code}]", _error_text(ord_err))
            return None

        # Non-prefixed fallback: check direct specimen ID and accession number before failing.
        if not _ACC_PREFIX_RE.match(q):
            spec, sp_err = await self._request("GET", f"v1/specimens/{q}")
            if sp_err is None and spec and spec.get("order_id"):
                return str(spec["order_id"]), str(spec.get("id") or q)
            if sp_err is not None:
                if sp_err.status == 401:
                    self._handle_unauthorized(sp_err)
                    return None
                if sp_err.status != 404:
                    self._set_status(f"[{sp_err.code}]", _error_text(sp_err))
                    return None

            by_acc, acc_err = await self._request("GET", "v1/specimens", params={"accession_number": q})
            if acc_err is not None:
                if acc_err.status == 401:
                    self._handle_unauthorized(acc_err)
                else:
                    self._set_status(f"[{acc_err.code}]", _error_text(acc_err))
                return None
            if oid := _first_order_id(by_acc):
                return oid, None

        self._set_status(
            f"[{ord_err.code}]",
            f"Lookup failed for '{_cp037(q)}': {_error_text(ord_err)}",
        )
        return None

    async def _lookup_and_open(self, raw_query: str, target_screen: str) -> None:
        if not self._require_auth():
            return
        target = await self._resolve_target(raw_query)
        if target is None:
            return
        oid, sid = target
        await self._load_order_bundle(oid, target_screen, specimen_id=sid)

    async def _load_order_bundle(
        self,
        order_id: str,
        target_screen: str,
        *,
        specimen_id: str | None = None,
        quiet: bool = False,
    ) -> bool:
        order, err = await self._request("GET", f"v1/orders/{order_id}")
        if err is not None:
            if err.status == 401:
                self._handle_unauthorized(err)
            else:
                if err.status == 404 and order_id == self._selected_order_id:
                    self._clear_active_order()
                self._set_status(f"[{err.code}]", _error_text(err))
            return False
        assert order is not None
        prev_oid = self._selected_order_id
        self._order_detail = order
        self._selected_order_id = str(order.get("id") or order_id)
        spec_id = specimen_id or order.get("specimen_id")
        self._receive_specimen_id = str(spec_id or "")
        self._verify_order_id = self._selected_order_id
        self._custody_page = 0
        self._results_page = 0
        if self._selected_order_id != prev_oid:
            self._last_alerts = []

        warnings: list[str] = []
        if spec_id:
            spec, sp_err = await self._request("GET", f"v1/specimens/{spec_id}")
            if sp_err is not None:
                if sp_err.status == 401:
                    self._handle_unauthorized(sp_err)
                    return False
                self._specimen_detail = None
                warnings.append(sp_err.code)
            else:
                self._specimen_detail = spec

            custody, c_err = await self._request("GET", f"v1/specimens/{spec_id}/custody")
            if c_err is not None:
                if c_err.status == 401:
                    self._handle_unauthorized(c_err)
                    return False
                self._custody_log = []
                warnings.append(c_err.code)
            else:
                raw_log = (custody or {}).get("custody_log")
                self._custody_log = (
                    [e for e in raw_log if isinstance(e, dict)] if isinstance(raw_log, list) else []
                )
        else:
            self._specimen_detail = None
            self._custody_log = []

        mrn = order.get("patient_mrn")
        if mrn:
            pat, p_err = await self._request("GET", f"v1/patients/{mrn}")
            if p_err is not None:
                if p_err.status == 401:
                    self._handle_unauthorized(p_err)
                    return False
                self._patient_detail = None
                warnings.append(p_err.code)
            else:
                self._patient_detail = pat
        else:
            self._patient_detail = None

        res_data, r_err = await self._request("GET", f"v1/orders/{order_id}/results")
        if r_err is not None:
            if r_err.status == 401:
                self._handle_unauthorized(r_err)
                return False
            self._order_results = []
            warnings.append(r_err.code)
        else:
            raw_res = (res_data or {}).get("results")
            self._order_results = (
                [r for r in raw_res if isinstance(r, dict)] if isinstance(raw_res, list) else []
            )

        self._go(target_screen)
        if not quiet:
            acc = _cp037(order.get("accession_number"))
            sts = _cp037(order.get("status"))
            if warnings:
                self._set_status(
                    "[WARN]",
                    f"Loaded {acc} ({sts}); partial errors: {','.join(warnings)}.",
                )
            else:
                self._set_status(
                    "[OK]",
                    f"Loaded {acc} ({sts}, {len(self._order_results)} result(s)).",
                )
        return True

    # -- 24x80 rendering ------------------------------------------------------------------

    def _render(self) -> Panel:
        is3270 = self._mode == "3270"
        scr_id = _SCREEN_IDS[self._mode].get(self._screen, "LIS")
        sys_lbl = "HALCLIS" if is3270 else "HALCYON1"
        title = "HALCYON LIS z/OS 3270" if is3270 else "HALCYON LIS IBM i 5250"
        user = "USER:APIKEY" if self._api_key else "USER:*NONE"

        header = f"{sys_lbl} {scr_id:<7}  {title:^30}  {user:>18}"
        sep = ("=" if is3270 else "-") * COLS

        body = self._render_body()
        if len(body) > BODY_ROWS:
            body = body[:BODY_ROWS]
        while len(body) < BODY_ROWS:
            body.append("")

        active_ord = self._order_detail
        context_line = (
            f"Active: {_cp037(active_ord.get('accession_number'))} "
            f"({_cp037(active_ord.get('status'))})  Mode: {self._mode}"
            if active_ord and self._screen != "signon"
            else f"Mode: {self._mode}  Screen: {scr_id}"
        )

        # Row 22 (index 21): label strictly in cols 1..9, spaces in cols 10..80.
        label = self._row22_label()
        row22 = f"{label[:LABEL_MAX_WIDTH]:<{LABEL_MAX_WIDTH}}" + (" " * (COLS - LABEL_MAX_WIDTH))

        status_line = f"{self._status_code} {self._status_msg}"
        fkey_line = _FKEY_HINT_BAR[self._mode]

        lines = [
            _pad(header),
            _pad(sep),
            *(_pad(line) for line in body),
            _pad(context_line),
            row22,
            _pad(status_line),
            _pad(fkey_line),
        ]
        assert len(lines) == ROWS
        assert len(lines[ROW - 1]) == COLS
        return Panel(lines=tuple(lines), hidden=(self._screen == "signon"))

    def _row22_label(self) -> str:
        if self._screen == "signon":
            return "API Key >"
        if self._screen == "confirm":
            return "YES/NO  >"
        if self._mode == "3270":
            return "Command >"
        return "Cmd ===> "

    def _render_body(self) -> list[str]:
        renderers = {
            "signon": self._body_signon,
            "worklist": self._body_worklist,
            "lookup": self._body_lookup,
            "detail": self._body_detail,
            "results": self._body_results,
            "receive": self._body_receive,
            "verify": self._body_verify,
            "confirm": self._body_confirm,
            "help": self._body_help,
        }
        return renderers[self._screen]()

    def _body_signon(self) -> list[str]:
        is3270 = self._mode == "3270"
        heading = "TSO/CICS LIS LOGON" if is3270 else "SIGN ON - HALCYON LIS"
        return [
            heading,
            "",
            f"Emulation Mode : {self._mode}   Auth: X-API-Key (hidden input, not echoed)",
            "",
            "Enter your LIS API key on the input line below and press ENTER.",
            "Credentials are validated against GET v1/orders and kept in memory only.",
            "No credential is echoed on screen or written to logs.",
            "",
            "Session controls:",
            "  ENTER     Submit hidden API key",
            "  F1        Help (shows key hints for both 5250 and 3270)",
            "  F3        Disconnect session" + (" (PF11 also signs off)" if is3270 else ""),
            f"  {'F9' if is3270 else 'F6'}        Switch to {'5250' if is3270 else '3270'} mode",
            "",
            "5250 keys: F1=Hlp F2=Wrk F3=Ext F4=Lkp F5=Rfr F6=3270 F7/8=Pg F9=Vfy F10=Rcv",
            "3270 keys: PF1=Hlp PF2=Lkp PF3=End PF4=Res PF5=Rcv PF6=Vfy PF7/8=Pg PF11=Off",
            "",
            "",
        ]

    def _body_worklist(self) -> list[str]:
        is3270 = self._mode == "3270"
        page = len(self._cursor_stack)
        start = 0 if not self._orders else (page - 1) * WORKLIST_PAGE_SIZE + 1
        end = 0 if start == 0 else start + len(self._orders) - 1
        more = "More..." if self._has_more else "Bottom"
        flt_parts = [f"{k}={v}" for k, v in self._filters.items() if v]
        flt_text = " ".join(flt_parts) if flt_parts else "none"
        legend = (
            "Opts: S=Detail R=Results C=Receive V=Verify  (or type ACC-... / row #)"
            if is3270
            else "Opts: 5=Detail 2=Results 3=Receive 4=Verify  (or type ACC-... / row #)"
        )
        worklist_hdr = (
            f"{'#':>2} {'Accession':<16} {'MRN':<5} {'Panels':<13} "
            f"{'Prio':<7} {'Status':<11} {'Spec':<9} {'Date':<10}"
        )
        rows = [
            f"Worklist  Page {page}  Rows {start}-{end} of {self._total_orders}  [{more}]  Flt: {flt_text}",
            legend,
            "Cmds: FLT status=<s> prio=<p> mrn=<m> | TOP | UP | DOWN | ACC <id> | SIGNOFF",
            worklist_hdr,
        ]
        if not self._orders:
            rows.append("   No orders matched the current filter.")
        else:
            for idx, ord_rec in enumerate(self._orders, start=1):
                acc = _cp037(ord_rec.get("accession_number"))[:16]
                mrn = _cp037(ord_rec.get("patient_mrn"))[:5]
                raw_panels = ord_rec.get("panels")
                panels = ",".join(_cp037(p) for p in raw_panels) if isinstance(raw_panels, list) else "-"
                prio_raw = _cp037(ord_rec.get("priority")).lower()
                prio = "*STAT*" if prio_raw == "stat" else ("ASAP" if prio_raw == "asap" else prio_raw)
                sts = _cp037(ord_rec.get("status"))[:11]
                spec = _cp037(ord_rec.get("specimen_status"))[:9]
                dt = _date_short(ord_rec.get("ordered_at"))
                rows.append(
                    f"{idx:>2} {acc:<16} {mrn:<5} {panels:<13} {prio:<7} {sts:<11} {spec:<9} {dt:<10}"
                )
        while len(rows) < 14:
            rows.append("")
        rows.append("-" * COLS)
        if is3270:
            rows.append("Examples: S 1   R 1   C 1   V 1   ACC-2026-000001   PF7=Up  PF8=Down")
        else:
            rows.append("Examples: 5 1   2 1   3 1   4 1   ACC-2026-000001   F7=PgUp  F8=PgDn")
        rows.append(f"Selected: {_cp037(self._selected_order_id or '*NONE')}   Scroll: {more}")
        rows.append("")
        return rows

    def _body_lookup(self) -> list[str]:
        return [
            "Lookup Accession / Order / Specimen",
            "",
            "Enter one of the following and press ENTER:",
            "  - Accession number : ACC-2026-000001",
            "  - Order ID         : ord-9bfbec352c74  or  ord_<id>",
            "  - Specimen ID      : spec-d2817de132f3 or  spec_<id>",
            "  - Worklist row #   : 1 .. 10",
            "",
            "Commands: WRK=Worklist  F1=Help  F12=Cancel/Back",
            "",
        ]

    def _body_detail(self) -> list[str]:
        ord_rec = self._order_detail
        if not ord_rec:
            return ["Order Detail", "", "No order selected. Press F2/F4 or type ACC <id>."]
        pat = self._patient_detail or {}
        spec = self._specimen_detail or {}
        panels = ",".join(_cp037(p) for p in (ord_rec.get("panels") or []))
        codes = ",".join(_cp037(c) for c in (ord_rec.get("panel_codes") or []))
        icd10 = ",".join(_cp037(c) for c in (ord_rec.get("icd10_codes") or []))
        pat_name = _cp037(pat.get("display_name") or "-")
        ver_by = _cp037(ord_rec.get("verified_by") or "-")
        ver_at = _stamp(ord_rec.get("verified_at"))

        total_log = len(self._custody_log)
        c_start = self._custody_page * CUSTODY_PAGE_SIZE
        c_slice = self._custody_log[c_start : c_start + CUSTODY_PAGE_SIZE]
        c_hdr = (
            f"--- Custody Log ({c_start + 1}-{c_start + len(c_slice)} of {total_log}) [F7/F8 page] ---"
            if total_log
            else "--- Custody Log (empty) ---"
        )

        vol_val = spec.get("volume_ml")
        vol_txt = _cp037(vol_val) if vol_val is not None else "-"
        acc = _cp037(ord_rec.get("accession_number"))
        ord_sts = _cp037(ord_rec.get("status"))
        prio = _cp037(ord_rec.get("priority"))
        pat_dob = _cp037(pat.get("date_of_birth") or "-")
        pat_sex = _cp037(pat.get("sex") or "-")
        spec_id = _cp037(spec.get("id") or ord_rec.get("specimen_id"))
        barcode = _cp037(spec.get("barcode") or "-")
        spec_type = _cp037(spec.get("specimen_type") or "-")
        container = _cp037(spec.get("container") or "-")
        spec_sts = _cp037(spec.get("status") or ord_rec.get("specimen_status"))
        cond = _cp037(spec.get("condition") or "-")
        storage = _storage_text(spec.get("storage_location"))
        rows = [
            f"Detail: {acc}  Status: {ord_sts}  Prio: {prio}",
            f"Order ID: {_cp037(ord_rec.get('id')):<24} Placer: {_cp037(ord_rec.get('placer_order_number'))}",
            f"Panels  : {panels:<24} LOINC : {codes}",
            f"ICD-10  : {icd10:<24} Fac   : {_cp037(ord_rec.get('facility_id'))}",
            f"Ordered : {_stamp(ord_rec.get('ordered_at')):<24} Rcvd  : {_stamp(ord_rec.get('received_at'))}",
            f"Verified: {ver_at:<24} By    : {ver_by}",
            f"Patient : {_cp037(ord_rec.get('patient_mrn'))} {pat_name[:22]:<22} DOB: {pat_dob} Sex: {pat_sex}",
            f"Specimen: {spec_id:<24} Barcd : {barcode}",
            f"Type    : {spec_type:<24} Cont  : {container}",
            f"SpecSts : {spec_sts:<24} Cond  : {cond} Vol:{vol_txt}",
            f"Storage : {storage:<24} Res   : {len(self._order_results)} analyte(s)",
            c_hdr,
        ]
        if c_slice:
            for ev in c_slice:
                line = (
                    f" {_stamp(ev.get('timestamp')):<16} {_cp037(ev.get('action')):<13} "
                    f"{_cp037(ev.get('actor')):<14} {_cp037(ev.get('location')):<10} "
                    f"{_cp037(ev.get('notes'))}"
                )
                rows.append(line)
        else:
            rows.append(" No custody entries recorded.")
        while len(rows) < 16:
            rows.append("")
        if spec.get("rejection_reason"):
            rows.append(f"REJECTED: {_cp037(spec.get('rejection_reason'))}")
        else:
            rows.append("Actions: RES=Results  RCV=Receive  VFY=Verify  WRK=Worklist")
        rows.append("")
        return rows

    def _body_results(self) -> list[str]:
        ord_rec = self._order_detail
        if not ord_rec:
            return ["Lab Results", "", "No order selected. Press F2/F4 or type ACC <id>."]
        total = len(self._order_results)
        start = self._results_page * RESULTS_PAGE_SIZE
        page_items = self._order_results[start : start + RESULTS_PAGE_SIZE]
        crit = [
            f"{_cp037(r.get('short_name') or r.get('test_code'))}={_cp037(r.get('value'))}"
            for r in self._order_results
            if r.get("is_critical") or r.get("abnormal_flag") in ("HH", "LL")
        ]
        rows = [
            f"Results: {_cp037(ord_rec.get('accession_number'))} ({_cp037(ord_rec.get('status'))})  "
            f"{start + 1 if total else 0}-{start + len(page_items)} of {total} [F7/F8]",
        ]
        if crit:
            rows.append(f"*** CRITICAL ALERT: {', '.join(crit)} ***")
        else:
            rows.append("No critical panic values on this order.")
        rows.append(
            f"{'LOINC':<8} {'Analyte':<10} {'Value':<9} {'Units':<8} "
            f"{'Ref':<11} {'Flag':<11} {'Status':<11} {'Inst':<7}"
        )
        if not page_items:
            rows.append("No results posted for this order yet.")
        else:
            for r in page_items:
                flag = _cp037(r.get("abnormal_flag") or "N")
                if r.get("is_critical") or flag in ("HH", "LL"):
                    flag = f"{flag}*CRIT*"
                elif r.get("delta_flag"):
                    flag = f"{flag}+DLT"
                rows.append(
                    f"{_cp037(r.get('test_code')):<8} "
                    f"{_cp037(r.get('short_name') or r.get('test_name'))[:10]:<10} "
                    f"{_cp037(r.get('value'))[:9]:<9} "
                    f"{_cp037(r.get('units'))[:8]:<8} "
                    f"{_cp037(r.get('reference_range'))[:11]:<11} "
                    f"{flag[:11]:<11} "
                    f"{_cp037(r.get('status'))[:11]:<11} "
                    f"{_cp037(r.get('instrument_id'))[-7:]:<7}"
                )
        while len(rows) < 12:
            rows.append("")
        rows.append("-" * COLS)
        if ord_rec.get("status") == "cancelled":
            rows.append("Order is CANCELLED; result entry is locked.")
        else:
            rows.append("Enter result (requires confirmation):")
            rows.append("  ADD <test_code> <value> [inst=<id>] [notes=...]")
            rows.append("  Example: ADD 2823-3 4.2   or   2345-7 95.0 inst=inst-roche-c503")
        rows.append("Other: VFY=Verify Order  DET=Order Detail  WRK=Worklist")
        rows.append("")
        return rows

    def _body_receive(self) -> list[str]:
        spec = self._specimen_detail or {}
        ord_rec = self._order_detail or {}
        vol_val = spec.get("volume_ml")
        vol_txt = _cp037(vol_val) if vol_val is not None else "-"
        return [
            f"Receive Specimen  (Order: {_cp037(ord_rec.get('accession_number') or '*NONE')})",
            "",
            f"Specimen ID : {_cp037(self._receive_specimen_id or '*NONE')}",
            f"Barcode     : {_cp037(spec.get('barcode') or '-')}",
            f"Status      : {_cp037(spec.get('status') or '-')}",
            f"Condition   : {_cp037(spec.get('condition') or '-')}",
            f"Volume (mL) : {vol_txt}",
            f"Storage     : {_storage_text(spec.get('storage_location'))}",
            f"Received At : {_stamp(spec.get('received_at'))}",
            "",
            "Valid conditions: acceptable, hemolyzed, lipemic, qns, clotted",
            "",
            "Commands (all require YES confirmation before POST):",
            "  GO                                (receive as acceptable, auto slot)",
            "  <condition>                       (e.g. acceptable)",
            "  cond=acceptable vol=5.0 loc=R-01/B-01/A1 notes=bench2",
            "  RCV <spec_id> [cond=...] [vol=...] [loc=R/B/S]",
            "",
        ]

    def _body_verify(self) -> list[str]:
        ord_rec = self._order_detail or {}
        acc = _cp037(ord_rec.get("accession_number") or "*NONE")
        return [
            f"Verify & Release Final Results  (Order: {acc})",
            "",
            f"Order ID    : {_cp037(self._verify_order_id or '*NONE')}",
            f"Status      : {_cp037(ord_rec.get('status') or '-')}",
            f"Result Count: {len(self._order_results)}",
            f"Verified By : {_cp037(ord_rec.get('verified_by') or '-')}",
            f"Verified At : {_stamp(ord_rec.get('verified_at'))}",
            "",
            "Requires at least one posted result on a non-cancelled order.",
            "",
            "Commands (all require YES confirmation before POST):",
            "  GO                                (verify using API key actor)",
            "  by=p035 comments=Reviewed         (override verifier/comments)",
            "  VFY <order_id|ACC-...> [by=...] [comments=...]",
            "",
            "Other: RES=Results  DET=Order Detail  WRK=Worklist",
            "",
            "",
        ]

    def _body_confirm(self) -> list[str]:
        pending = self._pending
        if pending is None:
            return ["Confirmation", "", "No pending action. Press F12 to return."]
        rows = [
            "*** CONFIRMATION REQUIRED - MUTATING ACTION ***",
            "",
            f"Action   : {pending.title}",
            f"Endpoint : POST {pending.endpoint}",
            "",
            *pending.summary,
        ]
        while len(rows) < 13:
            rows.append("")
        rows.append("WARNING: This action modifies live LIS records.")
        rows.append("")
        rows.append("Type YES and press ENTER to execute.")
        rows.append("Type NO (or press F12 / Cancel) to abort without changes.")
        rows.append("")
        return rows

    def _body_help(self) -> list[str]:
        return [
            f"Keyboard & Command Help   (Active mode: {self._mode})",
            "Key  5250 (IBM i)     3270 (z/OS)       Other Keys",
            "---  ---------------  ----------------  -----------------------------------",
            "F1   Help             PF1  Help         ENTER  Submit cmd / hidden key",
            "F2   Worklist         PF2  Lookup       PGUP   Prev page (same as F7)",
            "F3   Exit / SignOff   PF3  End/SignOff  PGDN   Next page (same as F8)",
            "F4   Lookup           PF4  Results      CLEAR  Refresh current screen",
            "F5   Refresh          PF5  Receive",
            "F6   Mode 3270        PF6  Verify       5250 Opts: 5=Det 2=Res 3=Rcv 4=Vfy",
            "F7   Page Up          PF7  Up           3270 Cmds: S=Det R=Res C=Rcv V=Vfy",
            "F8   Page Down        PF8  Down",
            "F9   Verify           PF9  Mode 5250    Mutations require YES confirmation;",
            "F10  Receive          PF10 Refresh      NO or F12 aborts with no changes.",
            "F11  Results          PF11 Sign Off",
            "F12  Cancel / Back    PF12 Cancel/Back",
            "Cmds: WRK | TOP | UP | DOWN | ACC <id> | DET | RES | RCV | VFY | MODE 3270",
            "      ADD <code> <val> | FLT status=<s> prio=<p> mrn=<m> | SIGNOFF (disc.)",
            "Press F12, F3, or ENTER to return.",
        ]


def _mode_switch_key(mode: str) -> str:
    return "F9" if mode == "3270" else "F6"
