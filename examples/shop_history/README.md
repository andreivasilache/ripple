# shop history

The git history of the `shop` demo repo, stored as plain files because a nested `.git`
cannot be committed. `ripple.sample.build_sample_repo(dest)` replays it into a real,
deterministic git repo (same HEAD SHA on every machine).

```
steps/NN_slug/commit.json   {"author_name", "author_email", "date" (ISO 8601 with offset), "message"}
steps/NN_slug/files/...     full contents of every file added or changed in this step
steps/NN_slug/delete.txt    optional: repo-relative paths to remove, one per line
```

Steps are applied in name order; after each step everything is committed (`git add -A`) with the
author and committer set from `commit.json`. Editing anything here changes the HEAD SHA and
probably the answers in [EXPECTED.md](EXPECTED.md) — rebuild and re-verify both.

```python
from ripple.sample import build_sample_repo
build_sample_repo("tmp/shop", overwrite=True)
```
