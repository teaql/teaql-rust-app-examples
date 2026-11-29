# Can an Order consumer survive a model change?

A receiving operator asks for a delivery note on an existing purchase order.
Later the team renames the receiving instruction field. An external app also
depends on the generated crate's documented public `Q` import. Both changes
are exercised against the same synthetic Order scenario and real SQLite.

From the repository root, with Rust 1.97.1, Python 3.12+, Git and a C compiler:

```sh
python3 005-order-contract-replay/verify.py
```

The verifier downloads the locked public dependencies from crates.io and uses
temporary build and database directories. Run one case at a time with
`verify.py schema` or `verify.py consumer`.

## Model change replay

| Model | Change | Expected result |
| --- | --- | --- |
| [v1](models/v1/model.xml) | Order with `order_note` | Seed and read `PO-42` through the generated API. |
| [v2](models/v2/model.xml) | Add optional `delivery_note` | The original app compiles and reads the same receiving instruction after the migration. |
| [v3](models/v3/model.xml) | Rename `order_note` to `handling_note` | The original app fails to compile. The two-call application update and explicit rename migration restore the same query result. |

The [application](rust-app-console/src/main.rs) stays byte-identical across the
initial generation replay. [Migrations](migrations) describe database changes
explicitly. The runner prints actual SQLite queries and checks the resulting
schema and data with a separate read-only connection.

The example keeps the v1 generated files and the two verified diffs from the
generator. The default command replays those snapshots, with hashes for each
model and generated tree. The [generation manifest](generation.json) records
the producer, evaluation outcome, exact field Assist targets, and public
runtime version.

With `curl` and the exact generator version still live, add
`--live-generator` to re-evaluate each model, retrieve its field Assist and
compare fresh output against the recorded hashes before running the cases.

## Check the external app

The verifier runs `cargo check --lib` and creates a local `.crate` archive.
An independent app outside the producer workspace consumes the unpacked archive
through its explicit manifest dependency. The verifier prints the archive hash.
A second package has a crate-private root `Q` re-export. Its internal check
still succeeds, and the separate app receives the expected Rust privacy error.

The original package compiles and seeds, queries and edits `PO-42` with an
audited save. The competing stale save is rejected. A read-only SQLite check
confirms the edited note and exact persisted version. The generated Order
library is packaged locally. The TeaQL runtime and provider are public crates.
