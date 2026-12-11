#!/usr/bin/python3
# pylint: disable=import-outside-toplevel,too-few-public-methods

import argparse
import logging
import math
import os
from datetime import datetime

from photo_importer import fileprop

from mmdiary.utils import log, medialib, progressbar
from mmdiary.utils.medialib import TIME_OUT_FORMAT

from mmdiary.transcriber.verifier import check_text

DESCRIPTION = """
Transcribes audio/video file(s).
Result will be saved to json file along with the original file.
Optional environment variables:
    MMDIARY_TRANSCRIBE_BACKEND - Transcription backend: "openai" (default) or "whisper" (local)
    MMDIARY_TRANSCRIBE_MODEL - Transcribe model name (default: "medium")
        For openai: short names mapped to Systran/faster-whisper-<name>, or full HuggingFace ID.
            See: https://huggingface.co/Systran
        For whisper: standard model names (tiny, base, small, medium, large).
    MMDIARY_TRANSCRIBE_LANGUAGE - Transcribe language (default: "ru")
    MMDIARY_TRANSCRIBE_SERVER_URL - OpenAI-compatible server URL (default: "http://localhost:8100"), openai backend only
    MMDIARY_TRANSCRIBE_TIMEOUT - Request read/write timeout in seconds, including server queue wait (default: 3600)
"""


def _openai_model_id(model: str) -> str:
    if "/" in model:
        return model
    return f"Systran/faster-whisper-{model}"


class _OpenAIBackend:
    def __init__(self, model, language):
        from openai import OpenAI, Timeout

        server_url = os.getenv("MMDIARY_TRANSCRIBE_SERVER_URL", "http://localhost:8100")
        logging.info("OpenAI backend initialization (server: %s)...", server_url)
        timeout = float(os.getenv("MMDIARY_TRANSCRIBE_TIMEOUT", "3600"))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("MMDIARY_TRANSCRIBE_TIMEOUT must be a positive finite number")
        self.__client = OpenAI(
            base_url=f"{server_url.rstrip('/')}/v1",
            api_key="not-needed",
            timeout=Timeout(timeout, connect=10.0),
        )
        self.__model = _openai_model_id(model)
        self.__language = language
        logging.info("OpenAI backend inited (model: %s)", self.__model)

    @property
    def model_name(self):
        return self.__model

    @staticmethod
    def __segment_field(segment, name, default=None):
        # Older SDKs return dictionaries; newer SDKs return typed objects.
        if isinstance(segment, dict):
            return segment.get(name, default)
        return getattr(segment, name, default)

    def __to_text(self, res):
        segments = getattr(res, "segments", None)
        if segments:
            return "\n".join(
                (self.__segment_field(segment, "text", "") or "").strip()
                for segment in segments
            )
        return (getattr(res, "text", None) or "").strip()

    def __duration(self, res):
        duration = getattr(res, "duration", None)
        if duration:
            return duration
        segments = getattr(res, "segments", None)
        if segments:
            return self.__segment_field(segments[-1], "end", 0) or 0
        return 0

    def transcribe(self, file):
        with open(file.name(), "rb") as f:
            res = self.__client.audio.transcriptions.create(
                model=self.__model,
                file=f,
                language=self.__language,
                response_format="verbose_json",
            )
        return self.__to_text(res), self.__duration(res)


class _WhisperBackend:
    def __init__(self, model, language):
        # Optional backend: installed separately from the OpenAI client.
        import whisper  # pylint: disable=import-error

        logging.info("Whisper backend initialization...")
        self.__model_obj = whisper.load_model(model)
        self.__model = "whisper/" + model
        self.__language = language
        logging.info("Whisper backend inited (model: %s)", self.__model)

    @property
    def model_name(self):
        return self.__model

    def __to_text(self, res):
        if "segments" in res:
            return "\n".join([s.get("text", "").strip() for s in res["segments"]])
        return ""

    def __duration(self, res):
        if "segments" in res and len(res["segments"]) > 0:
            return res["segments"][-1]["end"]
        return 0

    def transcribe(self, file):
        res = self.__model_obj.transcribe(file.name(), language=self.__language)
        return self.__to_text(res), self.__duration(res)


def _create_backend(model, language):
    backend = os.getenv("MMDIARY_TRANSCRIBE_BACKEND", "openai").lower()
    logging.info("Using transcription backend: %s", backend)
    if backend == "whisper":
        return _WhisperBackend(model, language)
    return _OpenAIBackend(model, language)


class Transcriber:
    def __init__(self, model, language):
        self.__backend = _create_backend(model, language)
        self.__language = language

    def __extract_caption(self, text):
        res = ""
        if len(text) != 0:
            res = text[0].upper()
            for ch in text[1:]:
                res += ch
                if ch in ('\n', '.', '?', '!', ';'):
                    break
        return res.strip()

    def process(self, file):
        logging.info("Process file: %s", file)

        prop = file.prop()
        tp = ""
        if prop.type() == fileprop.AUDIO:
            tp = "audio"
        elif prop.type() == fileprop.VIDEO:
            tp = "video"
        else:
            logging.info("Not audio file, skip")
            return

        text, duration = self.__backend.transcribe(file)
        text = check_text(text, self.__language)

        cont = {
            "caption": self.__extract_caption(text),
            "text": text,
            "model": self.__backend.model_name,
            "type": tp,
            "source": os.path.split(file.name())[1],
            "duration": duration,
            "recordtime": prop.time().strftime(TIME_OUT_FORMAT) if prop.time() is not None else "",
            "processtime": datetime.now().strftime(TIME_OUT_FORMAT),
        }

        file.save_json(cont)

        logging.info("Saved to: %s", file.json_name())

    def process_list(self, fileslist):
        pbar = progressbar.start("Transcribe", len(fileslist))

        for af in fileslist:
            try:
                self.process(af)
            except Exception:
                logging.exception("Transcribe failed")
            pbar.increment()

        pbar.finish()


def __args_parse():
    parser = argparse.ArgumentParser(
        description=DESCRIPTION, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument('inpath', help='Input path (single file or dir for search)')
    parser.add_argument('-l', '--logfile', help='Log file', default=None)
    parser.add_argument('-u', '--update', help='Update existing', action='store_true')
    return parser.parse_args()


def main():
    args = __args_parse()
    log.init_logger(args.logfile)

    fileslist = []
    if os.path.isfile(args.inpath):
        fileslist = (medialib.MediaFile(args.inpath),)
    elif os.path.isdir(args.inpath):
        lib = medialib.MediaLib(args.inpath)
        fileslist = lib.get_all() if args.update else lib.get_new()

    if len(fileslist) == 0:
        return

    print("Model loading... ", end='', flush=True)
    tr = Transcriber(
        os.getenv("MMDIARY_TRANSCRIBE_MODEL", "medium"),
        os.getenv("MMDIARY_TRANSCRIBE_LANGUAGE", "ru"),
    )
    print("done")

    tr.process_list(fileslist)

    logging.info("Done.")


if __name__ == "__main__":
    main()
