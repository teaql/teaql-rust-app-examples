#!/usr/bin/env python3
"""Replay a generated Order contract and its packaged public API in scratch storage."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from contextlib import closing
from zipfile import ZipFile


EXAMPLE = Path(__file__).resolve().parent
MANIFEST = json.loads((EXAMPLE / "generation.json").read_text())
CRATE = "order-contract-replay-core-0.1.0"
ORDER = "PO-42"
NOTE = "Use the north loading dock"
DELIVERY_NOTE = "Call receiving on arrival"
SERVICE = "https://api.teaql.io/latest"


def run(args, cwd, env, expected_error=None):
    result = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True)
    output = result.stdout + result.stderr
    if expected_error:
        matches = [line for line in output.splitlines() if all(word in line for word in expected_error)]
        if result.returncode and matches:
            print(matches[0])
            return output
    elif result.returncode == 0:
        return output
    raise RuntimeError(f"{' '.join(map(str, args[:3]))} did not give the expected result\n{output}")


def cargo(cwd, env, *args, expected_error=None):
    return run(["cargo", *args], cwd, env, expected_error)


def sha256(contents):
    return hashlib.sha256(contents).hexdigest()


def verify_revision(root, revision):
    files = sorted(p for p in root.rglob("*") if p.is_file())
    entries = b"".join(
        path.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest()
        for path in files
    )
    expected = MANIFEST["revisions"][revision]
    model = EXAMPLE / "models" / revision / "model.xml"
    assert sha256(model.read_bytes()) == expected["modelSha256"]
    assert sha256(entries) == expected["generatedTreeSha256"], f"{revision} generated tree drift"
    print(f"{revision} model={expected['modelSha256']} generated={expected['generatedTreeSha256']}")


def verify_service(work, env):
    def request(target, *args):
        return ["curl", "--disable", "-fsS", "--max-time", "40", *args, f"{SERVICE}/{target}"]

    producer = MANIFEST["generator"]
    before = run(request("version"), work, env)
    assert producer["serverVersion"] in before and producer["sourceCommit"][:8] in before, (
        "The live generator no longer matches the retained examples; run the snapshot replay"
    )
    for revision, expected in MANIFEST["revisions"].items():
        model = EXAMPLE / "models" / revision / "model.xml"
        form = ["-F", f"file=@{model}"]
        evaluation = run(request("evaluate", *form), work, env)
        findings = {
            key.lower(): int(value)
            for key, value in re.findall(r"\*\*(Errors|Warnings|Suggestions)\*\*: (\d+)", evaluation)
        }
        assert findings == expected["evaluation"], (revision, findings)
        assist = expected["fieldAssist"]
        output = work / f"{revision}-assist.md"
        run(request(assist["target"], *form, "-o", str(output)), work, env)
        assert sha256(output.read_bytes()) == assist["sha256"], f"{revision} Assist changed"
        archive = work / f"{revision}.zip"
        run(request(producer["target"], *form, "-o", str(archive)), work, env)
        with ZipFile(archive) as source:
            for member in source.infolist():
                path = PurePosixPath(member.filename)
                if path.is_absolute() or ".." in path.parts or member.external_attr >> 16 & 0o170000 == 0o120000:
                    raise ValueError(f"unexpected generated path: {path}")
            source.extractall(work / f"generated-{revision}")
        verify_revision(work / f"generated-{revision}", revision)
    assert run(request("version"), work, env) == before, "The generator changed during replay"
    print(f"PASS live evaluation, field Assist and generation against {producer['serverVersion']}")


def patch(path, name, env):
    run(["git", "apply", "--whitespace=nowarn", str(name)], path, env)


def make_app(folder, env, revision="v1", artifact=None):
    folder.mkdir()
    app = folder / "rust-app-console"
    shutil.copytree(EXAMPLE / "rust-app-console", app)
    if artifact:
        manifest = app / "Cargo.toml"
        manifest.write_text(manifest.read_text().replace("../rust-lib-core/lib", artifact.as_posix()))
    else:
        generated = folder / "rust-lib-core"
        shutil.copytree(EXAMPLE / "rust-lib-core", generated)
        for step in ("v2", "v3")[: ("v1", "v2", "v3").index(revision)]:
            patch(generated, EXAMPLE / "models" / step / "generated.patch", env)
        verify_revision(generated, revision)
    return app


def app_run(app, env, action, database):
    output = cargo(app, env, "run", "--quiet", "--locked", "--", action, str(database))
    print("\n".join(line for line in output.splitlines() if line.startswith(("SQL ", "order=", "stale "))))
    assert any(line.startswith("SQL ") and "select" in line.lower() for line in output.splitlines()), (
        "SQLite must execute a real Order query"
    )
    return output


def migrate(database, name):
    sql = (EXAMPLE / "migrations" / name).read_text()
    print(sql.strip())
    with closing(sqlite3.connect(database)) as connection:
        connection.executescript("BEGIN;\n" + sql + "\nCOMMIT;")


def state(database, expected_columns, expected_rows, projection):
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        columns = [entry[1] for entry in connection.execute("PRAGMA table_info(customer_order_data)")]
        rows = connection.execute(f"SELECT {projection} FROM customer_order_data").fetchall()
    print(f"columns={columns} expected={expected_rows} actual={rows}")
    assert set(expected_columns).issubset(columns)
    assert ("handling_note" in columns) == ("handling_note" in expected_columns)
    assert ("order_note" in columns) == ("order_note" in expected_columns)
    assert ("delivery_note" in columns) == ("delivery_note" in expected_columns)
    assert rows == expected_rows


def replay(work, env):
    database = work / "replay.sqlite"
    first = make_app(work / "v1", env)
    applied = make_app(work / "v2", env, "v2")
    renamed = make_app(work / "v3", env, "v3")
    caller_hash = sha256((first / "src/main.rs").read_bytes())
    assert all(sha256((app / "src/main.rs").read_bytes()) == caller_hash for app in (applied, renamed))
    print(f"same handwritten caller before and after regeneration {caller_hash}")

    assert NOTE in app_run(first, env, "seed", database)
    state(database, ["order_note"], [(ORDER, NOTE)], "order_number, order_note")
    migrate(database, "01-add-delivery-note.sql")
    assert NOTE in app_run(applied, env, "read", database)
    state(database, ["order_note", "delivery_note"], [(ORDER, NOTE, DELIVERY_NOTE)],
          "order_number, order_note, delivery_note")

    cargo(renamed, env, "check", "--locked", expected_error=("error[E0599]", "order_note"))
    migrate(database, "02-rename-handling-note.sql")
    patch(renamed, EXAMPLE / "models/v3/caller.patch", env)
    assert NOTE in app_run(renamed, env, "read", database)
    state(database, ["handling_note", "delivery_note"], [(ORDER, NOTE, DELIVERY_NOTE)],
          "order_number, handling_note, delivery_note")
    print("PASS schema replay: additive compatibility, compile-time rename failure, explicit migration")


def package(work, env, omit_root_export):
    work.mkdir()
    generated = work / "producer"
    shutil.copytree(EXAMPLE / "rust-lib-core", generated)
    verify_revision(generated, "v1")
    library = generated / "lib"
    shutil.copyfile(EXAMPLE / "library.Cargo.lock", library / "Cargo.lock")
    if omit_root_export:
        root = library / "src/lib.rs"
        source = root.read_text()
        assert source.count("pub use q::*;") == 1
        root.write_text(source.replace("pub use q::*;", "pub(crate) use q::*;"))
    cargo(library, env, "check", "--locked", "--lib")
    cargo(library, env, "package", "--locked", "--allow-dirty", "--no-verify")
    crate = Path(env["CARGO_TARGET_DIR"]) / "package" / f"{CRATE}.crate"
    artifact = work / "installed"
    with tarfile.open(crate, mode="r:gz") as archive:
        archive.extractall(artifact, filter="data")
    print(f"local packaged crate sha256={sha256(crate.read_bytes())} internal cargo check passed")
    return artifact / CRATE


def consumer(work, env):
    good = package(work / "original-package", env, False)
    broken = package(work / "private-export-package", env, True)
    app = make_app(work / "external-original", env, artifact=good)
    probe = make_app(work / "external-private-export", env, artifact=broken)
    cargo(probe, env, "check", "--locked", expected_error=("error[E0603]", "Q"))
    database = work / "consumer.sqlite"
    assert NOTE in app_run(app, env, "seed", database)
    assert "stale version rejected" in app_run(app, env, "edit", database)
    state(database, ["order_note"], [(ORDER, "Use the west loading dock", 2)],
          "order_number, order_note, version")
    print("PASS installed consumer: documented root import, audited edit, stale version rejection")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", nargs="?", default="all", choices=["all", "schema", "consumer"])
    parser.add_argument("--live-generator", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="teaql-order-contract-") as directory:
        work = Path(directory)
        env = os.environ.copy()
        env.update(
            CARGO_HOME=env.get("TEAQL_EXAMPLE_CARGO_CACHE", str(work / "cargo-home")),
            CARGO_TARGET_DIR=str(work / "target"),
            CARGO_INCREMENTAL="0",
            CARGO_PROFILE_DEV_DEBUG="0",
            TEAQL_LOG_ENDPOINT=str(work / "runtime.log"),
        )
        version = run(["rustc", "--version"], work, env)
        assert version.split()[1] == MANIFEST["toolchain"], version
        if args.live_generator:
            verify_service(work, env)
        if args.case in ("all", "schema"):
            replay(work, env)
        if args.case in ("all", "consumer"):
            consumer(work, env)


if __name__ == "__main__":
    main()
