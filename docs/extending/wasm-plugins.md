# WASM plugins

A plugin is a small WebAssembly module that reads a privacy-safe portfolio view and returns structured cards, Inbox alerts, proposals, and logs. Plugins run offline in an isolated sandbox with **no network, filesystem, or secret access**. Chavanni draws the card data itself — plugins never inject HTML or JavaScript.

Use a plugin when a recipe or built-in can't do the job: for example a computed asset-mix card or a goal projection.

## What a plugin can read and return

- **Views:** `holdings` or `overview` (declare only what you need in `views`). Views mask PANs, PRANs, and account numbers.
- **Outputs:** `cards` (shown on Overview), `alerts` (shown in Inbox → Alerts), `proposals` (wait in Inbox → To review), and `logs`.
- **Settings:** typed fields declared in the manifest and edited in Settings → Extensions.

## Quick start from an example

Two complete, copyable plugins live in the repository:

- [`plugins/asset-drift`](../../plugins/asset-drift/README.md) — TypeScript/AssemblyScript: reads `holdings`, returns a card and alert.
- [`plugins/goal-projection`](../../plugins/goal-projection/README.md) — Rust: reads `overview`, runs a deterministic Monte Carlo simulation and returns a card.

Copy one into your own repo, rename its `id` and entry points, and build for `wasm32-wasip1`:

```bash
rustup target add wasm32-wasip1   # Rust only, once
# Build for wasm32-wasip1 (AssemblyScript or Rust)
pnpm install --frozen-lockfile   # asset-drift
pnpm run build
# or
cargo build --target wasm32-wasip1 --release
cp target/wasm32-wasip1/release/chavanni-plugin-goal-projection.wasm plugin.wasm
```

Test and zip the two files that are allowed in an upload:

```bash
uv run --project ~/chavanni chavanni ext test .   # offline; runs on built-in sample data
zip my-plugin.zip manifest.toml plugin.wasm
```

`~/chavanni` stands for your clone of this repository. Add `--json` to see the whole output, `--settings '{"threshold_pct": "7"}'` to try other settings, and `--input input.json` to use your own input. What the plugin prints on stderr, such as a Rust panic, is shown too. In the app, you find it in **Last run & logs** after a failed run.

Zip the two files, not the folder they are in. In the installed app, upload the ZIP from **Settings → Extensions → Install local plugin (.zip)**. It appears as **Unverified** and starts switched off; preview it on sample data before enabling.

## Manifest

`manifest.toml` is strictly validated. Allowed top-level keys:

`schema_version` (must be `1`), `id`, `name`, `version`, `description`, `author`, `wasm_file`, `views`, `outputs`, `settings`.

```toml
schema_version = 1
id = "my_plugin"
name = "My plugin"
version = "1.0.0"
description = "What this plugin shows"
author = "You"
wasm_file = "plugin.wasm"
views = ["overview"]        # holdings | overview
outputs = ["cards"]         # cards | alerts | proposals

[[settings]]
key = "threshold_pct"
label = "Threshold (%)"
type = "decimal"            # decimal | integer | boolean | string | select
default = "5"
min = "1"
max = "50"
help = "Shown in Settings → Extensions."
```

- `id` must match `^[a-z0-9][a-z0-9_-]{1,39}$`; `version` is three numbers such as `1.0.0`, optionally with a pre-release or build part (`1.0.0-beta.1+build.5`).
- Settings support `decimal`, `integer`, `boolean`, `string`, and `select` (`options` list + `default`). Up to 20 settings.
- Keys like `network`, `http`, `secrets`, `filesystem`, and `env` are rejected.

## Contract

Input arrives as JSON on **WASI stdin**:

```json
{
  "schema_version": 1,
  "run_date": "2026-06-15",
  "settings": {"threshold_pct": "5"},
  "views": {"overview": {"...": "privacy-safe values"}}
}
```

Output is JSON on **WASI stdout**:

```json
{
  "schema_version": 1,
  "cards": [],
  "alerts": [],
  "proposals": [],
  "logs": []
}
```

### Views

Both views have these fields. An amount is a decimal string in rupees, or `null` when Chavanni doesn't know it: show that as unknown, not as 0.

| Field | Meaning |
| --- | --- |
| `as_of` | The date of the figures, `YYYY-MM-DD` |
| `currency` | Always `INR` |
| `holdings_count`, `priced_count`, `unpriced_count` | How many holdings there are, and how many have a price |
| `cost_unknown_count` | How many holdings have an unknown cost |
| `valuation_complete` | `true` when every holding has a price |

