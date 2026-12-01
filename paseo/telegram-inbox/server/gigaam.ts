// A self-contained PEP 723 script for uv on the workstation. The plugin distributes
// the script in its own bundle so that it always matches the worker that invokes it.
export const recognizer = String.raw`# /// script
# requires-python = ">=3.11,<3.12"
# dependencies = ["torch==2.8.0", "torchaudio==2.8.0", "transformers==4.57.6", "numpy<3", "omegaconf==2.3.0", "soundfile==0.13.1", "sentencepiece==0.2.1", "imageio-ffmpeg==0.6.0", "truststore==0.10.4"]
# [[tool.uv.index]]
# name = "pytorch-cpu"
# url = "https://download.pytorch.org/whl/cpu"
# explicit = true
# [tool.uv.sources]
# torch = { index = "pytorch-cpu", marker = "sys_platform != 'darwin'" }
# torchaudio = { index = "pytorch-cpu", marker = "sys_platform != 'darwin'" }
# ///
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

MODEL = "ai-sage/GigaAM-v4"
REVISION = "180301a192bb45bc2b2ca122e0d4aab24ffe7a96"


def main(source, output):
    import truststore
    truststore.inject_into_ssl()
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    import imageio_ffmpeg
    import torch
    from transformers import AutoModel

    torch.set_num_threads(min(8, os.cpu_count() or 1))
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        # GigaAM uses ffmpeg by name for its canonical WAV input.
        exe = work / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        try:
            os.link(imageio_ffmpeg.get_ffmpeg_exe(), exe)
        except OSError:
            shutil.copy2(imageio_ffmpeg.get_ffmpeg_exe(), exe)
        os.environ["PATH"] = str(work) + os.pathsep + os.environ.get("PATH", "")
        audio = work / "speech.wav"
        fmt = {".3gp": "mov", ".m4a": "mov", ".wav": "wav", ".mp3": "mp3"}[source.suffix]
        args = [str(exe), "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                "-f", fmt, "-i", str(source), "-map", "0:a:0", "-vn", "-ac", "1",
                "-ar", "16000", "-t", "7201", "-c:a", "pcm_s16le", str(audio)]
        if subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600).returncode:
            return 21
        with wave.open(str(audio)) as wav:
            if wav.getnframes() > 7200 * 16000:
                return 22
        # Pin both the weights and the upstream Python implementation.
        options = dict(revision=REVISION, trust_remote_code=True, device="cpu", fp16_encoder=False)
        try:
            model = AutoModel.from_pretrained(MODEL, local_files_only=True, **options)
        except OSError:
            model = AutoModel.from_pretrained(MODEL, **options)
        model.eval()
        result = model.transcribe_longform(str(audio), fr_batch_size=2, vad_batch_size=8)
        text = "\n".join(s.text.strip() for s in result["e2e"].segments if s.text.strip())
        if not text:
            return 23
        output.write_text(text, encoding="utf-8")
        return 0


if __name__ == "__main__":
    try:
        status = main(Path(sys.argv[1]), Path(sys.argv[2]))
    except Exception:
        status = 24
    sys.exit(status)
`;
