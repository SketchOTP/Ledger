# Ledger MCP

The optional Model Context Protocol (MCP) bridge connects a local MCP client to a Ledger account. It starts with two read tools:

- `list_scheduled_deposits` lists the signed-in account's income sources.
- `get_cashflow_plan` returns a 30-, 60-, 90-, or 180-day forecast, including scheduled bills and income.

The bridge only runs when you start it. It binds to `127.0.0.1:19543` and talks to Ledger at `127.0.0.1:9543`. Keep it on loopback. Run a regular Ledger instance with authentication enabled, and connect from an MCP client running on the same machine. The bridge has its own Python environment and is installed separately from Ledger and the Ledger Docker image.

## Start the bridge

From the Ledger checkout, with Python 3.12 and [uv](https://docs.astral.sh/uv/) installed:

```sh
cd mcp
uv sync --locked
uv run --locked python ledger_mcp.py
```

## Enable write tools

For changes to Ledger records, start the bridge with explicit write access:

```sh
uv run --locked python ledger_mcp.py --allow-writes
```

Write mode can create or edit a scheduled deposit, mark a deposit received, create a dated bill, or mark a bill payment already made. When editing a deposit, supply its record ID and all four schedule fields. The schedule edit preserves the deposit's notes and owner. Use each write only after reviewing the intended record, date, and amount. If a create request times out, check the forecast or deposit list before trying again. A retry can create a second record.

These tools change records in Ledger. Bill payments and checking transfers must be handled separately. Restart the bridge without the flag to return to read-only mode.

## Connect a client

Configure your client's Streamable HTTP connection to `http://127.0.0.1:19543/mcp` and supply an active Ledger session token as a bearer credential. Keep the token in the client's credential store or the client's process environment. It grants access to your Ledger account and should be treated like a password.

The following Bash example obtains a short-lived Ledger session from the local sign-in API without typing your PIN or session token into a shell command or saving either to a configuration file:

```bash
LEDGER_MCP_TOKEN="$(python3 - <<'PY'
import getpass
import json
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

payload = json.dumps({
    "username": getpass.getpass("Ledger username: "),
    "password": getpass.getpass("Ledger PIN: "),
    "remember_me": False,
}).encode()
request = Request(
    "http://127.0.0.1:9543/api/auth/login",
    data=payload,
    headers={"Content-Type": "application/json"},
)
try:
    with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
        print(json.load(response)["token"])
except (URLError, KeyError, ValueError):
    raise SystemExit("Could not sign in to local Ledger.")
PY
)" && export LEDGER_MCP_TOKEN
```

For Codex CLI, run once to configure the URL and the environment variable name:

```sh
codex mcp add ledger --url http://127.0.0.1:19543/mcp --bearer-token-env-var LEDGER_MCP_TOKEN
```

Start the client from the shell where the token is exported. Sign in again when the token expires. To end the dedicated session immediately, call Ledger's logout API with its bearer token, then unset the local variable and end the client session.

Your connected MCP client can read financial data through these tools. A client that sends tool results to a remote model can transmit the returned Ledger records to that provider. See [Ledger privacy](privacy.md).
