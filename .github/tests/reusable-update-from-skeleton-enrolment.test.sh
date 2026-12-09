#!/usr/bin/env bash
# Tests the "Read Repository Properties" run block of reusable-update-from-skeleton.yml,
# as written in the workflow, against a stub `curl`, and the wiring that keeps the
# update job from running for an enrolled repository or after a failed read.
# Needs yq (mikefarah, v4) and jq.
#
#   .github/tests/reusable-update-from-skeleton-enrolment.test.sh [<workflow file>]
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
workflow="${1:-${here}/../workflows/reusable-update-from-skeleton.yml}"

tmp="$(mktemp -d "${TMPDIR:-/tmp}/enrolment-test.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT

yq '.jobs.check-enrolment.steps[] | select(.id == "properties") | .run' "$workflow" > "${tmp}/properties.sh"
if [[ ! -s "${tmp}/properties.sh" ]] || [[ "$(cat "${tmp}/properties.sh")" == "null" ]]; then
  echo "FAIL: could not extract the properties run block from ${workflow}"
  exit 1
fi

mkdir "${tmp}/bin"
# Prints CURL_STUB_BODY, or fails the way `curl --fail` does for an HTTP error.
cat > "${tmp}/bin/curl" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$CURL_STUB_CALLS"
authorised=false
for arg in "$@"; do [[ "$arg" == "Authorization: Bearer token-for-tests" ]] && authorised=true; done
if ! $authorised; then echo "curl: (22) The requested URL returned error: 401" >&2; exit 22; fi
if [[ -n "${CURL_STUB_STATUS:-}" ]]; then
  for arg in "$@"; do
    if [[ "$arg" == "--fail" ]]; then
      echo "curl: (22) The requested URL returned error: ${CURL_STUB_STATUS}" >&2
      exit 22
    fi
  done
fi
printf '%s' "$CURL_STUB_BODY"
STUB
chmod +x "${tmp}/bin/curl"

jq_dir="$(dirname "$(command -v jq)")"
failures=0
fail() { echo "FAIL: $1"; failures=$((failures + 1)); }

# run <body> [status]: runs the block; sets rc, out (GITHUB_OUTPUT), summary, calls.
run() {
  : > "${tmp}/output"; : > "${tmp}/summary"; : > "${tmp}/calls"
  set +e
  env -i PATH="${tmp}/bin:${jq_dir}:/usr/bin:/bin" HOME="$tmp" \
    GITHUB_OUTPUT="${tmp}/output" GITHUB_STEP_SUMMARY="${tmp}/summary" \
    GITHUB_TOKEN=token-for-tests API_URL=https://api.github.com REPOSITORY=launchbynttdata/tf-example \
    CURL_STUB_BODY="$1" CURL_STUB_STATUS="${2:-}" CURL_STUB_CALLS="${tmp}/calls" \
    "$BASH" -e "${tmp}/properties.sh" > "${tmp}/log" 2>&1
  rc=$?
  set -e
  out="$(cat "${tmp}/output")"
  summary="$(cat "${tmp}/summary")"
  calls="$(cat "${tmp}/calls")"
}

props() { # props <pr-review-policy value as JSON, or none> [extra entry as JSON]
  jq -cn --arg policy "$1" --arg extra "${2:-}" '
    [{property_name: "prerelease", value: "false"}]
    + (if $policy == "none" then [] else [{property_name: "pr-review-policy", value: ($policy | fromjson)}] end)
    + (if $extra == "" then [] else [$extra | fromjson] end)'
}

# Not enrolled: the update job runs, with the properties passed on.
run "$(props '"codeowner-review"')"
[[ $rc -eq 0 ]] || fail "codeowner-review: exit $rc ($(cat "${tmp}/log"))"
grep -qx "enrolled=false" <<< "$out" || fail "codeowner-review: enrolled isn't false: ${out}"
grep -q '^properties=\[.*"prerelease".*\]$' <<< "$out" || fail "codeowner-review: properties not passed on: ${out}"
[[ $(grep -c '^properties=' <<< "$out") -eq 1 ]] || fail "codeowner-review: properties isn't one line"
[[ -z "$summary" ]] || fail "codeowner-review: wrote a summary"
grep -q -- "--fail" <<< "$calls" || fail "curl called without --fail: ${calls}"
grep -q "https://api.github.com/repos/launchbynttdata/tf-example/properties/values" <<< "$calls" \
  || fail "wrong properties URL: ${calls}"

for policy in standard-review codeowner-review-automerge-later Codeowner-Review-Automerge ""; do
  run "$(props "\"${policy}\"")"
  [[ $rc -eq 0 ]] && grep -qx "enrolled=false" <<< "$out" || fail "'${policy}': should count as not enrolled (rc ${rc}, ${out})"
  [[ $(grep -c '^properties=\[' <<< "$out") -eq 1 ]] || fail "'${policy}': properties not passed on as one line"
  [[ -z "$summary" ]] || fail "'${policy}': wrote a summary"
done

# A pretty-printed body still reaches GITHUB_OUTPUT as one line.
run "$(props '"codeowner-review"' | jq .)"
[[ $rc -eq 0 ]] || fail "pretty body: exit $rc"
[[ $(wc -l < "${tmp}/output") -eq 2 ]] || fail "pretty body: GITHUB_OUTPUT has $(wc -l < "${tmp}/output") lines, not 2"
grep -q '^properties=\[{"property_name":"prerelease"' <<< "$out" || fail "pretty body: properties not compacted: ${out}"

