"""Reference implementation of the Hessenbot side of API v1.

Used as contract test double, as development target (``compose.dev.yml``) and
as the simulated bot target of the replay namespace. It implements the ingest
semantics of the contract - authentication, schema validation, idempotency,
conflict detection, acknowledgement after commit - and nothing of the bot's
own logic. It never sends anything anywhere.
"""
