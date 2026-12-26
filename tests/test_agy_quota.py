"""Antigravity quota and accounting checks with synthetic local events only."""
from datetime import datetime, timedelta, timezone
import json
import subprocess
import unittest
from unittest.mock import call, patch

from intuiarch.model import agy_quota as quota, model_cli, providers


GEMINI = "gemini-4-neon-xhigh"
CLAUDE = "claude-opus-5-5-high"


def stream(*events):
    return b"".join(json.dumps(e).encode() + b"\n" for e in events)


def success(inputs=20, cached=12):
    usage = dict(input_tokens=inputs, cache_read_tokens=cached, output_tokens=7, thinking_tokens=3)
    return stream(dict(event="result", result=dict(status="SUCCESS", response="KEEP", num_turns=1,
                                                    usage=usage)))


class QuotaCli(unittest.TestCase):
    def test_groups_are_specific_to_provider_and_model(self):
        cfg = dict(id="test", provider="antigravity")
        for model, group in ((GEMINI, "gemini"), (CLAUDE, "3p")):
            setting = dict(cfg, model=model, quota_group=group)
            self.assertEqual(providers.parse([setting])["test"]["quota_group"], group)
            for bad in (dict(setting, provider="claude-code"), dict(setting, quota_group="other"),
                        dict(setting, quota_group="gemini" if group == "3p" else "3p")):
                with self.subTest(config=bad), self.assertRaises(ValueError):
                    providers.parse([bad])

    def test_cache_reads_count_once_under_both_accounting_conventions(self):
        for model, inputs, total in ((GEMINI, 20, 20), (CLAUDE, 20, 32), (CLAUDE, 3, 15)):
            with self.subTest(model=model, inputs=inputs):
                reply = model_cli.parse("antigravity", success(inputs), model=model)
                self.assertEqual(reply["usage"], dict(input_tokens=total, cached_input_tokens=12,
                                 output_tokens=7, reasoning_output_tokens=3, cache_write_input_tokens=0))
        with self.assertRaises(ValueError):
            model_cli.parse("antigravity", success(3), model=GEMINI)

    def test_quota_wait_does_not_consume_the_response_deadline(self):
        cfg = dict(provider="antigravity", model=CLAUDE, quota_group="3p")
        now = 100
        attempts = []

        def run(argv, body, cwd, env, deadline, *, errors):
            nonlocal now
            attempts.append((body, deadline - now))
            if len(attempts) == 1:
                now += 1
                errors.write(b"private quota exceeded")
                return b"", 1
            now += 4
            return success(3), 0

        def pause(group, *, refused):
            nonlocal now
            self.assertTrue(refused)
            self.assertEqual(group, "3p")
            now += 18000

        with (patch.object(model_cli.time, "monotonic", side_effect=lambda: now),
              patch.object(model_cli, "_run", side_effect=run),
              patch.object(quota, "rejected", wraps=quota.rejected) as rejected,
              patch.object(quota, "wait", side_effect=pause) as wait):
            result = model_cli.invoke(cfg, "prompt", 1200, env={})
        wait.assert_called_once()
        self.assertEqual(rejected.call_args_list[0].args, (b"", 1, b"private quota exceeded"))
        self.assertEqual(attempts, [(attempts[0][0], 1200)] * 2)
        self.assertEqual((result["status"], result["answer"], result["wall_ms"]), ("OK", "KEEP", 4000))
        self.assertEqual(result["usage"]["input_tokens"], 15)
        self.assertNotIn("private", str(result))

    def test_timeout_is_not_retried(self):
        cfg = dict(provider="antigravity", model=GEMINI, quota_group="gemini")
        with (patch.object(model_cli, "_run", side_effect=subprocess.TimeoutExpired("agy", 10)) as run,
              patch.object(quota, "wait") as wait):
            reply = model_cli.invoke(cfg, "prompt", 10, env={})
        self.assertEqual(reply["status"], "BUDGET_EXCEEDED")
        run.assert_called_once()
        wait.assert_not_called()


def window(name, remaining, reset=None):
    return dict(id=name, window=name.split("-")[-1], remaining_fraction=remaining, reset_time=reset)


def usage(*rows, status="SUCCESS", command="usage"):
    groups = [dict(buckets=list(rows[:2])), dict(buckets=list(rows[2:]))]
    return json.dumps(dict(status=status, command=dict(name=command, data=dict(groups=groups)))).encode()


