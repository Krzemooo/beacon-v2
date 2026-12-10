"""The GitHub App: a task's pull request, found or opened, and its review
(docs/github.md).

Everything here is optional: with ``BEACON_GITHUB_ENABLED`` off, no module in
this package makes a network call, and the rest of Beacon works unchanged.
Beacon is LAN-only, so there are no webhooks: the worker polls.
"""
