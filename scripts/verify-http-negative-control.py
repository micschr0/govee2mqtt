#!/usr/bin/env python3
"""Negative control for the HTTP opt-in process checks in verify-runtime.py.

The process checks in ``scripts/verify-runtime.py`` prove that the real ``serve``
startup path opens no HTTP listener without an opt-in and binds exactly the
configured loopback address. This script proves those assertions can fail.

It copies the application source to a scratch directory (the working tree is
never modified), builds it, runs the two HTTP-related process cases and requires
them to pass. Then it injects each defect the issue names into the scratch copy
only, rebuilds and requires the unchanged process assertions to fail:

* no opt-in still enables an HTTP listener, and
* the server ignores the configured bind address and listens on a wildcard.

Finally it rebuilds the pristine binary and verifies the working tree and the
binary are restored. Run it from the repository root:

    python3 scripts/verify-http-negative-control.py
"""

import argparse
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "govee2mqtt_security_local" / "local-source"
HARNESS = ROOT / "scripts" / "verify-runtime.py"
CARGO = os.environ.get("CARGO", "cargo")
BINARY = "govee"

# The startup defects named by issue #11. Each entry patches exactly one
# occurrence in the scratch copy and expects the relevant unchanged assertion.
MUTATIONS = {
    "default-listener": {
        "file": "src/commands/serve.rs",
        "old": '            None => crate::opt_env_var::<SocketAddr>("GOVEE_HTTP_BIND")?,\n',
        "new": '            // negative control: HTTP is enabled without any opt-in\n'
               '            None => crate::opt_env_var::<SocketAddr>("GOVEE_HTTP_BIND")?\n'
               '                .or(Some("0.0.0.0:0".parse().unwrap())),\n',
        "case": "no-http",
        "error": "unexpected default TCP listener",
    },
    "wildcard-bind": {
        "file": "src/service/http.rs",
        "old": "    let listener = tokio::net::TcpListener::bind(bind_addr)\n",
        "new": "    // negative control: ignore the configured bind address\n"
               "    let bind_addr: SocketAddr =\n"
               "        (std::net::Ipv4Addr::UNSPECIFIED, bind_addr.port()).into();\n"
               "    let listener = tokio::net::TcpListener::bind(bind_addr)\n",
        "case": "http",
        "error": "bridge did not bind HTTP exclusively to the selected loopback address",
    },
}

CASES = {"no-http": {}, "http": {"http": True}}


def run_harness_case(kind, binary):
    spec = importlib.util.spec_from_file_location("verify_runtime", HARNESS)
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    with harness.bridge_fixture() as fixture:
        harness.bridge(binary, *fixture, **CASES[kind])
    print(f"PASS: {kind}")


def build(source_dir, target_dir):
    subprocess.run(
        [CARGO, "build", "--locked", "--bin", BINARY, "--target-dir", str(target_dir)],
        cwd=source_dir, check=True, timeout=900,
    )
    return target_dir / "debug" / BINARY


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def invoke(kind, binary, timeout):
    started = time.monotonic()
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--run-case", kind, str(binary)],
        capture_output=True, text=True, timeout=timeout,
    )
    return result, time.monotonic() - started


def failure_line(output):
    lines = [line.strip() for line in output.splitlines() if line.startswith("AssertionError:")]
    return lines[-1] if lines else ""


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run-case", choices=CASES, help=argparse.SUPPRESS)
    parser.add_argument("binary", nargs="?", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.run_case:
        run_harness_case(args.run_case, args.binary.resolve(strict=True))
        return

    if subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"],
                      capture_output=True, text=True, check=True).stdout:
        raise SystemExit("refusing to run from a dirty working tree")
    target_dir = SOURCE / "target"
    pristine = build(SOURCE, target_dir)
    pristine_sha = sha256(pristine)
    print(f"pristine binary {pristine} sha256={pristine_sha}")

    scratch_root = Path(tempfile.mkdtemp(prefix="govee-http-negative-control-"))
    scratch = scratch_root / "local-source"
    print(f"scratch copy {scratch}")
    try:
        shutil.copytree(SOURCE, scratch, ignore=shutil.ignore_patterns("target", "docker-target"))
        for kind in CASES:
            result, elapsed = invoke(kind, pristine, timeout=180)
            print(f"baseline {kind}: exit={result.returncode} in {elapsed:.1f}s")
            if result.returncode != 0:
                raise SystemExit(f"baseline {kind} did not pass:\n{result.stderr[-2000:]}")

        for name, mutation in MUTATIONS.items():
            original = SOURCE / mutation["file"]
            path = scratch / mutation["file"]
            shutil.copy2(original, path)
            text = path.read_text()
            if text.count(mutation["old"]) != 1:
                raise SystemExit(f"mutation {name}: expected one anchor in {mutation['file']}")
            path.write_text(text.replace(mutation["old"], mutation["new"]))
            mutant = build(scratch, target_dir)
            # Keep the mutant: the next build overwrites the shared output path.
            kept = scratch_root / f"govee-{name}"
            shutil.copy2(mutant, kept)
            result, elapsed = invoke(mutation["case"], kept, timeout=180)
            observed = failure_line(result.stderr)
            print(f"mutation {name}: exit={result.returncode} in {elapsed:.1f}s "
                  f"| {observed or 'no AssertionError'}")
            if result.returncode == 0 or mutation["error"] not in result.stderr:
                raise SystemExit(
                    f"mutation {name} was not caught by {mutation['case']}; "
                    f"expected {mutation['error']!r}\n{result.stderr[-2000:]}"
                )

        # Restore the binary the mutants overwrote and prove the tree is clean.
        pristine.unlink()
        build(SOURCE, target_dir)
        if sha256(pristine) != pristine_sha:
            raise SystemExit("restored binary differs from the pristine build")
        if subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"],
                          capture_output=True, text=True, check=True).stdout:
            raise SystemExit("working tree is dirty after the control")
    except BaseException:
        print(f"scratch kept for inspection: {scratch_root}", file=sys.stderr)
        raise
    shutil.rmtree(scratch_root)
    print("PASS: both startup defects are rejected by the unchanged process checks")


if __name__ == "__main__":
    main()
