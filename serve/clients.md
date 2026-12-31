# Connect a client

Start [Deep Mountain](README.md) and wait for `Ready`. For a quick
answer in another terminal, run this from the checkout root.

```sh
./deep-mountain ask "What is 3 + 3? Reply with one digit."
```

This sends one request to Qwen4 Spellbreaker. To use an installed extra,
pass its ID, for example `./deep-mountain ask --model inkling-2-mini "What is a haiku?"`.
Switching models can take time.

## Use an OpenAI-compatible client

Run a trusted program with `./deep-mountain client COMMAND [ARG ...]`.
The wrapper sets three environment variables for that program.

| Variable | Value |
|---|---|
| `OPENAI_BASE_URL` | This session's loopback URL including `/v1` |
| `OPENAI_API_KEY` | The active server's bearer token |
| `OPENAI_MODEL` | `qwen4-35b-a3b-spellbreaker` |

Confirm your client honors the base URL and uses the intended model for
background tasks too. It receives the key and can pass it to child
processes. Avoid commands that dump the environment, log headers or
forward requests to another provider.

For a foreground start, the wrapper gets a temporary key and port through a private
Unix socket. Restart the client after restarting the server.

For [automatic startup](controller.md), the wrapper checks the current
boot, startup attempt, jobs and worker before reading the serving login's persistent key.
The local endpoint stays on loopback port 8000. Keep that key private
across restarts. Close clients and pause retries before draining.

To list the models without installing a client library, run this in a
second terminal.

```sh
./deep-mountain client python3 -I - <<'PY'
import http.client, json, os
from urllib.parse import urlsplit

url = urlsplit(os.environ["OPENAI_BASE_URL"])
conn = http.client.HTTPConnection(url.hostname, url.port, timeout=30)
try:
    conn.request("GET", url.path + "/models", headers={
        "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]
    })
    response = conn.getresponse()
    if response.status != 200:
        raise SystemExit(f"Model discovery failed ({response.status})")
    for row in json.load(response)["data"]:
        print(row["id"])
finally:
    conn.close()
PY
```

Only the selected models should appear. For a remote client, configure
[private HTTPS](controller.md#private-https) at installation. Keep the
credential in the client's secret store. Never forward a foreground session.

## Before acting on a response

Keep tools disabled when the task only needs an answer. For a tool call,
check the completed stream, allowed tool name, arguments and target
against the client's own permissions. Stop on a truncated stream, token
limit or unexpected output. Require a fresh decision before retrying
an action that may already have run.

Validate the whole value when a field needs an exact format. In the
[two-client test](../docs/app-candidate.md#two-clients-and-exact-references),
some answers included extra text around a correct reference. For a
six-digit field, require exactly six ASCII digits. Extracting digits from
arbitrary text can turn an invalid answer into an unintended action.

A cached request can still wait behind a
[long prompt](../docs/app-candidate.md#a-short-question-during-a-long-request).
If a client times out before the first text arrives, check whether the
original request is still running before submitting it again. When
latency matters, finish the short exchange before sending a large
document to the same server.
