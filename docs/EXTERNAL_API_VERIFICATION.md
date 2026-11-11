# External API Verification

Run at: 2026-11-11T18:49:01.001063+00:00

These are real HTTP calls from this machine. Failures are reported as failures; no simulated records are used as evidence.

| Service | URL | Status | Observation | Example | Seconds |
| --- | --- | --- | --- | --- | --- |
| g:Profiler GO | https://biit.cs.ut.ee/gprofiler/api/gost/profile/ | OK | 197 real GO terms returned | regulation of growth | 2.09 |
| Reactome | https://reactome.org/AnalysisService/identifiers/ | OK | 10 pathways; reactomeVersion= | Interleukin-4 and Interleukin-13 signaling | 1.32 |
| PubMed ESearch | https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi | OK | 3 real PMIDs: 42973320, 42928156, 42753428 | 42973320 | 1.49 |
| PubMed EFetch | https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi | OK | 3 records, 43 DOIs | Integrative Multi-Model Analysis Identifies a Core Gene Signature Associated with WEE1 Inhibitor Resistance, the Resista | 1.08 |

Galaxy and LLM services are not checked here because no credentials are configured. Their status is `CONFIG_REQUIRED` / `LLM not configured` respectively.
