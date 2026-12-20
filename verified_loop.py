#!/usr/bin/env python3
"""verified_loop.py — resumable execute->verify->retry->escalate state machine for browser batches.

Inspired by alirezarezvani/claude-skills (engineering/agent-harness verification discipline)
and pixelbrowse brief R4 (idempotent batch scaffold):

  - Single JSON state file: a fresh agent session resumes from it alone.
  - No fake success: a step cannot be marked 'done' without verified=True and non-empty evidence.
  - Bounded retries: exhausting max_attempts automatically transitions the step to 'escalated'
    with directive 'escalate' so the agent stops blind loops (brief R7).
  - Usable both as a Python library (VerifiedLoop) alongside cdp_spa.Conn and as a CLI.

CLI usage:
    python3 verified_loop.py init --state /tmp/run.json --goal "Update 5 items" --steps steps.json
    python3 verified_loop.py next --state /tmp/run.json
    python3 verified_loop.py record --state /tmp/run.json --step s1 --approach "cdp click" --verified --evidence "GET 200 status=ok"
    python3 verified_loop.py record --state /tmp/run.json --step s2 --approach "cdp click" --evidence "422 validation"
    python3 verified_loop.py escalate --state /tmp/run.json --step s3 --reason "login_wall"
    python3 verified_loop.py status --state /tmp/run.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class VerifiedLoop:
    """Resumable JSON-backed loop controller enforcing verification evidence and retry caps."""

    def __init__(self, state_path: str | Path):
        self.state_path = Path(state_path)
        self.state: dict[str, Any] = {}
        if self.state_path.exists():
            self.load()

    def load(self) -> dict[str, Any]:
        self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        return self.state

    def save(self) -> None:
        self.state["updated_at"] = _now_iso()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    @classmethod
    def init(
        cls,
        state_path: str | Path,
        goal: str,
        steps: list[dict[str, Any]],
        *,
        max_attempts: int = 3,
        max_iterations: int = 20,
    ) -> "VerifiedLoop":
        if not goal or not goal.strip():
            raise ValueError("goal must be non-empty")
        if not steps:
            raise ValueError("steps must be a non-empty list")
        norm_steps = []
        seen_ids: set[str] = set()
        for i, s in enumerate(steps, 1):
            sid = str(s.get("id") or f"step-{i}")
            if sid in seen_ids:
                raise ValueError(f"duplicate step id: {sid}")
            seen_ids.add(sid)
            norm_steps.append(
                {
                    "id": sid,
                    "title": str(s.get("title") or sid),
                    "target": s.get("target"),
                    "verify": str(s.get("verify") or "explicit verification evidence required"),
                    "max_attempts": int(s.get("max_attempts") or max_attempts),
                    "status": "pending",
                    "attempts": [],
                    "escalation_reason": None,
                }
            )
        inst = cls(state_path)
        inst.state = {
            "schema": "pixelbrowse/verified-loop.v1",
            "goal": goal.strip(),
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "max_iterations": int(max_iterations),
            "iterations": 0,
            "steps": norm_steps,
        }
        inst.save()
        return inst

    def _find_step(self, step_id: str) -> dict[str, Any]:
        for s in self.state.get("steps", []):
            if s["id"] == step_id:
                return s
        raise KeyError(f"Unknown step id: {step_id}")

    def next_directive(self) -> dict[str, Any]:
        """Compute current loop directive: 'execute', 'close', or 'escalate'."""
        steps = self.state.get("steps", [])
        escalated = [s for s in steps if s["status"] == "escalated"]
        pending = [s for s in steps if s["status"] == "pending"]
        done = [s for s in steps if s["status"] in ("done", "skipped")]

        if self.state.get("iterations", 0) >= self.state.get("max_iterations", 20) and pending:
            return {
                "directive": "escalate",
                "reason": "max_iterations_exhausted",
                "done": len(done),
                "total": len(steps),
                "escalated": [s["id"] for s in escalated],
                "pending": [s["id"] for s in pending],
            }

        if pending:
            nxt = pending[0]
            return {
                "directive": "execute",
                "step": {
                    "id": nxt["id"],
                    "title": nxt["title"],
                    "target": nxt["target"],
                    "verify": nxt["verify"],
                    "attempt_number": len(nxt["attempts"]) + 1,
                    "max_attempts": nxt["max_attempts"],
                    "previous_approaches": [a["approach"] for a in nxt["attempts"]],
                },
                "done": len(done),
                "total": len(steps),
            }

        if escalated:
            return {
                "directive": "escalate",
                "reason": "steps_escalated",
                "done": len(done),
                "total": len(steps),
                "escalated": [{"id": s["id"], "reason": s["escalation_reason"]} for s in escalated],
            }

        return {
            "directive": "close",
            "done": len(done),
            "total": len(steps),
        }

    def record_attempt(
        self,
        step_id: str,
        *,
        approach: str,
        verified: bool,
        evidence: str,
        skip: bool = False,
    ) -> dict[str, Any]:
        """Record an execution attempt and adjudicate status strictly from verification evidence."""
        step = self._find_step(step_id)
        if step["status"] in ("done", "skipped"):
            return self.next_directive()

        ev = (evidence or "").strip()
        if verified and not ev:
            raise ValueError("Cannot mark step verified=True without non-empty verification evidence")

        self.state["iterations"] = int(self.state.get("iterations", 0)) + 1
        step["attempts"].append(
            {
                "at": _now_iso(),
                "approach": (approach or "").strip() or "unspecified",
                "verified": bool(verified),
                "evidence": ev,
            }
        )

        if skip:
            step["status"] = "skipped"
        elif verified:
            step["status"] = "done"
        elif len(step["attempts"]) >= step["max_attempts"]:
            step["status"] = "escalated"
            step["escalation_reason"] = f"attempts_exhausted ({len(step['attempts'])}/{step['max_attempts']}): {ev or 'unverified'}"

        self.save()
        return self.next_directive()

    def escalate(self, step_id: str, reason: str) -> dict[str, Any]:
        """Explicitly escalate a step (e.g. login_wall, destructive_action, missing_verifier)."""
        step = self._find_step(step_id)
        if not (reason or "").strip():
            raise ValueError("escalation reason must be non-empty")
        step["status"] = "escalated"
        step["escalation_reason"] = reason.strip()
        self.save()
        return self.next_directive()

    def summary(self) -> dict[str, Any]:
        steps = self.state.get("steps", [])
        counts = {
            st: sum(1 for s in steps if s["status"] == st)
            for st in ("pending", "done", "skipped", "escalated")
        }
        return {
            "goal": self.state.get("goal"),
            "iterations": self.state.get("iterations", 0),
            "max_iterations": self.state.get("max_iterations", 20),
            "counts": counts,
            "next": self.next_directive(),
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Resumable verified execution loop for pixelbrowse batches.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Initialize a new loop state JSON")
    p_init.add_argument("--state", required=True)
    p_init.add_argument("--goal", required=True)
    p_init.add_argument("--steps", required=True, help="JSON file with list of {id, title, target?, verify?, max_attempts?}")
    p_init.add_argument("--max-attempts", type=int, default=3)
    p_init.add_argument("--max-iterations", type=int, default=20)

    p_next = sub.add_parser("next", help="Print next directive as JSON")
    p_next.add_argument("--state", required=True)

    p_rec = sub.add_parser("record", help="Record an attempt and update state")
    p_rec.add_argument("--state", required=True)
    p_rec.add_argument("--step", required=True)
    p_rec.add_argument("--approach", required=True)
    p_rec.add_argument("--verified", action="store_true")
    p_rec.add_argument("--skip", action="store_true", help="Mark already-satisfied idempotent step as skipped")
    p_rec.add_argument("--evidence", required=True)

    p_esc = sub.add_parser("escalate", help="Explicitly escalate a step")
    p_esc.add_argument("--state", required=True)
    p_esc.add_argument("--step", required=True)
    p_esc.add_argument("--reason", required=True)

    p_st = sub.add_parser("status", help="Print loop summary JSON")
    p_st.add_argument("--state", required=True)

    a = ap.parse_args(argv)
    try:
        if a.cmd == "init":
            steps = json.loads(Path(a.steps).read_text(encoding="utf-8"))
            loop = VerifiedLoop.init(
                a.state,
                a.goal,
                steps,
                max_attempts=a.max_attempts,
                max_iterations=a.max_iterations,
            )
            print(json.dumps(loop.summary(), indent=2, ensure_ascii=False))
            return 0
        loop = VerifiedLoop(a.state)
        if a.cmd == "next":
            out = loop.next_directive()
        elif a.cmd == "record":
            out = loop.record_attempt(
                a.step,
                approach=a.approach,
                verified=a.verified,
                evidence=a.evidence,
                skip=a.skip,
            )
        elif a.cmd == "escalate":
            out = loop.escalate(a.step, a.reason)
        else:
            out = loop.summary()
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
