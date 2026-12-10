# EKS validation checklist

Last updated: 2026-09-07

The Kubernetes deploy target is built and tested without an AWS account: the driver runs against `kind` in CI and the
EKS-specific values are golden-tested against the official chart (spec `docs/specs/2026-09-07-n8n-topology-and-kubernetes.md`,
section 4.7.2). This checklist is what the first customer engagement on EKS walks through. Anything that fails here is a
bug against the spec, not a new feature.

## 1. Cluster access

- [ ] EKS cluster on Kubernetes 1.25 or newer (`kubectl version`), access mode `API` or `API_AND_CONFIG_MAP`.
- [ ] An IAM principal for the dashboard with an **access entry** on the cluster (`eks:DescribeCluster` plus a cluster
      access policy that allows namespace create, Secrets, Deployments, Services, Ingresses, PVCs, ConfigMaps, ServiceAccounts
      in the `n8n-*` namespaces). Least privilege: `AmazonEKSEditPolicy` scoped to those namespaces, or a custom policy.
- [ ] Either an access key pair for that principal stored as `$AWS_<CLUSTER>_ACCESS_KEY_ID` and
      `$AWS_<CLUSTER>_SECRET_ACCESS_KEY` in Settings > Secrets, or the dashboard running on AWS with an instance or IRSA
      role (no keys; the cluster record then carries no key refs).
- [ ] Cluster registered in Settings > Targets with `auth: aws-iam`, region, and cluster name; **Test** reports nodes,
      version, and every RBAC check green.

## 2. Ingress

- [ ] AWS Load Balancer Controller installed (`kubectl -n kube-system get deploy aws-load-balancer-controller`).
- [ ] Subnets tagged for ALB discovery (`kubernetes.io/role/elb` on public subnets).
- [ ] An ACM certificate for the instance hostnames (a wildcard for the cluster's host suffix is the simplest);
      its ARN on the cluster record as `cert_arn`, `ingress_class: alb`.
- [ ] DNS: the hostname (or the suffix wildcard) points at the ALB created for the first release.
- [ ] After a deploy, `kubectl -n <ns> get ingress` shows an ADDRESS and the n8n login page loads over HTTPS.

## 3. Database (RDS PostgreSQL)

- [ ] RDS PostgreSQL 18 (or 16+) reachable from the cluster's security group on 5432, one database and user per instance.
- [ ] `rds.force_ssl` on; the RDS CA bundle (`global-bundle.pem`) stored as a secret ref, given on the form as the
      database SSL CA so the chart mounts it (`database.ssl.ca`).
- [ ] Password as a secret ref (`$<NAME>`), never inline.
- [ ] Deploy with `database: external`; the main pod reaches `Ready` and the n8n log shows the migrations ran.

## 4. Redis (ElastiCache)

- [ ] ElastiCache for Redis 7 with in-transit encryption **on** (the form's `redis_tls` flag) and an AUTH token stored as
      a secret ref.
- [ ] Reachable from the cluster's security group on 6379; queue mode deploys show workers connected in the main log
      (`Worker ... registered`) and `QUEUE_HEALTH_CHECK_ACTIVE` probes pass.

## 5. Binary data on S3 (optional, needs an n8n Enterprise license)

- [ ] S3 bucket in the cluster's region; an IAM role for IRSA with `s3:GetObject/PutObject/DeleteObject/ListBucket` on it.
- [ ] Role ARN on the form (`s3_role_arn`); the chart sets `serviceAccount.awsRoleArn` and `s3.auth.autoDetect`.
- [ ] Alternative without IRSA: access key pair as secret refs.

## 6. Secrets

- [ ] Default `secrets: managed`: the dashboard creates `<release>-core`, `-db`, `-redis`, `-runners`, `-s3` Secrets in
      the release namespace from its store. Confirm with `kubectl -n <ns> get secrets`.
- [ ] Alternative `secrets: external`: External Secrets Operator syncs those names from Secrets Manager; the dashboard
      writes no Secrets. Confirm the `ExternalSecret` objects are `SecretSynced` before the first deploy.

## 7. Existing release (adopt)

- [ ] For a customer already running the chart: Settings > Targets > Releases lists it as **unmanaged**; **Adopt** reads `helm get values --all`, records the topology, and the row turns managed. Inline secrets in their values are redacted in the stored copy; secret *names* (`existingSecret`, `passwordSecret.name`) are kept.
- [ ] **Register** with an n8n API key afterwards makes it a managed instance without a redeploy.

## 8. Round trip

- [ ] `tests/test_k8s_integration.py` with `AGD_TEST_KUBECONFIG` pointing at the cluster passes (standalone sqlite release
      deploys and uninstalls).
- [ ] A queue-mode release (2 workers, 1 webhook processor, RDS, ElastiCache) deploys, `Status` in Settings > Targets shows
      every role ready, **Register** turns it into a managed instance, and a webhook workflow fires through the ALB.
- [ ] `Rollback` to the previous revision and `Uninstall` (history kept) both complete from the dashboard.

## Known gaps (2026-09-07)

- The task-runner stdlib allowlist ConfigMap (`taskRunners.customConfig`) is not generated on Kubernetes yet; Docker
  bundles get it.
- Multi-main, KEDA/HPA autoscaling, and ALB session stickiness are `values_extra` passthrough only.
