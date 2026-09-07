"""Exercise private readiness with a real, slow status subprocess."""

import os
import subprocess
import sys

import pytest

from tools.computer_use import cua_backend
from tools.computer_use.cua_backend_daemon import _EmbeddedCuaDaemon


@pytest.mark.parametrize("returncode,expected", [(0, True), (1, False)])
def test_readiness_accepts_slow_success_but_not_failure(monkeypatch, tmp_path, returncode, expected):
    """A status round trip longer than two seconds must retain exit-code semantics."""
    status_program = tmp_path / "status.py"
    status_program.write_text(
        "import sys, time\ntime.sleep(2.5)\nsys.exit(int(sys.argv[1]))\n",
        encoding="utf-8",
    )
    daemon = _EmbeddedCuaDaemon(sys.executable, "unrestricted")
    run_quiet = cua_backend._run_quiet

    def run_status(argv, **kwargs):
        """Substitute only the executable while preserving real timeout behavior."""
        assert argv == [sys.executable, "status", "--socket", daemon.socket_path]
        return run_quiet([sys.executable, str(status_program), str(returncode)], **kwargs)

    monkeypatch.setattr(cua_backend, "_run_quiet", run_status)
    assert daemon._socket_ready(dict(os.environ)) is expected


def test_readiness_probe_timeout_still_fails_closed(monkeypatch):
    """A genuinely unresponsive status process must not count as ready."""
    daemon = _EmbeddedCuaDaemon(sys.executable, "unrestricted")

    def timeout_run(argv, **kwargs):
        """Simulate subprocess timeout through the real quiet-probe wrapper."""
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(cua_backend.subprocess, "run", timeout_run)
    assert daemon._socket_ready(dict(os.environ)) is False
