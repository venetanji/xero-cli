# Xero API — endpoints, filters, reports, rate limits

Base: `https://api.xero.com/api.xro/2.0`. Auth header `Authorization: Bearer <token>`
plus `Xero-tenant-id: <id>` (the client adds both). `Accept: application/json` for data,
`application/pdf` for invoice PDFs.

## Reading endpoints

| Endpoint | Record key | Notes |
|---|---|---|
| `Organisation` | `Organisations` | single record; `Class`, FY end, base currency |
| `Contacts` | `Contacts` | 100/page; `where Name=="X"` |
| `Invoices` | `Invoices` | `where Type=="ACCREC"` (sales) / `"ACCPAY"` (bills) |
| `Payments` | `Payments` | invoice/bill settlements; filter bank client-side by `Account.AccountID` |
| `BankTransactions` | `BankTransactions` | Spend/Receive money; `where BankAccount.AccountID==Guid("..")` |
| `ManualJournals` | `ManualJournals` | rare bank-affecting JEs |
| `Accounts` / `TaxRates` / `Items` | resp. | masters |

`xero get <Endpoint> --where '...' --order 'Date ASC' --all` paginates everything.

## `where` range filters (the efficiency win)

The REST `where` parameter supports range operators — pull **one FY of one account in a
handful of calls** instead of brute-paginating tens of thousands of records:

```
Date>=DateTime(2018,04,01) AND Date<DateTime(2019,04,01)
  AND BankAccount.AccountID==Guid("a9d603a9-....") AND Status=="AUTHORISED"
```

Always add `order=Date ASC` for deterministic pagination. Use `If-Modified-Since` (header)
for incremental re-sync.

FY helpers in `xero_client.py` build these for you (April-start FY by default; override
with `XERO_FY_START_MONTH`):

```python
from xero_client import XeroClient, bank_txns_for_fy, payments_for_fy, mjes_for_fy
api = XeroClient()
bt = bank_txns_for_fy(api, "FY18-19", "<bank-account-id>")
pm = payments_for_fy(api, "FY18-19", "<bank-account-id>")   # client-side bank filter
mj = mjes_for_fy(api, "FY18-19")
```

A complete bank picture for a FY = BankTransactions + Payments + (rare) ManualJournals.
Beware: inter-account transfers double-count across source+destination — dedup when
combining. Also: a `ManualJournal` with `ShowOnCashBasisReports:false` (the default is
`true`) is **excluded from bank/cash reports** — if a bank-affecting MJE is missing from
BankSummary, check that flag.

## Pagination & query optimisation

- **`pageSize` goes up to 1000** (default 100, min 1; out-of-range values are clamped).
  `xero_client.list_all` pages at 1000 → ~10x fewer calls. Pass `?page=N&pageSize=1000`.
