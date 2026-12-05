#!/usr/bin/env bash
# Propose upstream changes without overwriting fork-owned HCI configuration.
set -euo pipefail

: "${SYNC_BASE_BRANCH:=main}"
: "${SYNC_DRY_RUN:=0}"
: "${GH_REPO:=iegorch86/zirconium-hci}"
upstream_url='https://github.com/zirconium-dev/zirconium.git'

git remote get-url upstream >/dev/null 2>&1 || git remote add upstream "$upstream_url"
git fetch origin "+refs/heads/${SYNC_BASE_BRANCH}:refs/remotes/origin/${SYNC_BASE_BRANCH}"
git fetch upstream '+refs/heads/main:refs/remotes/upstream/main'
base_ref="refs/remotes/origin/${SYNC_BASE_BRANCH}"
upstream_sha=$(git rev-parse refs/remotes/upstream/main)

last_synced=''
if marker=$(git show "${base_ref}:.github/upstream-sync.sha" 2>/dev/null); then
  if [[ "$marker" =~ ^[0-9a-fA-F]{40}$ ]] &&
      git cat-file -e "${marker}^{commit}" 2>/dev/null &&
      git merge-base --is-ancestor "$marker" "$upstream_sha"; then
    last_synced=$(git rev-parse "${marker}^{commit}")
  else
    echo 'Invalid or stale upstream marker; using common merge base.'
  fi
fi
if [ -z "$last_synced" ]; then
  last_synced=$(git merge-base "$base_ref" refs/remotes/upstream/main)
fi

# Do not read or touch the shared production sync branch during dry runs.
previous_branch_sha=''
patch_file=''
body_file=''
cleanup() {
  [ -z "$patch_file" ] || rm -f "$patch_file"
  [ -z "$body_file" ] || rm -f "$body_file"
}
trap cleanup EXIT
if [ "$SYNC_DRY_RUN" != 1 ]; then
  if [ "$SYNC_BASE_BRANCH" != main ]; then
    echo '::error::Publishing upstream sync is allowed only from main.' >&2
    exit 1
  fi
  previous_branch_sha=$(git ls-remote --heads origin refs/heads/upstream-sync | cut -f1)
fi

git switch --force-create upstream-sync "$base_ref"

if [ "$last_synced" != "$upstream_sha" ]; then
  patch_file=$(mktemp "${RUNNER_TEMP:-/tmp}/hci-upstream-patch.XXXXXX")

  # HCI owns CI, signing identity and custom configurations; upstream owns
  # other source files. Never copy upstream signing keys or CI automation.
  # Assets and zdots are advanced exclusively by the branch-tip updater below.
  git diff --binary --full-index --no-renames "$last_synced" "$upstream_sha" -- . \
    ':(top,literal,exclude)assets' \
    ':(top,literal,exclude)mkosi.extra/usr/share/zirconium/zdots' \
    ':(top,exclude)README.md' \
    ':(top,glob,exclude).github/**' \
    ':(top,exclude)renovate.json' \
    ':(top,exclude)cosign.pub' \
    ':(top,glob,exclude)build-scripts/hci-*' \
    ':(top,glob,exclude)**/hci-*.conf' \
    ':(top,glob,exclude)**/99-hci*.conf' \
    ':(top,exclude)mkosi.extra/usr/lib/systemd/system-preset/00-hci.preset' > "$patch_file"

  if [ -s "$patch_file" ]; then
    if git -c rerere.enabled=false apply --3way --index --whitespace=nowarn "$patch_file"; then
      :
    else
      apply_status=$?
      # Resolve only allowlisted mkosi Packages= or DNF exclude= list
      # conflicts whose surrounding configuration is identical. Without
      # --reject, Git writes the complete index or leaves it untouched on
      # an application error. The helper requires actual unmerged entries.
      if [ "$apply_status" -ne 1 ] || ! python3 build-scripts/hci-merge-packages.py; then
        echo '::error::Upstream contains a genuine HCI conflict. No push or PR was performed.' >&2
        exit 1
      fi
    fi
  fi
fi

# Preserve existing submodule update policy, matching configured branches.
for path in assets mkosi.extra/usr/share/zirconium/zdots; do
  url=$(git config -f .gitmodules --get "submodule.$path.url")
  branch=$(git config -f .gitmodules --get "submodule.$path.branch" || :)
  ref=HEAD
  if [ -n "$branch" ]; then
    ref="refs/heads/$branch"
  fi
  remote_ref=$(git ls-remote --exit-code "$url" "$ref")
  read -r sha resolved_ref <<< "$remote_ref"
  if [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]] || [ "$resolved_ref" != "$ref" ]; then
    echo "::error::Could not resolve submodule $path at $ref." >&2
    exit 1
  fi
  entry=$(git ls-files --stage -- "$path")
  read -r mode old_sha stage entry_path <<< "$entry"
  if [ "$mode" != 160000 ] || [ "$stage" != 0 ]; then
    echo "::error::Expected an existing, unconflicted gitlink at $path." >&2
    exit 1
  fi
  if [ "$old_sha" != "$sha" ]; then
    git update-index --cacheinfo 160000 "$sha" "$path"
  fi
