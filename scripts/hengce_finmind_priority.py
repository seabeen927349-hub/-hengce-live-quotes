"""Temporary allocation shared by the existing scheduled FinMind clients.

Set BROKER_ONLY_YEAR to None to restore the usual consumers, shared reserves
and historical queue after verification. No automatic expiry based on time,
the public counter, or a single successful run.
"""
BROKER_ONLY_YEAR = "2026"
