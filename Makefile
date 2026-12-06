TEST_IMAGE=tinyos-test-tools
PYTHON_VERSION ?= 3.14.9
TEST_DOCKER=docker run --rm
KVM_DEVICE=$(if $(wildcard /dev/kvm),--device=/dev/kvm,)

help:
	@echo "make rootfs           Build the cached rootfs tarball"
	@echo "make package          Package the rootfs into a raw disk image"
	@echo "make tinyos           Build rootfs and disk image"
	@echo "make test-tinyos      Run the offline boot and storage-growth test"
	@echo "make test-runtime     Run unified runtime and maintained package tests"
	@echo "make clean            Remove result/ only; keep downloads and Docker cache"

rootfs:
	bash build/scripts/build.sh rootfs

package:
	bash build/scripts/build.sh package

tinyos:
	bash build/scripts/build.sh all

clean:
	rm -rf -- result

test-tools:
	docker build -f tests/Dockerfile -t $(TEST_IMAGE) tests

test-runtime: test-tools
	$(TEST_DOCKER) -v "$(CURDIR):/work" -w /work/packages/tinyos-runtime -e UV_PYTHON=$(PYTHON_VERSION) -e UV_PYTHON_DOWNLOADS=automatic -e UV_PYTHON_PREFERENCE=only-managed -e UV_PROJECT_ENVIRONMENT=/tmp/tinyos-runtime-venv $(TEST_IMAGE) uv run --locked --no-editable python -m unittest discover -s tests -v
	$(TEST_DOCKER) -v "$(CURDIR):/work" -w /work/packages/tinyos-runtime -e UV_PYTHON=$(PYTHON_VERSION) -e UV_PYTHON_DOWNLOADS=automatic -e UV_PYTHON_PREFERENCE=only-managed -e UV_PROJECT_ENVIRONMENT=/tmp/tinyos-runtime-venv $(TEST_IMAGE) uv run --locked --no-editable python -m unittest discover -s ../tinybox-hardware/tests -v
	$(TEST_DOCKER) -v "$(CURDIR):/work" -w /work/packages/tinyos-runtime -e UV_PYTHON=$(PYTHON_VERSION) -e UV_PYTHON_DOWNLOADS=automatic -e UV_PYTHON_PREFERENCE=only-managed -e UV_PROJECT_ENVIRONMENT=/tmp/tinyos-runtime-venv $(TEST_IMAGE) uv run --locked --no-editable python -m unittest discover -s ../tinybox-display/tests -v
	$(TEST_DOCKER) -v "$(CURDIR):/work" -w /work/packages/tinyos-runtime -e UV_PYTHON=$(PYTHON_VERSION) -e UV_PYTHON_DOWNLOADS=automatic -e UV_PYTHON_PREFERENCE=only-managed -e UV_PROJECT_ENVIRONMENT=/tmp/tinyos-runtime-venv $(TEST_IMAGE) uv run --locked --no-editable python -m unittest discover -s ../tinybox-button/tests -v
	$(TEST_DOCKER) -v "$(CURDIR):/work" -w /work/packages/tinyos-runtime -e UV_PYTHON=$(PYTHON_VERSION) -e UV_PYTHON_DOWNLOADS=automatic -e UV_PYTHON_PREFERENCE=only-managed -e UV_PROJECT_ENVIRONMENT=/tmp/tinyos-runtime-venv $(TEST_IMAGE) uv run --locked --no-editable python -m unittest discover -s ../tinybox-provision/tests -v
	$(TEST_DOCKER) -v "$(CURDIR):/work" -w /work/packages/tinyos-runtime -e UV_PYTHON=$(PYTHON_VERSION) -e UV_PYTHON_DOWNLOADS=automatic -e UV_PYTHON_PREFERENCE=only-managed -e UV_PROJECT_ENVIRONMENT=/tmp/tinyos-runtime-venv $(TEST_IMAGE) uv run --locked --no-editable python -m unittest discover -s ../tinybox-validation/tests -v
	$(TEST_DOCKER) -v "$(CURDIR):/work" -w /work/packages/tinyos-runtime -e UV_PYTHON=$(PYTHON_VERSION) -e UV_PYTHON_DOWNLOADS=automatic -e UV_PYTHON_PREFERENCE=only-managed -e UV_PROJECT_ENVIRONMENT=/tmp/tinyos-runtime-venv $(TEST_IMAGE) uv run --locked --no-editable python -m unittest discover -s ../tinyturing/tests -v

test-tinyos: test-tools
	$(TEST_DOCKER) $(KVM_DEVICE) -v "$(CURDIR):/work" -w /work $(TEST_IMAGE) python3 tests/test-tinyos.py

.PHONY: help rootfs package tinyos clean test-tools test-runtime test-tinyos
