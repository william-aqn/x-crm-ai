"""Install the pinned CPU E5 model and its matching tokenizer for offline inference."""
import hashlib
from pathlib import Path
import shutil
import sys
import tempfile
import time
from urllib.request import urlopen


BASE = 'https://huggingface.co/'
TOKENIZER = 'intfloat/multilingual-e5-small/resolve/614241f622f53c4eeff9890bdc4f31cfecc418b3/'
ONNX = 'Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78/'
FILES = {
    'model.onnx': (ONNX + 'onnx/model_quantized.onnx', 'f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193'),
    'tokenizer.json': (TOKENIZER + 'tokenizer.json', '0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39'),
    'config.json': (TOKENIZER + 'config.json', '69137736cab8b8903a07fe8afaafdda25aac55415a12a55d1bffa9f581abf959'),
    'tokenizer_config.json': (TOKENIZER + 'tokenizer_config.json', 'a1d6bc8734a6f635dc158508bef000f8e2e5a759c7d92f984b2c86e5ff53425b'),
    'special_tokens_map.json': (TOKENIZER + 'special_tokens_map.json', 'd05497f1da52c5e09554c0cd874037a083e1dc1b9cfd48034d1c717f1afc07a7'),
    'sentencepiece.bpe.model': (TOKENIZER + 'sentencepiece.bpe.model', 'cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865'),
}


def digest(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def install(target):
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as work:
        for name, (source, expected) in FILES.items():
            final = target / name
            if final.is_file() and digest(final) == expected:
                continue
            part = Path(work) / name
            for attempt in range(3):
                try:
                    with urlopen(BASE + source, timeout=60) as response, part.open('wb') as out:
                        shutil.copyfileobj(response, out)
                    if digest(part) != expected:
                        raise ValueError('Incorrect digest for ' + name)
                    part.chmod(0o644)
                    part.replace(final)
                    break
                except OSError:
                    if attempt == 2:
                        raise
                    time.sleep(2 ** attempt)


if __name__ == '__main__':
    install(Path(sys.argv[1]))
