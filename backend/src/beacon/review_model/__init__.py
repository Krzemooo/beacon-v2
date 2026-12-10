"""The review model: a second, separate model that reads a pull request's
diff and drafts review comments (docs/github.md#the-review-model).

It is given the project's review guidelines and the diff, nothing else of
the task, and it only *drafts*: what reaches GitHub is the operator's
decision. Nothing here touches the database.

Optional like the chat: with ``BEACON_REVIEW_AI_BASE_URL`` unset, no module
in this package makes a network call.
"""