- Paged responses carry a `pagination` object — `{page, pageSize, pageCount, itemCount}`
  — terminate on `page >= pageCount` (the client does this; falls back to short-page on
  endpoints that don't return `pagination`).
- **Paging returns full child lines** (LineItems / JournalLines). An *unpaged* multi-record
  Invoice/ManualJournal/Contact response omits them — always page.
- Only specific fields are **optimised** for `where`/`order` per endpoint; an unoptimised
  filter or sort on a large org returns **HTTP 400** (not a slow success):
  - BankTransactions: `where` on `Type`, `Status`, `Date`(range), `Contact.ContactID`; `order` by `Date`, `BankTransactionID`, `UpdatedDateUTC`.
  - Invoices: `where` on `Status`, `Type`, `Date`/`DueDate`/`AmountDue`(range), `Contact.ContactID`/`Name`/`ContactNumber`, `InvoiceNumber`, `Reference`.
  - Contacts: `where` on `ContactStatus`, `Name`, `EmailAddress`, `AccountNumber`, `ContactID`.
- `OR` and any `UpdatedDateUTC` predicate are **unoptimised** — prefer `AND`-only filters and
  use the `If-Modified-Since` header for incremental sync. List params (`IDs=`, `Statuses=`,
  `ContactIDs=`) beat `OR`.
- Requests that would process **>100k documents** return 400 `HighVolumeException`
  (`ErrorNumber 51`) — narrow the date range. `ContactName` is **not unique**; key on `ContactID`.

## Reports

`xero report <Name> [--date D | --from D --to D]`:

| Report | Params |
|---|---|
| `TrialBalance` | `--date` |
| `BalanceSheet` | `--date` |
| `ProfitAndLoss` | `--from --to` |
| `BankSummary` | `--from --to` (opening/closing + in/out per bank) |
| `ExecutiveSummary` | `--date` |
| `AgedReceivablesByContact` / `AgedPayablesByContact` | `contactId`, `date` (via `get`) |

Report rows are nested `Reports[0].Rows[]` where each row has a `RowType`
(`Header`/`Section`/`Row`/`SummaryRow`); `Section` rows nest more `Rows[]`. Each
`Cells[].Value` is a **string** (parse numbers as float). The account/invoice GUID for a
cell is in `Cells[].Attributes[]` as `{Id:"account"|"invoiceID", Value:"<GUID>"}` — that's
how you map a report line back to a ledger account.

- Reports don't paginate (full data in one call).
- A Xero user with the **"No reports" role → HTTP 403** on all `/Reports` and `/Journals`.
- Useful params beyond dates: `periods` + `timeframe` (MONTH/QUARTER/YEAR) for multi-period
  columns; **`paymentsOnly=true`** on BalanceSheet/ProfitAndLoss/TrialBalance returns the
  **cash basis** (handy to cross-check against bank statements); `standardLayout=true` avoids
  custom layouts. Aged reports require `contactID`.

## General Ledger (`/Journals`)

The true GL. **Separate scope `accounting.journals.read`** (NOT covered by any
`accounting.transactions`/`manualjournals` scope), and typically gated behind a paid tier +
security assessment. Paginates by **`offset`** (pass `?offset=100`, `200`, …), hard cap
**100 records/call**. Often unavailable — document the gap rather than assuming access.

## Attachments & Files

Two distinct mechanisms:

**Per-record attachments** (Accounting API) — `GET/POST/PUT
{Endpoint}/{Guid}/Attachments/{Filename}` on Invoices, BankTransactions, ManualJournals,
Contacts, Accounts, Receipts, CreditNotes, PurchaseOrders, Quotes, etc. Limits: **10 MB and
10 attachments per document**. Upload body is **raw bytes** with the file's `Content-Type`.
Forbidden filename chars `< > : " / \ | ? * + \0` (encode brackets only). List returns
`FileName, MimeType, ContentLength, Url`. Scope `accounting.attachments[.read]`.

```bash
xero attachments Invoices <InvoiceID>                 # list
xero attachments Invoices <InvoiceID> bill.pdf out.pdf # download one
```

**Files API** (`files.xro/1.0/`, scope `files[.read]`, available to all apps) — a shared
folder/inbox **library**: a file lives once and is *associated* with multiple objects.
Upload is **multipart/form-data** (not raw). Every org has an undeletable **Inbox** folder
with an email address. Use it when one document backs several ledger records; use per-record
attachments for a simple 1:1 attach.

## Rate limits (per tenant)

| Window | Limit | Header |
|---|---|---|
| Concurrent | 5 in-flight | — |
| Minute | 60 | `X-MinLimit-Remaining` |
| Day | **1,000 (starter tier) / 5,000 (higher tiers)** | `X-DayLimit-Remaining` |
| App-wide minute | 10,000 | `X-AppMinLimit-Remaining` |

Limits are per **tenant×app-connection** pair (one tenant hitting a limit doesn't affect
others); only the app-wide minute limit is shared. The daily window is **fixed (not
rolling)** and resets at a per-tenant time — Xero cannot reset it on request.

On 429: `Retry-After` (integer seconds) + `X-Rate-Limit-Problem` (`minute`/`day`/`concurrent`).
The client raises a clear `XeroError` on 429. **Run `xero ratecheck` before a big batch**;
gate long jobs on the live `X-DayLimit-Remaining` (an internal counter can't see prior runs
in the same window). `client.rate_remaining()` returns the last call's headers. Note: the day
limit may be **1,000** on a starter-tier app — verify in the Developer Portal before assuming
5,000.

Ref: <https://developer.xero.com/documentation/best-practices/api-call-efficiencies/rate-limits/>
