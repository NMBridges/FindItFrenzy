import json

import av
import cv2
import numpy as np

LONG_SIDE = 640


def encode_jpeg(image: np.ndarray, long_side: int = LONG_SIDE) -> bytes:
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest > long_side:
        scale = long_side / longest
        width = max(2, round(width * scale))
        height = max(2, round(height * scale))
    width -= width % 2
    height -= height % 2
    if width < 2 or height < 2:
        return b""
    frame = av.VideoFrame.from_ndarray(image, format="bgr24")
    frame = frame.reformat(width=width, height=height, format="yuvj420p")
    codec = av.CodecContext.create("mjpeg", "w")
    codec.width = width
    codec.height = height
    codec.pix_fmt = "yuvj420p"
    codec.options = {"q": "5"}
    codec.open()
    packets = list(codec.encode(frame))
    packets.extend(codec.encode(None))
    return b"".join(bytes(packet) for packet in packets)


def downscale(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA)


def outline_document(label: str, confidence: float, mask: list) -> bytes:
    return json.dumps({"cls": label, "conf": confidence, "mask": mask}).encode()


def advertise(sdp: str, public_host: str) -> str:
    if not public_host:
        return sdp
    lines = []
    for line in sdp.splitlines():
        if line.startswith("c=IN IP4 "):
            lines.append(f"c=IN IP4 {public_host}")
        elif line.startswith("a=candidate:"):
            parts = line.split()
            if len(parts) >= 6:
                parts[4] = public_host
            lines.append(" ".join(parts))
        else:
            lines.append(line)
    return "\r\n".join(lines) + "\r\n"