class QuotaWindows(unittest.TestCase):
    def test_select_both_windows_by_group_not_order(self):
        raw = usage(window("3p-weekly", 0), window("3p-5h", 1),
                    window("gemini-5h", 0, "2030-01-02T03:04:05+03:00"), window("gemini-weekly", .125))
        stamp = datetime(2030, 1, 2, 0, 4, 5, tzinfo=timezone.utc)
        self.assertEqual(quota.buckets(raw, "3p"), {"5h": (1, None), "weekly": (0, None)})
        self.assertEqual(quota.buckets(raw, "gemini"), {"5h": (0, stamp), "weekly": (.125, None)})
        with self.assertRaises(ValueError):
            quota.buckets(raw, "other")

    def test_unknown_or_incomplete_usage_never_admits(self):
        first, second = window("3p-5h", .25), window("3p-weekly", 1)
        invalid = [b"not JSON", usage(), usage(first), usage(second), usage(first, second, first),
                   usage(first, second, status="ERROR"), usage(first, second, command="unknown"),
                   usage(first, window("gemini-weekly", 1)), usage(first, dict(second, window="5h")),
                   usage(first, dict(second, reset_time="2030-01-02T00:00:00"))]
        invalid += [usage(first, dict(second, remaining_fraction=x)) for x in (False, None, "1", -1, 1.01)]
        for raw in invalid:
            with self.subTest(data=raw), self.assertRaises(ValueError):
                quota.buckets(raw, "3p")

    def test_wait_respects_each_window_and_the_later_reset(self):
        now = datetime(2030, 1, 2, tzinfo=timezone.utc)
        early, late = now + timedelta(seconds=30), now + timedelta(seconds=180)
        ready = {"5h": (.01, None), "weekly": (1, None)}
        sequence = [{"5h": (0, early), "weekly": (1, None)},
                    {"5h": (1, None), "weekly": (0, late)},
                    {"5h": (0, early), "weekly": (0, now+timedelta(days=1))},
                    {"5h": (0, None), "weekly": (1, None)}, ready]
        with (patch.object(quota, "_read", side_effect=sequence) as read,
              patch.object(quota, "datetime") as clock, patch.object(quota.time, "sleep") as sleep,
              patch.object(quota.sys, "stderr")):
            clock.now.return_value = now
            quota.wait("gemini")
        self.assertEqual(read.call_args_list, [call("gemini")] * len(sequence))
        self.assertEqual(sleep.call_args_list, [call(32), call(182), call(3600), call(120)])

    def test_refusal_and_unavailable_usage_wait_for_confirmed_capacity(self):
        ready = {"5h": (1, None), "weekly": (1, None)}
        sequence = [KeyError("missing usage"), ValueError("unknown window"),
                    subprocess.TimeoutExpired("agy", 30), ready]
        with (patch.object(quota, "_read", side_effect=sequence) as read,
              patch.object(quota.time, "sleep") as sleep, patch.object(quota.sys, "stderr")):
            quota.wait("3p", refused=True)
        self.assertEqual(read.call_args_list, [call("3p")] * len(sequence))
        self.assertEqual(sleep.call_args_list, [call(120)] * 4)

    def test_unknown_group_does_not_dispatch(self):
        with (patch.object(quota, "_read") as read, patch.object(quota.time, "sleep") as sleep,
              self.assertRaises(ValueError)):
            quota.wait("unknown")
        read.assert_not_called()
        sleep.assert_not_called()


class Refusals(unittest.TestCase):
    def test_pre_generation_quota_refusal(self):
        init = dict(event="init")
        for value in ("Quota exceeded", "exhausted quota", "RESOURCE_EXHAUSTED", "rate_limit_exceeded"):
            with self.subTest(reason=value):
                err = dict(event="result", result=dict(status="ERROR", error=value, usage=dict(output_tokens=0)))
                self.assertTrue(quota.rejected(b"", 1, value.encode()))
                self.assertTrue(quota.rejected(stream(init, err), 1, b""))

    def test_never_retry_generated_text_tools_or_ambiguous_failures(self):
        message = b"quota exceeded"
        for code, err in ((0, message), (-9, message), (1, b"authentication failed"), (1, b"")):
            self.assertFalse(quota.rejected(b"", code, err))
        refusal = dict(status="FAILED", error=message.decode())
        result = dict(event="result", result=refusal)
        invalid = [b"broken stream", success(), stream(dict(event="init")), stream(result, result),
                   stream(dict(event="tool_call"), result),
                   stream(dict(event="step_update", step_update=dict(step_type="agent_response",
                                                                     text_delta="partial")), result)]
        invalid += [stream(dict(event="result", result=dict(refusal, **changes)))
                    for changes in (dict(response="partial"), dict(status="SUCCESS"), dict(error="unrelated"),
                                    dict(usage=dict(output_tokens=1)), dict(usage=dict(thinking_tokens=1)),
                                    dict(usage=dict(tool_calls=1)))]
        for raw in invalid:
            with self.subTest(data=raw):
                self.assertFalse(quota.rejected(raw, 1, message))
