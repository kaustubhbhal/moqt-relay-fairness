#!/usr/bin/env python3
"""Generate and decode-check a one-second loop of independently coded pictures."""
import argparse
import hashlib
import struct
import subprocess
import tempfile
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("out", type=Path)
args = parser.parse_args()
with tempfile.TemporaryDirectory() as temp:
    pattern = str(Path(temp) / "%03d.jpg")
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=400x224:rate=30",
            "-frames:v",
            "30",
            "-q:v",
            "4",
            "-threads",
            "1",
            pattern,
        ],
        check=True,
    )
    decoded = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-xerror", "-i", pattern, "-f", "framemd5", "-"]
    )
    assert (
        len(
            [
                line
                for line in decoded.splitlines()
                if line and not line.startswith(b"#")
            ]
        )
        == 30
    )
    images = [p.read_bytes() for p in sorted(Path(temp).glob("*.jpg"))]
    assert len(images) == 30 and max(map(len, images)) <= 16666 - 32
    output = b"".join(struct.pack(">I", len(image)) + image for image in images)
    with args.out.open("xb") as dest:
        dest.write(output)
    print(
        len(images),
        min(map(len, images)),
        max(map(len, images)),
        hashlib.sha256(output).hexdigest(),
    )
