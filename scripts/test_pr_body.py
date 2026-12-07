#!/usr/bin/env python3
"""Tests for scripts/check-tradeoffs.sh, which CI runs on every PR body, and scripts/decision-card.sh, on bodies given
on stdin. The union of both model repos' tests: Inkling's test_decision_card.py and Qwen4's test_pr_body.py.

  python3 scripts/test_pr_body.py
"""

import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def sh(script, body, *args):
    return subprocess.run(["sh", str(HERE / script), *args], input=body, capture_output=True, text=True)


BODY = """## Why
The window was noisy; the floor is not measured yet.

## Tradeoffs
- Costs 2% on c4 (inferred from one panel).

## Verification
- `sh scripts/check.sh origin/main` passes.
- Pending: the gates on this tree, queued for the next window.
"""
REPEATED = BODY.replace("panel).", "panel).\n- Pending: the gates on this tree, queued for the next window.")


class Tradeoffs(unittest.TestCase):
    def test_empty_or_missing_tradeoffs_fail(self):
        self.assertIn("no \"## Tradeoffs\"", sh("check-tradeoffs.sh", "## Why\nx\n").stdout)
        r = sh("check-tradeoffs.sh", "## Tradeoffs\n<!-- template -->\n\n## Verification\n- ok\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is empty", r.stdout)

    def test_pending_item_not_in_tradeoffs_fails(self):
        r = sh("check-tradeoffs.sh", BODY)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("pending verification item: the gates on this tree, queued for the next window.", r.stdout)

    def test_pending_item_repeated_passes(self):
        r = sh("check-tradeoffs.sh", REPEATED)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("pending items included", r.stdout)

    def test_repeat_may_wrap_and_bold_differently(self):
        body = ("## Tradeoffs\n- **Pending** the gates on this tree,\n  queued for the next window.\n\n"
                "## Verification\n- **Pending:** the gates on this\n  tree, queued for the next window.\n- passes\n")
        self.assertEqual(sh("check-tradeoffs.sh", body).returncode, 0)

    def test_pending_elsewhere_is_not_an_item(self):
        """Only a Verification item that opens with Pending must be repeated."""
        body = "## Tradeoffs\nNone\n\n## Verification\n- The KLD run is pending review elsewhere.\n## Why\n- Pending: x\n"
        self.assertEqual(sh("check-tradeoffs.sh", body).returncode, 0)

    def test_every_way_to_write_the_label_is_checked(self):
        for item in ("- [ ] Pending: zig build test", "1. PENDING: zig build test", "- *Pending*: zig build test",
                     "Pending: zig build test", "- **Pending:**\n  - zig build test", "* _pending_ zig build test"):
            body = f"## Tradeoffs\nNone\n\n### verification\n{item}\n"
            r = sh("check-tradeoffs.sh", body)
            self.assertEqual(r.returncode, 1, item)
            self.assertIn("item: zig build test", r.stdout, item)
            self.assertEqual(sh("check-tradeoffs.sh", body.replace("None", "zig build test")).returncode, 0, item)

    def test_not_an_item(self):
        """A word that starts with pending, and a Pending line in a code fence or a comment, are not items."""
        body = ("## Tradeoffs\nNone\n\n## Verification\n- Pendingly odd\n```\n## x\n- Pending: fenced\n```\n"
                "- <!-- Pending: commented -->\n")
        self.assertEqual(sh("check-tradeoffs.sh", body).returncode, 0)

    def test_subheadings_stay_in_their_section(self):
        body = "## Tradeoffs\n### Costs\n- zig build test\n\n## Verification\n### Gates\n- Pending: zig build test\n"
        self.assertEqual(sh("check-tradeoffs.sh", body).returncode, 0)
        self.assertEqual(sh("check-tradeoffs.sh", body.replace("### Costs\n- zig build test", "### Costs\n- costs nothing")).returncode, 1)
        # a Verification heading at any depth is checked; "### Verification notes" stays inside Tradeoffs
        deep = "## Tradeoffs\n- costs nothing\n\n#### Verification\n- Pending: zig build test\n"
        self.assertEqual(sh("check-tradeoffs.sh", deep).returncode, 1)
        notes = "## Tradeoffs\n### Verification notes\n- zig build test\n\n## Verification\n- Pending: zig build test\n"
        self.assertEqual(sh("check-tradeoffs.sh", notes).returncode, 0)

    def test_wrapped_lines_and_blank_lines(self):
        """A wrapped line that starts with pending is no item; a blank line before an item's sub-bullets keeps them."""
        wrapped = "## Tradeoffs\nNone\n\n## Verification\n- The KLD run is\n  pending review elsewhere.\n"
        self.assertEqual(sh("check-tradeoffs.sh", wrapped).returncode, 0)
        mid = "## Tradeoffs\nNone\n\n## Verification\nRan all.\nPending: zig build test\n"
        self.assertEqual(sh("check-tradeoffs.sh", mid).returncode, 1)  # a labelled line mid-paragraph is an item
        gap = "## Tradeoffs\nNone\n\n## Verification\n- **Pending:**\n\n  - zig build test\n"
        self.assertIn("item: zig build test", sh("check-tradeoffs.sh", gap).stdout)

    def test_an_item_with_no_text_fails(self):
        r = sh("check-tradeoffs.sh", "## Tradeoffs\nNone\n\n## Verification\n- Pending\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("has no text", r.stdout)

    def test_crlf(self):
        self.assertEqual(sh("check-tradeoffs.sh", REPEATED.replace("\n", "\r\n")).returncode, 0)


class DecisionCard(unittest.TestCase):
    def test_card(self):
        r = sh("decision-card.sh", BODY, "-")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "## Tradeoffs\n- Costs 2% on c4 (inferred from one panel).\n\n\n## Caveats\n"
                         "The window was noisy; the floor is not measured yet.\n"
                         "- Costs 2% on c4 (inferred from one panel).\n"
                         "- Pending: the gates on this tree, queued for the next window.\n")

    def test_card_reads_words_from_their_start(self):
        self.assertIn("(none)", sh("decision-card.sh", "## Why\nDepending on spending.\n", "-").stdout)
        self.assertIn("Two floors, provisionally.", sh("decision-card.sh", "## Why\nTwo floors, provisionally.\n", "-").stdout)

    def test_card_skips_comments(self):
        body = "## Tradeoffs\n<!-- each item that opens\n\"Pending\" -->\nNone\n"
        self.assertTrue(sh("decision-card.sh", body, "-").stdout.endswith("## Caveats\n(none)\n"))

    def test_card_without_either(self):
        self.assertEqual(sh("decision-card.sh", "## Why\nx\n", "-").stdout,
                         "(no \"## Tradeoffs\" section)\n\n## Caveats\n(none)\n")


