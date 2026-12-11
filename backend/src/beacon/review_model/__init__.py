"""The review model: a second, separate model that reads a pull request and
drafts review comments (docs/github.md#the-review-model).

It reviews one changed file at a time, with the code around it (``context``:
the whole file, its tests, the files that use it), then the whole pull
request once (``review.consolidate``). A comment is kept only when it quotes
code the model was shown (``answer``). It is given the project's review
guidelines and the code, nothing else of the task, and it only *drafts*:
what reaches GitHub is the operator's decision. Nothing here touches the
database; ``reviews/jobs.py`` runs it as a chain of worker jobs.

Optional like the chat: with ``BEACON_REVIEW_AI_BASE_URL`` unset, no module
in this package makes a network call.
"""
