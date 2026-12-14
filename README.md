# ai-infra-dashboard

GPU usage dashboards for OpenShift AI. Work in progress; see `docs/`.

## Decisions for the team

- Idle alert `ClientGpuIdle` (`rules/alerts.rules.yaml`): `idle_threshold` 0.05 (busy below 5% of allocated GPUs) and `idle_for` 2h are placeholders. Change them in the rule and in `rules/tests/alerts.test.yaml` together.
