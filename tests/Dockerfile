FROM ghcr.io/astral-sh/uv:0.13.5 AS uv

FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -yq --no-install-recommends \
    build-essential \
    ca-certificates \
    clang \
    git \
    linux-libc-dev \
    ovmf \
    python3 \
    python3-pexpect \
    qemu-system-x86 \
    qemu-utils \
    usbutils && \
    rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
