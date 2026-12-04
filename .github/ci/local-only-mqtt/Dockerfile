FROM docker.io/library/python:3.14.10-slim-trixie@sha256:080b4f1282edb604b21e61dfca35d1d215ed6cd1c17de27ccfc34e6fadc4ee49
COPY --chmod=0444 diagnostic.py /diagnostic.py
USER 65534:65534
CMD ["python", "-I", "-c", "import time; time.sleep(3600)"]
