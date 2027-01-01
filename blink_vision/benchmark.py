"""How fast Camera Vision is on this machine: milliseconds per stage, so you know before buying an accelerator.

In the add-on:   docker exec -it addon_<repo>_blink_vision python /benchmark.py [photo.jpg] [runs]
Elsewhere:       MODELS=./models python benchmark.py photo.jpg 20

Without a photo it uses a synthetic 1280x720 picture: object detection costs the same, but there are no
faces to recognize, so the face stage only measures finding none. Use a real camera snapshot for both.
"""

from __future__ import annotations

import os
import platform
import statistics
import sys
import time

import cv2
import numpy as np
import server


def timed(runs: int, call) -> list[float]:
    call()  # warm-up: the first run allocates
    out = []
    for _ in range(runs):
        start = time.perf_counter()
        call()
        out.append((time.perf_counter() - start) * 1000)
    return out


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else None
    runs = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    image = cv2.imread(path) if path else np.random.default_rng(0).integers(0, 255, (720, 1280, 3), np.uint8)
    if image is None:
        sys.exit(f"Can't read {path}")
    server.load_settings()  # the add-on's options, detect_size among them
    server.load_models()
    threads = cv2.getNumThreads()
    print(f"{platform.machine()} {platform.processor() or ''}, {os.cpu_count()} CPUs, OpenCV {cv2.__version__}")
    print(f"picture {image.shape[1]}x{image.shape[0]}, {runs} runs, OpenCV threads {threads}")
    found = server.faces(image)
    print(f"faces: {len(found)}, objects: {len(server.objects(image))}, package: {server.package(image):.2f}")
    for label, call in (
        ("faces (YuNet + SFace)", lambda: server.faces(image)),
        (f"objects (YOLOX-S {server.SIZE})", lambda: server.objects(image)),
        ("package (CLIP, Pro)", lambda: server.package(image)),
        ("search query (CLIP text, Pro)", lambda: server.text_vector("a delivery person with a box")),
        ("plates (per frame, Pro)", lambda: server.plates(image, server.objects(image))),
        ("one frame, all", lambda: (server.faces(image), server.objects(image), server.package(image))),
    ):
        times = timed(runs, call)
        print(f"{label:24} median {statistics.median(times):7.1f} ms   worst {max(times):7.1f} ms")
    print("A Blink clip or a local event reads up to 10 frames; multiply 'one frame' by the frames per detection.")
    print("Objects at each detect_size (the add-on option), to see what a smaller one saves and misses:")
    for size in (640, 416, 320):
        server.SIZE, (server.GRID, server.STRIDE) = size, server.anchor_grid(size)
        times = timed(runs, lambda: server.objects(image))
        print(f"  {size}: median {statistics.median(times):6.1f} ms, {len(server.objects(image))} objects found")


if __name__ == "__main__":
    main()
