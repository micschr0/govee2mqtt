#!/usr/bin/env python3
"""Run the hardware-independent runtime checks from one bounded entry point.

The checks reuse the existing fixture suites: the add-on launcher contract
tests, the Rust cloud-refresh worker test, the bridge process harness (HTTP,
MQTT discovery/restart and cloud outage/recovery) and the HTTP negative control.
Each check starts only its own loopback fixtures and cleans them up. This
wrapper adds per-check and total deadlines, keeps redacted logs next to the
source SHA and fails on any assertion or timeout.

Run it from the repository root:

    python3 scripts/run-runtime-checks.py
    python3 scripts/run-runtime-checks.py --list
    python3 scripts/run-runtime-checks.py --self-test

``GOVEE_RUNTIME_LOG_DIR`` overrides where evidence is written (default:
``target/runtime-logs``). ``CARGO`` and ``CARGO_TARGET_DIR`` follow the
documented project overrides.
"""

import argparse
from collections import namedtuple
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "govee2mqtt_security_local" / "local-source"
CARGO = os.environ.get("CARGO", "cargo")
BINARY = "govee"
TOTAL_TIMEOUT = 2400  # 40 minutes, including fixture startup and cleanup.
LOG_DIR = Path(os.environ.get("GOVEE_RUNTIME_LOG_DIR", ROOT / "target" / "runtime-logs"))

SENSITIVE_NAME = re.compile(
    r"(PASSWORD|PASSWD|TOKEN|SECRET|API[_-]?KEY|CREDENTIAL|PRIVATE[_-]?KEY)", re.I)
SENSITIVE_LINE = re.compile(
    r"(?i)\b(password|passwd|token|secret|api[_-]?key|credential|private[_-]?key)\b"
    r"(\s*[=:]\s*)([^\s,;\"']+)")

Check = namedtuple("Check", "name timeout scope command cwd")
Result = namedtuple("Result", "check status duration log returncode")
SELF_TEST_CREDENTIAL = "runtime-self-test-secret"


def target_dir():
    configured = Path(os.environ.get("CARGO_TARGET_DIR", "target"))
    return configured if configured.is_absolute() else SOURCE / configured


def checks():
    binary = target_dir() / "debug" / BINARY
    return (
        Check(
            "launcher", 60,
            "stubbed bashio/Supervisor contract and recording exec; no services",
            [sys.executable, "-m", "unittest", "discover", "-s", "tests",
             "-p", "test_launcher.py", "-v"],
            ROOT,
        ),
        Check(
            "cloud-recovery", 600,
            "synthetic cache and worker failure/recovery data; no network or credentials",
            [CARGO, "test", "--locked",
             "platform_inventory_recovers_without_replacing_local_identity"],
            SOURCE,
        ),
        Check(
            "bridge", 900,
            "loopback MQTT broker, UDP lamp, HTTPS proxy and HTTP bind probes; "
            "no devices or cloud credentials",
            [sys.executable, "-u", str(ROOT / "scripts" / "verify-runtime.py"), str(binary)],
            SOURCE,
        ),
        Check(
            "http-negative-control", 600,
            "scratch copy with injected HTTP startup defects; proves the bridge assertions fail",
            [sys.executable, str(ROOT / "scripts" / "verify-http-negative-control.py")],
            ROOT,
        ),
    )


def redact(text, extra=()):
    values = {value for name, value in os.environ.items()
              if SENSITIVE_NAME.search(name) and len(value) >= 4}
    values.update(value for value in extra if value)
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, "[redacted]")
    return SENSITIVE_LINE.sub(r"\1\2[redacted]", text)