done

if [ -n "$(git ls-files -u)" ]; then
  echo '::error::Unresolved Git conflicts remain; stopping.' >&2
  exit 1
fi
# Lonicera is an upstream-pinned live-ISO submodule, not a floating
# assets/zdots dependency. Verify its exact staged commit over HTTPS
# when introduced/changed, and on every read-only dry run.
if git ls-files --error-unmatch -- lonicera >/dev/null 2>&1; then
  read -r mode pinned stage entry_path <<< "$(git ls-files --stage -- lonicera)"
  if [ "$mode" != 160000 ] || [ "$stage" != 0 ] || [ "$entry_path" != lonicera ]; then
    echo '::error::Expected an unconflicted Lonicera gitlink.' >&2
    exit 1
  fi
  if [ "$SYNC_DRY_RUN" = 1 ] || ! git diff --cached --quiet -- .gitmodules lonicera; then
    git -c url.https://github.com/.insteadOf=git@github.com: submodule update --init --checkout -- lonicera
    test "$(git -C lonicera rev-parse HEAD)" = "$pinned"
    echo "Verified upstream-pinned Lonicera commit: $pinned"
  fi
fi

if [ "$last_synced" != "$upstream_sha" ]; then
  mkdir -p .github
  printf '%s\n' "$upstream_sha" > .github/upstream-sync.sha
  git add -- .github/upstream-sync.sha
fi

# Upstream's Anaconda template intentionally arrives with a blank EOF
# line. Preserve its exact bytes and relax only that whitespace rule for
# this path; all other files retain the normal checks.
iso_template='mkosi.profiles/liveiso-bootc-ostree/mkosi.extra/usr/share/anaconda/interactive-defaults.ks.tmpl'
git -c core.whitespace=-blank-at-eol diff --cached --check -- . ":(top,exclude)$iso_template"
git -c core.whitespace=-blank-at-eol,-blank-at-eof diff --cached --check -- "$iso_template"
git diff --cached --stat
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  {
    echo '## Zirconium HCI upstream synchronization'
    echo "- Source: zirconium-dev/zirconium"
    echo "- Accepted upstream: $last_synced"
    echo "- Proposed upstream: $upstream_sha"
    echo "- Base branch: $SYNC_BASE_BRANCH"
    echo "- Dry run: $SYNC_DRY_RUN"
    echo '### Staged changes'
    echo '```'
    git diff --cached --stat
    echo '```'
  } >> "$GITHUB_STEP_SUMMARY"
fi
if git diff --cached --quiet; then
  echo 'No upstream or submodule changes.'
  exit 0
fi
if [ "$SYNC_DRY_RUN" = 1 ]; then
  echo 'DRY RUN SUCCESS: clean staged upstream sync; no commit, push or PR.'
  exit 0
fi

git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
git commit -m 'chore: sync Zirconium upstream and submodules'
git push --force-with-lease="refs/heads/upstream-sync:$previous_branch_sha" \
  origin refs/heads/upstream-sync:refs/heads/upstream-sync

body_file=$(mktemp "${RUNNER_TEMP:-/tmp}/hci-upstream-body.XXXXXX")
cat > "$body_file" <<EOF
Source: zirconium-dev/zirconium:main
Previous accepted upstream SHA: $last_synced
Proposed upstream SHA: $upstream_sha

HCI-owned and excluded: .github/, README.md, renovate.json,
cosign.pub (fork signing identity), build-scripts/hci-*, local mkosi
configuration snippets, and 00-hci.preset (HCI service enablement).
See docs/HCI-UPSTREAM-SYNC.md.

Allowlisted mkosi Packages= and DNF exclude= list conflicts may be combined
with local additions/removals preserved. Other conflicts stop for review.
Assets/zdots follow their configured branches; Lonicera stays upstream-pinned.

This PR is NOT auto-merged. Merging into main triggers the HCI image build.
EOF
existing_pr=$(gh pr list --state open --base main --head upstream-sync \
  --json number --jq '.[0].number // empty')
if [ -n "$existing_pr" ]; then
  gh pr edit "$existing_pr" --body-file "$body_file"
else
  gh pr create --base main --head upstream-sync \
    --title 'chore: sync Zirconium upstream' --body-file "$body_file"
fi
