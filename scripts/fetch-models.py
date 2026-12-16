#!/usr/bin/env python3
import hashlib
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

REVISION = "48b10fa505aeb51fbd127fc60a5c660040e823b7"
BASE = f"https://media.githubusercontent.com/media/opencv/opencv_zoo/{REVISION}/models"
MODELS = (
    ("face_detection_yunet", "face_detection_yunet_2023mar.onnx",
     "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    ("face_recognition_sface", "face_recognition_sface_2021dec.onnx",
     "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
)


def checked(path, digest):
    if not path.is_file():
        return False
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(256 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest() == digest


def main():
    folder = Path(__file__).resolve().parents[1] / "models"
    folder.mkdir(exist_ok=True)
    for group, name, digest in MODELS:
        model = folder / name
        if checked(model, digest):
            print(f"已校验 {name}")
            continue
        print(f"正在下载 {name}", flush=True)
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as temp:
            path = Path(temp.name)
            try:
                with urlopen(f"{BASE}/{group}/{name}", timeout=30) as response:
                    for chunk in iter(lambda: response.read(256 * 1024), b""):
                        temp.write(chunk)
                temp.close()
                if not checked(path, digest):
                    raise ValueError(f"模型校验失败 {name}")
                path.replace(model)
            finally:
                path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
