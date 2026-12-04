#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"

# One controller checkout owns the lock and the durable request record.
evidence="$PWD/lifecycle-evidence"
export AWS_RETRY_MODE=standard AWS_MAX_ATTEMPTS=3

aws_json() {
  aws --region eu-west-2 --no-cli-pager --output json \
    --cli-connect-timeout 5 --cli-read-timeout 15 "$@"
}

microvm() {
  aws_json lambda-microvms "$@"
}

lock_controller() {
  mkdir -p "$evidence"
  mkdir "$evidence/lock" || { echo "Controller lock is held. Check for an interrupted operation before recovery." >&2; exit 1; }
  trap 'rmdir "$evidence/lock"' EXIT
}

active_vms() {
  microvm list-microvms --image-identifier "$1" |
    jq -ce 'if (.items | type) == "array" then [.items[] | select(.state != "TERMINATED")] else error("missing VM inventory") end'
}

digest() {
  python3 -c 'import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$1"
}

require_approval() {
  local hash
  hash=$(digest "$2") || return 1
  jq -e --arg stage "$1" --arg hash "$hash" '
    .stage == $stage and .sha256 == $hash and
    (.approvedBy | type == "string" and length > 0)
  ' "$3" >/dev/null || { echo "Missing or mismatched approval for $1." >&2; return 1; }
}

