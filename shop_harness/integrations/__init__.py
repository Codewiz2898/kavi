"""Live retailer integrations.

Each module here implements a tool body against a real API but returns plain
``Offer`` dicts, so the rest of the harness (planner, execution engine,
decision engine, CLI) is unchanged whether a tool is mocked or live.
"""
