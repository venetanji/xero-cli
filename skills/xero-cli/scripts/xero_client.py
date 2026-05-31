#!/usr/bin/env python3
"""
xero_client — a small, dependency-light Xero API client built for catch-up
bookkeeping / audit reconstruction work, not for live transactional apps.

Design goals
------------
* **Config-driven, zero hardcoded org.** Everything tenant- or deployment-specific
  lives in a config file resolved from ``$XERO_HOME`` (default ``~/.config/xero-cli``).
  Genericized: no company names, tenant IDs, or paths baked into the code.
* **Wrong-org guard.** The single most expensive Xero auth failure is silently
  authorizing against the *wrong* organisation (e.g. a TRIAL org). The client knows
  the *expected* tenant and refuses to operate against a different live tenant unless
  explicitly overridden. See ``assert_tenant()``.
* **Auto-refresh + clear failure.** Access tokens (30-min life) auto-refresh from the
  stored refresh_token. A dead refresh_token raises a single, actionable error telling
  you to re-run the OAuth flow — never a stack trace.
* **Range-filtered reads.** ``get()`` passes a ``where`` query straight through so one
  FY of a single bank account returns in a handful of calls instead of brute pagination.

This is the "good base" the SleepHereHK swiss-army scripts grew from, lifted into a
reusable home. Heavy batch operations (PDF dumps, attachment backups, multi-FY ledger
extraction) live as thin scripts that import this client — see CONTRIBUTING.md.

Reference: https://developer.xero.com/documentation/
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

API_BASE = "https://api.xero.com/api.xro/2.0"
TOKEN_URL = "https://identity.xero.com/connect/token"
AUTHORIZE_URL = "https://login.xero.com/identity/connect/authorize"
CONNECTIONS_URL = "https://api.xero.com/connections"

_DATE_RE = re.compile(r"/Date\((\d+)([+-]\d+)?\)/")


# ── config resolution ───────────────────────────────────────────────────────
def xero_home() -> Path:
    return Path(os.environ.get("XERO_HOME", str(Path.home() / ".config/xero-cli")))


def _load_json(p: Path) -> dict:
    return json.loads(p.read_text()) if p.exists() else {}


class XeroError(RuntimeError):
    """Actionable, user-facing error — print str(e), don't dump a traceback."""


def parse_xero_date(s: str) -> str:
    """Xero dates come as ISO or ``/Date(unix_ms)/`` — normalize to YYYY-MM-DD."""
    if not s:
        return ""
    m = _DATE_RE.match(s)
    if m:
        return datetime.utcfromtimestamp(int(m.group(1)) / 1000).strftime("%Y-%m-%d")
    return s[:10]


