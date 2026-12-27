#!/usr/bin/env bash
# Run inside the evaluation VM only. Standalone pods expire after six hours.
# No changes to the original chain, PVs, registry, DNS, hosts or wallet are needed.
set -euo pipefail
umask 077
k() { sudo -n microk8s kubectl --request-timeout=30s "$@"; }
lab() { k --namespace=writ "$@"; }
pods=$(k get statefulsets -n default -o json | jq -e '
[.items[]
|select(.metadata.name |test("^(pod|senate|idempod|sentinel)-us-west1-[0-4]$"))
|select(.spec.template.spec.containers[0].image == "localhost:32000/weilliptic-platform:latest")
|(.metadata.name+"-0") as $host
|{apiVersion:"v1",kind:"Pod",metadata:{name:$host,labels:{app:"weilliptic"}},
  spec:{hostname:$host,subdomain:"weilliptic",setHostnameAsFQDN:true,
  automountServiceAccountToken:false,activeDeadlineSeconds:21600,restartPolicy:"OnFailure",
  volumes:[.spec.template.spec.volumes[]|{name:.name,emptyDir:{sizeLimit:"3Gi"}}],
  containers:[.spec.template.spec.containers[0] |
  {name,image,command,volumeMounts,env,imagePullPolicy:"Never"}
  |.env |= map(if .value then .value |= (gsub("weilliptic.default";"weilliptic.writ")) else . end)]}}]
|select(length==14)')
k create namespace writ
lab create -f - <<'YAML'
apiVersion: v1
kind: Service
metadata:
  name: weilliptic
spec:
  clusterIP: None
  publishNotReadyAddresses: true
  selector:
    app: weilliptic
YAML
start_group() {
  local role="$1"
  jq --arg role "$role-" '{apiVersion:"v1",kind:"List",items:map(select(.metadata.name|startswith($role)))}' <<<"$pods" | lab create -f -
  lab wait --for=condition=Ready --timeout=90s pod -l app=weilliptic
  if [[ $role == senate || $role == pod ]]; then
    for ip in $(lab get pods -o json | jq -r --arg role "$role-" '.items[] | select(.metadata.name|startswith($role)) | .status.podIP'); do
      for _ in {1..50}; do
        if curl -s --max-time 3 "http://$ip:50000/rest" >/dev/null; then break; fi
        sleep 2
      done
      curl -sS --max-time 3 "http://$ip:50000/rest" >/dev/null
    done
  fi
  sleep 15
}
register() {
  local role=$1 result
  local payload
  payload=$(jq -cn --arg role "$role" '{category:"ClusterManagement",request_type:"CreatePod",
    params:{serviceType:($role|ascii_upcase),endpoints:[range(5)|"\($role)-us-west1-\(.)-0.weilliptic.writ.svc.cluster.local:8000"]}}')
  result=$(curl --fail --silent --show-error --max-time 100 -H 'Content-Type: application/json' -d "$payload" "http://$target/rest")
  printf '%s\n' "$result"
  if [[ $role == pod ]]; then
    local ticket
    ticket=$(jq -er .transaction_id <<<"$result")
    for _ in {1..60}; do
      result=$(curl -fsS --max-time 10 -F "txn_ticket=$ticket" "http://$target/txstatus")
      if jq -e '.status=="Finalized"' <<<"$result" >/dev/null; then echo 'WeilPod finalized'; return 0; fi
      if jq -e '.status=="Failed"' <<<"$result" >/dev/null; then break; fi
      sleep 2
    done
    echo "WeilPod registration unconfirmed: $result" >&2; exit 1
  fi
}
start_group idempod
start_group senate
target=$(lab get pod senate-us-west1-0-0 -o jsonpath='{.status.podIP}'):50000
register senate
start_group pod
register pod
start_group sentinel
lab get pods
