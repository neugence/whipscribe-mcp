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


class _ReplayClient:
    """Stand-in for WhipscribeClient that replays by Idempotency-Key, as the API does."""

    def __init__(self, statuses: dict[str, str] | None = None) -> None:
        self.keys: dict[str, str] = {}
        self.jobs: dict[str, dict[str, Any]] = {}
        self.statuses = statuses or {}
        self.transcripts: dict[str, Any] = {}

    async def _submit(self, source: str, diarize: bool, idempotency_key: str | None) -> dict[str, Any]:
        if idempotency_key in self.keys:
            return {"job_id": self.keys[idempotency_key], "status": "done"}
        job_id = f"job-{len(self.jobs) + 1}"
        if idempotency_key is not None:
            self.keys[idempotency_key] = job_id
        self.jobs[job_id] = {"source": source, "diarize": diarize}
        return {"job_id": job_id, "status": "queued", "claim_token": f"claim-{job_id}"}

    async def submit_url(self, url: str, *, diarize: bool = False,
                         idempotency_key: str | None = None, **_: Any) -> dict[str, Any]:
        return await self._submit(url, diarize, idempotency_key)

    async def submit_file(self, path: Path, *, diarize: bool = False,
                          idempotency_key: str | None = None, **_: Any) -> dict[str, Any]:
        return await self._submit(str(path), diarize, idempotency_key)

    async def get_job_status(self, job_id: str, **_: Any) -> dict[str, Any]:
        source = self.jobs.get(job_id, {}).get("source", "")
        return {"status": self.statuses.get(source, "done")}

    async def get_transcript(self, job_id: str, *, format: str = "txt", **_: Any) -> Any:
        if job_id in self.transcripts:
            return self.transcripts[job_id]
        speakers = self.jobs.get(job_id, {}).get("diarize")
        return ("Speaker 1: " if speakers else "") + "Hello and welcome."


class TestRepeatWithOptionsMakesNewJob:
    def test_url_key_changes_with_diarize(self) -> None:
        a = _key_for_url("https://example.com/a.mp3", "en")
        b = _key_for_url("https://example.com/a.mp3", "en", diarize=True)
        assert a != b

    def test_url_key_changes_with_word_timestamps(self) -> None:
        a = _key_for_url("https://example.com/a.mp3", "en")
        b = _key_for_url("https://example.com/a.mp3", "en", word_timestamps=True)
        assert a != b

    def test_file_key_changes_with_options(self, tmp_path: Path) -> None:
        path = tmp_path / "media.mp3"
        path.write_bytes(b"x")
        plain = _key_for_file(path, None)
        assert plain != _key_for_file(path, None, diarize=True)
        assert plain != _key_for_file(path, None, word_timestamps=True)

    @pytest.mark.asyncio
    async def test_url_repeat_with_speakers_returns_speakers(self) -> None:
        client = _ReplayClient()
        first = await tools.transcribe_url("https://example.com/a.mp3", client=client)  # type: ignore[arg-type]
        again = await tools.transcribe_url(
            "https://example.com/a.mp3", client=client, diarize=True,  # type: ignore[arg-type]
        )
        assert first["job_id"] != again["job_id"]  # type: ignore[typeddict-item]
        assert again["transcript_preview"].startswith("Speaker 1:")  # type: ignore[typeddict-item]

    @pytest.mark.asyncio
    async def test_file_repeat_with_speakers_returns_speakers(self, tmp_path: Path) -> None:
        path = tmp_path / "a.mp3"
        path.write_bytes(b"x")
        client = _ReplayClient()
        first = await tools.transcribe_file(str(path), client=client)  # type: ignore[arg-type]
        again = await tools.transcribe_file(str(path), client=client, diarize=True)  # type: ignore[arg-type]
        assert first["job_id"] != again["job_id"]  # type: ignore[typeddict-item]
        assert again["transcript_preview"].startswith("Speaker 1:")  # type: ignore[typeddict-item]

    @pytest.mark.asyncio
    async def test_plain_repeat_still_reuses_job(self) -> None:
        client = _ReplayClient()
        first = await tools.transcribe_url("https://example.com/a.mp3", client=client)  # type: ignore[arg-type]
        again = await tools.transcribe_url("https://example.com/a.mp3", client=client)  # type: ignore[arg-type]
        assert first["job_id"] == again["job_id"]  # type: ignore[typeddict-item]


