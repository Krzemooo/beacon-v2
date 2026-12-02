"""Read-only view of the LLM calls an Arize Phoenix server has traced.

LiteLLM exports an OpenTelemetry span per model call to Phoenix; Beacon asks
Phoenix's REST API for them and shows the metadata (and, on request, the
clipped messages) in the panel. Off unless ``BEACON_PHOENIX_URL`` is set.

* ``spans.py``: a Phoenix span -> ``Call`` / ``Message`` (pure).
* ``phoenix.py``: ``PhoenixClient``, the one place that talks to the server.
"""
