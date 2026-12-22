"""Read-only private Factor Results API v1.

Only :mod:`src.factor_api.app`, :mod:`store`, :mod:`policy`, :mod:`freshness`
and :mod:`contracts` are used by the online process; they import the Python
standard library only.  Batch computation lives in :mod:`src.factors.ohlcv_results`
and :mod:`src.factor_api.publication`.
"""

API_VERSION = "v1"
