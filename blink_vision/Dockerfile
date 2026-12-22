FROM python:3.13-slim-bookworm

RUN pip install --no-cache-dir opencv-python-headless==4.12.0.88 numpy==2.2.6 onnxruntime==1.32.0 tokenizers==0.22.1

# OpenCV Model Zoo: YuNet (MIT), SFace (Apache-2.0), YOLOX-S (Apache-2.0); CLIP (MIT). Pinned by hash.
COPY fetch_models.py /
RUN python /fetch_models.py /models && rm /fetch_models.py

COPY server.py benchmark.py prompts.json /
ENV MODELS=/models DATA=/data PYTHONUNBUFFERED=1
CMD ["python", "/server.py"]
