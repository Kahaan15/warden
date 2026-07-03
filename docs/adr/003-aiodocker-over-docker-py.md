# ADR 003: aiodocker over docker-py SDK

## Status
Accepted

## Context
Warden acts as an autonomous AI SRE interacting with the Docker Engine daemon. Since Warden is designed as a highly concurrent async FastAPI and MCP service, calling external processes or making block I/O requests to the Docker Engine could block the primary event loop.

We evaluated two libraries:
1. **`docker` (docker-py)**: The official Docker SDK for Python. It is synchronous and would require wrapping every call in `asyncio.to_thread()`.
2. **`aiodocker`**: An async-native Python library built on top of `aiohttp` to communicate directly with the Docker Engine API over the UNIX socket or named pipe.

## Decision
We chose `aiodocker` for async Docker API integration.

## Consequences
- **Native Async I/O**: Aligns with the core coding convention (§20) of using async-by-default for anything performing I/O.
- **Zero Thread-Pool Overhead**: Avoids spawning or managing thread-pools (required for `to_thread()`) for routine read operations like querying container stats or listing logs.
- **Simplified API Interface**: Communicates via standard dict-based structures matching Docker's engine REST API directly, simplifying custom parsing logic.
- **Compatibility**: Supports unix sockets (Linux/macOS) and named pipes (Windows development), ensuring seamless host/container integration.
