"""Language hints and explicit one-file Telegram speech recognition."""
from __future__ import annotations

import os
from pathlib import Path
import stat

from pydantic import Field

from .insights import Result
from .models import UntrustedText
from .navigation import ChatId, Request, cloud_chat, text
from .platform_support import ensure_private_dir, open_owned_readonly, private_temp_file


class Languages(Request):
    chat_id: ChatId | None = None


class LanguageResult(Result):
    language_codes: list[str] = Field(max_length=3)


class Audio(Request):
    file_path: str = Field(min_length=1, max_length=4096)


class Transcript(Result):
    transcript: UntrustedText


def languages(session, req):
    if req.chat_id is not None:
        cloud_chat(session, req.chat_id)
    response = session.request({"@type": "getSpeechRecognitionLanguages", "chat_id": req.chat_id or 0})
    return LanguageResult(language_codes=response["language_codes"])


def transcribe_file(session, req, directory):
    path = Path(req.file_path)
    if not path.is_absolute() or path.resolve() != path or path.suffix.lower() not in {".ogg", ".opus", ".oga"}:
        raise ValueError("Select an absolute OGG/Opus path without links")
    with os.fdopen(open_owned_readonly(path), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= 1_000_000:
            raise ValueError("Expected OGG/Opus up to 1 MB")
        data = source.read(1_000_001)
    if (len(data) != info.st_size or len(data) < 47 or not data.startswith(b"OggS\x00")
            or data[26] < 1 or data[27] < 19 or not data[27 + data[26]:].startswith(b"OpusHead")):
        raise ValueError("Invalid OGG/Opus file")
    ensure_private_dir(directory)
    fd, name = private_temp_file(directory, prefix="speech-")
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(data)
        result = session.request({"@type": "recognizeSpeechInFile",
                                  "audio_file": {"@type": "inputFileLocal", "path": str(name)},
                                  "recognition_id": "0"}, timeout=60)
        return Transcript(transcript=text(result["text"], 32000))
    finally:
        Path(name).unlink(missing_ok=True)