class FromQwen4(unittest.TestCase):
    """Qwen4's cases, on the shared rule: an item that opens with Pending is repeated in Tradeoffs."""

    def code(self, trade, ver):
        return sh("check-tradeoffs.sh", f"## Tradeoffs\n{trade}\n\n## Verification\n{ver}\n").returncode

    def test_states_its_tradeoffs(self):
        self.assertEqual(sh("check-tradeoffs.sh", "## Tradeoffs\nNone\n").stdout, "ok   the PR body states its tradeoffs\n")
        self.assertEqual(sh("check-tradeoffs.sh", "## Tradeoffs: None\n").returncode, 0)
        self.assertIn("is empty", sh("check-tradeoffs.sh", "## Tradeoffs\n## Verification\nNone\n").stdout)

    def test_pending_counts_as_a_word_and_outside_comments_only(self):
        for line, code in (("- Pending: the long gates.", 1), ("- PENDING the long gates", 1),
                           ("- The suspending step passed.", 0), ("<!-- pending -->", 0), ("1. [ ] pending", 1)):
            self.assertEqual(self.code("None", line), code, line)

    def test_review_cases(self):
        """A short item is not repeated by a line that lacks it; a wrapped item reads as one line; "Nothing is
        pending" is no item; a "## " line or a comment opener in a code block ends no section and opens no comment."""
        self.assertEqual(self.code("- Some checks are still waiting.", "- [ ] Pending: the gates"), 1)
        self.assertEqual(self.code("- The gates wait; we accept that.", "- [ ] Pending: The gates wait"), 0)
        self.assertEqual(self.code("- the row and its second window.", "- [ ] Pending: the row and its\n  second window."), 0)
        self.assertEqual(self.code("- the row and its\nsecond window.", "- Pending: the row and its second window."), 0)
        self.assertEqual(self.code("None", "- Nothing is pending."), 0)
        self.assertEqual(self.code("None", "```\n## Scope\n```\n- Pending: the gates."), 1)
        self.assertEqual(self.code("None", "```\n<!-- x\n```\n- Pending: the gates."), 1)
        self.assertEqual(self.code("- KV row A\n- costs", "- Pending: A - costs"), 1)  # one item repeats it, not two
        self.assertEqual(self.code("- the row\n  and its window", "- Pending: the row and its window"), 0)

    def test_only_verification_is_read_for_pending(self):
        body = "## Tradeoffs\nNone\n\n## Scope\n- Pending upstream's fix.\n\n## Verification\n- The tests pass.\n"
        self.assertEqual(sh("check-tradeoffs.sh", body).returncode, 0)

    def test_card_prints_tradeoffs_then_every_flagged_line(self):
        body = BODY + "## Blast Radius\nThe count is a floor: 30 of 100 read.\nInferred, not measured: the cost.\n"
        out = sh("decision-card.sh", body, "-").stdout
        trade, caveats = out.split("\n## Caveats\n")
        self.assertTrue(trade.startswith("## Tradeoffs\n- Costs 2% on c4"))
        self.assertEqual(caveats.splitlines()[-2:], ["The count is a floor: 30 of 100 read.",
                                                      "Inferred, not measured: the cost."])

    def test_card_skips_comments_and_reads_code_blocks_as_text(self):
        body = "## Tradeoffs\n<!-- What this costs. -->\n- a\n```\n## x\n<!-- y\n```\n- b, pending.\n\n## Why\nz\n"
        trade, caveats = sh("decision-card.sh", body, "-").stdout.split("\n## Caveats\n")
        self.assertEqual(trade, "## Tradeoffs\n\n- a\n```\n## x\n<!-- y\n```\n- b, pending.\n\n")
        self.assertEqual(caveats, "- b, pending.\n")

    def test_a_fenced_tradeoffs_section_has_text(self):
        self.assertEqual(sh("check-tradeoffs.sh", "## Tradeoffs\n```\n| cost | 2% |\n```\n").returncode, 0)
        commented = "## Tradeoffs\n<!--\ne.g.\n```\nslower\n```\n-->\n"
        self.assertEqual(sh("check-tradeoffs.sh", commented).returncode, 1)  # a fence inside a comment is no text

    def test_every_tradeoffs_section_is_searched(self):
        body = ("## Tradeoffs\n- a\n- b\n- the soak run\n\n## Verification\n- Pending: the soak run\n\n"
                "## Tradeoffs\n- c\n")
        self.assertEqual(sh("check-tradeoffs.sh", body).returncode, 0)

    def test_card_usage(self):
        self.assertEqual(sh("decision-card.sh", "").returncode, 2)


if __name__ == "__main__":
    unittest.main()