class XeroClient:
    """
    Resolves config from ``$XERO_HOME/config.json``:

        {
          "client_id":     "...",            # OAuth2 app (required for refresh/exchange)
          "client_secret": "...",
          "redirect_uri":  "http://localhost:1234/callback",
          "tokens_path":   "/abs/path/tokens.json",   # where tokens are stored
          "expected_tenant_id":   "....-....",  # wrong-org guard (optional but recommended)
          "expected_tenant_name": "ACME LTD"
        }

    ``tokens_path`` may point at an existing token store so this client is a drop-in
    over scripts that already manage tokens. Token file fields used:
    ``access_token, refresh_token, obtained_at, expires_in, tenant_id, tenant_name, scope``.
    """

    def __init__(self, home: Optional[Path] = None, require_tokens: bool = True):
        self.home = Path(home) if home else xero_home()
        self.cfg = _load_json(self.home / "config.json")
        if not self.cfg:
            raise XeroError(
                f"No config at {self.home/'config.json'}. "
                f"Set XERO_HOME or run `xero init`."
            )
        self.tokens_path = Path(self.cfg.get("tokens_path", self.home / "tokens.json"))
        self._toks = _load_json(self.tokens_path)
        self.access_token: Optional[str] = None
        self.tenant_id: Optional[str] = self._toks.get("tenant_id") or self.cfg.get("expected_tenant_id")
        if require_tokens:
            if not self._toks.get("refresh_token"):
                raise XeroError(
                    f"No tokens at {self.tokens_path}. Run `xero auth url` then "
                    f"`xero auth exchange <redirect-url>` to authorize."
                )
            self._refresh_if_needed()

    # ── token lifecycle ──────────────────────────────────────────────────────
    def _save_tokens(self):
        self.tokens_path.parent.mkdir(parents=True, exist_ok=True)
        self.tokens_path.write_text(json.dumps(self._toks, indent=2))
        self.tokens_path.chmod(0o600)

    def _refresh_if_needed(self, force: bool = False):
        obtained = self._toks.get("obtained_at", 0)
        expires_in = self._toks.get("expires_in", 1800)
        if not force and time.time() < obtained + expires_in - 60:
            self.access_token = self._toks["access_token"]
            return
        basic = base64.b64encode(
            f"{self.cfg['client_id']}:{self.cfg['client_secret']}".encode()
        ).decode()
        body = urllib.parse.urlencode(
            {"grant_type": "refresh_token", "refresh_token": self._toks["refresh_token"]}
        ).encode()
        req = urllib.request.Request(
            TOKEN_URL, data=body, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Authorization": f"Basic {basic}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                tok = json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "ignore")
            raise XeroError(
                f"Token refresh failed (HTTP {e.code}): {detail}\n"
                f"The refresh_token is dead (revoked/rotated). Re-authorize: "
                f"`xero auth url` then `xero auth exchange <redirect-url>`."
            ) from None
        self._toks = {
            **self._toks, **tok, "obtained_at": int(time.time()),
        }
        self._save_tokens()
        self.access_token = tok["access_token"]

    def authorize_url(self, scope: str) -> tuple[str, dict]:
        """Build a PKCE authorize URL + the pending-auth record to persist."""
        verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode()
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).rstrip(b"=").decode()
        state = secrets.token_urlsafe(24)
        params = {
            "response_type": "code", "client_id": self.cfg["client_id"],
            "redirect_uri": self.cfg["redirect_uri"], "scope": scope,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        }
        pending = {"state": state, "code_verifier": verifier,
                   "redirect_uri": self.cfg["redirect_uri"], "scope": scope}
        return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params), pending

    def exchange_code(self, redirect_url: str, pending: dict) -> list[dict]:
        """Exchange an auth code for tokens; pick + persist a tenant. Returns connections."""
        q = urllib.parse.parse_qs(urllib.parse.urlparse(redirect_url).query)
        if "error" in q:
            raise XeroError(f"Xero returned error: {q['error']} — {q.get('error_description')}")
        if "code" not in q or "state" not in q:
            raise XeroError(f"redirect URL missing code/state; got {list(q)}")
        if q["state"][0] != pending["state"]:
            raise XeroError("state mismatch (anti-CSRF) — generate a fresh `xero auth url`.")
        body = urllib.parse.urlencode({
            "grant_type": "authorization_code", "code": q["code"][0],
            "redirect_uri": pending["redirect_uri"], "client_id": self.cfg["client_id"],
            "client_secret": self.cfg["client_secret"], "code_verifier": pending["code_verifier"],
        }).encode()
        req = urllib.request.Request(
            TOKEN_URL, data=body, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                tok = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise XeroError(f"code exchange failed (HTTP {e.code}): {e.read()[:300].decode('utf-8','ignore')}") from None
        self.access_token = tok["access_token"]
        conns = self.connections()
        self._toks = {**tok, "obtained_at": int(time.time())}
        self._select_tenant(conns)
        self._save_tokens()
        return conns

    def _select_tenant(self, conns: list[dict]):
        """Persist the expected tenant if present; else the sole/first connection."""
        want = self.cfg.get("expected_tenant_id")
        chosen = None
        if want:
            chosen = next((c for c in conns if c.get("tenantId") == want), None)
        if chosen is None and conns:
            chosen = conns[0]
        if chosen:
            self._toks["tenant_id"] = chosen.get("tenantId")
            self._toks["tenant_name"] = chosen.get("tenantName")
            self.tenant_id = chosen.get("tenantId")

    # ── identity / guard ─────────────────────────────────────────────────────
    def connections(self) -> list[dict]:
        req = urllib.request.Request(
            CONNECTIONS_URL,
            headers={"Authorization": f"Bearer {self.access_token}", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())

    def organisation(self) -> dict:
        return self.get("Organisation")["Organisations"][0]

    def assert_tenant(self, allow_override: bool = False):
        """Refuse to run against the wrong org. THE check that catches a TRIAL/wrong tenant.

        Raises XeroError unless the live connected tenant matches expected_tenant_id,
        or there is no expectation configured, or allow_override is set."""
        want = self.cfg.get("expected_tenant_id")
        if not want or allow_override:
            return
        if self.tenant_id != want:
            raise XeroError(
                f"WRONG ORG: token is connected to tenant {self.tenant_id}, "
                f"expected {want} ({self.cfg.get('expected_tenant_name','?')}). "
                f"Re-authorize and select the correct organisation."
            )

    # ── reads ────────────────────────────────────────────────────────────────
    def _request(self, path: str, params: dict | None = None, accept="application/json"):
        url = f"{API_BASE}/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {self.access_token}",
            "Xero-tenant-id": self.tenant_id or "",
            "Accept": accept,
        })
        self.last_headers: dict = {}
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                self.last_headers = dict(r.headers)
                data = r.read()
                return json.loads(data) if accept == "application/json" else data
        except urllib.error.HTTPError as e:
            self.last_headers = dict(e.headers)
            if e.code == 429:
                raise XeroError(
                    f"rate limited ({self.last_headers.get('X-Rate-Limit-Problem','?')}); "
                    f"Retry-After={self.last_headers.get('Retry-After','?')}s"
                ) from None
            raise XeroError(f"HTTP {e.code} on {path}: {e.read()[:200].decode('utf-8','ignore')}") from None

    def get(self, path: str, params: dict | None = None):
        self._refresh_if_needed()
        return self._request(path, params)

    def get_pdf(self, path: str) -> bytes:
        self._refresh_if_needed()
        return self._request(path, accept="application/pdf")

    def get_bytes(self, path: str, accept: str = "application/octet-stream") -> bytes:
        self._refresh_if_needed()
        return self._request(path, accept=accept)

    def attachments(self, endpoint: str, guid: str) -> list[dict]:
        """List attachments on a record (FileName, MimeType, ContentLength, Url)."""
        return self.get(f"{endpoint}/{guid}/Attachments").get("Attachments", [])

    def download_attachment(self, endpoint: str, guid: str, filename: str) -> bytes:
        return self.get_bytes(f"{endpoint}/{guid}/Attachments/{urllib.parse.quote(filename)}")

    def list_all(self, endpoint: str, where: str | None = None,
                 order: str | None = None, record_key: str | None = None,
                 page_size: int = 1000) -> Iterator[dict]:
        """Iterate a paginated endpoint. record_key defaults to the endpoint name.

        pageSize defaults to 1000 (Xero's max; values are clamped to 1..1000) — ~10x
        fewer calls than the old 100 default. Paged responses also include full child
        lines (LineItems / JournalLines), so paging beats per-record fetches. Endpoints
        that don't paginate just return everything on page 1."""
        record_key = record_key or endpoint
        page = 1
        while True:
            params = {"page": page, "pageSize": page_size}
            if where:
                params["where"] = where
            if order:
                params["order"] = order
            resp = self.get(endpoint, params)
            batch = resp.get(record_key, [])
            if not batch:
                return
            yield from batch
            pg = resp.get("pagination")           # {page,pageSize,pageCount,itemCount}
            if pg:
                if page >= pg.get("pageCount", page):
                    return
            elif len(batch) < page_size:
                return
            page += 1
            time.sleep(0.4)

    def rate_remaining(self) -> dict:
        """Headers from the last call: minute / day / app-minute remaining."""
        h = getattr(self, "last_headers", {})
        return {
            "minute": h.get("X-MinLimit-Remaining"),
            "day": h.get("X-DayLimit-Remaining"),
            "app_minute": h.get("X-AppMinLimit-Remaining"),
        }


