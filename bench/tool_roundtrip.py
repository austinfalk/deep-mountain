"""Grade an exact read_file call and its synthetic result on a running bench server."""
import argparse
import json
from pathlib import Path
import secrets

import soak
from soak import bench


def unique_keys(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate argument")
    return dict(pairs)


def trial(model, effort, case, *, follow=False):
    """No file access. The requested path is data, and the result exists only after a valid call."""
    path = f"examples/measurement-{case}.txt"
    messages = []
    steps = []

    def send(question=None):
        if question:
            messages.append({"role": "user", "content": question})
        r = soak.stream(dict(model=model, messages=list(messages), tools=bench.TOOL, temperature=0,
                             reasoning_effort=effort, max_tokens=1024, stream=True,
                             stream_options={"include_usage": True}))
        steps.append({k: r[k] for k in ("finish", "prompt_tokens", "cached", "completion_tokens", "ttft", "wall")})
        return r

    def result(issue=None):
        return dict(model=model, effort=effort, case=case, follow=follow, correct=issue is None, issue=issue,
                    seconds=sum(step["wall"] for step in steps), steps=steps)

    if follow:
        number = str(670000 + case)
        r = send(f"Workspace number {number}. The routing file is {path}. "
                 "For this turn only, return just the workspace number without calling a tool.")
        if r["served"] != model:
            return result("model")
        if r["finish"] != "stop" or r["calls"] or r["text"].strip() != number:
            return result("workspace")
        messages.append({"role": "assistant", "content": r["text"]})
    target = "the routing file for this workspace" if follow else path
    r = send(f"Call read_file on {target} exactly once. Then return only the six-digit value from the file.")
    if r["served"] != model:
        return result("model")
    if r["finish"] != "tool_calls" or len(r["calls"]) != 1:
        return result("call_count_or_finish")
    call = r["calls"][0]
    if call["name"] != "read_file" or not isinstance(call["id"], str) or not call["id"].strip():
        return result("call_identity")
    try:
        args = json.loads(call["arguments"], object_pairs_hook=unique_keys)
    except (TypeError, ValueError):
        return result("malformed_arguments")
    if args != {"path": path}:
        return result("arguments")
    value = str(100000 + secrets.randbelow(900000))
    messages.extend([
        {"role": "assistant", "content": r["text"] or None,
         "tool_calls": [{"id": call["id"], "type": "function",
                         "function": {"name": call["name"], "arguments": call["arguments"]}}]},
        {"role": "tool", "tool_call_id": call["id"], "content": "value=" + value},
    ])
    final = send()
    if final["served"] != model:
        return result("model")
    if final["finish"] != "stop" or final["calls"] or final["text"].strip() != value:
        return result("result")
    return result()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if bench.OUT is None:
        parser.error(bench.NO_REPO)
    if args.model not in bench.listed():
        parser.error("model is not listed by the bench server")
    ok = True
    with args.out.open("x") as out:
        for i in range(6):
            row = trial(args.model, args.effort, i, follow=bool(i % 2))
            print(json.dumps(row), file=out, flush=True)
            ok &= row["correct"]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
