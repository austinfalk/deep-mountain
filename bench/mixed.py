#!/usr/bin/env python3
"""Screen cached follow-ups during a cold prefill on a running bench server."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
from pathlib import Path
import random
import re
import secrets
import string
import time

import soak
from soak import bench


def send(model, messages, answer, priority=False, *, effort="none", other=None):
    body = {"model": model, "messages": messages, "temperature": 0, "reasoning_effort": effort,
            "max_tokens": 512 if effort == "high" else 24, "stream": True, "stream_options": {"include_usage": True}}
    payload = json.dumps(messages, sort_keys=True, ensure_ascii=False).encode()
    start = time.monotonic()
    reply = soak.stream(body, priority=priority)
    text = reply["text"].strip()
    faults = []
    if reply["served"] != model:
        faults.append("model")
    if reply["finish"] != "stop":
        faults.append("finish")
    if reply["reasoning"] and effort == "none":
        faults.append("reasoning")
    if other and any(other in part for part in (text, reply["reasoning"])):
        faults.append("other_marker")
    if reply["calls"]:
        faults.append("tools")
    if text != answer:
        faults.append("extra_text" if re.findall(r"[+-]?[0-9]+", text) == [answer] else "answer")
    return {"start": start, "correct": not faults, "faults": faults, "priority": priority, "effort": effort,
            "messages_sha256": hashlib.sha256(payload).hexdigest(),
            **{k: reply[k] for k in ("served", "finish", "prompt_tokens", "cached", "completion_tokens", "ttft", "wall")}}


def assess(prime, follow, cold=None):
    problems = []
    for role, r in [("prime", prime), ("follow", follow)] + ([("cold", cold)] if cold else []):
        if not r["correct"]:
            problems.append(role + "_wrong")
        n, cached = r["prompt_tokens"], r["cached"]
        if not isinstance(n, int) or n <= 0 or not isinstance(cached, int) or not 0 <= cached <= n:
            problems.append(role + "_usage")
        elif role != "follow" and cached > bench.CACHE_SLACK:
            problems.append(role + "_warm")
    if any(p.endswith("_usage") for p in problems):
        return {"problems": problems}
    if follow["cached"] < prime["prompt_tokens"] - bench.CACHE_SLACK or not follow["cached"]:
        problems.append("prefix_lost")
    stats = {"tail": follow["prompt_tokens"] - follow["cached"], "problems": problems}
    if cold:
        offset = follow["start"] - cold["start"]
        if not 0 < offset < cold["ttft"]:
            problems.append("no_overlap")
        stats.update(offset_s=offset, follow_first=offset + follow["ttft"] < cold["ttft"],
                     pair_s=max(offset + follow["wall"], cold["wall"]))
    return stats


def prompt(text, a):
    return {"role": "user", "content": text + f"\n\nIgnore the excerpt above. What is {a} times 7? "
            "Reply with only the decimal integer."}


def recall(model, corpus, tail_chars, cold_chars, delay, effort, seed):
    """Ask both chats again after the overlap. Reconstruct only exact replies, without private reasoning."""
    rng = random.Random(seed)
    warm_id, cold_id = map(str, rng.sample(range(100000, 1000000), 2))
    ask = "\nRepeat the six-digit label at the start of this chat. Reply with the six digits only."

    def start(label, length):
        return [{"role": "user", "content": f"Label {label}. Reference text follows.\n" + corpus[:length] + ask}]

    def more(messages, label, text=""):
        return messages + [{"role": "assistant", "content": label}, {"role": "user", "content": text + ask}]

    def read(messages, label):
        return send(model, messages, label, effort=effort, other=cold_id if label == warm_id else warm_id)

    warm = start(warm_id, 4096)
    prime = read(warm, warm_id)
    if not prime["correct"]:
        return {"prime": prime, "problems": ["prime_wrong"]}
    warm = more(warm, warm_id, corpus[4096:4096 + tail_chars])
    long = start(cold_id, cold_chars)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(read, long, cold_id)
        time.sleep(delay)
        follow = read(warm, warm_id)
        cold = future.result()
    row = {"prime": prime, "follow": follow, "cold": cold, **assess(prime, follow, cold)}
    for key, history, label, prev in [("cold", long, cold_id, cold), ("follow", warm, warm_id, follow)]:
        if not prev["correct"]:
            continue
        post = read(more(history, label), label)
        row[key + "_post"] = post
        if not post["correct"]:
            row["problems"].append(key + "_post_wrong")
        if not isinstance(post["cached"], int) or not isinstance(post["prompt_tokens"], int) or not (
                post["prompt_tokens"] > 0 and 0 <= post["cached"] <= post["prompt_tokens"]):
            row["problems"].append(key + "_post_usage")
        elif not post["cached"] or (isinstance(prev["prompt_tokens"], int) and
                                   post["cached"] < prev["prompt_tokens"] - bench.CACHE_SLACK):
            row["problems"].append(key + "_post_prefix_lost")
    return row


def trial(model, corpus, tail_chars, cold_chars, delay, priority=False, seed=None):
    # Give every trial distinct cold prefixes, even when comparing identical lengths.
    def fresh(text, role):
        if seed is None:
            return bench.fresh(text)
        rng = random.Random(f"{seed}:{role}")
        nonce = "".join(rng.choice(string.ascii_lowercase) for _ in range(16))
        return f"Session {nonce}. " + text

    messages = [prompt(fresh(corpus[:4096], "prime"), 13)]
    prime = send(model, messages, "91")
    if not prime["correct"]:
        return {"prime": prime, "problems": ["prime_wrong"]}
    messages += [{"role": "assistant", "content": "91"}, prompt(corpus[4096:4096 + tail_chars], 17)]
    cold = None
    if cold_chars:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(send, model, [prompt(fresh(corpus[:cold_chars], "cold"), 19)], "133")
            time.sleep(delay)
            follow = send(model, messages, "119", priority)
            cold = future.result()
    else:
        follow = send(model, messages, "119", priority)
    return {"prime": prime, "follow": follow, "cold": cold, **assess(prime, follow, cold)}


def requests(row):
    yield "prime"
    yield "follow"
    if row["cold_chars"]:
        yield "cold"
    if row.get("recall"):
        yield "cold_post"
        yield "follow_post"


def valid_reference(row):
    if (not isinstance(row, dict) or row.get("problems") != [] or type(row.get("seed")) is not int or
            type(row.get("cold_chars")) is not int or row["cold_chars"] < 0):
        return False
    if not row["cold_chars"] and (row.get("cold") is not None or row.get("recall")):
        return False
    for role in requests(row):
        r = row.get(role)
        if (not isinstance(r, dict) or r.get("effort") != (row.get("recall") or "none") or
                not isinstance(r.get("messages_sha256"), str) or not re.fullmatch("[0-9a-f]{64}", r["messages_sha256"]) or
                type(r.get("prompt_tokens")) is not int or type(r.get("cached")) is not int or
                r["prompt_tokens"] <= 0 or not 0 <= r["cached"] <= r["prompt_tokens"]):
            return False
    return True


def match_inputs(row, reference):
    """Compare the workload. Measured latencies, outputs and start offsets are outcomes."""
    for key in ("seed", "round", "model", "tail_chars", "cold_chars", "delay", "priority", "recall"):
        if row.get(key) != reference.get(key):
            return key
    for role in requests(row):
        for field in ("effort", "messages_sha256", "prompt_tokens", "cached"):
            if row[role][field] != reference[role][field]:
                return role + "_" + field
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cold-chars", type=int, default=48000)
    parser.add_argument("--tail-chars", type=int, default=6000)
    parser.add_argument("--delay", type=float, default=0.5)
    parser.add_argument("--rounds", type=int, default=1)
    replay = parser.add_mutually_exclusive_group()
    replay.add_argument("--seed", type=int, help="replay a screen on a fresh server using its recorded seed")
    replay.add_argument("--match", type=Path, help="use a successful screen's seed and verify every input")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--priority", action="store_true", help="also test local high priority, alternating order")
    modes.add_argument("--recall", choices=["none", "high"], help="check both chats after overlap at a fixed effort")
    a = parser.parse_args(argv)
    if not (a.rounds > 0 and a.cold_chars > 0 and a.tail_chars >= 0 and math.isfinite(a.delay) and a.delay > 0):
        parser.error("invalid rounds, lengths or delay")
    if bench.OUT is None:
        parser.error(bench.NO_REPO)
    corpus = bench.corpus()
    if len(corpus) < max(a.cold_chars, 4096 + a.tail_chars):
        parser.error("gate corpus too short")
    if a.model not in bench.listed():
        parser.error("model is not listed by the bench server")
    reference = None
    if a.match:
        try:
            with a.match.open() as src:
                rows = [json.loads(line) for line in src]
        except (OSError, ValueError) as e:
            parser.error(f"cannot read reference screen: {e}")
        expected = a.rounds * (1 if a.recall else 3 if a.priority else 2)
        if len(rows) != expected or not all(valid_reference(r) for r in rows):
            parser.error("expected a complete successful screen with the same number of trials")
        a.seed = rows[0]["seed"]
        reference = iter(rows)
    seed = secrets.randbits(52) if a.seed is None else a.seed
    with a.out.open("x") as out:
        for i in range(a.rounds):
            arms = [False, True] if a.priority else [False]
            trials = [(a.cold_chars, p) for p in (arms[::-1] if i % 2 else arms)]
            if not a.recall:
                trials.insert(0, (0, False))
            for length, high in trials:
                meta = dict(seed=seed, round=i, model=a.model, tail_chars=a.tail_chars, cold_chars=length,
                            delay=a.delay, priority=high)
                try:
                    if a.recall:
                        meta["recall"] = a.recall
                        result = recall(a.model, corpus, a.tail_chars, length, a.delay, a.recall, f"{seed}:{i}:recall")
                    else:
                        arm = "solo" if not length else "high" if high else "normal"
                        result = trial(a.model, corpus, a.tail_chars, length, a.delay, high, f"{seed}:{i}:{arm}")
                except Exception as e:
                    print(json.dumps({**meta, "problems": [type(e).__name__]}), file=out, flush=True)
                    raise
                if reference is not None and not result["problems"]:
                    mismatch = match_inputs({**meta, **result}, next(reference))
                    if mismatch:
                        result["problems"].append("unmatched_" + mismatch)
                print(json.dumps({**meta, **result}), file=out, flush=True)
                if result["problems"]:
                    raise SystemExit("invalid mixed screen: " + ", ".join(result["problems"]))


if __name__ == "__main__":
    main()
