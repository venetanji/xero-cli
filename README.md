# xero-cli

A small, dependency-light **swiss-army CLI + Python client over the Xero accounting API**,
built for catch-up bookkeeping and audit reconstruction — bulk reads, range-filtered
extraction, report pulls, invoice-PDF/attachment download, and robust OAuth2 connection
management. Generic over any Xero organisation.

Packaged as a [Claude Code skill](https://docs.claude.com/en/docs/claude-code/skills) so an
agent picks it up automatically, but the CLI runs standalone from any shell.

## Why

The expensive, silent Xero failure mode is authorizing against the **wrong organisation**
(a trial org, the wrong company file): auth "works", quota headers look fine, but every
record 404s and scheduled jobs burn quota forever. This tool makes *"which org am I actually
connected to?"* a first-class, enforced check (`xero auth status`, `assert_tenant()`), and
gives a clean re-auth path when a connection breaks.

## Skills

| Skill | What it covers |
|---|---|
| [`xero-cli`](skills/xero-cli/SKILL.md) | The CLI commands, the OAuth2/PKCE auth lifecycle and wrong-org guard, the read API (endpoints, `where` range filters, reports, rate limits, FY helpers), and how to extend it. |

### Layout

```
skills/xero-cli/
├── SKILL.md                 # entry point: when to use, quick reference, re-auth flow
├── CONTRIBUTING.md          # how to add commands + batch scripts; genericization rules
├── references/
│   ├── auth.md              # OAuth2/PKCE, token lifecycle, multi-tenant, wrong-org trap, scope regime
│   └── api.md               # endpoints, where-filters, reports, rate limits, FY helpers
└── scripts/
    ├── xero_client.py       # the library — config, auth, get/list_all, assert_tenant, FY helpers
    ├── xero                 # the CLI — argparse dispatcher + @command registry
    ├── config.example.json  # template for $XERO_HOME/config.json (real one is gitignored)
    └── README.md            # script registry + batch-script template
```

## Install

```bash
git clone https://github.com/venetanji/xero-cli.git ~/.claude/skills-source/xero-cli
ln -s ~/.claude/skills-source/xero-cli/skills/xero-cli ~/.claude/skills/xero-cli
ln -s ~/.claude/skills/xero-cli/scripts/xero ~/.local/bin/xero   # optional: on PATH
```

## Configure

```bash
mkdir -p ~/.config/xero-cli
cp skills/xero-cli/scripts/config.example.json ~/.config/xero-cli/config.json
# edit: client_id, client_secret, redirect_uri, tokens_path, expected_tenant_id/name
xero auth url           # authorize (PICK THE RIGHT ORG)
xero auth exchange '<redirect-url>'
xero auth status        # ✓ OK, non-TRIAL
```

`config.json` holds the client secret + tenant pin and is **never committed** — only
`config.example.json` is.

## Scope & versioning

- Targets Xero's **post-2026-03 granular-scope regime** (broad scopes return `invalid_scope`
  for new Web/PKCE apps). `DEFAULT_SCOPE` carries a proven granular set.
- Read-oriented: designed for reconstruction/extraction, not as a live posting system.
- **No client-specific data** in committed code — org identifiers live in the gitignored
  config or in command arguments.

## License

MIT (to be added).
