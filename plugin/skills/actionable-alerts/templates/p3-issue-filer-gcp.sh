#!/usr/bin/env bash
# P3 issue filer for Google Cloud (sanitized example, copy it into your project and adapt it).
#
# What it does: pulls a batch of messages from a Pub/Sub subscription and files GitHub issues
# for P3 alerts. One issue per policy, a comment on every repeat, a comment when the incident
# closes. Closing is a human step, never the filer's: a root cause record must be linked first.
#
# Environment (no ids live in this file):
#   P3_REPO              owner/repo that receives the issues (example: example-org/example-project)
#   P3_SUBSCRIPTION      Pub/Sub subscription name or full path the filer pulls from
#   P3_FILER_LOGIN       GitHub login the filer's token opens issues as; only issues opened by
#                        this login are ever selected (check it with a first run of the issue list)
#   ALERT_SCOPE_SUFFIX   scope text used in titles and in the family marker (example: prod)
#   P3_LABEL             label every filer issue carries (default: alert-p3)
#   MAX_ISSUES           new issues per run; the rest stay unacked and one summary issue is filed (default: 5)
#   PULL_LIMIT           messages pulled per run (default: 50)
#   BODY_MAX             characters of untrusted text kept in one body (default: 3000)
#   GH_TOKEN             the workflow token (issues: write); the gcloud project comes from the
#                        gcloud configuration (CLOUDSDK_CORE_PROJECT)
#
# Messages understood: Cloud Monitoring notification payloads (version 1.2: incident.policy_name,
# incident.state, incident.policy_user_labels.family and .priority) and billing budget payloads
# (budgetDisplayName, costIntervalStart, alertThresholdExceeded or forecastThresholdExceeded).
# Anything else goes to one "could not read" issue per day, with a count and no payload text.
#
# Deployment rules (IAM and CI), review them with your Security Engineer:
#   Topic publisher: only the Cloud Monitoring notification service agent
#     (service-<project-number>@gcp-sa-monitoring-notification, role roles/pubsub.publisher) and
#     the billing budget publisher may publish to the topic. Never grant allUsers or
#     allAuthenticatedUsers.
#   Subscriber: only the filer service account holds roles/pubsub.subscriber, on the
#     subscription, not on the project.
#   Workload identity federation: CI signs in to Google Cloud through a workload identity pool
#     provider, never a key file. The provider has an attribute condition that pins
#     assertion.repository to your repo, and only the filer service account trusts it
#     (roles/iam.workloadIdentityUser).
#   Workflow: triggers are schedule and workflow_dispatch only, never pull_request or
#     pull_request_target; permissions are issues: write and contents: read; a concurrency
#     group stops two runs racing. See p3-issue-filer.workflow.yml.
# Residual risk: whoever can publish to the topic can add comments or open issues, up to
# MAX_ISSUES per run. The filer cannot close an issue, so a forged message cannot hide a real one.
#
# Rules this script keeps: payload text goes only through files, never onto a command line;
# an existing issue is selected only when it has the label, was opened by P3_FILER_LOGIN and
# shows its marker exactly on the right line of its body; a message is acked only after the
# GitHub call for it succeeded.
#
# Needs: bash, jq 1.6 or newer, gh, gcloud, sha256sum or shasum.
# shortcut: the open-issue lookup reads at most 200 issues, raise it if you keep more P3 issues open.

set -euo pipefail

: "${P3_REPO:?set P3_REPO to owner/repo}"
: "${P3_SUBSCRIPTION:?set P3_SUBSCRIPTION}"
: "${P3_FILER_LOGIN:?set P3_FILER_LOGIN}"
: "${ALERT_SCOPE_SUFFIX:?set ALERT_SCOPE_SUFFIX}"
P3_LABEL="${P3_LABEL:-alert-p3}"
MAX_ISSUES="${MAX_ISSUES:-5}"
PULL_LIMIT="${PULL_LIMIT:-50}"
BODY_MAX="${BODY_MAX:-3000}"
TODAY="${P3_TODAY:-$(date -u +%F)}"

die() { echo "p3-issue-filer: $*" >&2; exit 2; }

