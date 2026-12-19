# Presentation Outline

1. **Problem, scope, and design adjustments (Section 3.1):** Multi-operator EV
   fleets, safe site power limits, and tenant-specific pricing. Summarize
   practical implementation choices documented in `docs/adr/` compared with
   Assignment 2.
2. **Working system demo across three portals (Section 3.1):** Run the local
   stack (`tools/app/start.py`) or [clean-stack script](demo.md) and open the
   Operator (`/?portal=operator`), EV Driver (`/?portal=driver`), and Platform
   Ops (`/?portal=ops`) portals side by side to show site/tariff edits,
   maintenance-window enforcement, live session start/stop, power allocation,
   receipts, alerts, and tenant JSON export.
3. **Cloud deployment and resource management (Section 3.2):** Walk through
   the containerized multi-service topology in `compose.yaml`, independent
   worker scaling, and the offline-validated AWS Terraform profiles in
   `infra/aws/`.
4. **Workload and elasticity experiment (Section 3.3):** Present measured Low,
   Normal, and Peak demand results from `docs/evidence/` alongside the fixed,
   reactive, and predictive autoscaling comparisons (`artifacts/autoscaler/`)
   and MapReduce archive analytics.
5. **Operational feasibility drills (Section 3.4):** Highlight worker recovery
   under load, broker restart, PostgreSQL backup/restore, schema upgrade
   compatibility, `/health/ready`, `/api/v1/metrics`, and per-tenant rate
   limiting.
6. **Economic validation and lifecycle (Section 3.5):** Compare the three-tier
   economic model (AWS infrastructure, H.E.R.B.I.E. SaaS fees, operator sales)
   with observed DynamoDB item counts and review remaining gaps in
   [traceability](../product/traceability.md).
