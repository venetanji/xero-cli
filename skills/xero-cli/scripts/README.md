# scripts/

| File | What |
|---|---|
| `xero_client.py` | The library — config, OAuth lifecycle, `get`/`list_all`, `assert_tenant()` wrong-org guard, FY helpers. Import it; don't reinvent auth. |
| `xero` | The CLI — argparse dispatcher + `@command` registry. Run `./xero <cmd>`. |
| `config.example.json` | Template for `$XERO_HOME/config.json` (the real one is gitignored — holds the client secret + tenant pin). |
| `commands/` | Optional home for larger command modules as the CLI grows. |

## Running

```bash
export XERO_HOME=~/.config/xero-cli        # default; holds config.json + tokens
./xero auth status                          # health + wrong-org guard
./xero ratecheck                            # quota
./xero get Invoices --where 'Type=="ACCREC"' --order 'Date ASC' --all > inv.json
./xero report TrialBalance --date 2026-03-31
```

Put `xero` on your PATH (symlink) for `xero …` without the `./`.

## Adding a batch script (template)

Heavy/resumable jobs import the client rather than being CLI verbs:

```python
#!/usr/bin/env python3
"""<what it does>. Resumable, idempotent, quota-gated."""
import sys, json, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from xero_client import XeroClient, XeroError

def main():
    api = XeroClient()
    api.assert_tenant()                      # refuse wrong org
    done = set(json.loads(Path("manifest.json").read_text())) if Path("manifest.json").exists() else set()
    for rec in api.list_all("Invoices", where='Type=="ACCREC"', order="Date ASC"):
        if rec["InvoiceID"] in done:
            continue
        # ... do work ...
        done.add(rec["InvoiceID"])
        if int(api.rate_remaining()["day"] or 0) < 60:    # gate on live day-quota
            print("day-quota low; stopping"); break
        time.sleep(1)
    Path("manifest.json").write_text(json.dumps(sorted(done)))

if __name__ == "__main__":
    try:
        main()
    except XeroError as e:
        print(f"✗ {e}", file=sys.stderr); sys.exit(1)
```

Register it here with a one-line description when you add it.
