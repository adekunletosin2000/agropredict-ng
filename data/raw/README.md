# Local yield CSV drop

Put a verified CSV at `data/raw/yields.csv` to use it instead of the online yield
sources. Required columns:

```text
region_id,year,crop,yield_mt_ha
```

`region_id` must be a stable code (for example `NGA` or an admin code); `crop`
must be `maize`, `sorghum`, or `cassava`; yield must be a positive numeric value
in metric tonnes per hectare. Each crop/year/region row must be unique.

An optional `yields.metadata.json` alongside the CSV can declare `source`,
`url`, and `license`. If omitted, the generated lineage says the source is
user-provided and the license is undeclared. The importer tags the run `Local
CSV`; it does not claim that a user file is public or independently verified.
