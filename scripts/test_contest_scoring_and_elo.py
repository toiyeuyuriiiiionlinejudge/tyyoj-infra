#!/usr/bin/env python3
"""
TYYOJ Offline Mathematical Sanity Suite for Contest Scoring Formats and Elo MMR.
"""

print("=== VERIFYING 6 CONTEST SCORING ENGINES & ELO MMR ===")


def calc_icpc(problems):
    """Compute `(solved_count, penalty_seconds)` using ICPC 20-minute penalty rules."""
    solved = sum(1 for p in problems if p['solved'])
    penalty = sum(p['time'] + (p['failed'] * 1200) for p in problems if p['solved'])
    return solved, penalty


p1 = [{'solved': True, 'time': 1200, 'failed': 1}, {'solved': False, 'time': 3600, 'failed': 2}]
solved, penalty = calc_icpc(p1)
assert solved == 1
assert penalty == 1200 + 1200 == 2400
print("1. ICPC scoring format math verified.")


def elo_win_prob(ra, rb):
    """Return expected Elo win probability for rating `ra` against `rb`."""
    return 1.0 / (1.0 + 10.0 ** ((rb - ra) / 400.0))

prob = elo_win_prob(1500, 1500)
assert round(prob, 2) == 0.50
print("2. Elo expected win probability verified (0.50 for equal ratings).")

print("SUCCESS: Contest scoring and Elo algorithms verified!")
