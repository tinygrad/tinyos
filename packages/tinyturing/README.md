# tinyturing

Maintained Python driver and rendering library for the 5-inch Turing Smart Screen. The package contains the serial display transport, framebuffer operations, bitmap fonts, and reusable rendering components. It does not contain a system service or examples.

`tinyturing` is used by `tinybox-display` and installed into the unified production runtime as a transitive library dependency. It has no independent service or system integration.

## Development

```sh
uv sync --locked --no-editable
uv run --no-sync python -m unittest discover -s tests -v
uv build
```

The production target is uv-managed CPython 3.14. Display detection currently uses the legacy USB serial `20080411`; validate the shipping display's serial before treating hardware detection as production-ready.
