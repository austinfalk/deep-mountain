# Connect a client

Before sending a key, have the operator verify the [login service](README.md#verification)
or the [signed deployment](controller.md#routing-and-recovery). Obtain the
verified endpoint and the key over a trusted channel. For a remote
connection, join the tailnet on an approved device and check
`tailscale status`. On [the server itself](#on-the-server-itself), use
the local endpoint and the existing key.

1. [Store the key](#the-key) separately from the client settings.
2. [List the models](#discover-the-models) and choose an ID the server
   actually offers.
3. [Configure your client](#generated-settings) with the base URL ending
   in `/v1`. [Check a session](#check-a-session) in a scratch directory.

## Default model

The [login installer](README.md#choose-models) generates client settings
for `qwen4-35b-a3b`. The [signed worker](controller.md) loads
`qwen4-35b-a3b-spellbreaker` first. Starting it leaves existing client
settings in place.

If a client still asks for regular Qwen4, it can load that model even
when Spellbreaker was ready. To use Spellbreaker, confirm its ID appears
in `/v1/models` and select it explicitly. Check model choices for
background tasks such as summaries, too.

## The key

Clients read `~/.config/llm-server/api-key`. Keep it private, mode 600,
with no trailing newline. Never paste the key into a command, log or config.
Use a password manager to write it directly to the file, or use the
following on a remote client with existing SSH access. Set `SERVER` to the
server's SSH destination. This replaces the local key after a successful copy.

```sh
(
  set -eu
  umask 077
  dir="$HOME/.config/llm-server"
  mkdir -p "$dir"
  tmp=$(mktemp "$dir/key.XXXXXX")
  trap 'rm -f "$tmp"' EXIT
  ssh "$SERVER" 'tr -d "\r\n" < ~/.config/llm-server/api-key' > "$tmp"
  test -s "$tmp"
  mv "$tmp" "$dir/api-key"
)
```

## Discover the models

Export `ENDPOINT` as the trusted endpoint **without** `/v1` or a trailing
slash. This check prints only model IDs and the unauthenticated status.
Expect the default first and a `401`. It sends the key directly to the
specified endpoint and does not follow redirects.

```sh
python3 - <<'PY'
import http.client, json, os
from pathlib import Path
from urllib.parse import urlsplit

url = urlsplit(os.environ["ENDPOINT"])
if url.scheme == "https":
    client = http.client.HTTPSConnection(url.hostname, url.port, timeout=30)
elif url.geturl() == "http://127.0.0.1:8000":
    client = http.client.HTTPConnection(url.hostname, url.port, timeout=30)
else:
    raise SystemExit("Use the trusted HTTPS endpoint or local server")
key = (Path.home() / ".config/llm-server/api-key").read_text().strip()
client.request("GET", "/v1/models", headers={"Authorization": "Bearer " + key})
response = client.getresponse()
if response.status != 200:
    raise SystemExit(f"Model discovery failed ({response.status})")
for model in json.load(response)["data"]:
    print(model["id"])
client.request("GET", "/v1/models")
print(client.getresponse().status)
client.close()
PY
```

## Generated settings

`install.sh` writes these files under `~/.deep-mountain/serve/clients/`
on the server. They contain a private endpoint and key references. Treat
these files as private. Transfer them over an approved channel and merge
the relevant entries into your settings. **Copying over existing
files replaces unrelated providers, agent settings and permissions.**
Refresh the entries when the endpoint, model list or default changes.

| File | Client destination or use |
|---|---|
| `pi-models.json` | `providers.tailnet` in `~/.pi/agent/models.json` |
| `pi-settings.json` | Selected defaults in `~/.pi/agent/settings.json` |
| `opencode.json` | Provider, model and agent choices in `~/.config/opencode/opencode.json` |
| `openai.env` | Base URL including `/v1` and default ID for other OpenAI-compatible clients |

### pi

The provider reads the key with `!cat`. Its `thinkingLevelMap` comes from
each model's configuration. Check that map before using `--thinking off`.
The generated defaults select `high` and restrict cycling to `tailnet/*`.
Omit that restriction if you want to cycle through other providers.
Check the provider and model IDs with `pi --list-models`.

### OpenCode

The provider uses a file reference for the key and a one-hour chunk timeout.
The generated configuration also assigns the default model to the title,
summary and compaction agents. Review permissions before allowing tools.
Check `opencode models --standalone` for the expected IDs. After rotating
the key, refresh the file and run `opencode service restart`.

### Other clients

Use the base URL and a listed ID. Supply the key through the client's
secret mechanism. Allow time for cold loads and long prompts. The generated
providers reserve 32,768 output tokens, including reasoning.

## On the server itself

Use `export ENDPOINT=http://127.0.0.1:8000` for discovery. Set the provider's
base URL to `http://127.0.0.1:8000/v1`. Keep authentication enabled.
To keep both endpoints, name the local provider `local` and update its
model references, default provider and any enabled-model filters accordingly.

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

## Check a session

Validate your installed client version with a short conversation and a tool
call. Start with text only. Review the [tool permissions](#before-acting-on-a-response)
before the file-read test. For pi, use a scratch directory and a fresh conversation.

```sh
(
  set -e
  cd "$(mktemp -d)"
  printf 'blue heron\n' > note.txt
  pi -p "Reply with the single word OK." </dev/null
  pi -c -p "Now reply with the single word YES." </dev/null
  pi -p "Read note.txt with your tool and reply with its contents only." </dev/null
)
```

Expect `OK`, `YES` and `blue heron`. For another model, add
`--model tailnet/<id>` with an ID from the list. A switch can load weights
and delay other requests.
