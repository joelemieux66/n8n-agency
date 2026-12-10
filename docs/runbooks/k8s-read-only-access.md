# Read-only Kubernetes access for n8n Agency

How to give Agency a cluster account that can see n8n Helm releases but change nothing. Manifest:
[`deploy/rbac/agency-reader.yaml`](../../deploy/rbac/agency-reader.yaml).

## What the account needs

| Permission | Scope | Why |
|---|---|---|
| get, list pods, namespaces, nodes | cluster | Targets page, per-role health, the namespace walk below |
| get, list deployments, statefulsets | cluster | Release workloads (`helm.workloads`) |
| get, list ingresses | cluster | Release addresses |
| get, list secrets | **each namespace that holds an n8n release** | Helm stores release state in Secrets (`sh.helm.release.v1.<release>.v<N>`); without them `helm list` and `helm history` see nothing |

Agency first runs `helm list -A`. With Secrets readable only per namespace that is forbidden, so it lists the
namespaces and runs `helm list -n <ns>` in each (8 at a time), skipping the ones it may not read
(`backend/modules/k8s_mgr/helm.py`, since 2026-12-09). Release detail uses the release's own namespace.

**Trade-off.** Reading Secrets in a release namespace also reads the n8n encryption key and database passwords
there. Grant it only in namespaces that hold n8n releases, never cluster-wide, and keep the kubeconfig for this
account in the Agency secrets store (`$KUBECONFIG_...` ref), not on disk.

## Apply

The Role and RoleBinding in the file name a placeholder namespace, so apply the file once per release namespace:

```bash
for ns in n8n-dev n8n-staging n8n-prod; do sed "s/RELEASE_NAMESPACE/$ns/" deploy/rbac/agency-reader.yaml | kubectl apply -f -; done
```

The ServiceAccount, ClusterRole and ClusterRoleBinding are re-applied on each pass, which is harmless.

## Check

```bash
kubectl auth can-i list secrets -n n8n-dev --as=system:serviceaccount:kube-system:agency-reader
```

Expect `yes` in release namespaces, `no` in `kube-system` and other namespaces, and `no` for any write
(`kubectl auth can-i delete secrets -n n8n-dev --as=...`).

## Credentials for Agency

Give Agency a short-lived token for the account, not a long-lived token Secret. A bound token expires on its own
and is not stored in the cluster, so a leaked copy stops working.

```bash
TOKEN=$(kubectl create token agency-reader -n kube-system --duration=720h)
SERVER=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
# --flatten embeds the CA even when your kubeconfig points at a certificate-authority file.
CA=$(kubectl config view --minify --flatten -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')
[ -n "$CA" ] || echo "no CA data: check the cluster entry before going on" >&2
# The file holds a bearer token: create it readable by you only.
(umask 077; cat > agency-reader.kubeconfig) <<KUBE
apiVersion: v1
kind: Config
clusters: [{name: cluster, cluster: {server: "$SERVER", certificate-authority-data: "$CA"}}]
users: [{name: agency-reader, user: {token: "$TOKEN"}}]
contexts: [{name: agency-reader, context: {cluster: cluster, user: agency-reader}}]
current-context: agency-reader
KUBE
```

Then:

1. Store the file's contents in the Agency secrets store (Settings > Secrets) as, for example,
   `KUBECONFIG_PROD_READER`, and delete the local file.
2. In Settings > Targets, set the cluster's kubeconfig to `$KUBECONFIG_PROD_READER`, then **Test**. Expect the
   reads to pass and every write check to fail.
3. Re-run the commands before the token expires and replace the secret's value. The API server may cap
   `--duration` (`--service-account-max-token-expiration`; managed clusters often do), so check the expiry
   `kubectl create token` actually gave: decode the token's `exp` claim.

On EKS, use the cluster's `aws-iam` auth instead of a token: map an IAM role to a group bound to the same
ClusterRole and Roles (an access entry or `aws-auth`), and give Agency that role's keys as `$refs`.

Avoid a `kubernetes.io/service-account-token` Secret. It never expires, and anyone who can read Secrets in its
namespace can read it.

## Local lab, 2026-12-09

On the local cluster (`n8n-enterprise-local`) the grant is applied to n8n-dev, n8n-obs, n8n-prod, n8n-staging and
n8n-tenant-1 to n8n-tenant-6. Checked: list secrets yes in those, no in ingress-nginx and kube-system, delete no;
Settings > Targets lists all 10 releases and release detail shows history.
