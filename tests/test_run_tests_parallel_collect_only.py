"""Collection-only accounting for scripts/run_tests_parallel.py.

Execution-summary scraping misses ``--collect-only``/``--co`` (especially
``-qq``'s ``file.py: N`` form). These tests drive the real runner over tiny
subprocess fixtures and pin MEASURED selected counts, exit gates, and the
execution-duration cache staying untouched.
"""

from __future__ import annotations

import subprocess
import shutil
import runpy
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNNER = REPO_ROOT / "scripts" / "run_tests_parallel.py"
PYTHON = sys.executable


@pytest.fixture(autouse=True)
def isolated_runner(tmp_path: Path, monkeypatch):
    """Keep nested runner duration writes independent of concurrent test files."""
    root = tmp_path / "runner_repo"
    (root / "scripts").mkdir(parents=True)
    runner = root / "scripts" / RUNNER.name
    shutil.copy2(RUNNER, runner)
    monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", root)
    monkeypatch.setattr(sys.modules[__name__], "RUNNER", runner)


def _write(path: Path, body: str) -> Path:
    """Write ``body`` to ``path`` (creating parents) and return ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    return path


def _param_probe(tmp_path: Path) -> Path:
    """One plain test + a 3-way parametrize (4 selected items total)."""
    d = tmp_path / "param_probe"
    _write(
        d / "test_param.py",
        """
        import pytest
        import warnings
        warnings.warn("999 tests collected; 888 passed; node_id[123456]")

        def test_one():
            assert False, "collection must not execute"

        @pytest.mark.parametrize("n", [1, 2, 3])
        def test_param(n):
            assert False, "collection must not execute"
        """,
    )
    return d


def _run_runner(probe: Path, *extra: str, timeout: float = 90) -> subprocess.CompletedProcess:
    """Invoke the parallel runner against ``probe`` with shared safe defaults."""
    return subprocess.run(
        [
            PYTHON,
            str(RUNNER),
            "--paths",
            str(probe),
            "-j",
            "1",
            "--file-timeout",
            "30",
            "--file-retries",
            "0",
            *extra,
        ],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


@pytest.mark.parametrize(
    "extra",
    [
        ("--collect-only",),
        ("--co",),
        ("--collect-only", "-q"),
        ("--co", "-q"),
        ("--collect-only", "-qq"),
        ("--co", "-qq"),
        ("--", "--collect-only"),
        ("--", "--co"),
        ("--", "--collect-only", "-q"),
        ("--", "--collect-only", "-qq"),
        ("--", "--co", "-q"),
        ("--", "--co", "-qq"),
        ("-q", "--", "--collect-only"),
    ],
)
def test_parameterized_collection_all_flag_forms(tmp_path: Path, extra: tuple[str, ...]) -> None:
    """Collect-only reports MEASURED selected=4 for every flag/verbosity form."""
    probe = _param_probe(tmp_path)
    proc = _run_runner(probe, *extra)
    assert proc.returncode == 0, proc.stdout
    assert "4 tests selected (collection only; not executed)" in proc.stdout
    assert "tests passed" not in proc.stdout
    assert "NO TESTS RAN" not in proc.stdout
    assert "~" not in proc.stdout


def test_partial_deselection_accurate_selected_count(tmp_path: Path) -> None:
    """``-k`` that keeps one of four items reports selected=1, not approx source counts."""
    probe = _param_probe(tmp_path)
    proc = _run_runner(probe, "--collect-only", "-q", "-k", "test_one")
    assert proc.returncode == 0, proc.stdout
    assert "1 tests selected (collection only; not executed)" in proc.stdout


def test_fully_deselected_is_nonzero(tmp_path: Path) -> None:
    """A collect-only ``-k`` that matches nothing fails the aggregate-zero gate."""
    probe = _param_probe(tmp_path)
    proc = _run_runner(probe, "--co", "-q", "-k", "zzz_no_match")
    assert proc.returncode == 1, proc.stdout
    assert "NO TESTS RAN" in proc.stdout


def test_empty_discovery_is_nonzero(tmp_path: Path) -> None:
    """No discoverable test files is a hard failure (not a green zero)."""
    empty = tmp_path / "empty_root"
    empty.mkdir()
    proc = _run_runner(empty, "--collect-only", "-q")
    assert proc.returncode == 1, proc.stdout
    assert "No test files to run" in proc.stdout


def test_zero_file_plus_positive_succeeds(tmp_path: Path) -> None:
    """Per-file empty collection is tolerated when another file selects tests."""
    d = tmp_path / "mixed"
    _write(d / "test_empty.py", "# no tests here\n")
    _write(
        d / "test_ok.py",
        """
        def test_ok():
            assert True
        """,
    )
    proc = _run_runner(d, "--collect-only", "-q")
    assert proc.returncode == 0, proc.stdout
    assert "1 tests selected (collection only; not executed)" in proc.stdout


def test_all_zero_files_fail(tmp_path: Path) -> None:
    """Every file collecting zero items fails aggregate-zero, even if per-file rc=5 is remapped."""
    d = tmp_path / "all_zero"
    _write(d / "test_empty_a.py", "# none\n")
    _write(d / "test_empty_b.py", "# none\n")
    proc = _run_runner(d, "--co", "-q")
    assert proc.returncode == 1, proc.stdout
    assert "NO TESTS RAN" in proc.stdout


def test_positive_plus_import_error_is_nonzero(tmp_path: Path) -> None:
    """A good collect file cannot launder a sibling collection/import error."""
    d = tmp_path / "import_mix"
    _write(
        d / "test_ok.py",
        """
        def test_ok():
            assert True
        """,
    )
    _write(d / "test_bad.py", "import nonexistent_mod_xyz_collect_only\n")
    proc = _run_runner(d, "--collect-only", "-q")
    assert proc.returncode != 0, proc.stdout


def test_usage_error_is_nonzero(tmp_path: Path) -> None:
    """Pytest CLI usage errors stay non-zero under collect-only."""
    probe = _param_probe(tmp_path)
    proc = _run_runner(probe, "--collect-only", "--definitely-not-a-pytest-flag")
    assert proc.returncode != 0, proc.stdout


def test_timeout_is_nonzero(tmp_path: Path) -> None:
    """A hung collection tripwire still exits non-zero via the file-timeout gate."""
    d = tmp_path / "hang"
    _write(
        d / "test_hang.py",
        """
        import time
        time.sleep(60)

        def test_never():
            assert True
        """,
    )
    proc = subprocess.run(
        [
            PYTHON,
            str(RUNNER),
            "--paths",
            str(d),
            "-j",
            "1",
            "--file-timeout",
            "2",
            "--file-retries",
            "0",
            "--collect-only",
            "-q",
        ],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode != 0, proc.stdout
    assert "exceeded" in proc.stdout.lower() or "timeout" in proc.stdout.lower()


def test_ordinary_pass_fail_skipped_xfail_unchanged(tmp_path: Path) -> None:
    """Execution-mode accounting is unchanged when collect-only is not requested."""
    d = tmp_path / "exec_modes"
    _write(
        d / "test_modes.py",
        """
        import pytest

        def test_pass():
            assert True

        def test_fail():
            assert False

        @pytest.mark.skip(reason="skipme")
        def test_skip():
            assert False

        @pytest.mark.xfail(strict=False, reason="expect fail")
        def test_xfail():
            assert False
        """,
    )
    proc = _run_runner(d, "-q")
    assert proc.returncode == 1, proc.stdout
    assert "1 tests passed" in proc.stdout
    assert "1 failed" in proc.stdout
    assert "skipped" in proc.stdout
    assert "collection only" not in proc.stdout


def test_collection_summary_explicitly_no_execution(tmp_path: Path) -> None:
    """Successful collect-only summary names selection and denies execution."""
    probe = _param_probe(tmp_path)
    proc = _run_runner(probe, "--collect-only", "-q")
    assert proc.returncode == 0, proc.stdout
    assert "collection only; not executed" in proc.stdout
    assert "tests passed" not in proc.stdout
    assert "Durations cached" not in proc.stdout


@pytest.mark.parametrize("seed_cache", [False, True])
def test_collect_only_leaves_duration_cache_bytes_unchanged(tmp_path: Path, seed_cache: bool) -> None:
    """Collect-only must not create or mutate the execution-duration cache file."""
    probe = _param_probe(tmp_path)
    cache = REPO_ROOT / "test_durations.json"
    if seed_cache:
        cache.write_bytes(b'{"existing.py": 123.456}\n')
    before_exists = cache.is_file()
    before = cache.read_bytes() if before_exists else None

    proc = _run_runner(probe, "--co", "-qq")
    assert proc.returncode == 0, proc.stdout
    assert "Durations cached" not in proc.stdout

    if before_exists:
        assert cache.is_file()
        assert cache.read_bytes() == before
    else:
        assert not cache.is_file(), "collect-only must not create test_durations.json"


def test_missing_collection_evidence_fails_closed(tmp_path: Path) -> None:
    """Disabling the accounting plugin must not turn unmeasured files green."""
    probe = _param_probe(tmp_path)
    proc = _run_runner(probe, "--co", "-p", "no:hermes_parallel_collect_acct")
    assert proc.returncode == 1, proc.stdout
    assert "Collection accounting unavailable" in proc.stdout


def test_launch_failure_cleans_collection_plugin(tmp_path: Path, monkeypatch) -> None:
    """An OS launch failure cannot leave a private plugin temp root behind."""
    runner = runpy.run_path(str(RUNNER))
    roots = []

    def fail_launch(*args, **kwargs):
        """Capture the real attempt directory before simulating launch failure."""
        root = Path(kwargs["env"]["PYTEST_DEBUG_TEMPROOT"])
        roots.append(root)
        assert (root / "hermes_parallel_collect_acct.py").is_file()
        raise OSError("fixture launch failure")

    monkeypatch.setattr(subprocess, "Popen", fail_launch)
    with pytest.raises(OSError, match="fixture launch failure"):
        runner["_run_one_file_once"](tmp_path / "test_unused.py", ["--co"], REPO_ROOT, 5)
    assert roots
    assert all(not root.exists() for root in roots)
