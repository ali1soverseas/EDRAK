"""The Usage tab: EDRAK's own, business-friendly view of what Langfuse records.

- langfuse_reader: workspace-scoped reads from Langfuse's public REST API
- normalize: raw Langfuse objects -> Generation / Trace records
- pricing: fallback prices for calls Langfuse did not price
- local: what EDRAK's database knows about runs (works without Langfuse)
- service: joins the two into KPIs, breakdowns, insights, runs and run detail
- demo: generated data for USAGE_DEMO=1 (development only)
"""
