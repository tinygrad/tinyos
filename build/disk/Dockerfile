FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -yq --no-install-recommends \
    ca-certificates \
    dosfstools \
    kpartx \
    e2fsprogs \
    libcap2-bin \
    systemd-repart \
    util-linux && \
    rm -rf /var/lib/apt/lists/*

ENTRYPOINT ["/bin/bash"]