def source_identity():
    try:
        sha = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout.strip()
        dirty = bool(subprocess.run(
            ["git", "-C", str(ROOT), "status", "--porcelain"],
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout)
        return sha, dirty
    except (OSError, subprocess.SubprocessError):
        return "unknown", True


def signal_group(process, sig):
    try:
        os.killpg(os.getpgid(process.pid), sig)
    except ProcessLookupError:
        pass


def run_check(check, log_dir, deadline, extra_secrets=()):
    log = log_dir / f"{check.name}.log"
    remaining = min(check.timeout, deadline - time.monotonic())
    if remaining <= 0:
        log.write_text("not run: total runtime deadline reached\n")
        return Result(check, "skipped", 0.0, log, None)

    print(f"\n== {check.name} (timeout {check.timeout}s; {check.scope})", flush=True)
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            check.command, cwd=check.cwd, env=os.environ.copy(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            start_new_session=True,
        )
    except OSError as error:
        log.write_text(redact(f"failed to start: {error}\n", extra_secrets))
        print(redact(str(error), extra_secrets), file=sys.stderr)
        return Result(check, "fail", time.monotonic() - started, log, None)

    status, returncode = "pass", None
    try:
        output, _ = process.communicate(timeout=remaining)
        returncode = process.returncode
        if returncode != 0:
            status = "fail"
    except subprocess.TimeoutExpired:
        status = "timeout"
        signal_group(process, signal.SIGTERM)
        try:
            output, _ = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            signal_group(process, signal.SIGKILL)
            output, _ = process.communicate()
    except BaseException:
        signal_group(process, signal.SIGKILL)
        process.communicate()
        raise

    elapsed = time.monotonic() - started
    output = redact(output or "", extra_secrets)
    log.write_text(output or "(no output)\n")
    if output:
        print(output, end="" if output.endswith("\n") else "\n")
    if status == "timeout":
        print(f"FAIL: {check.name} timed out after {check.timeout}s", file=sys.stderr)
    elif status == "fail":
        print(f"FAIL: {check.name} exited {returncode}", file=sys.stderr)
    else:
        print(f"PASS: {check.name} in {elapsed:.1f}s", flush=True)
    return Result(check, status, elapsed, log, returncode)


def write_console(log_dir, sha, dirty, results, extra_secrets=()):
    lines = [
        f"source sha: {sha}",
        f"working tree: {'dirty' if dirty else 'clean'}",
        f"log dir: {log_dir}",
        "",
    ]
    for result in results:
        lines.append(
            f"{result.status.upper():7} {result.check.name:22} "
            f"{result.duration:7.1f}s  {' '.join(result.check.command)}")
    summary = redact("\n".join(lines) + "\n", extra_secrets)
    (log_dir / "summary.txt").write_text(summary)

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        rows = "\n".join(
            f"| {result.check.name} | {result.status} | {result.duration:.1f}s "
            f"| {result.check.scope} |" for result in results)
        with open(step_summary, "a", encoding="utf-8") as stream:
            stream.write(
                "## Runtime checks\n\n"
                f"Source: `{sha}` ({'dirty' if dirty else 'clean'})\n\n"
                "| Check | Result | Duration | Fixture scope |\n"
                "| --- | --- | --- | --- |\n"
                f"{rows}\n\n"
                f"Evidence: `{log_dir}`\n")
    return summary


def execute(selected, log_dir, total=TOTAL_TIMEOUT, extra_secrets=()):
    log_dir.mkdir(parents=True, exist_ok=True)
    sha, dirty = source_identity()
    deadline = time.monotonic() + total
    results = [run_check(check, log_dir, deadline, extra_secrets) for check in selected]
    summary = write_console(log_dir, sha, dirty, results, extra_secrets)
    return sha, results, summary


def list_checks():
    print(f"total budget: {TOTAL_TIMEOUT}s; log dir: {LOG_DIR}/<source-sha>")
    for check in checks():
        print(f"\n{check.name} (timeout {check.timeout}s, cwd {check.cwd})\n"
              f"  fixtures: {check.scope}\n"
              f"  command: {' '.join(check.command)}")


def intentional_checks():
    return (
        Check(
            "intentional-assertion", 30, "none",
            [sys.executable, "-c",
             "import sys; print('credential=' + sys.argv[1]); "
             "sys.stderr.write('AssertionError: intentional fixture failure\\n'); sys.exit(1)",
             SELF_TEST_CREDENTIAL],
            ROOT,
        ),
        Check(
            "intentional-timeout", 1, "none",
            [sys.executable, "-c", "import time; time.sleep(30)"],
            ROOT,
        ),
    )


def finish(results, sha, log_dir):
    failed = [result for result in results if result.status != "pass"]
    if failed:
        print(f"FAIL: {len(failed)} runtime check(s) failed; evidence in {log_dir} "
              f"for source sha {sha}", file=sys.stderr)
        return 1
    print(f"PASS: all runtime checks passed for source sha {sha}; evidence in {log_dir}")
    return 0


def failure_fixture(log_dir):
    sha, results, summary = execute(intentional_checks(), Path(log_dir), total=60,
                                    extra_secrets=[SELF_TEST_CREDENTIAL])
    print("\n" + summary)
    return finish(results, sha, log_dir)


def self_test():
    with tempfile.TemporaryDirectory(prefix="govee-runtime-self-test-") as scratch:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--failure-fixture", scratch],
            capture_output=True, text=True, timeout=120,
        )
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        problems = []
        if result.returncode != 1:
            problems.append(f"intentional CLI run exited {result.returncode}, not 1")
        assertion_log = Path(scratch) / "intentional-assertion.log"
        timeout_log = Path(scratch) / "intentional-timeout.log"
        if not assertion_log.exists() or "intentional fixture failure" not in assertion_log.read_text():
            problems.append("assertion log lost the failure message")
        if not timeout_log.exists():
            problems.append("timeout log was not written")
        if not assertion_log.exists() or SELF_TEST_CREDENTIAL in assertion_log.read_text() \
                or "[redacted]" not in assertion_log.read_text():
            problems.append("assertion log did not redact the fixture credential")
        sha = source_identity()[0]
        summary = (Path(scratch) / "summary.txt").read_text()
        if "TIMEOUT intentional-timeout" not in summary:
            problems.append("summary lost the timeout result")
        if sha not in summary:
            problems.append("summary lost the source SHA")
        if SELF_TEST_CREDENTIAL in summary:
            problems.append("summary did not redact the fixture credential")
        if problems:
            raise SystemExit("FAIL: wrapper self-test: " + "; ".join(problems))
        print(f"PASS: wrapper exited 1 and recorded assertion and timeout failures "
              f"with redacted logs and source sha {sha}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--list", action="store_true", help="show included checks and fixtures")
    parser.add_argument("--self-test", action="store_true",
                        help="prove the wrapper records intentional failures")
    parser.add_argument("--failure-fixture", metavar="LOG_DIR", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.list:
        list_checks()
        return 0
    if args.failure_fixture:
        return failure_fixture(args.failure_fixture)
    if args.self_test:
        self_test()
        return 0

    binary = target_dir() / "debug" / BINARY
    if not binary.exists():
        raise SystemExit(f"FAIL: missing {binary}; run `mise run build` first")
    sha, _ = source_identity()
    log_dir = LOG_DIR / sha
    _, results, summary = execute(checks(), log_dir)
    print("\n" + summary)
    return finish(results, sha, log_dir)


if __name__ == "__main__":
    sys.exit(main())