# Enrolled: skipped, and the summary says why.
run "$(props '"codeowner-review-automerge"')"
[[ $rc -eq 0 ]] || fail "automerge: exit $rc ($(cat "${tmp}/log"))"
grep -qx "enrolled=true" <<< "$out" || fail "automerge: enrolled isn't true: ${out}"
grep -q "central job" <<< "$summary" || fail "automerge: no summary"
grep -q 'pr-review-policy: "codeowner-review-automerge"' "${tmp}/log" || fail "automerge: policy not logged JSON-encoded"

# Only the exact value enrolls: a trailing newline, or a newline and a workflow command, doesn't.
for value in '"codeowner-review-automerge\n"' '"codeowner-review-automerge\n::warning::x"' '" codeowner-review-automerge"'; do
  run "$(props "$value")"
  [[ $rc -eq 0 ]] && grep -qx "enrolled=false" <<< "$out" || fail "${value}: should count as not enrolled (rc ${rc}, ${out})"
  grep -q '^::warning::' "${tmp}/log" && fail "${value}: logged a workflow command"
done

# A failed or unusable read fails the run, so the update job never starts.
run "$(props '"codeowner-review"')" 503
[[ $rc -ne 0 ]] || fail "HTTP 503 didn't fail the run"
grep -q "^enrolled=" <<< "$out" && fail "HTTP 503 still wrote enrolled"
run "$(props '"codeowner-review"')" 404
[[ $rc -ne 0 ]] || fail "HTTP 404 didn't fail the run"
grep -q "^enrolled=" <<< "$out" && fail "HTTP 404 still wrote enrolled"
for body in '<html>bad gateway</html>' '' '{"message":"Not Found"}' "$(props none)" "$(props null)" "$(props '["a"]')" \
            '{"wrapped":{"property_name":"pr-review-policy","value":"codeowner-review-automerge"}}' \
            '[{"property_name":"pr-review-policy","value":"codeowner-review-automerge"},"stray"]' \
            '[{"value":"codeowner-review-automerge"}]' '"codeowner-review-automerge"' \
            '[null,{"property_name":"pr-review-policy","value":"codeowner-review"}]' \
            '[["x"],{"property_name":"pr-review-policy","value":"codeowner-review"}]' \
            "$(props '"codeowner-review"' '{"property_name":"pr-review-policy","value":"codeowner-review-automerge"}')"; do
  run "$body"
  [[ $rc -ne 0 ]] || fail "body ${body:0:60} didn't fail the run"
  grep -q "^enrolled=" <<< "$out" && fail "body ${body:0:60} still wrote enrolled"
done

# Wiring: the update job needs the check and runs only when it says "false".
needs="$(yq '.jobs.update-from-skeleton.needs' "$workflow")"
condition="$(yq '.jobs.update-from-skeleton.if' "$workflow")"
[[ "$needs" == "check-enrolment" ]] || fail "update job needs: ${needs}"
[[ "$condition" == "needs.check-enrolment.outputs.enrolled == 'false'" ]] || fail "update job if: ${condition}"
[[ "$(yq '.jobs.check-enrolment.outputs.enrolled' "$workflow")" == '${{ steps.properties.outputs.enrolled }}' ]] \
  || fail "check job doesn't output enrolled"
[[ "$(yq '.jobs.check-enrolment.outputs.properties' "$workflow")" == '${{ steps.properties.outputs.properties }}' ]] \
  || fail "check job doesn't output properties"
[[ "$(yq '.jobs.check-enrolment.permissions | to_entries | map(.key + "=" + .value) | join(",")' "$workflow")" == "contents=read" ]] \
  || fail "check job permissions aren't contents: read only"
grep -q "secrets\." <<< "$(yq '.jobs.check-enrolment' "$workflow")" && fail "check job uses a secret"
# continue-on-error would turn a failed read back into a silent skip.
[[ "$(yq '[.jobs.check-enrolment.continue-on-error, (.jobs.check-enrolment.steps[] | .continue-on-error)] | map(select(. != null)) | length' "$workflow")" == "0" ]] \
  || fail "the check sets continue-on-error"
[[ "$(yq '.jobs.check-enrolment.steps[] | select(.id == "properties") | .env | to_entries | map(.key + "=" + .value) | join(",")' "$workflow")" \
   == 'GITHUB_TOKEN=${{ github.token }},API_URL=${{ github.api_url }},REPOSITORY=${{ github.repository }}' ]] \
  || fail "the properties step's env isn't the workflow's own token, API URL and repository"
# Every property read in the update job comes from the check, not a second, unchecked read.
[[ "$(yq '[.jobs.update-from-skeleton.steps[] | select(.uses != null and (.uses | test("get-custom-properties")))] | length' "$workflow")" == "0" ]] \
  || fail "update job still reads properties itself"
while read -r value; do
  [[ "$value" == '${{ needs.check-enrolment.outputs.properties }}' ]] || fail "CUSTOM_PROPERTIES comes from ${value}"
done < <(yq '.jobs.update-from-skeleton.steps[] | select(.env.CUSTOM_PROPERTIES != null) | .env.CUSTOM_PROPERTIES' "$workflow")
[[ "$(yq '[.jobs.update-from-skeleton.steps[] | select(.env.CUSTOM_PROPERTIES != null)] | length' "$workflow")" == "2" ]] \
  || fail "expected two steps reading CUSTOM_PROPERTIES"

if [[ $failures -gt 0 ]]; then
  echo "${failures} failure(s)"
  exit 1
fi
echo "all enrolment checks passed"
