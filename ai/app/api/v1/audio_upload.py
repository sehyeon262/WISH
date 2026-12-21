from fastapi import HTTPException, UploadFile

MAX_AUDIO_BYTES = 5 * 1024 * 1024


async def read_audio(file: UploadFile) -> bytes:
    """Bound the in-memory copy after multipart parsing, even if size is unknown."""
    if file.size is None or file.size <= MAX_AUDIO_BYTES:
        audio = await file.read(MAX_AUDIO_BYTES + 1)
        if len(audio) <= MAX_AUDIO_BYTES:
            return audio
    raise HTTPException(status_code=413, detail="Recording exceeds 5 MiB")