`overview` adds:

| Field | Meaning |
| --- | --- |
| `total_market_value` | Value of the holdings with a price. `null` when there are holdings but none has one. |
| `cost_unknown_value` | Value of the holdings with an unknown cost |
| `allocation_rows` | List of `label` (such as `Direct Stocks`), `count`, `priced_count`, `unpriced_count` and `market_value` |

`holdings` adds `total_priced_value`, which is the same as `total_market_value` above, and `items`, one for each holding:

| Field | Meaning |
| --- | --- |
| `instrument_id` | Number that identifies the holding, also in a proposal |
| `name` | Name, with PANs and account numbers masked |
| `kind` | `equity`, `etf`, `mutual_fund`, `sgb`, `fixed_deposit`, `epf`, `ppf`, `nps` or `custom` |
| `bucket` | `equity` (shares and ETFs), `mutual_funds`, `nps` or `fixed_gold` (all the rest, including a government bond whose `kind` is `equity`) |
| `allocation_label` | Its row in `allocation_rows` |
| `asset_class` | `equity`, `debt`, `gold`, `hybrid`, `international`, `other` or `unknown` |
| `asset_class_source` | How the class was found, such as `kind`, `isin`, `amfi_category` or `guess` |
| `category`, `sub_category` | AMFI's scheme category, such as `Equity Scheme` and `Large Cap Fund`, or `null` |
| `units` | Units held |
| `cost_basis`, `cost_known` | Cost of the units held, and whether it is known |
| `market_value`, `is_priced` | Value, and whether there is a price |
| `currency` | Always `INR` |

### Proposals

```json
{
  "title": "Example Ltd: split 5:1",
  "operations": [
    {"action_kind": "SPLIT", "isin": "INE081A01012", "ex_date": "2026-06-01", "ratio_num": "5", "ratio_den": "1"}
  ],
  "evidence": [{"source": "NSE circular", "quote": "Face value split from Rs 10 to Rs 2"}],
  "retry_key": "example-split-2026"
}
```

A plugin can propose corporate actions only. `operations` has the same fields as [`propose_corporate_action`](../cli-and-mcp.md#corporate-action-fields). `title` is required, `evidence` is a list of `source` and `quote`, and there is no `choices`. Return the same proposal with the same `retry_key` in every run, and it waits in Inbox once.

### Limits

The full machine-readable schema is [`plugin-contract-v1.json`](../../src/chavanni/core/extensions/plugin-contract-v1.json). Money and quantities are **decimal strings**, never floats. Limits: at most 3 cards, 10 alerts, 5 proposals, 50 logs; keep decimal values as strings. Your WASM file must be ≤2 MiB, and the ZIP may contain only `manifest.toml` and the declared `.wasm` file at its root (≤2 MiB total, ≤10 entries, no symlinks/encryption).

## Lifecycle and safety

- **Global kill switch:** Settings → Extensions can turn off all plugins, hiding plugin cards and pausing scheduled runs without erasing settings.
- **Starts off:** enabling shows the plain-language permissions and a sample-data preview first. Bundled plugins also start off.
- **Bundled IDs are reserved:** an uploaded ZIP can't shadow a bundled plugin.
- **Alerts close by themselves:** return an alert in every run while it is true, each time with the same `dedup_key`. When a successful run leaves it out, Chavanni closes it. Turning the plugin off closes its alerts too.
- **Updating:** upload the new ZIP with the same `id` and confirm. Settings are kept, except values that the new version doesn't accept; those get the default. The plugin stays off until it is turned on.
- **Failures pause the plugin:** repeated failures pause it and surface the error in **Settings → Extensions** and on the **Quality** page. A `retry_key` used again for a different proposal is a failure; leave it out, or change it with the proposal.
- **Unverified limits:** uploaded plugins can raise Inbox alerts but cannot trigger external webhooks. An alert about a proposal of theirs stays in Inbox too.
- **Runs:** every day, after enabling or saving settings, with **Run now**, and when Summary is opened after the ledger changed. Plugins execute in a separate limited child process.

See [`examples` in the repo](../../plugins) and [Extending Chavanni](README.md) · [Alerts & webhooks](alerts-and-webhooks.md) · [Connected apps](connected-apps.md)
