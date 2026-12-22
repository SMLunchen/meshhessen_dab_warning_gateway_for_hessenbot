"""Fast Information Channel decoding.

Everything in this package is pure (no I/O, no clock) so that the same code
path serves live reception, file replay and the unit tests.

References:
    ETSI EN 300 401 V2.1.1  - DAB system, FIC/FIB/FIG structure
    ETSI TS 104 089 V1.1.1  - DAB Emergency Warning System (FIG 0/15)
    ETSI TS 101 756         - character sets
"""
