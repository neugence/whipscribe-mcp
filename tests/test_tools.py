"""Tests for the tool layer.

Focus on the contracts that aren't visible from client.py alone:
* Status normalization (backend ``processing`` → public ``running``).
* Idempotency-key derivation is deterministic for the same input.
* Preview building (truncation, whitespace collapse).
* Tool handlers never raise across the MCP boundary — failures
  return a structured ``ToolFailure`` object.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from whipscribe_mcp import tools
from whipscribe_mcp.tools import (
    _build_preview,
    _key_for_file,
    _key_for_url,
    _normalize_status,
)


class TestStatusNormalization:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("queued", "queued"),
            ("processing", "running"),
            ("running", "running"),
            ("done", "done"),
            ("completed", "done"),
            ("failed", "failed"),
            ("error", "failed"),
            ("PROCESSING", "running"),
            ("unknown-future-value", "queued"),
            (None, "queued"),
            (123, "queued"),
        ],
    )
    def test_normalize(self, raw: Any, expected: str) -> None:
        assert _normalize_status(raw) == expected


class TestKeyDerivation:
    def test_url_key_deterministic(self) -> None:
        a = _key_for_url("https://example.com/a.mp3", "en")
        b = _key_for_url("https://example.com/a.mp3", "en")
        assert a == b

    def test_url_key_changes_with_url(self) -> None:
        a = _key_for_url("https://example.com/a.mp3", "en")
        b = _key_for_url("https://example.com/b.mp3", "en")
        assert a != b

    def test_url_key_changes_with_language(self) -> None:
        a = _key_for_url("https://example.com/a.mp3", "en")
        b = _key_for_url("https://example.com/a.mp3", "es")
        assert a != b

    def test_url_key_format(self) -> None:
        key = _key_for_url("https://example.com/a.mp3", None)
        assert key.startswith("u-")
        assert len(key) == 50  # "u-" + 48 hex chars

    def test_file_key_changes_with_size(self, tmp_path: Path) -> None:
        path = tmp_path / "media.mp3"
        path.write_bytes(b"x" * 10)
        key_a = _key_for_file(path, "en")
        path.write_bytes(b"x" * 20)
        key_b = _key_for_file(path, "en")
        assert key_a != key_b

    def test_file_key_returns_none_for_missing(self, tmp_path: Path) -> None:
        assert _key_for_file(tmp_path / "missing.mp3", "en") is None


class TestPreview:
    def test_short_text_returned_verbatim(self) -> None:
        assert _build_preview("hello world") == "hello world"

    def test_whitespace_collapsed(self) -> None:
        assert _build_preview("  hello\n\n  world  ") == "hello world"

    def test_long_text_truncated(self) -> None:
        text = "a" * 500
        result = _build_preview(text)
        assert len(result) == 300
        assert result.endswith("…")


class TestTranscribeUrlValidation:
    @pytest.mark.asyncio
    async def test_empty_url_returns_failure(self) -> None:
        result = await tools.transcribe_url("", client=None)  # type: ignore[arg-type]
        assert result == {
            "ok": False,
            "error": {
                "code": "invalid_input",
                "message": "url must be a non-empty string.",
                "retryable": False,
            },
        }


class TestTranscribeFileValidation:
    @pytest.mark.asyncio
    async def test_missing_file_returns_failure(self, tmp_path: Path) -> None:
        result = await tools.transcribe_file(
            str(tmp_path / "nope.mp3"),
            client=None,  # type: ignore[arg-type]
        )
        assert result["ok"] is False
        assert result["error"]["code"] == "file_not_found"  # type: ignore[index]


class TestGetJobStatusValidation:
    @pytest.mark.asyncio
    async def test_empty_job_id_returns_failure(self) -> None:
        result = await tools.get_job_status("", client=None)  # type: ignore[arg-type]
        assert result["ok"] is False
        assert result["error"]["code"] == "invalid_input"  # type: ignore[index]


class TestListRecentJobsValidation:
    @pytest.mark.asyncio
    async def test_invalid_limit_returns_failure(self) -> None:
        result = await tools.list_recent_jobs("not-an-int", cache=None)  # type: ignore[arg-type]
        assert result["ok"] is False
        assert result["error"]["code"] == "invalid_input"  # type: ignore[index]


class _PollingBackend:
    """Accepts the submit, then refuses status reads until ``refused`` have been made."""

    def __init__(self, refused: int, final: str = "done") -> None:
        self.refused, self.final, self.reads = refused, final, 0

    async def submit_url(self, url: str, **_kw: Any) -> dict[str, Any]:
        return {"job_id": "job-1", "status": "queued"}

    async def get_job_status(self, job_id: str, claim_token: str | None = None) -> dict[str, Any]:
        self.reads += 1
        if self.reads <= self.refused:
            raise tools.ToolError("rate_limited", "Too many requests.", retryable=True)
        return {"job_id": job_id, "status": self.final, "audio_duration_seconds": 1568.3}

    async def get_transcript(self, job_id: str, **_kw: Any) -> str:
        return "Hello and welcome."


class TestPollSurvivesRefusedReads:
    """A free key allows 10 requests a minute. The loop read every 3 s; the tenth read was
    refused and the tool answered rate_limited for a recording that had finished (2026-12-14)."""

    @pytest.mark.asyncio
    async def test_refused_read_then_done_is_a_transcript(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("WHIPSCRIBE_MCP_POLL_INTERVAL_SECONDS", "0.5")
        monkeypatch.setattr(tools, "MAX_POLL_INTERVAL_SECONDS", 0.5)
        backend = _PollingBackend(refused=2)
        result = await tools.transcribe_url("https://example.com/a.mp3", client=backend)  # type: ignore[arg-type]
        assert result["ok"] is True
        assert result["status"] == "done" and result["job_id"] == "job-1"

    @pytest.mark.asyncio
    async def test_refused_until_the_deadline_returns_the_job_not_an_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("WHIPSCRIBE_MCP_POLL_INTERVAL_SECONDS", "0.5")
        monkeypatch.setenv("WHIPSCRIBE_MCP_POLL_TIMEOUT_SECONDS", "1")
        monkeypatch.setattr(tools, "MAX_POLL_INTERVAL_SECONDS", 0.5)
        backend = _PollingBackend(refused=99)
        result = await tools.transcribe_url("https://example.com/a.mp3", client=backend)  # type: ignore[arg-type]
        assert result["ok"] is True
        assert result["job_id"] == "job-1" and result["status"] == "queued"

    @pytest.mark.asyncio
    async def test_an_auth_error_on_a_read_still_fails(self) -> None:
        backend = _PollingBackend(refused=0)

        async def _denied(job_id: str, claim_token: str | None = None) -> dict[str, Any]:
            raise tools.ToolError("auth_invalid", "Key revoked.", retryable=False)

        backend.get_job_status = _denied  # type: ignore[method-assign]
        result = await tools.transcribe_url("https://example.com/a.mp3", client=backend)  # type: ignore[arg-type]
        assert result["ok"] is False and result["error"]["code"] == "auth_invalid"

    def test_default_interval_fits_a_free_keys_ten_a_minute(self) -> None:
        assert 60 / tools.DEFAULT_POLL_INTERVAL_SECONDS + 1 <= 10