# ── FY helpers (April–March fiscal year; override FY_START_MONTH for others) ──
FY_START_MONTH = int(os.environ.get("XERO_FY_START_MONTH", "4"))


def fy_range(fy: str) -> tuple[str, str]:
    """'FY18-19' -> ('2018-04-01','2019-04-01') for an April-start fiscal year."""
    m = re.match(r"FY(\d{2})-(\d{2})", fy)
    if not m:
        raise ValueError(f"bad FY label {fy!r} (want e.g. FY18-19)")
    y0 = 2000 + int(m.group(1))
    start = f"{y0}-{FY_START_MONTH:02d}-01"
    end = f"{y0 + 1}-{FY_START_MONTH:02d}-01"
    return start, end


def _xero_dt(d: str) -> str:
    y, mo, da = d.split("-")
    return f"DateTime({y},{mo},{da})"


def bank_txns_for_fy(api: XeroClient, fy: str, bank_account_id: str) -> list[dict]:
    s, e = fy_range(fy)
    where = (f'Date>={_xero_dt(s)} AND Date<{_xero_dt(e)} '
             f'AND BankAccount.AccountID==Guid("{bank_account_id}") AND Status=="AUTHORISED"')
    return list(api.list_all("BankTransactions", where=where, order="Date ASC"))


def payments_for_fy(api: XeroClient, fy: str, bank_account_id: str | None = None) -> list[dict]:
    s, e = fy_range(fy)
    where = f'Date>={_xero_dt(s)} AND Date<{_xero_dt(e)} AND Status=="AUTHORISED"'
    pmts = list(api.list_all("Payments", where=where, order="Date ASC"))
    if bank_account_id:
        pmts = [p for p in pmts if (p.get("Account") or {}).get("AccountID") == bank_account_id]
    return pmts


def mjes_for_fy(api: XeroClient, fy: str) -> list[dict]:
    s, e = fy_range(fy)
    where = f'Date>={_xero_dt(s)} AND Date<{_xero_dt(e)}'
    return list(api.list_all("ManualJournals", where=where, record_key="ManualJournals", order="Date ASC"))
