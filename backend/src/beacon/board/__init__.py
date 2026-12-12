"""The Board: tasks queued for sessions, leased to one session at a time.

* ``service.py``: every write (create, assign, release, status, report,
  answer_permission), with its rules and audit rows. HTTP routes, the MCP
  tool, the worker and (later) chat actions all call it.
* ``directives.py``: the outbox, how a brief reaches a running session.
* ``branches.py``: a task's repository, base branch and own branch.
* ``messages.py``: the operator's replies to a session, through the outbox.
* ``grants.py``: tool grants, allow-only and short-lived.
* ``hookout.py``: the two hook-response contributors.
* ``sweep.py``: the lease sweep job.
* ``mcp_tools.py``: the ``task_list``, ``task_claim``, ``task_report`` and
  ``task_create`` MCP tools.

Design and safety notes: ``docs/board.md``.
"""