class TestKeyIsPerInstall:
    """Without an API key all installs share one account at the API: same link, different person."""

    def test_url_key_differs_between_installs(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HOME", str(tmp_path / "first"))
        first = _key_for_url("https://example.com/a.mp3", None)
        assert first == _key_for_url("https://example.com/a.mp3", None)
        monkeypatch.setenv("HOME", str(tmp_path / "second"))
        assert _key_for_url("https://example.com/a.mp3", None) != first

    def test_file_key_differs_between_installs(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        path = tmp_path / "a.mp3"
        path.write_bytes(b"x")
        monkeypatch.setenv("HOME", str(tmp_path / "first"))
        first = _key_for_file(path, None)
        monkeypatch.setenv("HOME", str(tmp_path / "second"))
        assert _key_for_file(path, None) != first

    @pytest.mark.asyncio
    async def test_second_person_gets_own_job_and_claim_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from whipscribe_mcp.cache import JobCache

        client = _ReplayClient()  # one shared account, as the website key is
        monkeypatch.setenv("HOME", str(tmp_path / "first"))
        async with JobCache(tmp_path / "first.db") as cache:
            first = await tools.transcribe_url("https://example.com/a.mp3", client=client, cache=cache)  # type: ignore[arg-type]
        monkeypatch.setenv("HOME", str(tmp_path / "second"))
        async with JobCache(tmp_path / "second.db") as cache:
            second = await tools.transcribe_url("https://example.com/a.mp3", client=client, cache=cache)  # type: ignore[arg-type]
            token = await cache.get_claim_token(second["job_id"])  # type: ignore[typeddict-item]
        assert first["job_id"] != second["job_id"]  # type: ignore[typeddict-item]
        assert token == f"claim-{second['job_id']}"  # type: ignore[typeddict-item]


def _docx_bytes() -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<w:document>Hello and welcome.</w:document>")
    return buf.getvalue()


class TestBinaryTranscriptHasNoTextPreview:
    @pytest.mark.asyncio
    async def test_client_returns_bytes_for_docx(self) -> None:
        import httpx

        from whipscribe_mcp.client import WhipscribeClient

        body = _docx_bytes()
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
        async with WhipscribeClient(api_base="https://example.local/v1") as client:
            await client._client.aclose()
            client._client = httpx.AsyncClient(base_url="https://example.local/v1", transport=transport)
            result = await client.get_transcript("job1", format="docx")
        assert result == body

    @pytest.mark.asyncio
    async def test_docx_gives_note_and_saved_file(self, tmp_path: Path) -> None:
        client = _ReplayClient()
        body = _docx_bytes()
        client.transcripts["job-1"] = body
        result = await tools.get_transcript("job-1", client=client, format="docx")  # type: ignore[arg-type]
        assert result["ok"] is True
        assert "transcript_preview" not in result
        assert "binary" in result["note"]  # type: ignore[typeddict-item]
        assert result["size_bytes"] == len(body)  # type: ignore[typeddict-item]
        saved = Path(result["transcript_file"])  # type: ignore[typeddict-item]
        assert saved.read_bytes() == body
        assert saved.parent == tmp_path / ".whipscribe-mcp" / "transcripts"

    @pytest.mark.asyncio
    async def test_saved_name_cannot_leave_the_folder(self, tmp_path: Path) -> None:
        client = _ReplayClient()
        client.transcripts["../../evil"] = _docx_bytes()
        result = await tools.get_transcript("../../evil", client=client, format="docx")  # type: ignore[arg-type]
        saved = Path(result["transcript_file"])  # type: ignore[typeddict-item]
        assert saved.parent == tmp_path / ".whipscribe-mcp" / "transcripts"

    @pytest.mark.asyncio
    async def test_txt_still_previews(self) -> None:
        client = _ReplayClient()
        result = await tools.get_transcript("job-1", client=client, format="txt")  # type: ignore[arg-type]
        assert result["transcript_preview"] == "Hello and welcome."  # type: ignore[typeddict-item]
        assert "transcript_file" not in result
