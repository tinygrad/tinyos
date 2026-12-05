# syntax=docker/dockerfile:1
# check=error=true
ARG TINYOS_RUNTIME_SOURCE=git

FROM ghcr.io/astral-sh/uv:0.13.5 AS uv
FROM scratch AS ubuntu-base
ARG UBUNTU_BASE_IMAGE
ADD ${UBUNTU_BASE_IMAGE} /

ENV DEBIAN_FRONTEND=noninteractive
COPY build/rootfs/run-stage.sh /tmp/tinyos/run-stage.sh
COPY build/rootfs/stages/00-base/ /tmp/tinyos/stages/00-base/
ARG APT_REFRESH=0
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    echo "APT baseline refresh: ${APT_REFRESH}" && \
    bash /tmp/tinyos/run-stage.sh /tmp/tinyos/stages/00-base

FROM ubuntu-base AS firmware
ARG BMC_FIRMWARE_FILE
ARG BIOS_FIRMWARE_FILE
COPY build/downloads/$BMC_FIRMWARE_FILE /tmp/tinyos/firmware/bmc.ima
COPY build/downloads/$BIOS_FIRMWARE_FILE /tmp/tinyos/firmware/bios.rom
COPY build/rootfs/stages/02-firmware/ /tmp/tinyos/stages/02-firmware/
RUN bash /tmp/tinyos/run-stage.sh /tmp/tinyos/stages/02-firmware

FROM firmware AS nix-userspace
ARG APT_REFRESH=0
COPY build/rootfs/stages/05-nix/ /tmp/tinyos/stages/05-nix/
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    echo "Nix baseline refresh: ${APT_REFRESH}" && \
    bash /tmp/tinyos/run-stage.sh /tmp/tinyos/stages/05-nix

FROM nix-userspace AS rocm-userspace
ARG APT_REFRESH=0
COPY build/rootfs/stages/10-rocm/ /tmp/tinyos/stages/10-rocm/
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    echo "ROCm baseline refresh: ${APT_REFRESH}" && \
    bash /tmp/tinyos/run-stage.sh /tmp/tinyos/stages/10-rocm

FROM rocm-userspace AS cuda-userspace
ARG APT_REFRESH=0
COPY build/rootfs/stages/20-cuda/ /tmp/tinyos/stages/20-cuda/
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    echo "CUDA baseline refresh: ${APT_REFRESH}" && \
    bash /tmp/tinyos/run-stage.sh /tmp/tinyos/stages/20-cuda

FROM cuda-userspace AS runtime-local
COPY packages/ /opt/tinyos-local/packages/

FROM cuda-userspace AS runtime-git

FROM runtime-${TINYOS_RUNTIME_SOURCE} AS tinyos-runtime
COPY --from=uv /uv /uvx /usr/local/bin/
ARG TINYOS_RUNTIME_SOURCE=git
ARG TINYOS_GIT_REPOSITORY
ARG TINYOS_GIT_BRANCH=v2
ARG TINYOS_GIT_COMMIT=unknown
ARG TINYOS_PYTHON_VERSION=3.14.9
COPY build/rootfs/uv.toml /root/.config/uv/uv.toml
COPY build/rootfs/stages/30-runtime/ /tmp/tinyos/stages/30-runtime/
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    echo "Runtime source commit: ${TINYOS_GIT_COMMIT}" && \
    bash /tmp/tinyos/run-stage.sh /tmp/tinyos/stages/30-runtime

WORKDIR /

FROM tinyos-runtime AS tinyos-rootfs
ARG GIT_HASH=unknown
ARG UBUNTU_BASE_VERSION=unknown
ARG IMAGE_VERSION=0.3.0
COPY build/rootfs/stages/50-finalize/ /tmp/tinyos/stages/50-finalize/
RUN GIT_HASH="${GIT_HASH}" UBUNTU_BASE_VERSION="${UBUNTU_BASE_VERSION}" \
    IMAGE_VERSION="${IMAGE_VERSION}" bash /tmp/tinyos/run-stage.sh /tmp/tinyos/stages/50-finalize

FROM tinyos-rootfs AS tinyos-archive
# Docker filesystem exports discard xattrs. Preserve them inside an archive
# instead; the single archive file does not need metadata of its own.
RUN getcap /usr/bin/ping | grep -q 'cap_net_raw=ep' && \
    tar --numeric-owner --xattrs --xattrs-include='*' --acls --one-file-system \
    --exclude='./rootfs.tar' --exclude='./proc' --exclude='./sys' --exclude='./dev' \
    -cpf /rootfs.tar -C / .

FROM scratch AS tinyos-export
COPY --from=tinyos-archive /rootfs.tar /rootfs.tar
