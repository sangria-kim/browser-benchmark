# Agent work rules

These rules apply to all agents that work in this repository, including Podo and Codex.

## Branches

- Use `work/browser-benchmark` for repository changes.
- Use `main` as the owner-reviewed branch.
- Do not push changes directly to `main`.
- Do not merge a pull request into `main`. The repository owner performs that action.
- Keep the work branch after a merge. Reuse it for later work.
- Do not force-push, rewrite shared history, or delete shared branches.

For collection results, follow the [collection handoff and Pages checks](docs/scheduled-storage.md#수집-결과-인계). Keep UI and collection changes in separate PRs. If the work branch is in use, preserve the run and wait. Check the pinned base again before delivery.

## Before work

1. Read this file from `work/browser-benchmark`.
2. Fetch the latest remote refs.
3. Check for local changes. Preserve changes made by other contributors.
4. Update the local work branch from its remote branch with a fast-forward.
5. If `main` has commits missing from the work branch, merge `origin/main` into the work branch. Do not change `main`.
6. Inspect conflicts and concurrent edits before continuing. Do not overwrite another contributor's work.

## Delivery

1. Make only the changes needed for the task.
2. Validate the changed files before pushing. Check JSON syntax and local document links when relevant.
3. Fetch again before pushing. Integrate new work-branch commits and repeat affected checks.
4. Push to `work/browser-benchmark`.
5. Create or update a pull request from `work/browser-benchmark` to `main`.
6. State the changes, validation results, and known limits in the pull request.
7. For Codex delivery, run the `browser-benchmark-pr-review` skill after creating or updating the PR. The owner authorizes an independent review and a COMMENT review posted by `sangria-review-bot` for each new head commit. Read the skill from the local Codex skills directory. If it is unavailable, report the review step as pending.
8. Leave the pull request open for the owner. Do not enable automatic merge.

Use clear, short sentences in repository documents and pull requests. Follow ASD-STE100 principles where practical, at the requested approximate 80% level. Do not claim certified compliance.

## Collection scope

After the owner enables [managed scheduling](docs/scheduled-storage.md) for a schedule, use `pipeline.scheduled` for that schedule and its retries. Reuse the managed root and original cutoff. Do not create independent clones, parallel schedules, or bypass the existing publication and PR rules.

Collect browser updates from enabled entries in `config/sources.yml`. Classify each item using `docs/collection-policy.md`. Save browser features, their official evidence and the required collection status records. Keep other candidates and operational files outside the repository.

For each daily run, record a separate status for every browser in the daily scope. Save each browser with `--save-browser` as soon as its required sources, classifications and evidence pass validation. Keep unfinished browsers incomplete. Mark the day complete only after every browser in scope is complete.

For every browser update investigation, including daily, weekly and user-requested work, update [the collection status table](reports/collection-status.md) and link it in the results PR. Follow the date and retry rules in [the collection policy](docs/collection-policy.md#조사-완료표와-pr). Count a browser as failed only if its investigation started and did not finish. Append one result line in the same report for every investigation, even if the table stays the same. Include that change in the results PR.

Before retrying a failed source or changing its parser, check the [collection recovery history](docs/collection-recovery/README.md). Append reproducible public-source failure, retry, and verified fix summaries there in sequence. Keep raw logs and private inputs outside the repository.

For scheduled daily and weekly runs, the final selected browser save updates the report automatically. If the report write fails, keep the published receipts and repeat the same save. For an investigation that ends before all selected browsers are complete, run the [partial result command](docs/scheduled-storage.md#정기-조사-종료-기록) once. Review the row and entry before commit. Each changed receipt requires a new entry for its KST date.

After you validate the feature catalog and its evidence, record the investigation result in the table. Internal transfer preparation, packaging, import, synchronization and downstream analysis belong to the consumer. Preserve existing historical records and links.
