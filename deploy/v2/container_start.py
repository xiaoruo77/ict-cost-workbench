"""Start the standalone endpoint without putting bearer tokens in an image."""

import os
from pathlib import Path
import sys


def main():
    token_map = os.environ.pop("COST_V2_MCP_TOKEN_HASHES_JSON", None)
    if token_map:
        if os.environ.get("COST_V2_MCP_TOKENS"):
            raise SystemExit("configure a mounted token map or a runtime token-hash value")
        path = Path("/run/cost-v2/token-hashes.json")
        # The directory belongs to the non-root service account and is recreated for a new container.
        descriptor = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(token_map)
        os.environ["COST_V2_MCP_TOKENS"] = str(path)
    if not os.environ.get("COST_V2_MCP_TOKENS") or not os.environ.get("COST_V2_MCP_HOSTS"):
        raise SystemExit("set the V2 token-map path and allowed hosts before starting the service")
    os.umask(0o077)
    os.execv(sys.executable, [
        sys.executable, "-m", "uvicorn", "v2_mcp:app",
        "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-server-header", "--log-config", "/app/logging.json",
    ])


if __name__ == "__main__":
    main()
