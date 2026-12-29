# 0004. Drift reports every difference, and only a person approves

- **Status:** Accepted
- **Date:** 2026-12-28

## Context
Drift detection compares the server with a baseline, a saved state that was known to be right. Two questions decide whether it is useful: who may change the baseline, and what to do about things that change by themselves.

The second one matters most for listening ports. Some programs get a new random high port at every start. In the homelab script Pervigil grew out of, all high ports were ignored for that reason. That is quiet, but a backdoor on port 45000 would never be reported.

## Decision
- **Only `pervigil drift --approve`, run by a person, changes the baseline.** Pervigil never learns a change by itself, however long it has been there. Approving prints what is being accepted.
- **Severity follows who can reach a new port:** other machines is CRIT; only this machine, or only the user's Tailscale network, is WARN. An address Pervigil doesn't understand counts as reachable.
- **A high TCP port that moved is not a change:** one gone and one new on the same address cancel out. One extra port is still reported.
- **High UDP ports, and high TCP ports on loopback, are left out.** Nearly all of them are short-lived and belong to programs asking something, not offering it.
- **Units and containers that are new or gone are WARN.** Snap units are compared without their revision number, which changes with every automatic update. Containers are compared by image *name*, not by the exact image ID.
- **A section that can't be read is UNKNOWN, never "everything is gone"**, and nothing can be approved until it can be read again.
- Anything else that is noisy on one particular server goes under `[drift] ignore`.

## Consequences
- A planned change also raises a warning until it is approved. That's intended: approve right after making the change.
- A baseline says nothing has changed since it was approved. It doesn't say that the state was right, so it is worth reading the list before the first approval.
- A service on a fixed UDP port in the high range (WireGuard's usual 51820, for example) isn't watched.
- A newer image behind the same name (`:latest` pulled again) isn't reported, so routine updates stay quiet and a swapped image under the same name does too.
- If a known high port closes and an unwanted one opens on the same address, that looks like a move and isn't reported.
- Someone who can already run commands as this user can approve their own changes. Drift is for noticing mistakes and surprises, not for stopping an attacker who has the account.

## Alternatives considered
- **Approve automatically after a few days:** less work, but it teaches Pervigil that anything is fine if you wait long enough. Rejected.
- **Ignore all high ports:** simple and quiet, but it hides exactly the kind of port malware uses. Rejected.
- **Report who owns each port:** more helpful, but `ss` only shows that to root for other users' programs, and Pervigil runs as a normal user.
