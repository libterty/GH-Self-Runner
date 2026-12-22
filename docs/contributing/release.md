**English** | [繁體中文](./release.zh-TW.md)

# Release: tag main

For: the maintainer who cuts a release, using `git` and `gh`.

When to read this: `main` has a set of changes ready to ship and needs a tag; or a release got the wrong version; or you need to find the first release that contains a change.

**A release does not touch any host.** A tag only records which commit is which version and triggers no deployment. Deploying a host is in [`../operations/deploy.md`](../operations/deploy.md).

The whole flow:

| Step | What to do | Details |
|---|---|---|
| 1 | Confirm the CI on `main` is green and `make check` passes on your local `main` | [Check before releasing](#check-before-releasing), steps 1 and 2 |
| 2 | List the changes in this release and write the release notes | [Check before releasing](#check-before-releasing), steps 3 and 4 |
| 3 | Dry-run the version, then create the tag with the SHA from the dry run and approve it in the `release` environment | [Create the tag](#create-the-tag) |

A wrong version is in [Fix a wrong version](#fix-a-wrong-version); finding where a change first shipped is in [Find the first release that contains a change](#find-the-first-release-that-contains-a-change).

---

## Branches and merging

`main` is the only long-lived branch. There is no `dev` branch and no release pull request.

| Branch | Purpose | How it gets merged |
|---|---|---|
| Feature branches (`feat/…`, `fix/…`, `docs/…`) | One change each | Pull request into `main`, **squash merge** |
| `main` | The next release and every released version | Takes only pull requests from feature branches, never a direct push |

A release is a tag on one commit of `main`. `release.yml` always checks out `main` and tags the HEAD of `main` at the moment its `check` job runs.

---

## Check before releasing

1. Confirm the CI of the latest push to `main` is green:

   ```bash
   gh run list --branch main --workflow ci.yml --limit 3
   ```

   The top row must be `completed` and `success`. The CI on a pull request ran against an older base; only the run on the push to `main` has checked the merged result.

2. Run `make check` once more on your local `main`:

   ```bash
   git fetch origin
   git switch main
   git pull --ff-only origin main
   make check
   ```

   Continue only when it ends without a failure. CI runs the same checks; this step confirms that what you see locally is what you are about to release.

3. List the changes in this release:

   ```bash
   git log --oneline "$(gh release view --json tagName --jq .tagName)"..origin/main
   ```

   Before the first release, use `git log --oneline origin/main` instead.

4. Turn them into a list with one sentence per change, using the `change-summary` skill, and paste it into the Release after it is created. Write each item under "Needs attention", or write "None this time":
   - Host path changes, for example directories under `/var/lib/gh-self-runner`.
   - New required inventory values: which fields to add to `hosts.yml` and `host_vars`.
   - Whether values read by served repositories changed: scale set names, runner Pod environment variables, templates under `examples/consumer-workflows/`.
   - Which playbook to rerun when deploying (`bundle.yml`, `deploy_k3s.yml`, `deploy_observability.yml`, `deploy_runner.yml`, or all of them with `site.yml`).

---

## Create the tag

1. Dry-run the version first:

   ```bash
   gh workflow run release.yml --ref main -f version=vX.Y.Z -f dry_run=true
   sleep 5
   gh run list --workflow release.yml --limit 3
   ```

   Pick **the run you just started** from the list (check its creation time) and follow it with `gh run watch <run id>`. Taking the newest row blindly may follow the previous run. The job summary lists the commit the tag will point at, the previous release, and the commits included.

2. When it looks right, create it for real with the commit SHA from the dry run:

   ```bash
   gh workflow run release.yml --ref main -f version=vX.Y.Z -f expected_sha=<SHA from the dry run>
   ```

   If someone merged into `main` after the dry run, the HEAD of `main` no longer matches and the workflow fails, so the tag never lands on a commit nobody has looked at.

3. Approve the run. The `check` job runs first and writes the same summary as the dry run. The `publish` job, which creates the tag and the Release, then stops at **Waiting for review** because it uses the `release` environment, whose required reviewer is `libterty`. Open the run on the Actions page (`gh run view <run id> --web`), check the summary of `check`, then choose **Review deployments**, tick `release` and choose **Approve and deploy**. Choose **Reject** instead to stop: nothing is created.

   The dry run (`dry_run=true`) skips `publish`, so it never waits for approval. The tag goes on the SHA that `check` resolved, even if someone merges into `main` while the run waits; `publish` only warns about it. While a run waits for approval it holds the `release` concurrency group: a later dispatch, a dry run included, waits behind it, and GitHub keeps only the newest of those waiting dispatches.

   Note: the approval comes from the repository setting, not from the workflow. If the `release` environment is missing, GitHub creates it on first use with no protection rules and `publish` runs without approval. The environment needs `libterty` as required reviewer, "Prevent self-review" off (the maintainer both starts and approves the run), and deployments allowed only from the `main` branch. Check it with `gh api repos/libterty/GH-Self-Runner/environments/release`.

When it finishes, `gh release view vX.Y.Z` shows the tag, the commit it points at, and the generated release notes. Replace the notes with the list from step 4 of [Check before releasing](#check-before-releasing), using `gh release edit vX.Y.Z --notes-file <file>` or the web page.

The version format is `v<major>.<minor>.<patch>`, optionally with a prerelease suffix such as `-rc.1`. A version with a suffix is marked as a prerelease and does not replace Latest. A person decides the version; the workflow does not derive it from the commits.

To deploy this release, follow [`../operations/deploy.md`](../operations/deploy.md#redeploy-after-a-merge). Deploying is a separate action and needs its own approval.

---

## Fix a wrong version

The workflow refuses to overwrite an existing tag. To release the same version again:

1. Delete the Release and the tag:

   ```bash
   gh release delete vX.Y.Z --cleanup-tag --yes
   ```

2. Run [Create the tag](#create-the-tag) again.

**Anyone who already fetched the tag keeps it locally after you delete it.** Once a version has been out for more than a few minutes, releasing the next patch version is safer.

---

## Find the first release that contains a change

Feature branches are always squashed into `main`, so each change is exactly one commit on `main`. Find that commit, then list the tags that contain it:

```bash
git log --oneline origin/main -- <file path>
git tag --contains <commit> --sort=version:refname
```

The first tag listed is the first release with the change. To check the code itself rather than the commit, look at the file in each release:

```bash
for t in $(git tag --sort=version:refname); do
  printf '%s ' "${t}"; git show "${t}:<file path>" 2>/dev/null | grep -c '<keyword>'
done
```

The tag where the number goes from 0 to non-zero is the first release with that code. Always write `"${t}:<path>"` between the variable and the path: zsh reads the `:p` in `$t:p` as a modifier.

---

## Rules

| | Rule |
|---|---|
| Do not | Push to `main` directly |
| Do not | Use a branch name as the tag target; the workflow resolves it to a commit SHA first, so a merge between the dry run and the tag cannot move it |
| Do not | Release while the CI of the latest push to `main` is still running or red |
| Do | Get approval every time before you create a tag: it is visible to everyone. The `release` environment enforces it: `publish` does not start until a reviewer approves |
