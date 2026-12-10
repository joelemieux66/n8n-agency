# Worker health ping on Kubernetes

Status: HELD (2026-11-22). Specified, not built. Frosty decides when to pick it up.
Date: 2026-11-22
Owner: The maintainer
Scope: `backend/modules/queues/paths.py`, `backend/modules/k8s_mgr/helm.py`, the Workers view and Fleet > Load.

## What it is

A measured latency per worker pod on a Kubernetes instance, the same figure Docker instances already show.

## Today

| Runtime | How a worker row is built | Latency |
|---|---|---|
| Docker bundle, compose | Agency calls each worker's `/healthz` and `/healthz/readiness` on port 5678 and times the reply | measured |
| Kubernetes | `kubectl get pods`: up is the pod phase, ready is the Ready condition. No request reaches the worker | not measured |

Since 2026-11-22 the Kubernetes rows carry restarts and age from the same pod list, and the latency cell reads
"not measured".

## Why it is not a small change

- A worker pod has a pod IP only. The chart puts no Service or Ingress in front of the worker health port.
- Agency often runs outside the cluster and reaches the API server alone.
- The kubeconfig an operator registers for a read-only instance usually grants `get` and `list` on pods and
  nothing on the `pods/proxy` subresource.

## Design

1. Probe through the API server's pod proxy:
   `GET /api/v1/namespaces/{ns}/pods/{pod}:5678/proxy/healthz` and `.../healthz/readiness`, with the cluster
   session `kubeconfig.session(cluster)` already used for the pod list. No port-forward process, no new network path.
2. One request pair per worker pod per sample, in parallel, each under `C.SAMPLE_TIMEOUT_SEC`. A pool of 8 workers
   at a 5 s tick is 16 small requests per tick to the API server.
3. Permission check first: `kubectl auth can-i get pods/proxy -n {ns}` once per cluster, cached for 10 minutes.
   When it is refused, do not probe; the row keeps the pod-list state and latency stays "not measured" with the
   title "needs pods/proxy on the cluster role".
4. Off by default. Switch per instance under `queue.k8s_health_ping` on the instance record, set from the
   Thresholds form on the Workers view.
5. The stored and shown figure is labelled "via API server": it includes the API server hop and is not comparable
   with a Docker figure. `worker_samples.latency_ms` holds it; a new `latency_via` column (`direct`, `apiserver`)
   says which kind.
6. Ready stays the pod's Ready condition. The probe adds latency and a `note` when the worker answers non-200
   while the pod is Ready; it never overrides Ready.

## What the operator has to grant

A Role in the release namespace, bound to the identity in the registered kubeconfig:

```yaml
rules:
  - apiGroups: [""]
    resources: ["pods/proxy"]
    verbs: ["get"]
```

`pods/proxy` with `get` lets the holder send GET requests to any port of any pod in that namespace. That is wider
than reading pod state, and a customer's security review will ask about it. The doc for this feature has to say so.

## Order of work

| Step | What | Proof |
|---|---|---|
| 1 | `helm.pod_proxy_get(sess, ns, pod, port, path)` and the `can-i` check | unit test on the command line built; kind job answers 200 from a worker |
| 2 | Probe in `_k8s_workers` behind the per-instance switch | pg-order rows show a latency; with the role removed they show "not measured" and no error |
| 3 | `latency_via` column, the label in both tables | screenshot of a mixed fleet |
| 4 | Guide section with the Role and the security note | reviewed |

## Open questions

1. Whether the API server hop makes the figure too noisy to be useful. Measure on pg-order before step 3.
2. Whether to probe webhook and main pods the same way, or workers only.
3. In-cluster installs (the Helm package) can call pod IPs directly. Decide whether that path is worth a second
   code branch or whether the pod proxy serves both.
