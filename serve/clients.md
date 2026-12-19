# Connecting a client

How to use the server from pi, the primary client, from OpenCode, or from
any OpenAI-compatible client. Another Linux or macOS machine reaches the
server over Tailscale; a client on the server itself uses the local address
([on the server](#on-the-server-itself)). Do the steps in order and run each
check before the next. Written for pi 1.7.0 and OpenCode 2.3.2, from the
single-model setup a model repo ran before; the shared server's configs
are *not yet* checked with either client.

**If you are an agent:** do one step at a time and run its check. If a check
fails, or a command, flag or config key is missing from the installed
version's docs or `--help`, stop and tell the user. Never print the key, put
it on a command line, or write it anywhere but the file in step 2. Give
anything that needs `sudo` or a GUI to the user. When a client misbehaves
with the server, check the client's and mlx-serve's docs and issues. Never
rewrite requests or put a proxy in between.

## What you need

- The server set up and verified ([README](README.md), steps 1-7).
- A device with access to the endpoint under the existing tailnet policy.
  Keep existing device restrictions. SSH and SCP below are optional and
  require separate access. If unavailable, use the password manager and
  merge the generated provider settings into your managed client configs.
- A way to read the key on the server, `~/.config/llm-server/api-key`: a
  password manager's CLI, or SSH over the tailnet.
- The client configs `install.sh` wrote on the server, in
  `~/.deep-mountain/serve/clients/`. They name the endpoint, every served
  model and the default, and read the key from its file; none holds the key.

| File | For |
|---|---|
| `pi-models.json` | pi's `~/.pi/agent/models.json` |
| `pi-settings.json` | pi's `~/.pi/agent/settings.json` |
| `opencode.json` | OpenCode's `~/.config/opencode/opencode.json` |
| `openai.env` | The base URL and default model for any other client |

Below, `ENDPOINT` is the `Endpoint` line `install.sh` printed, without the
trailing `/v1`. In a shell, run `export ENDPOINT=https://...` once.

## 1. Tailscale

Install [Tailscale](https://tailscale.com/download), log in with the account
the policy grants, and approve the device in the admin console.

**Check:** `tailscale status` lists the server.

## 2. The key

Every client reads the key from `~/.config/llm-server/api-key`. The file
holds the key alone with **no trailing newline**, which OpenCode would send.
Write it from a command, so the key never reaches a command line or history.
Over SSH from the server, which needs Remote Login:

```sh
mkdir -p ~/.config/llm-server && chmod 700 ~/.config/llm-server
( umask 077; ssh <machine> 'tr -d "\n" < ~/.config/llm-server/api-key' > ~/.config/llm-server/api-key.new ) \
  && mv ~/.config/llm-server/api-key.new ~/.config/llm-server/api-key
```

Or from a password manager's CLI, such as `op read --no-newline`, into the
same `.new` file. The `.new` file keeps the old key if the command fails.

**Check:**

```sh
printf 'header = "Authorization: Bearer %s"\n' "$(cat ~/.config/llm-server/api-key)" \
  | curl -sf -K - "$ENDPOINT/v1/models" | grep -o -E '"id": *"[^"]*"'
curl -s -o /dev/null -w '%{http_code}\n' "$ENDPOINT/v1/models"
```

The first lists each served model, the default first. The second prints
`401`.

## 3. pi

Install pi (`brew install pi-coding-agent`). The commands below
**replace** your own `~/.pi/agent/models.json` and `settings.json`. Back
both files up first, or merge the server's keys into them by hand.
[`docs/omarchy.md`](../docs/omarchy.md) proposes writing an overlay at
launch instead. Copy the two files from the server:

```sh
scp <machine>:.deep-mountain/serve/clients/pi-models.json ~/.pi/agent/models.json
scp <machine>:.deep-mountain/serve/clients/pi-settings.json ~/.pi/agent/settings.json
```

Why each setting is there:

- `apiKey` `!cat ~/.config/llm-server/api-key`: pi runs it at each request,
  so the key stays in its file.
- `compat`: pi guesses these from the URL and knows only hosted services.
  With them, pi sends `reasoning_effort`, and `--thinking off` reaches the
  server as `reasoning_effort=none` on all four packs.
- `thinkingLevelMap`: each of pi's levels to the model's own effort word,
  from `serve.json`. pi offers a level only when the map names it.
- `contextWindow` is the server's `--ctx-size`; `maxTokens` 32768 is the
  output limit, which counts thinking.
- `defaultModel` is `serve.json`'s `default`; `defaultThinkingLevel` `high`,
  where pi's own default is `medium`.
- `enabledModels` `tailnet/*`: pi cycles through only this server's models.

**Check:** `pi --list-models` lists each served model under `tailnet`.

## 4. OpenCode

Install OpenCode 2 from [its docs](https://opencode.ai/docs), then copy
`opencode.json` from the server to `~/.config/opencode/opencode.json`,
keeping any other keys already in yours. OpenCode reads the key file itself
(`{file:...}`). The file pins the default model for OpenCode's hidden
`title`, `summary` and `compaction` agents too, and sets `chunkTimeout` to an
hour, since a cold prompt near the limit takes minutes to read.

By default OpenCode edits, runs commands and fetches without asking. To be
asked, add a `permissions` list, `*` rules first, since the last matching
rule wins:

```json
"permissions": [
  {"action": "edit", "resource": "*", "effect": "ask"},
  {"action": "shell", "resource": "*", "effect": "ask"},
  {"action": "webfetch", "resource": "*", "effect": "ask"},
  {"action": "shell", "resource": "git status", "effect": "allow"}
]
```

**Check:** `opencode models --standalone | grep '^tailnet/'` lists each
served model. After the server's key changes, run `opencode service
restart`: OpenCode's background server keeps the key it read.

## 5. Check a session

In a scratch folder, run a first turn, a follow-up and a tool call:

```sh
cd "$(mktemp -d)" && printf 'blue heron\n' > note.txt
pi -p "Reply with the single word OK." </dev/null
pi -c -p "Now reply with the single word YES." </dev/null
pi -p "Read note.txt with your tool and reply with its contents only." </dev/null
```

The replies are `OK`, `YES` and `blue heron`. In print mode pi reads piped
standard input to its end, so without `</dev/null` it waits forever under a
script. For another model, add `--model tailnet/<id>`; the first request to
it loads it, which takes as long as a start.

## Other clients

Any OpenAI client works with the key, a model id from `/v1/models` and the
base URL `ENDPOINT/v1` (`openai.env`). Set an output limit of about 32,768
tokens and long timeouts. Requests share the GPU, and a request for another
model waits while it loads.

## On the server itself

A client on the server uses `http://127.0.0.1:8000/v1` and the same key
file, because the server asks for the key from loopback too. Skip steps 1
and 2. `install.sh` writes the key with no trailing newline; a key file
made by an older setup may end in one, which a client would send. Remove it
with `( umask 077; tr -d '\n' < ~/.config/llm-server/api-key > ~/.config/llm-server/api-key.new ) && mv ~/.config/llm-server/api-key.new ~/.config/llm-server/api-key`;
the key, and so the server, stay as they are. Use the provider id `local` instead of `tailnet` and that address as
the base URL; for pi, `defaultProvider` `local` and `enabledModels`
`["local/*"]`.
