# Samples (synthetic)

| File | Content |
|---|---|
| `sample_portfolio.zip` | invented portfolio: Python Flask API + a v2 copy, Node portal and admin dashboard sharing a copied library, C# solution, Java Spring CRM with SQL schema, reporting DB repeating the schema, PHP shop (+ an old release as a nested ZIP), ops scripts/compose/Terraform, loose scripts, a Git repository, and a three-package Dynamics 365 F&O repository. Contains deliberately planted, invalid credential-like strings and insecure patterns for the detectors to find. Rebuild with `cia make-sample samples/sample_portfolio.zip`. |
| `sample_edge_cases.zip` | archive-safety edge cases: `../` traversal, a 12 MiB zip-bomb-like entry, an entry flagged as encrypted, a duplicate entry name, case-only name collision, Windows reserved name, Arabic/accented names, a double-extension executable name, an empty file |
| `reports/sample_portfolio/` | reports generated from `sample_portfolio.zip` (COMPLETE coverage) incl. SBOMs and the D365 deliverables in `d365/` |
| `reports/edge_cases/` | reports generated from `sample_edge_cases.zip` (INCOMPLETE - shows how blocked and encrypted entries are reported) |

Absolute paths inside the sample reports refer to the environment they were generated in.