login_re='^[A-Za-z0-9/_.-]+(\[bot\])?$'
[[ $P3_REPO =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "P3_REPO must look like owner/repo"
[[ $P3_SUBSCRIPTION =~ ^[A-Za-z0-9._~%+/-]{3,255}$ ]] || die "P3_SUBSCRIPTION has characters outside the allowed set"
[[ $P3_FILER_LOGIN =~ $login_re ]] || die "P3_FILER_LOGIN has characters outside the allowed set"
[[ $ALERT_SCOPE_SUFFIX =~ ^[a-z0-9-]{1,20}$ ]] || die "ALERT_SCOPE_SUFFIX must be 1 to 20 of a-z, 0-9, dash"
[[ $P3_LABEL =~ ^[A-Za-z0-9._-]{1,50}$ ]] || die "P3_LABEL has characters outside the allowed set"
[[ $MAX_ISSUES =~ ^[0-9]{1,4}$ && $PULL_LIMIT =~ ^[0-9]{1,4}$ && $BODY_MAX =~ ^[0-9]{1,6}$ ]] || die "MAX_ISSUES, PULL_LIMIT and BODY_MAX must be whole numbers"
[[ $TODAY =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || die "P3_TODAY must be YYYY-MM-DD"

if command -v sha256sum >/dev/null 2>&1; then SHA=(sha256sum); else SHA=(shasum -a 256); fi

work=$(mktemp -d "${TMPDIR:-/tmp}/p3-issue-filer.XXXXXX")
trap 'rm -rf "$work"' EXIT

# --- jq programs: they read payload files and print text, no payload is ever passed as an argument

read -r -d '' JQ_LIB <<'JQ' || true
def keep: . == 10 or (. >= 32 and . != 127 and (. < 128 or . > 159)
  and ((. >= 8203 and . <= 8207) | not) and ((. >= 8234 and . <= 8238) | not) and ((. >= 8294 and . <= 8297) | not));
def ctrl: explode | map(select(keep)) | implode;
def nocomments: if test("<!--|-->") then gsub("<!--|-->"; "") | nocomments else . end;
def neutral: gsub("@"; "@​") | gsub("#"; "#​");
def field($v): ($v // "" | if type == "string" or type == "number" then tostring else "" end | ctrl | nocomments);
def fence($t): ([$t | match("`+"; "g") | .length] | max // 0) as $run | ([$run + 1, 3] | max) as $n | ("`" * $n);
def block($t): ($t | .[0:$max] | neutral) as $n | fence($n) as $f | $f + "\n" + $n + "\n" + $f;
def token($v; $re): ($v | type == "string" and test($re));
JQ

read -r -d '' JQ_META <<'JQ' || true
if (.incident | type) == "object" then
  .incident as $i | ($i.policy_user_labels // {}) as $l |
  if ($i.policy_name | type == "string" and length > 0) and ($i.state | IN("open", "closed"))
     and token($l.family; "^[a-z0-9][a-z0-9-]{0,39}\\z") and token($l.priority; "^p[123]\\z")
  then ["incident", $l.priority, $i.state, $l.family, "-", "-"] | @tsv
  else error("shape") end
elif (.budgetDisplayName | type == "string") and token(.costIntervalStart; "^[0-9]{4}-[0-9]{2}-")
     and (((.alertThresholdExceeded | type) == "number") or ((.forecastThresholdExceeded | type) == "number"))
then ["budget", "p3", "open", "budget", .costIntervalStart[0:7],
      (if (.alertThresholdExceeded | type) == "number" then (.alertThresholdExceeded * 100 | round | tostring) else "forecast" end)] | @tsv
else error("shape") end
JQ

read -r -d '' JQ_TAIL <<'JQ' || true
(if (.incident | type) == "object" then
   .incident as $i
   | ["policy: " + field($i.policy_name), "condition: " + field($i.condition_name),
      "resource: " + field($i.resource_display_name), "summary: " + field($i.summary)] | join("\n")
 else
   ["budget: " + field(.budgetDisplayName), "cost: " + field(.costAmount),
    "budget amount: " + field(.budgetAmount), "currency: " + field(.currencyCode)] | join("\n")
 end) as $details
| ((.incident.url? // "") | if type == "string" and test("^https://console\\.cloud\\.google\\.com/[A-Za-z0-9._~:/?#&=%+,-]*\\z") then . else "" end) as $url
| [$header, (if $url != "" then "Incident link: " + $url else empty end),
   "Details from the alert payload (untrusted text):", block($details)] | join("\n")
JQ

# --- helpers

hash16() { "${SHA[@]}" | cut -c1-16; }
key_marker() { printf '<!-- alert-key: %s -->\n' "$1"; }
family_marker() { printf '<!-- alert-family: %s/%s -->\n' "$ALERT_SCOPE_SUFFIX" "$1"; }

ensure_label() {
  gh label list --repo "$P3_REPO" --search "$P3_LABEL" --json name > "$work/labels.json"
  jq -e --arg l "$P3_LABEL" 'any(.[]; .name == $l)' "$work/labels.json" >/dev/null ||
    gh label create "$P3_LABEL" --repo "$P3_REPO" --color BFD4F2 --description "P3 alerts filed by the filer" >/dev/null
}

list_issues() {
  gh issue list --repo "$P3_REPO" --label "$P3_LABEL" --state open --limit 200 \
    --json number,body,author,labels > "$work/issues.json"
}

# $1 = body line index (0 key marker, 1 family marker), $2 = the exact marker line.
# Prints the lowest issue number that has the label, the filer's author and the marker on that line.
find_issue() {
  jq -r --arg login "$P3_FILER_LOGIN" --arg label "$P3_LABEL" --argjson at "$1" --arg marker "$2" '
    [.[] | select(.author.login == $login)
         | select(any(.labels[]?; .name == $label))
         | select((((.body // "") | split("\n") | map(rtrimstr("\r")))[$at]) == $marker)
         | .number] | min // empty' "$work/issues.json"
}

render_tail() { # $1 = fixed header text
  # Stopping here is safe: nothing was acked for this message, so the next run tries it again.
  jq -r --arg header "$1" --argjson max "$BODY_MAX" "$JQ_LIB $JQ_TAIL" "$work/data.json" > "$work/tail.md" ||
    { echo "p3-issue-filer: could not render a message" >&2; exit 1; }
}

add_comment() { gh issue comment "$1" --repo "$P3_REPO" --body-file "$2" >/dev/null; }

created=0
overflow=0
failures=0

# $1 = title, $2 = key hash, $3 = family. The body file is markers on lines 1 and 2, then the tail.
create_issue() {
  if (( created >= MAX_ISSUES )); then overflow=$((overflow + 1)); return 2; fi
  { key_marker "$2"; family_marker "$3"; cat "$work/tail.md"; } > "$work/body.md"
  gh issue create --repo "$P3_REPO" --label "$P3_LABEL" --title "$1" --body-file "$work/body.md" >/dev/null || return 1
  created=$((created + 1))
  list_issues || echo "p3-issue-filer: could not refresh the issue list" >&2
}

# One issue per policy: comment when it exists, else create (unless create is false).
comment_or_create() { # $1 key hash, $2 family, $3 title, $4 header when new, $5 header when it repeats
  local num
  num=$(find_issue 0 "$(key_marker "$1")") || return 1
  if [[ -n $num ]]; then
    render_tail "$5"
    add_comment "$num" "$work/tail.md" || return 1
  else
    render_tail "$4"
    create_issue "$3" "$1" "$2"
  fi
}

handle_incident() {
  local key num
  if [[ $prio != p3 ]]; then
    [[ $state == open ]] || return 0
    printf '%s\n' "$family" >> "$work/higher.families"
    num=$(find_issue 1 "$(family_marker "$family")") || return 1
    [[ -n $num ]] || return 0
    render_tail "A $prio incident opened for this family. This issue stays open until its root cause record is linked."
    add_comment "$num" "$work/tail.md" || return 1
    return 0
  fi
  key=$(jq -j '.incident.policy_name' "$work/data.json" | hash16)
  num=$(find_issue 0 "$(key_marker "$key")") || return 1
  if [[ -n $num ]]; then
    if [[ $state == open ]]; then render_tail "The alert fired again."; else render_tail "The incident closed in the cloud console. This issue stays open until its root cause record is linked."; fi
    add_comment "$num" "$work/tail.md" || return 1
    return 0
  fi
  [[ $state == open ]] || return 0
  # A higher-level incident of the family is already in this batch: it carries the signal.
  if [[ -f $work/higher.families ]] && grep -Fxq -- "$family" "$work/higher.families"; then return 0; fi
  render_tail "A P3 alert opened for family $family."
  create_issue "[P3] $family alert ($ALERT_SCOPE_SUFFIX)" "$key" "$family"
}

handle_budget() {
  local key
  [[ $pct == forecast ]] || (( pct >= 80 )) || return 0
  key=$(printf 'budget:%s' "$month" | hash16)
  if [[ $pct == forecast ]]; then budget_note="The forecast crossed a budget threshold."; else budget_note="The budget reached $pct percent."; fi
  comment_or_create "$key" budget "[P3] budget $month ($ALERT_SCOPE_SUFFIX)" "$budget_note" "$budget_note"
}

# Returns 0 to ack the message, 1 when the GitHub call failed, 2 to leave it unacked on purpose.
process_message() {
  local meta kind
  jq -c --argjson i "$1" '.[$i]' "$work/pull.json" > "$work/msg.json"
  ackid=$(jq -r '.ackId | strings' "$work/msg.json" 2>/dev/null) || ackid=""
  if [[ ! $ackid =~ ^[A-Za-z0-9_=+/:.-]{1,255}$ ]]; then echo "p3-issue-filer: message $1 has no usable ack id" >&2; return 2; fi
  jq -r '.message.data | strings | @base64d' "$work/msg.json" > "$work/data.json" 2>/dev/null || : > "$work/data.json"
  meta=$(jq -r "$JQ_LIB $JQ_META" "$work/data.json" 2>/dev/null) || meta=""
  if [[ -z $meta ]]; then
    printf '%s\n' "$ackid" >> "$work/garbage.ids"
    return 2
  fi
  IFS=$'\t' read -r kind prio state family month pct <<< "$meta"
  case $kind in
    incident) handle_incident ;;
    budget) handle_budget ;;
  esac
}

ack() { gcloud pubsub subscriptions ack "$P3_SUBSCRIPTION" --ack-ids="$1" >/dev/null; }

# A notice issue (could not read, cap summary): one per day, a comment when it exists. Never capped.
file_notice() { # $1 key source, $2 title, $3 text
  local key num
  key=$(printf '%s' "$1" | hash16)
  printf '%s\n' "$3" > "$work/notice.md"
  num=$(find_issue 0 "$(key_marker "$key")") || return 1
  if [[ -n $num ]]; then
    add_comment "$num" "$work/notice.md"
  else
    { key_marker "$key"; family_marker filer; cat "$work/notice.md"; } > "$work/notice-new.md"
    gh issue create --repo "$P3_REPO" --label "$P3_LABEL" --title "$2" --body-file "$work/notice-new.md" >/dev/null || return 1
    list_issues || echo "p3-issue-filer: could not refresh the issue list" >&2
  fi
}

# --- main

gcloud pubsub subscriptions pull "$P3_SUBSCRIPTION" --limit="$PULL_LIMIT" --format=json > "$work/pull.json"
count=$(jq 'if type == "array" then length else error("not an array") end' "$work/pull.json") || die "pull output is not a JSON array"
(( count > 0 )) || exit 0

ensure_label
list_issues
: > "$work/garbage.ids"
for ((n = 0; n < count; n++)); do
  rc=0
  process_message "$n" || rc=$?
  case $rc in
    0) ack "$ackid" || failures=$((failures + 1)) ;;
    1) failures=$((failures + 1)) ;;
  esac
done

garbage=$(grep -c . "$work/garbage.ids" || true)
if (( garbage > 0 )); then
  if file_notice "could-not-read:$TODAY" "[P3] filer could not read messages ($TODAY)" \
      "The filer dropped $garbage message(s) it could not read (not JSON, or not an incident or budget message). Check who publishes to the topic."; then
    while read -r id; do ack "$id" || failures=$((failures + 1)); done < "$work/garbage.ids"
  else
    failures=$((failures + 1))
  fi
fi

if (( overflow > 0 )); then
  file_notice "cap-summary:$TODAY" "[P3] filer hit its cap ($TODAY)" \
    "The filer reached MAX_ISSUES=$MAX_ISSUES. $overflow message(s) stay unacked and are tried again on the next run." || failures=$((failures + 1))
fi

echo "p3-issue-filer: messages=$count created=$created held=$overflow unreadable=$garbage failures=$failures"
(( failures == 0 ))
