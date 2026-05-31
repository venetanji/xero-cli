# Contributing to xero-cli

This skill is meant to grow as agents hit new Xero tasks. Two ways to extend it:
**(A) add a CLI subcommand**, **(B) add a batch script** that imports the client.
Plus: keep it **generic** (no org-specific data) and fold hard-won lessons into the docs.

## Architecture in one breath

```
scripts/
  xero_client.py   # the library: config resolution, auth lifecycle, get/list_all,
                   #   assert_tenant() guard, FY helpers. Import this; don't reinvent auth.
  xero             # the CLI: thin argparse dispatcher + @command registry. One func per verb.
  commands/        # (optional) place for larger command modules
  config.example.json
```

`config.json` lives in `$XERO_HOME` (default `~/.config/xero-cli`), **never in the repo** —
it holds `client_secret` and the tenant pin. Only `config.example.json` is committed.

## A. Add a CLI subcommand

Subcommands are functions registered with `@command(name, help)` in `scripts/xero`. To add
one:

```python
@command("contacts", "list contacts: xero contacts --where 'Name==\"X\"'")
def cmd_contacts(args):
    api = _api()
    api.assert_tenant(allow_override=args.force)   # ALWAYS guard reads
    for c in api.list_all("Contacts", where=args.where, order=args.order):
        print(c["ContactID"], c.get("Name"))
    return 0     # exit code: 0 ok, non-zero on guard/usage failure
```

Rules:
- **Call `api.assert_tenant()` in any command that reads org data.** The wrong-org guard is
  the reason this tool exists. `--force` exists for the rare deliberate cross-org call.
- Return an int exit code (cron/monitoring depends on it).
- Reuse existing argparse flags (`--where --order --date --from --to --all --force`) before
  adding new ones; add new flags to the parser in `main()` only if genuinely needed.
- Let `XeroError` propagate — `main()` prints it cleanly. Don't wrap in bare `except`.

## B. Add a batch script

Heavy operations (PDF dumps, attachment backups, multi-FY ledger extraction) are **scripts
that import `xero_client`**, not commands — they have their own state/resume logic. Start
from the template (see `scripts/README.md`). A good batch script:

- Constructs `api = XeroClient()` and calls `api.assert_tenant()` up front.
- Is **resumable** (manifest of what's done; re-run skips it) and **idempotent**.
- **Gates on live quota**: read `api.rate_remaining()['day']` and stop before exhausting it;
  honour `Retry-After` on 429 (the client raises `XeroError` carrying it).
- Writes outputs to a configurable path, never a hardcoded one.
- Logs progress unbuffered (don't pipe long runs through `tail` — output buffers and
  progress vanishes).

## Genericization rules (so the skill stays reusable)

- **No company names, tenant IDs, bank-account GUIDs, or absolute home paths in committed
  code or docs.** Those belong in `config.json` (gitignored) or in command arguments.
- Fiscal year is configurable: `XERO_FY_START_MONTH` (default 4 = April). Don't assume.
- Examples in docs use placeholders (`<bank-account-id>`, `ACME LTD`, `....-....`).
- If a behaviour is Xero-version- or regime-specific (e.g. the granular-scope cutover),
  date-stamp it in `references/`.

## Folding in operational lessons

When a Xero gotcha costs real time, add it to the right place so the next agent doesn't
repeat it:

- Auth/token/scope behaviour → `references/auth.md`
- Endpoint quirks, filters, report row shapes, rate limits → `references/api.md`
- A new reusable verb → a `@command`; a new heavy job → a script + a line in `scripts/README.md`

Keep `SKILL.md` lean — it routes; depth lives in `references/`.

## Quality bar before committing

- Run `python3 -c "import xero_client"` (imports cleanly, stdlib + nothing exotic).
- Exercise the command against a live org *or* document why you couldn't.
- `xero auth status` still passes its self-check.
- No secrets, no client-specific identifiers in the diff (`git diff` and look).
