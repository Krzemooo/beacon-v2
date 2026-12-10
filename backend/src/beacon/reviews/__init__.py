"""The review page of a task's pull request (docs/github.md).

* ``service.py``: the page (the pull request's files, read live from
  GitHub) and what every action shares: the task's pull request, read and
  written back, and the bounds of the operator's input.
* ``drafts.py``: the operator's line-comment drafts.
* ``submit.py``: submitting the drafts to GitHub as one review.
* ``consult.py``: asking the session that did the work about a line.
* ``jobs.py``: model reviews: queueing a run, and the ``review_model_run``
  job that has the review model draft comments.

The operator alone reviews: every write here is a human's, from the panel.
Nothing reaches GitHub until the operator submits a review.
"""
