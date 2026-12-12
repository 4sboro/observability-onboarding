# Observability onboarding (`onboard`)

Catalog-driven onboarding of AWS services into Datadog. The catalog says what every
resource type gets (alerts, priority, dashboard panels); the CLI finds a service's
resources, generates Terraform inputs, and opens a PR. Nothing reaches Datadog
except through a merged PR.

```
catalog/                    source of truth (YAML, validated by JSON Schema)
  schemas/                  rules for every record type
  resource_types/           alb, ecs_service, apigw_http  (Create API pilot)
  dashboard_layers/         BIZ, L2, L3
  teams/                    one file per team (OpsGenie team, Slack, Datadog handles)
  services/                 one file per service (written by `onboard discover`)
onboard/                    Python CLI
terraform/
  modules/service_monitoring/   datadog_monitor per generated monitor
  templates/team_root.tf        copied once per team; reads generated JSON
  teams/<team>/                 generated: services/*.json, dashboards/*.json
  iam/observability_readonly_role/  read-only role for every AWS account
.github/workflows/ci.yml    validate, test, terraform validate; plan/apply when enabled
```

## 1. Install

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q                      # 17 tests, no cloud access needed
onboard validate-catalog
```

## 2. Test the connections (phase 2)

1. Deploy the read-only role in each AWS account you want to test:
   ```bash
   cd terraform/iam/observability_readonly_role
   terraform init && terraform apply -var='trusted_principal_arns=["arn:aws:iam::<platform-account>:role/<your-role>"]'
   ```
2. `cp config/onboard.example.yaml config/onboard.yaml` and fill in accounts, Datadog site, repo.
3. Export secrets (never commit them):
   ```bash
   export DD_API_KEY=...        # Datadog API key
   export DD_APP_KEY=...        # Datadog application key with read scopes
   export GITHUB_TOKEN=...      # fine-grained token: monitoring repo only, contents + PRs read/write
   export OPSGENIE_API_KEY=...  # read access to teams
   ```
   AWS: use credentials for the platform account role you trusted in step 1.
4. Run:
   ```bash
   onboard check-connections               # all systems
   onboard check-connections --skip github opsgenie   # one at a time while setting up
   ```
   Each account and region, Datadog key, GitHub repo and OpsGenie team prints PASS or FAIL with the reason.

## 3. Check the catalog against your Datadog

```bash
onboard verify-metrics
```

Confirms every metric name in the catalog exists in your Datadog org. **Run this
before trusting any generated monitor**: metric names and tag keys (`loadbalancer`,
`clustername`, `servicename`, `apiid`) follow Datadog's AWS integration naming but
must be confirmed in your account. A failure means fixing one catalog record.

## 4. Onboard a service

### The easy way: the wizard

```bash
onboard wizard
```

It asks the 8 questions (team, service, 1-Click or not, account, how to find the
resources, review alerts, tag backfill, preview), then writes the service record,
generates the Terraform files, and offers to open the PR. To try it without AWS,
choose "By a list of ARNs" in step 5.

### The same steps as separate commands

```bash
# Built with 1-Click (tagged):
onboard discover --service-id payments-api --team team-payments --env prod --tier 1 \
  --account 111111111111 --region us-east-1 --by tag --value payments-api \
  --one-click create-api --write

# Older service, built outside 1-Click:
onboard discover ... --by stack  --value payments-api-stack --write
onboard discover ... --by prefix --value payments-         --write   # needs Resource Explorer
onboard discover ... --by arns   --value arn:...,arn:...   --write
```

Then:

```bash
# Create catalog/teams/team-payments.yaml if the team is new (copy team-example.yaml).
onboard validate-catalog
onboard check-data payments-api          # Datadog has data for each resource?
onboard backtest payments-api            # approximate 30-day breach count per monitor
onboard generate team-payments --check-existing
git diff terraform/teams/team-payments   # review
onboard open-pr team-payments            # or commit and open the PR yourself
```

New services are written with `shadow_mode: true`: every alert goes to the team's
Slack handle. Set it to `false` after the 2-week shadow period to route P1/P2 to OpsGenie.

## 5. Apply

Before the first apply, configure a remote backend in `terraform/teams/<team>/main.tf`.
CI `plan` and `apply` jobs are off until you set repository variables
`ONBOARD_PLAN_ENABLED` and `ONBOARD_APPLY_ENABLED` to `true` and add secrets
`DD_API_KEY`, `DD_APP_KEY_READ`, `DD_APP_KEY_WRITE`. The apply job uses the
`datadog-production` GitHub environment, so you can require approval there.

## Adding a resource type

1. Add `catalog/resource_types/<id>.yaml` (copy `alb.yaml`).
2. `onboard validate-catalog && onboard verify-metrics && pytest -q`.
3. Add a test case for its ARN in `tests/test_catalog.py`.

## Known limits (v0.1)

- Ratio alerts have no minimum-traffic guard yet (noted on the rules); low-traffic
  services may need a higher threshold until it is added.
- Backtest is approximate: Datadog rolls up long ranges, so short spikes can hide.
- `open-pr` uses a token; move to a GitHub App before production.
- Only three resource types are in the catalog. Add the rest in gap-register order.
