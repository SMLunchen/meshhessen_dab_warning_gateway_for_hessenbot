"""MeshHessen DAB+ Warning Gateway.

Receives ASA/EWS signalling (ETSI TS 104 089) from a DAB+ ensemble via an
external decoder backend, persists every observation locally and hands the
original warning information over to the Hessenbot ingest API.

The gateway never transmits on RF and never decides about dissemination.
"""

__version__ = "0.1.0"

DECODER_ADAPTER_NAME = "dabgw-fic"
"""Name reported as ``source.decoder_name`` for events decoded by this package."""
