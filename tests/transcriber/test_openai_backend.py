"""Regression tests for queue timeout and old/new OpenAI response shapes."""
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from openai.types.audio import TranscriptionVerbose, TranscriptionSegment
from mmdiary.transcriber.transcriber import _OpenAIBackend

def segment(text=" Тест ", end=5):
    return TranscriptionSegment(id=0,avg_logprob=0,compression_ratio=1,end=end,
        no_speech_prob=0,seek=0,start=0,temperature=0,text=text,tokens=[])

def transcribe_mock(response, tmp_path):
    p=tmp_path/"test.wav"
    p.write_bytes(b"test")
    with patch("openai.OpenAI") as factory:
        factory.return_value.audio.transcriptions.create.return_value=response
        backend=_OpenAIBackend("medium","ru")
        result=backend.transcribe(SimpleNamespace(name=lambda:str(p)))
        call=factory.return_value.audio.transcriptions.create.call_args.kwargs
        assert call["response_format"]=="verbose_json"
        assert call["model"]=="Systran/faster-whisper-medium"
        assert call["language"]=="ru"
        return result

def test_typed_segments(tmp_path):
    response=TranscriptionVerbose(
        text="ignored", duration=8, language="ru",
        segments=[segment(), segment(" ещё ")],
    )
    assert transcribe_mock(response,tmp_path)==("Тест\nещё",8)

def test_legacy_segments(tmp_path):
    response=SimpleNamespace(text="ignored",segments=[{"text": " Тест ", "end": 7}])
    assert transcribe_mock(response,tmp_path)==("Тест",7)

def test_typed_duration_fallback(tmp_path):
    response=SimpleNamespace(text="ignored",segments=[segment(end=9)])
    assert transcribe_mock(response,tmp_path)==("Тест",9)

def test_text_without_segments(tmp_path):
    assert transcribe_mock(SimpleNamespace(text=" Тест "),tmp_path)==("Тест",0)

def test_empty_response(tmp_path):
    assert transcribe_mock(SimpleNamespace(text=None,segments=[]),tmp_path)==("",0)

def test_default_timeout(monkeypatch):
    monkeypatch.delenv("MMDIARY_TRANSCRIBE_TIMEOUT",raising=False)
    with patch("openai.OpenAI") as factory:
        _OpenAIBackend("medium","ru")
        timeout=factory.call_args.kwargs["timeout"]
        assert timeout.read==3600
        assert timeout.connect==10

def test_custom_timeout(monkeypatch):
    monkeypatch.setenv("MMDIARY_TRANSCRIBE_TIMEOUT","7200")
    with patch("openai.OpenAI") as factory:
        _OpenAIBackend("medium","ru")
        assert factory.call_args.kwargs["timeout"].read==7200

@pytest.mark.parametrize("value",["0","-1","nan","inf","invalid"])
def test_invalid_timeout(monkeypatch,value):
    monkeypatch.setenv("MMDIARY_TRANSCRIBE_TIMEOUT",value)
    with pytest.raises(ValueError):
        _OpenAIBackend("medium","ru")

def test_real_sdk_client_initializes(monkeypatch):
    from openai import OpenAI  # pylint: disable=import-outside-toplevel

    monkeypatch.delenv("MMDIARY_TRANSCRIBE_TIMEOUT", raising=False)
    monkeypatch.setenv("MMDIARY_TRANSCRIBE_SERVER_URL", "http://localhost:8100")
    clients = []

    def create_client(**kwargs):
        client = OpenAI(**kwargs)
        clients.append(client)
        return client

    try:
        with patch("openai.OpenAI", side_effect=create_client):
            _OpenAIBackend("medium", "ru")
        assert len(clients) == 1
        assert clients[0].timeout.read == 3600
        assert clients[0].timeout.connect == 10
    finally:
        for client in clients:
            client.close()
