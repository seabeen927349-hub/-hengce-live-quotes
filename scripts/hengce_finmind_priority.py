"""Ordinary shared FinMind allocation. History and price levels stay off.

The TWSE sponsor only processes its latest eligible EOD (DAILY_ONLY_AFTER).
The separate incremental price-level exporter replays missed dates and
must not be switched on by restoring the quote and market-state consumers.
"""
BROKER_ONLY_YEAR = None
INCREMENTAL_9A81_ENABLED = False