launch_review() {
  local outputs committed request_json
  request_json=$1
  outputs=$(terraform output -json) || return 1
  committed=$(jq -cS . "$evidence/provisioned.json") || return 1
  [[ $(jq -cS . <<< "$outputs") == "$committed" ]] || return 1
  jq -enS --argjson request "$request_json" --argjson tf "$outputs" \
    --slurpfile trail "$evidence/trail-selectors.json" \
    --slurpfile status "$evidence/trail-status.json" \
    --slurpfile package "$evidence/package-head.json" --slurpfile image "$evidence/image-version.json" '
    $trail[0] as $t | $status[0] as $s | $package[0] as $p | $image[0] as $i |
    ($request.imageIdentifier | split(":")[4]) as $account |
    [
      {Field:"eventCategory", Equals:["Data"]},
      {Field:"resources.type", Equals:["AWS::Lambda::MicrovmImage"]},
      {Field:"resources.ARN", Equals:[$request.imageIdentifier]},
      {Field:"eventName", Equals:["RunMicrovm","TerminateMicrovm"]}
    ] as $required |
    select(
      $i.imageArn == $request.imageIdentifier and $i.imageVersion == $request.imageVersion and
      $i.state == "SUCCESSFUL" and $i.status == "ACTIVE" and
      $i.baseImageArn == "arn:aws:lambda:eu-west-2:aws:microvm-image:al2023-1" and
      $i.baseImageVersion == "4" and [$i.cpuConfigurations[].architecture] == ["ARM_64"] and
      $i.codeArtifact.uri == $tf.package_s3_uri.value and
      $tf.image_arn.value == $request.imageIdentifier and
      $tf.image_version.value == $request.imageVersion and
      ($request.egressNetworkConnectors[0] | sub(":[0-9]+$"; "")) == $tf.launch_connector_arn.value and
      ($t.TrailARN | type == "string" and startswith("arn:aws:cloudtrail:") and (split(":")[4] == $account)) and
      $s.IsLogging == true and ($s.LatestDeliveryError // "") == "" and
      any($t.AdvancedEventSelectors[]?;
        [.FieldSelectors[] | if .Field == "eventName" then .Equals |= sort else . end] |
        sort_by(.Field) == ($required | sort_by(.Field))) and
      ($p.VersionId | type == "string" and length > 0) and $p.VersionId == $tf.package_s3_version_id.value and
      ($p.ChecksumSHA256 | type == "string" and length > 0) and $p.ChecksumSHA256 == $tf.package_s3_checksum_sha256.value
    ) |
    {request:$request, release:$tf, trail:$t, trailStatus:$s, package:$p, image:$i}
  '
}

case "${1:-}" in
  provision-plan)
    [[ $# == 2 ]] || exit 2
    lock_controller
    [[ ! -e $evidence/provision-attempted ]] || exit 1
    terraform plan -var-file="$2" -out="$evidence/provision.tfplan"
    ;;
  provision-apply)
    [[ $# == 2 ]] || exit 2
    lock_controller
    [[ ! -e $evidence/provision-attempted ]] || exit 1
    require_approval provision "$evidence/provision.tfplan" "$2" || exit 1
    touch "$evidence/provision-attempted"
    terraform apply "$evidence/provision.tfplan"
    terraform output -json > "$evidence/provisioned.json.tmp"
    mv "$evidence/provisioned.json.tmp" "$evidence/provisioned.json"
    ;;
  run|render|launch-plan)
    if [[ $1 == run ]]; then [[ $# == 5 ]] || exit 2; else [[ $# == 4 ]] || exit 2; fi
    [[ $# -ge 4 ]] || { echo "Usage: $0 $1 IMAGE_ARN IMAGE_VERSION CONNECTOR_VERSION_ARN (set NORTHSTAR_RUN_TOKEN)" >&2; exit 2; }
    [[ $2 =~ ^arn:aws:lambda:eu-west-2:([0-9]{12}):microvm-image:[a-zA-Z0-9-]+$ ]] || exit 2
    account_id=${BASH_REMATCH[1]}
    [[ $3 =~ ^[0-9]+([.][0-9]+)?$ ]] || exit 2
    [[ $4 =~ ^arn:aws:lambda:eu-west-2:${account_id}:network-connector:nc-[a-zA-Z0-9-]+:[1-9][0-9]*$ ]] || exit 2
    token=${NORTHSTAR_RUN_TOKEN:?Set a stable client token for this job}
    [[ $token =~ ^[A-Za-z0-9_-]{1,128}$ ]] || exit 2
    request=$(jq -n --arg image "$2" --arg version "$3" --arg connector "$4" --arg token "$token" '{
      imageIdentifier: $image,
      imageVersion: $version,
      ingressNetworkConnectors: ["arn:aws:lambda:eu-west-2:aws:network-connector:aws-network-connector:NO_INGRESS"],
      egressNetworkConnectors: [$connector],
      maximumDurationInSeconds: 1800,
      idlePolicy: {maxIdleDurationSeconds: 1800, suspendedDurationSeconds: 0, autoResumeEnabled: false},
      logging: {disabled: {}},
      clientToken: $token
    }')
    if [[ $1 == render ]]; then
      printf '%s\n' "$request"
      exit 0
    fi

    lock_controller
    [[ ! -e $evidence/request.json && ! -e $evidence/launches-disabled ]] ||
      { echo "A launch has already been attempted or teardown has started." >&2; exit 1; }
    review=$(launch_review "$request") || { echo "Provisioning, package or CloudTrail launch prerequisite failed." >&2; exit 1; }
    if [[ $1 == launch-plan ]]; then
      printf '%s\n' "$review" > "$evidence/launch-review.json"
      exit 0
    fi
    [[ $review == "$(cat "$evidence/launch-review.json")" ]] || exit 1
    require_approval launch "$evidence/launch-review.json" "$5" || exit 1
    role=$(terraform output -raw launcher_role_arn)
    caller=$(aws_json sts get-caller-identity | jq -er .Arn)
    [[ $caller == "arn:aws:sts::$account_id:assumed-role/${role##*/}/"* ]] ||
      { echo "Use the dedicated lifecycle launcher role." >&2; exit 1; }
    active=$(active_vms "$2")
    [[ $active == '[]' ]] || { echo "Another VM is active for this image." >&2; exit 1; }

    terraform output -json > "$evidence/terraform-outputs.json"
    jq -n --arg arn "$caller" '{arn:$arn}' > "$evidence/launcher-caller.json"
    printf '%s\n' "$request" > "$evidence/request.json"
    # The CLI retries transient failures with the same idempotency token, at most three attempts.
    # Preserve the request even on an ambiguous response so a second process cannot launch.
    microvm run-microvm --cli-input-json "$request" > "$evidence/launch.json"
    jq -e '.microvmId | strings | select(length > 0)' "$evidence/launch.json"
    ;;
  status)
    [[ $# == 1 ]] || exit 2
    lock_controller
    id=$(jq -er '.microvmId | strings | select(test("^[A-Za-z0-9-]+$"))' "$evidence/launch.json")
    status=$(microvm get-microvm --microvm-identifier "$id")
    jq -ce --arg id "$id" 'select(.microvmId == $id and (.state | type) == "string")' <<< "$status" >> "$evidence/status.jsonl"
    printf '%s\n' "$status"
    ;;
  drain)
    [[ $# == 1 ]] || exit 2
    lock_controller
    touch "$evidence/launches-disabled"
    image=$(terraform output -raw image_arn)
    for ((attempt = 0; attempt < 36; attempt++)); do
      inventory=$(microvm list-microvms --image-identifier "$image")
      printf '%s\n' "$inventory" > "$evidence/inventory.json"
      active=$(jq -ce 'if (.items | type) == "array" then [.items[] | select(.state != "TERMINATED")] else error("missing VM inventory") end' <<< "$inventory")
      [[ $active == '[]' ]] && exit 0
      while IFS= read -r id; do
        [[ -n $id ]] || continue
        [[ $id =~ ^[A-Za-z0-9-]+$ ]] || exit 1
        # Record the intent first, including ambiguous termination responses.
        touch "$evidence/manual-terminate-$id"
        microvm terminate-microvm --microvm-identifier "$id" > "$evidence/terminate-$id.json"
      done < <(jq -r '.[] | select(.state == "RUNNING" or .state == "SUSPENDED") | .microvmId' <<< "$active")
      sleep 5
    done
    echo "Timed out draining MicroVMs. Recheck AWS state before destroying the stack." >&2
    exit 1
    ;;
  destroy-plan)
    [[ $# == 2 ]] || { echo "Usage: $0 destroy-plan APPROVED_TFVARS_FILE" >&2; exit 2; }
    lock_controller
    [[ -f $evidence/launches-disabled && -s $evidence/inventory.json ]] || exit 1
    image=$(terraform output -raw image_arn)
    [[ $(active_vms "$image") == '[]' ]] || exit 1
    group=$(terraform output -raw build_log_group)
    aws_json logs filter-log-events --log-group-name "$group" > "$evidence/build-logs.json.tmp"
    jq -e '.events | type == "array" and length > 0' "$evidence/build-logs.json.tmp" >/dev/null || exit 1
    mv "$evidence/build-logs.json.tmp" "$evidence/build-logs.json"
    # CloudTrail resource indexing and delivery can lag. An independently exported
    # event record is required after any attempted launch, including ambiguous failures.
    if [[ -e $evidence/request.json ]]; then
      [[ -s $evidence/cloudtrail.json && -s $evidence/launch.json && -s $evidence/status.jsonl ]] || exit 1
      version=$(jq -er .imageVersion "$evidence/request.json")
      id=$(jq -er '.microvmId | select(test("^[A-Za-z0-9-]+$"))' "$evidence/launch.json")
      caller=$(jq -er .arn "$evidence/launcher-caller.json")
      manual=false
      [[ ! -e $evidence/manual-terminate-$id ]] || manual=true
      jq -es --arg id "$id" --argjson manual "$manual" '
        def timestamp:
          if type == "number" then .
          else sub("[+]00:00$"; "Z") | sub("[.][0-9]+Z$"; "Z") | fromdateiso8601
          end;
        [.[] | select(.microvmId == $id)] as $states |
        ([$states[] | select(.state == "TERMINATED")][-1] // error("missing terminal status")) as $terminal |
        (($terminal.terminatedAt | timestamp) - ($terminal.startedAt | timestamp)) as $seconds |
        select($seconds >= 0) |
        {microvmId:$id, observedRunning:any($states[]; .state == "RUNNING"),
         manualDrainRequested:$manual, elapsedSeconds:$seconds, terminal:$terminal}
      ' "$evidence/status.jsonl" > "$evidence/lifecycle-result.json" ||
        { echo "Missing terminal status and timestamps for $id." >&2; exit 1; }
      jq -e --arg image "$image" --arg version "$version" --arg id "$id" --argjson manual "$manual" --arg caller "$caller" '
        def lifecycle_event($name):
          .eventSource == "lambda.amazonaws.com" and .eventName == $name and
          .eventCategory == "Data" and .awsRegion == "eu-west-2";
        any(.Records[]?; lifecycle_event("RunMicrovm") and .userIdentity.arn == $caller and
          (.requestParameters.microvmImageArn // .requestParameters.imageIdentifier) == $image and
          .responseElements.microvmId == $id and .responseElements.microvmImageVersion == $version) and
        (if $manual then any(.Records[]?; lifecycle_event("TerminateMicrovm") and
          (.requestParameters.microvmIdentifier // .requestParameters.microvmId //
           .responseElements.microvmId) == $id) else true end)
      ' "$evidence/cloudtrail.json" >/dev/null || exit 1
    fi
    terraform output -json > "$evidence/terraform-outputs.json"
    python3 - "$evidence" <<'PYTHON'
import hashlib
from pathlib import Path
import sys

directory = Path(sys.argv[1])
with (directory / "SHA256SUMS").open("w") as manifest:
    for path in sorted(directory.iterdir()):
        if path.suffix not in {".json", ".jsonl"} or path.name == "destroy-review.json":
            continue
        manifest.write(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n")
PYTHON
    terraform plan -destroy -var-file="$2" -out="$evidence/destroy.tfplan"
    jq -nS --arg plan "$(digest "$evidence/destroy.tfplan")" \
      --arg evidence "$(digest "$evidence/SHA256SUMS")" \
      '{planSha256:$plan, evidenceManifestSha256:$evidence}' > "$evidence/destroy-review.json"
    ;;
  destroy-apply)
    [[ $# == 2 ]] || exit 2
    lock_controller
    [[ -f $evidence/launches-disabled ]] || exit 1
    require_approval destroy "$evidence/destroy-review.json" "$2" || exit 1
    [[ $(digest "$evidence/destroy.tfplan") == "$(jq -er .planSha256 "$evidence/destroy-review.json")" ]] || exit 1
    [[ $(digest "$evidence/SHA256SUMS") == "$(jq -er .evidenceManifestSha256 "$evidence/destroy-review.json")" ]] || exit 1
    (cd "$evidence" && shasum -a 256 -c SHA256SUMS) || exit 1
    image=$(terraform output -raw image_arn)
    [[ $(active_vms "$image") == '[]' ]] || exit 1
    terraform apply "$evidence/destroy.tfplan"
    remaining=$(terraform state list)
    [[ -z $remaining ]] || { printf '%s\n' "$remaining" >&2; exit 1; }
    ;;
  *)
    echo "Usage: $0 {provision-plan|provision-apply|render|launch-plan|run|status|drain|destroy-plan|destroy-apply}" >&2
    exit 2
    ;;
esac
